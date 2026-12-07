"""Local desk for the Ronghang 操作账户 grid and its positions.

Run as administrator. Open http://127.0.0.1:8765/
"""

from __future__ import annotations

import json
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import live_positions as lp

HOST = "127.0.0.1"
PORT = 8765
ROOT = Path(__file__).resolve().parent
PAGE = ROOT / "desk.html"

_lock = threading.Lock()
_state: dict = {
    "ok": False,
    "error": "正在读取融航内存",
    "stamp": "",
    "elapsed": 0.0,
    "scanned_at": 0.0,
    "accounts": [],
    "positions": [],
}


def publish(payload: dict) -> None:
    with _lock:
        _state.clear()
        _state.update(payload)


def snapshot_payload(accounts: list[dict], positions: list[dict], elapsed: float) -> dict:
    return {
        "ok": True,
        "error": "",
        "stamp": time.strftime("%H:%M:%S"),
        "elapsed": round(elapsed, 2),
        "scanned_at": time.time(),
        "accounts": [
            {
                "account": row["account"],
                "equity": row["equity"],
                "margin": row["margin"],
                "pos": row["pos"],
                "close": row["close"],
                "fee": row["fee"],
                "frozen_m": row["frozen_m"],
                "frozen_f": row["frozen_f"],
                "available": row["available"],
                "warn": row["warn"],
                "force": row["force"],
                "pre": row["pre"],
                "withdraw": row["withdraw"],
                "net": row["close"] - row["fee"],
            }
            for row in accounts
        ],
        "positions": [
            {
                "account": row["account"],
                "broker": row["broker"],
                "instrument": row["instrument"],
                "side": row["side"],
                "hedge": row["hedge"],
                "volume": row["volume"],
                "today": row["today"],
                "margin": row["margin"],
                "avg_price": row["avg_price"],
                "last_price": row["last_price"],
            }
            for row in positions
        ],
    }


def scan_loop() -> None:
    try:
        pid = lp.find_pid()
        handle = lp.kernel32.OpenProcess(0x0410, False, pid)
        if not handle:
            publish(
                {
                    "ok": False,
                    "error": f"无法读取融航进程（错误 {lp.ctypes.get_last_error()}）。请用管理员身份运行。",
                    "stamp": "",
                    "elapsed": 0.0,
                    "scanned_at": 0.0,
                    "accounts": [],
                    "positions": [],
                }
            )
            return
        try:
            while True:
                started = time.perf_counter()
                accounts, positions, _fills, _trades, _orders, _local_orders = lp.snapshot(handle)
                elapsed = time.perf_counter() - started
                lp.write_csv(accounts)
                publish(snapshot_payload(accounts, positions, elapsed))
                print(
                    f"{time.strftime('%H:%M:%S')}  accounts {len(accounts)}  "
                    f"positions {len(positions)}  scan {elapsed:.1f}s",
                    flush=True,
                )
        finally:
            lp.kernel32.CloseHandle(handle)
    except Exception:
        publish(
            {
                "ok": False,
                "error": traceback.format_exc(limit=2),
                "stamp": "",
                "elapsed": 0.0,
                "scanned_at": 0.0,
                "accounts": [],
                "positions": [],
            }
        )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            body = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/book":
            with _lock:
                body = json.dumps(_state, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)


def main() -> None:
    threading.Thread(target=scan_loop, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"desk  http://{HOST}:{PORT}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
