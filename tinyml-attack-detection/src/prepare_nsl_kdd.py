#!/usr/bin/env python
"""Download the NSL-KDD benchmark and prepare its official binary train/test split."""

from __future__ import annotations

import argparse
import io
from pathlib import Path
from urllib.request import urlopen

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
DATASET_REVISION = "27bbbdf5c5cccf9970b8b6037a0f19dc09c5a0a9"
BASE_URL = (
    "https://raw.githubusercontent.com/Jehuty4949/NSL_KDD/"
    f"{DATASET_REVISION}/"
)
FEATURES = [
    "duration",
    "protocol_type",
    "service",
    "flag",
    "src_bytes",
    "dst_bytes",
    "land",
    "wrong_fragment",
    "urgent",
    "hot",
    "num_failed_logins",
    "logged_in",
    "num_compromised",
    "root_shell",
    "su_attempted",
    "num_root",
    "num_file_creations",
    "num_shells",
    "num_access_files",
    "num_outbound_cmds",
    "is_host_login",
    "is_guest_login",
    "count",
    "srv_count",
    "serror_rate",
    "srv_serror_rate",
    "rerror_rate",
    "srv_rerror_rate",
    "same_srv_rate",
    "diff_srv_rate",
    "srv_diff_host_rate",
    "dst_host_count",
    "dst_host_srv_count",
    "dst_host_same_srv_rate",
    "dst_host_diff_srv_rate",
    "dst_host_same_src_port_rate",
    "dst_host_srv_diff_host_rate",
    "dst_host_serror_rate",
    "dst_host_srv_serror_rate",
    "dst_host_rerror_rate",
    "dst_host_srv_rerror_rate",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data")
    return parser.parse_args()


def download_split(filename: str) -> pd.DataFrame:
    url = f"{BASE_URL}{filename}"
    with urlopen(url, timeout=60) as response:
        content = response.read()
    frame = pd.read_csv(io.BytesIO(content), header=None)
    if frame.shape[1] != len(FEATURES) + 2:
        raise ValueError(
            f"Unexpected NSL-KDD schema in {filename}: expected 43 columns, "
            f"received {frame.shape[1]}."
        )

    frame.columns = FEATURES + ["attack_type", "difficulty"]
    attack_type = frame.pop("attack_type").astype(str).str.strip().str.rstrip(".")
    frame.pop("difficulty")
    frame["label"] = (attack_type.str.lower() != "normal").astype("int8")
    if frame["label"].nunique() != 2:
        raise ValueError(f"{filename} did not contain both normal and attack records.")
    return frame


def prepare(output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    train_path = output_dir / "nsl_kdd_train.csv"
    test_path = output_dir / "nsl_kdd_test.csv"
    train = download_split("KDDTrain%2B.csv")
    test = download_split("KDDTest%2B.csv")
    train.to_csv(train_path, index=False)
    test.to_csv(test_path, index=False)
    print(f"NSL-KDD training records: {len(train):,} -> {train_path}")
    print(f"NSL-KDD official test records: {len(test):,} -> {test_path}")
    print(
        "Train labels:",
        {int(label): int(count) for label, count in train["label"].value_counts().sort_index().items()},
    )
    print(
        "Test labels:",
        {int(label): int(count) for label, count in test["label"].value_counts().sort_index().items()},
    )
    return train_path, test_path


if __name__ == "__main__":
    prepare(parse_args().output_dir)
