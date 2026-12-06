#!/usr/bin/env python
"""Extract packet and per-flow features from a PCAP using TShark."""

from __future__ import annotations

import argparse
import csv
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path


FIELDS = [
    "frame.time_epoch",
    "frame.protocols",
    "frame.len",
    "ip.src",
    "ip.dst",
    "ipv6.src",
    "ipv6.dst",
    "ip.ttl",
    "ipv6.hlim",
    "tcp.srcport",
    "tcp.dstport",
    "udp.srcport",
    "udp.dstport",
    "tcp.flags",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pcap", type=Path, required=True, help="Input PCAP or PCAPNG file.")
    parser.add_argument("--output", type=Path, default=Path("data/dataset.csv"))
    parser.add_argument(
        "--label",
        type=int,
        choices=(0, 1),
        required=True,
        help="Ground-truth label for this capture: 0 normal or 1 attack.",
    )
    parser.add_argument("--tshark", default="tshark", help="TShark executable name or path.")
    return parser.parse_args()


def first_number(value: str, default: int = 0) -> int:
    try:
        return int(value.split(",", maxsplit=1)[0], 0)
    except (ValueError, AttributeError):
        return default


def extract(args: argparse.Namespace) -> int:
    if not args.pcap.is_file():
        raise FileNotFoundError(f"Capture file not found: {args.pcap}")
    executable = shutil.which(args.tshark)
    if executable is None:
        raise FileNotFoundError(
            f"TShark executable '{args.tshark}' was not found. Install Wireshark/TShark "
            "or pass its path with --tshark."
        )
    command = [
        executable,
        "-r",
        str(args.pcap),
        "-T",
        "fields",
        "-E",
        "separator=/t",
        "-E",
        "quote=d",
    ]
    for field in FIELDS:
        command.extend(["-e", field])
    completed = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    packet_rows = []
    flow_state = defaultdict(lambda: {"count": 0, "bytes": 0, "first": None, "last": None})
    reader = csv.reader(completed.stdout.splitlines(), delimiter="\t", quotechar='"')
    for values in reader:
        values += [""] * (len(FIELDS) - len(values))
        (
            timestamp,
            protocols,
            length,
            ipv4_src,
            ipv4_dst,
            ipv6_src,
            ipv6_dst,
            ttl4,
            ttl6,
            tcp_src,
            tcp_dst,
            udp_src,
            udp_dst,
            flags,
        ) = values[: len(FIELDS)]
        source = ipv4_src or ipv6_src or "unknown"
        destination = ipv4_dst or ipv6_dst or "unknown"
        source_port = first_number(tcp_src or udp_src, -1)
        destination_port = first_number(tcp_dst or udp_dst, -1)
        protocol = protocols.split(":")[-1] if protocols else "unknown"
        try:
            packet_time = float(timestamp)
        except ValueError:
            packet_time = 0.0
        packet_length = first_number(length)
        endpoints = sorted(
            ((source, source_port), (destination, destination_port)),
            key=lambda endpoint: (endpoint[0], endpoint[1]),
        )
        flow_key = (protocol, *endpoints[0], *endpoints[1])
        flow = flow_state[flow_key]
        flow["count"] += 1
        flow["bytes"] += packet_length
        flow["first"] = packet_time if flow["first"] is None else min(flow["first"], packet_time)
        flow["last"] = max(flow["last"] or packet_time, packet_time)
        packet_rows.append(
            {
                "protocol": protocol,
                "packet_length": packet_length,
                "ttl": first_number(ttl4 or ttl6),
                "tcp_flags": first_number(flags),
                "source_port": source_port,
                "destination_port": destination_port,
                "inter_arrival_seconds": 0.0,
                "flow_packet_count": 0,
                "flow_bytes": 0,
                "flow_duration_seconds": 0.0,
                "label": args.label,
                "_time": packet_time,
                "_flow_key": flow_key,
            }
        )

    if not packet_rows:
        raise ValueError(f"TShark extracted no packets from {args.pcap}.")

    last_packet_time = {}
    for row in packet_rows:
        key = row.pop("_flow_key")
        packet_time = row.pop("_time")
        previous_time = last_packet_time.get(key)
        row["inter_arrival_seconds"] = (
            max(0.0, packet_time - previous_time) if previous_time is not None else 0.0
        )
        last_packet_time[key] = packet_time
        flow = flow_state[key]
        row["flow_packet_count"] = flow["count"]
        row["flow_bytes"] = flow["bytes"]
        row["flow_duration_seconds"] = max(0.0, flow["last"] - flow["first"])

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(packet_rows[0]))
        writer.writeheader()
        writer.writerows(packet_rows)
    print(f"Extracted {len(packet_rows)} packets into {args.output}")
    return len(packet_rows)


if __name__ == "__main__":
    extract(parse_args())
