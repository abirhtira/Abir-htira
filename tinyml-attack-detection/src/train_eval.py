#!/usr/bin/env python
"""Train, compress, and benchmark binary network-traffic classifiers."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import random
import time
from datetime import datetime, timezone
from collections import Counter
from pathlib import Path

import joblib
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import tensorflow as tf
from imblearn.over_sampling import SMOTE
from imblearn.pipeline import Pipeline as ImbalancedPipeline
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler


ROOT = Path(__file__).resolve().parents[1]
RANDOM_STATE = 42
BATCH_SIZE = 64
PRUNING_FRACTION = 0.5


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare Random Forest, LSTM and compact TensorFlow Lite models."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--data", type=Path, help="CSV file containing the target column.")
    source.add_argument("--synthetic", action="store_true", help="Run a synthetic smoke test.")
    parser.add_argument("--train-data", type=Path, help="Training CSV for a predefined split.")
    parser.add_argument("--test-data", type=Path, help="Held-out test CSV for a predefined split.")
    parser.add_argument("--label-col", default="label", help="Binary target column (0/1).")
    parser.add_argument("--dataset-name", help="Dataset name to show in result metadata.")
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--timesteps", type=int, default=1)
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    return parser.parse_args()


def set_seeds() -> None:
    random.seed(RANDOM_STATE)
    np.random.seed(RANDOM_STATE)
    tf.keras.utils.set_random_seed(RANDOM_STATE)


def load_data(args: argparse.Namespace) -> pd.DataFrame:
    if args.synthetic:
        from sklearn.datasets import make_classification

        features, labels = make_classification(
            n_samples=1200,
            n_features=16,
            n_informative=10,
            n_redundant=2,
            weights=[0.85, 0.15],
            class_sep=1.2,
            random_state=RANDOM_STATE,
        )
        data = pd.DataFrame(
            features, columns=[f"feature_{index}" for index in range(features.shape[1])]
        )
        data[args.label_col] = labels
        return data

    if not args.data.is_file():
        raise FileNotFoundError(f"Dataset not found: {args.data}")
    return pd.read_csv(args.data)


def validate_data(data: pd.DataFrame, label_col: str) -> pd.DataFrame:
    if label_col not in data:
        raise ValueError(f"Target column '{label_col}' was not found in the CSV.")
    data = data.dropna(subset=[label_col]).copy()
    labels = set(pd.unique(data[label_col]))
    if labels != {0, 1}:
        raise ValueError(
            f"Target '{label_col}' must contain exactly 0 (normal) and 1 (attack); "
            f"found {sorted(map(str, labels))}."
        )
    if len(data.columns) < 2:
        raise ValueError("The dataset must contain at least one feature column.")
    return data


def create_preprocessor(features: pd.DataFrame) -> ColumnTransformer:
    numeric = [
        column for column in features.columns
        if pd.api.types.is_numeric_dtype(features[column])
    ]
    categorical = [column for column in features.columns if column not in numeric]
    transformers = []
    if numeric:
        transformers.append(
            (
                "numeric",
                Pipeline(
                    [
                        ("imputer", SimpleImputer(strategy="median")),
                        ("scaler", StandardScaler()),
                    ]
                ),
                numeric,
            )
        )
    if categorical:
        transformers.append(
            (
                "categorical",
                Pipeline(
                    [
                        ("imputer", SimpleImputer(strategy="most_frequent")),
                        ("onehot", OneHotEncoder(handle_unknown="ignore", sparse_output=False)),
                    ]
                ),
                categorical,
            )
        )
    return ColumnTransformer(transformers, remainder="drop")


def reshape_sequences(features: np.ndarray, timesteps: int) -> tuple[np.ndarray, int]:
    if timesteps < 1:
        raise ValueError("--timesteps must be at least 1.")
    per_step = (features.shape[1] + timesteps - 1) // timesteps
    padded_width = per_step * timesteps
    if padded_width != features.shape[1]:
        features = np.pad(features, ((0, 0), (0, padded_width - features.shape[1])))
    return features.reshape((-1, timesteps, per_step)).astype(np.float32), per_step


def smote_training_data(features: np.ndarray, labels: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    counts = Counter(labels.tolist())
    print(f"Training class distribution before SMOTE: {dict(sorted(counts.items()))}")
    if min(counts.values()) < 2:
        raise ValueError("SMOTE requires at least two training samples in each class.")
    sampler = SMOTE(random_state=RANDOM_STATE, k_neighbors=min(5, min(counts.values()) - 1))
    balanced_features, balanced_labels = sampler.fit_resample(features, labels)
    print(
        "Training class distribution after SMOTE: "
        f"{dict(sorted(Counter(balanced_labels.tolist()).items()))}"
    )
    return balanced_features.astype(np.float32), balanced_labels.astype(np.int32)


def smote_neighbors(labels: pd.Series) -> int:
    counts = Counter(labels.tolist())
    if min(counts.values()) < 2:
        raise ValueError("SMOTE requires at least two training samples in each class.")
    return min(5, min(counts.values()) - 1)


def build_lstm(timesteps: int, features_per_step: int) -> tf.keras.Model:
    inputs = tf.keras.Input(shape=(timesteps, features_per_step), name="features")
    hidden = tf.keras.layers.LSTM(32, unroll=True, name="lstm")(inputs)
    hidden = tf.keras.layers.Dense(16, activation="relu", name="dense")(hidden)
    outputs = tf.keras.layers.Dense(1, activation="sigmoid", name="attack_probability")(hidden)
    model = tf.keras.Model(inputs, outputs)
    model.compile(optimizer="adam", loss="binary_crossentropy")
    return model


def magnitude_prune(model: tf.keras.Model, fraction: float = PRUNING_FRACTION) -> None:
    weights = model.get_weights()
    eligible = [(index, weight) for index, weight in enumerate(weights) if weight.ndim >= 2]
    total = sum(weight.size for _, weight in eligible)
    prune_count = int(total * fraction)
    magnitudes = np.concatenate([np.abs(weight).reshape(-1) for _, weight in eligible])
    prune_indices = np.argpartition(magnitudes, prune_count - 1)[:prune_count]
    offset = 0
    selected = np.zeros(total, dtype=bool)
    selected[prune_indices] = True
    for index, weight in eligible:
        mask = selected[offset : offset + weight.size].reshape(weight.shape)
        weight[mask] = 0
        weights[index] = weight
        offset += weight.size
    model.set_weights(weights)


def fixed_batch_copy(model: tf.keras.Model, timesteps: int, features_per_step: int):
    fixed_input = tf.keras.Input(
        batch_shape=(1, timesteps, features_per_step), name="features"
    )
    return tf.keras.models.clone_model(model, input_tensors=fixed_input)


def convert_tflite(
    model: tf.keras.Model,
    destination: Path,
    variant: str,
    timesteps: int,
    features_per_step: int,
) -> None:
    fixed_model = fixed_batch_copy(model, timesteps, features_per_step)
    fixed_model.set_weights(model.get_weights())
    converter = tf.lite.TFLiteConverter.from_keras_model(fixed_model)
    if variant in ("float16", "int8_dynamic"):
        converter.optimizations = [tf.lite.Optimize.DEFAULT]
    if variant == "float16":
        converter.target_spec.supported_types = [tf.float16]
    elif variant not in ("float32", "int8_dynamic"):
        raise ValueError(f"Unsupported TFLite variant: {variant}")
    try:
        destination.write_bytes(converter.convert())
    except Exception as error:
        raise RuntimeError(f"TFLite {variant} conversion failed: {error}") from error


def make_tflite_predictor(model_path: Path):
    interpreter = tf.lite.Interpreter(model_path=str(model_path), num_threads=1)
    interpreter.allocate_tensors()
    input_detail = interpreter.get_input_details()[0]
    output_detail = interpreter.get_output_details()[0]

    def predict(sample: np.ndarray) -> float:
        tensor = sample.reshape((1,) + sample.shape).astype(input_detail["dtype"])
        if np.issubdtype(input_detail["dtype"], np.integer):
            scale, zero_point = input_detail["quantization"]
            if scale <= 0:
                raise ValueError("TFLite input tensor has invalid quantization parameters.")
            bounds = np.iinfo(input_detail["dtype"])
            tensor = np.clip(np.round(tensor / scale + zero_point), bounds.min, bounds.max)
            tensor = tensor.astype(input_detail["dtype"])
        interpreter.set_tensor(input_detail["index"], tensor)
        interpreter.invoke()
        result = interpreter.get_tensor(output_detail["index"]).astype(np.float32)
        if np.issubdtype(output_detail["dtype"], np.integer):
            scale, zero_point = output_detail["quantization"]
            if scale <= 0:
                raise ValueError("TFLite output tensor has invalid quantization parameters.")
            result = (result - zero_point) * scale
        return float(result.reshape(-1)[0])

    return predict


def metrics_row(
    name: str,
    labels: np.ndarray,
    predictions: np.ndarray,
    model_bytes: bytes,
    latencies_ms: list[float],
) -> dict:
    decisions = (predictions >= 0.5).astype(np.int32)
    tn, fp, fn, tp = confusion_matrix(labels, decisions, labels=[0, 1]).ravel()
    return {
        "model": name,
        "accuracy": accuracy_score(labels, decisions),
        "precision": precision_score(labels, decisions, zero_division=0),
        "recall": recall_score(labels, decisions, zero_division=0),
        "f1": f1_score(labels, decisions, zero_division=0),
        "false_positive_rate": fp / (fp + tn) if fp + tn else 0.0,
        "confusion_matrix_tn_fp_fn_tp": f"{tn},{fp},{fn},{tp}",
        "model_size_kb": len(model_bytes) / 1024,
        "model_size_gzip_kb": len(gzip.compress(model_bytes)) / 1024,
        "inference_mean_ms": float(np.mean(latencies_ms)),
        "inference_p99_ms": float(np.percentile(latencies_ms, 99)),
    }


def benchmark(
    name: str,
    predictor,
    predict_batch,
    samples: np.ndarray,
    labels: np.ndarray,
    model_bytes: bytes,
):
    latency_samples = samples[: min(1000, len(samples))]
    for sample in latency_samples[: min(10, len(latency_samples))]:
        predictor(sample)
    predictions = np.asarray(predict_batch(samples), dtype=np.float32).reshape(-1)
    if len(predictions) != len(labels):
        raise ValueError(f"{name} returned a different number of predictions than test labels.")
    latencies_ms = []
    for sample in latency_samples:
        start = time.perf_counter_ns()
        predictor(sample)
        latencies_ms.append((time.perf_counter_ns() - start) / 1_000_000)
    return metrics_row(name, labels, predictions, model_bytes, latencies_ms)


def save_tradeoff(rows: list[dict], destination: Path) -> None:
    names = [row["model"] for row in rows]
    figure, axes = plt.subplots(1, 3, figsize=(15, 5))
    metrics = [
        ("f1", "F1 score"),
        ("model_size_kb", "Model size (KB)"),
        ("inference_mean_ms", "Mean latency (ms)"),
    ]
    for axis, (key, title) in zip(axes, metrics):
        axis.bar(range(len(rows)), [row[key] for row in rows])
        axis.set_title(title)
        axis.set_xticks(range(len(names)), names, rotation=45, ha="right")
        axis.grid(axis="y", alpha=0.25)
    figure.tight_layout()
    figure.savefig(destination, dpi=160)
    plt.close(figure)


def run(args: argparse.Namespace) -> list[dict]:
    if args.epochs < 1:
        raise ValueError("--epochs must be at least 1.")
    has_separate_splits = args.train_data is not None or args.test_data is not None
    if not has_separate_splits and args.data is None and not args.synthetic:
        raise ValueError("Provide --data, --synthetic, or both --train-data and --test-data.")
    if (args.train_data is None) != (args.test_data is None):
        raise ValueError("--train-data and --test-data must be provided together.")
    if has_separate_splits and (args.data is not None or args.synthetic):
        raise ValueError("Use either --data/--synthetic or the --train-data/--test-data pair.")
    set_seeds()
    if args.train_data is not None:
        train_data = validate_data(pd.read_csv(args.train_data), args.label_col)
        test_data = validate_data(pd.read_csv(args.test_data), args.label_col)
        feature_columns = [column for column in train_data.columns if column != args.label_col]
        if [column for column in test_data.columns if column != args.label_col] != feature_columns:
            raise ValueError("Training and test CSVs must have the same feature columns in the same order.")
        x_train_raw = train_data[feature_columns]
        y_train = train_data[args.label_col].astype(np.int32)
        x_test_raw = test_data[feature_columns]
        y_test = test_data[args.label_col].astype(np.int32)
        dataset_rows = len(train_data) + len(test_data)
        split_method = "provided train/test files"
        default_dataset_name = args.test_data.stem
    else:
        data = validate_data(load_data(args), args.label_col)
        features = data.drop(columns=[args.label_col])
        labels = data[args.label_col].astype(np.int32)
        x_train_raw, x_test_raw, y_train, y_test = train_test_split(
            features,
            labels,
            test_size=0.2,
            random_state=RANDOM_STATE,
            stratify=labels,
        )
        dataset_rows = len(data)
        split_method = "stratified 80/20 split"
        default_dataset_name = (
            "Synthetic smoke-test data" if args.synthetic else args.data.name
        )

    preprocessor = create_preprocessor(x_train_raw)
    x_train = np.asarray(preprocessor.fit_transform(x_train_raw), dtype=np.float32)
    x_test = np.asarray(preprocessor.transform(x_test_raw), dtype=np.float32)
    if not np.isfinite(x_train).all() or not np.isfinite(x_test).all():
        raise ValueError("Preprocessing produced non-finite feature values.")

    output_dir = args.output_dir.resolve()
    models_dir = output_dir / "models"
    results_dir = output_dir / "results"
    models_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)

    rf_pipeline = ImbalancedPipeline(
        [
            ("preprocessor", create_preprocessor(x_train_raw)),
            ("smote", SMOTE(random_state=RANDOM_STATE, k_neighbors=smote_neighbors(y_train))),
            (
                "classifier",
                RandomForestClassifier(n_estimators=200, random_state=RANDOM_STATE, n_jobs=1),
            ),
        ]
    )
    rf_pipeline.fit(x_train_raw, y_train)
    rf_path = models_dir / "random_forest.joblib"
    joblib.dump(rf_pipeline, rf_path, compress=3)
    rf_bytes = rf_path.read_bytes()

    rows = []
    rf_model = rf_pipeline.named_steps["classifier"]
    rows.append(
        benchmark(
            "random_forest",
            lambda sample: float(rf_model.predict_proba(sample.reshape(1, -1))[0, 1]),
            lambda samples: rf_model.predict_proba(samples)[:, 1],
            x_test,
            y_test.to_numpy(),
            rf_bytes,
        )
    )

    balanced_x, balanced_y = smote_training_data(x_train, y_train.to_numpy())
    x_train_seq, features_per_step = reshape_sequences(balanced_x, args.timesteps)
    x_test_seq, _ = reshape_sequences(x_test, args.timesteps)
    model = build_lstm(args.timesteps, features_per_step)
    model.fit(
        x_train_seq,
        balanced_y,
        epochs=args.epochs,
        batch_size=BATCH_SIZE,
        validation_split=0.1,
        verbose=0,
    )
    keras_path = models_dir / "lstm.keras"
    model.save(keras_path)
    rows.append(
        benchmark(
            "lstm_keras",
            lambda sample: float(model(sample[np.newaxis, ...], training=False).numpy()[0, 0]),
            lambda samples: model.predict(samples, batch_size=256, verbose=0).reshape(-1),
            x_test_seq,
            y_test.to_numpy(),
            keras_path.read_bytes(),
        )
    )

    magnitude_prune(model)
    pruned_path = models_dir / "lstm_pruned.keras"
    model.save(pruned_path)
    rows.append(
        benchmark(
            "lstm_pruned_keras",
            lambda sample: float(model(sample[np.newaxis, ...], training=False).numpy()[0, 0]),
            lambda samples: model.predict(samples, batch_size=256, verbose=0).reshape(-1),
            x_test_seq,
            y_test.to_numpy(),
            pruned_path.read_bytes(),
        )
    )

    for variant in ("float32", "float16", "int8_dynamic"):
        tflite_path = models_dir / f"lstm_pruned_{variant}.tflite"
        convert_tflite(model, tflite_path, variant, args.timesteps, features_per_step)
        rows.append(
            benchmark(
                f"lstm_pruned_tflite_{variant}",
                make_tflite_predictor(tflite_path),
                lambda samples, predict=make_tflite_predictor(tflite_path): np.asarray(
                    [predict(sample) for sample in samples]
                ),
                x_test_seq,
                y_test.to_numpy(),
                tflite_path.read_bytes(),
            )
        )

    result_path = results_dir / "results.csv"
    with result_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    save_tradeoff(rows, results_dir / "tradeoff.png")
    run_info = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_type": "synthetic" if args.synthetic else "real",
        "dataset_name": args.dataset_name or default_dataset_name,
        "dataset_source": (
            "https://github.com/Jehuty4949/NSL_KDD/tree/27bbbdf5c5cccf9970b8b6037a0f19dc09c5a0a9"
            if "nsl-kdd" in (args.dataset_name or default_dataset_name).lower()
            else None
        ),
        "dataset_note": (
            "NSL-KDD is a historical intrusion-detection benchmark based on simulated "
            "network activity, not a capture of current live network traffic."
            if "nsl-kdd" in (args.dataset_name or default_dataset_name).lower()
            else None
        ),
        "label_column": args.label_col,
        "split_method": split_method,
        "epochs": args.epochs,
        "timesteps": args.timesteps,
        "rows": dataset_rows,
        "training_samples": len(y_train),
        "test_samples": len(y_test),
        "latency_samples": min(1000, len(y_test)),
    }
    (results_dir / "run_info.json").write_text(
        json.dumps(run_info, indent=2), encoding="utf-8"
    )
    print(f"Results: {result_path}")
    print(f"Trade-off chart: {results_dir / 'tradeoff.png'}")
    print(pd.DataFrame(rows).to_string(index=False, float_format=lambda value: f"{value:.4f}"))
    return rows


if __name__ == "__main__":
    run(parse_args())
