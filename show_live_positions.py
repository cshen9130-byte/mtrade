"""Show the latest holdings from the running Rohon risk client.

RHMonitorClientApi.dll does not store the position book inside the file.
The running RohonServerRiskControl.exe loads that DLL, and every
OnRtnInvestorPosition callback is appended to log_files\\RHMonitor_*.log.
This script reads the newest of those logs and keeps the last callback
for each account / contract / direction / hedge.
"""

from __future__ import annotations

import csv
import re
from collections import OrderedDict
from pathlib import Path

import live_positions as lp

OUT = Path(__file__).with_name("holdings_live.csv")

DIRECTION = {"0": "买", "1": "卖"}
HEDGE = {"1": "投机", "2": "套利", "3": "套保"}

LINE = re.compile(
    r"\[(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?"
    r"OnRtnInvestorPosition - "
    r"\[(?P<account>[^\]]*)\]\[(?P<broker>[^\]]*)\]\[(?P<instrument>[^\]]*)\], "
    r"'(?P<direction>.)', '(?P<hedge>.)', "
    r"(?P<volume>-?\d+), (?P<today>-?\d+), (?P<int3>-?\d+), "
    r"(?P<margin>-?\d+(?:\.\d+)?), (?P<avg_price>-?\d+(?:\.\d+)?), "
    r"(?P<price>-?\d+(?:\.\d+)?)"
)


def newest_monitor_log(client: Path) -> Path:
    logs = list(client.joinpath("log_files").rglob("RHMonitor_*.log"))
    logs = [p for p in logs if p.stat().st_size > 0]
    if not logs:
        raise SystemExit(f"no RHMonitor log under {client}")
    return max(logs, key=lambda p: p.stat().st_mtime)


def snapshot(log_path: Path) -> list[dict]:
    text = log_path.read_bytes().decode("gbk", "replace")
    latest: OrderedDict[tuple, dict] = OrderedDict()
    for match in LINE.finditer(text):
        row = match.groupdict()
        key = (
            row["account"],
            row["broker"],
            row["instrument"],
            row["direction"],
            row["hedge"],
        )
        latest[key] = row
    open_rows = [row for row in latest.values() if int(row["volume"]) != 0]
    open_rows.sort(key=lambda row: (row["account"], row["instrument"], row["direction"]))
    return open_rows


def main() -> None:
    client = lp.find_client()
    if client is None:
        raise SystemExit("找不到融航风控端目录。请先打开 win_desk.py，在设置里选择安装目录。")
    log_path = newest_monitor_log(client)
    rows = snapshot(log_path)
    as_of = max(row["ts"] for row in rows) if rows else ""
    with OUT.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "time",
                "account",
                "broker",
                "instrument",
                "side",
                "hedge",
                "volume",
                "today",
                "int3",
                "margin",
                "avg_price",
                "price",
            ],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "time": row["ts"],
                    "account": row["account"],
                    "broker": row["broker"],
                    "instrument": row["instrument"],
                    "side": DIRECTION.get(row["direction"], row["direction"]),
                    "hedge": HEDGE.get(row["hedge"], row["hedge"]),
                    "volume": row["volume"],
                    "today": row["today"],
                    "int3": row["int3"],
                    "margin": f"{float(row['margin']):.2f}",
                    "avg_price": f"{float(row['avg_price']):.2f}",
                    "price": f"{float(row['price']):.2f}",
                }
            )
    print(f"log: {log_path}")
    print(f"as_of: {as_of}")
    print(f"open_positions: {len(rows)}")
    print(f"accounts: {len({row['account'] for row in rows})}")
    print(f"csv: {OUT}")


if __name__ == "__main__":
    main()
