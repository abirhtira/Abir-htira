# TinyML Attack Detection

A reproducible experiment for binary network-traffic classification. It compares a Random Forest baseline with a TensorFlow/Keras LSTM, applies 50% post-training magnitude pruning, and benchmarks float32, float16, and int8 dynamic-range TensorFlow Lite exports.

This repository contains the experiment code, not validated performance claims. Run the pipeline on a real, documented dataset before reporting any result.

## Pipeline

1. Load a CSV with a binary target column: `0` for normal traffic and `1` for attacks.
2. Stratify into train and held-out test sets.
3. Impute and standardize numeric features; impute and one-hot encode categorical features. Fit preprocessing on training data only.
4. Apply SMOTE to training data only and print class counts before and after resampling.
5. Train a Random Forest baseline and an LSTM (`unroll=True`).
6. Zero the 50% smallest-magnitude values among the LSTM's matrix weights. The pruned model is not fine-tuned afterward.
7. Convert a fixed-batch-one copy to TFLite float32, float16, and int8 dynamic-range quantization.
8. Benchmark CPU inference with one TFLite thread, batch size one, and warm-up calls. Record accuracy, precision, recall, F1, false-positive rate, confusion matrix, raw/gzip model size, mean latency, and p99 latency.
9. Write `results/results.csv`, `results/tradeoff.png`, and `results/run_info.json`.

The LSTM reshapes each tabular row's feature vector into the requested number of steps; it does not group different CSV rows into packet-time windows. With the default `--timesteps 1`, each row is represented as one step with all features. Larger values divide the feature vector across more steps (padding the final step when required). Therefore, this pipeline does not yet model temporal dependencies between packets or flows.

## Requirements

- Python 3.10 or 3.11
- A CSV dataset, unless using the synthetic smoke test
- Optional: Wireshark/TShark for PCAP feature extraction

Install in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

If PowerShell blocks activation, run `Set-ExecutionPolicy -Scope Process Bypass` in that terminal and activate again.

## Train and evaluate

Put a binary-labeled CSV at `data\dataset.csv` and run:

```powershell
python src\train_eval.py --data data\dataset.csv --label-col label --epochs 20
```

To change how each row's features are arranged for the LSTM, set the step count, for example:

```powershell
python src\train_eval.py --data data\dataset.csv --label-col label --epochs 20 --timesteps 8
```

The target must contain exactly the integer values `0` and `1`. For a multi-class dataset, create and document a binary mapping before training. The script reports invalid labels, missing files, insufficient SMOTE samples, and failed conversions as errors rather than silently skipping model variants.

### Reproduce with the public NSL-KDD benchmark

NSL-KDD is a historical intrusion-detection benchmark derived from simulated network activity. It is a real, published benchmark dataset, but it is **not a capture of current live network traffic**. The helper downloads a pinned copy of its official train/test files, drops the difficulty field, and maps `normal` to `0` and every attack type to `1`:

```powershell
python src\prepare_nsl_kdd.py
python src\train_eval.py --train-data data\nsl_kdd_train.csv --test-data data\nsl_kdd_test.csv --label-col label --dataset-name "NSL-KDD benchmark (official split)" --epochs 5
```

The official test file stays separate from training and SMOTE. No test records are used to fit preprocessing or the models. The source copy is pinned to [Jehuty4949/NSL_KDD](https://github.com/Jehuty4949/NSL_KDD/tree/27bbbdf5c5cccf9970b8b6037a0f19dc09c5a0a9); see the [dataset background](https://www.unb.ca/cic/datasets/nsl.html). Downloaded dataset CSVs are ignored by Git and are not published with the portfolio.

## Optional PCAP feature extraction

Each capture must have a known ground-truth label. TShark extracts packet fields and per-flow packet count, byte count, duration, and inter-arrival time. Labeling every packet in a capture with one class is only appropriate when the capture is known to contain that class.

```powershell
python src\extract_features.py --pcap captures\attack.pcap --label 1 --output data\attack.csv
```

For a normal capture, use `--label 0` and a different output path. Combine labeled CSVs into `data\dataset.csv` after checking their feature columns.

## Synthetic smoke test

```powershell
python src\train_eval.py --synthetic --epochs 2
```

This verifies the software path only. Synthetic results are not network-security results and must not be used as evidence in a CV, report, or application.

## Results

Measured on the NSL-KDD official train/test split (125,973 training rows; 22,543 held-out test rows), binary target (`normal` = 0, all attack categories = 1), five epochs, seed 42. The dataset is a historical benchmark based on simulated activity, not live modern traffic. Results are specific to this dataset and setup.

| Model | Accuracy | Precision | Recall | F1 | FPR | Model size (KB) | Gzip size (KB) | Mean latency (ms) | P99 latency (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Random Forest | 0.7833 | 0.9686 | 0.6400 | 0.7707 | 0.0274 | 8029.76 | 7802.80 | 7.5587 | 15.3623 |
| LSTM (Keras) | 0.7551 | 0.9188 | 0.6250 | 0.7440 | 0.0730 | 265.09 | 170.92 | 6.3125 | 11.9976 |
| LSTM pruned (Keras) | 0.7626 | 0.9202 | 0.6383 | 0.7537 | 0.0731 | 265.09 | 139.31 | 6.4603 | 13.0603 |
| LSTM pruned (TFLite float32) | 0.7626 | 0.9202 | 0.6383 | 0.7537 | 0.0731 | 67.61 | 38.93 | 0.0152 | 0.0370 |
| LSTM pruned (TFLite float16) | 0.7626 | 0.9202 | 0.6383 | 0.7537 | 0.0731 | 36.70 | 22.03 | 0.0099 | 0.0262 |
| LSTM pruned (TFLite int8 dynamic range) | 0.7630 | 0.9203 | 0.6391 | 0.7543 | 0.0731 | 21.95 | 13.61 | 0.0152 | 0.0349 |

### Live portfolio dashboard

Open [`dashboard/`](dashboard/) locally through a web server or visit the dashboard in the published portfolio at `https://abirhtira.github.io/Abir-htira/tinyml-attack-detection/dashboard/` (when GitHub Pages is enabled for the portfolio repository). The page loads `results/results.csv` and `results/run_info.json` at runtime. Replace those generated result files with the output from a new run and publish the changes to refresh the dashboard. Synthetic runs are prominently marked as smoke tests.

Latency is machine- and runtime-dependent. It measures model inference (preprocessing excluded) on 1,000 held-out samples in this Python process and should only be compared on the same hardware and software setup. Keras and Random Forest predictions are batched for metric calculation; latency is measured one sample at a time. The benchmark is CPU-only (TFLite uses one thread); it does not evaluate a TPU, microcontroller, energy use, or real-time scheduling guarantees. Gzip size is a transport/storage comparison, not the runtime model footprint.

## Limitations and next steps

- SMOTE may not be suitable for every dataset; document its use and compare against an unresampled baseline for scientific conclusions.
- Magnitude pruning is applied after training without fine-tuning; accuracy may decrease. Sparse weights do not guarantee smaller or faster inference on every runtime.
- Int8 uses dynamic-range weight quantization; activations and model I/O remain floating point. Full integer quantization with representative calibration data is a separate experiment.
- The LSTM uses a feature-axis reshape, not a temporal window over consecutive packets; temporal sequence modeling is a future improvement.
- Next steps: compare quantization-aware training, evaluate supported Edge TPU/hardware-accelerator deployment, and analyze real-time schedulability on the intended target.

## Publishing with the portfolio

This project and dashboard live inside the portfolio's Git repository. The results CSV, metadata, and trade-off chart are tracked so that GitHub Pages can serve them; datasets and trained models stay excluded by `.gitignore`. Review the dataset license and remove sensitive data before publishing updated results. GitHub Pages must be enabled for the portfolio repository (Settings → Pages, deploy from the `main` branch and root folder).
