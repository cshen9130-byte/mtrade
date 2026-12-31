# -*- coding: utf-8 -*-
"""Publish the trading server's Ronghang memory as the live desk book.

This process reads the risk client on this machine. It keeps the latest
snapshot on localhost and serves that book over HTTPS on this server. A
client downloads the book only when it asks. The phone reads that HTTPS
book with the same login token as 量化交易. Quant status and control
also come from this host, forwarded to the localhost quant service.

The last complete book is written to disk while the session is open. After
the close, or when Ronghang comes back without 持仓, that recorded book is
what the desk reads. If the day never recorded a live book, the settlement
positions for that close are the fallback.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import logging
import os
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time as clock, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
READER = HERE / "live_book"
if str(READER) not in sys.path:
    sys.path.insert(0, str(READER))

os.environ.setdefault("MOM_RONGHANG_CLIENT", r"C:\mom_trading\ronghang")

import live_positions as lp  # noqa: E402
import live_scan  # noqa: E402
import radar  # noqa: E402

try:
    import signal_rules as _session_rules  # noqa: E402
except ImportError:
    _session_rules = None

HOST = "127.0.0.1"
PORT = 8772
PUBLIC_HOST = "0.0.0.0"
HTTPS_PORT = 443
HTTP_PORT = 80
OPTION_URL = "https://8.154.33.143/ma/api/mom-analysis/option-positions"
FUTURE_URL = "https://8.154.33.143/ma/api/mom-analysis/today-position-detail"
EQUITY_URL = "https://8.154.33.143/ma/api/mom-analysis/equity-curve"
LOG_PATH = HERE / "live_book.log"
STORE_DIR = HERE / "runtime"
LAST_PATH = STORE_DIR / "live_book_last.json.gz"
CLOSE_PATH = STORE_DIR / "live_book_close.json.gz"
SECRET_FILE = HERE / "quant_gate.secret"
QUANT_UPSTREAM = "http://127.0.0.1:8771"
QUANT_PREFIX = "/api/quant"
QUANT_MAX_BODY = 20000
CERT_FILE = HERE / "certs" / "fullchain.pem"
KEY_FILE = HERE / "certs" / "privkey.pem"
ACME_ROOT = HERE / "acme"
STALE_AFTER = 180
SAVE_EVERY = 5.0
SLEEP_AFTER = 20.0
HISTORY_KEEP = 8.0
HISTORY_MAX = 120
TICK_GZIP = 6
RADAR_WAIT = 45.0

_lock = threading.Lock()
_history: list[dict] = []
_saved_at = 0.0
_https_server = None
_https_stamp = None
_pack_lock = threading.Lock()
_pack_key = None
_pack_bytes = b""
_tick_key = None
_tick_bytes = b""
_contract_stamp = None
_contract_bytes = b""
_live_stamp = None
_live_moved_at = 0.0
_book = {
    "ok": False,
    "error": "服务器融航还没有数据",
    "accounts": [],
    "positions": [],
    "fills": [],
    "trades": [],
    "orders": [],
    "local_orders": [],
    "elapsed": 0.0,
    "as_of": 0.0,
    "host": socket.gethostname(),
    "have_snapshot": False,
    "closed": False,
    "source": "",
    "contracts": {"names": {}, "mults": {}, "exchanges": {}, "expiries": {}},
}


def _log_setup() -> None:
    logging.basicConfig(
        filename=str(LOG_PATH),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )


def _plain_maps(contracts: dict) -> dict:
    return {
        "names": dict(contracts.get("names") or {}),
        "mults": {key: float(value) for key, value in (contracts.get("mults") or {}).items()},
        "exchanges": dict(contracts.get("exchanges") or {}),
        "expiries": {key: int(value) for key, value in (contracts.get("expiries") or {}).items()},
    }


def load_contracts() -> dict:
    names: dict[str, str] = {}
    mults: dict[str, float] = {}
    exchanges: dict[str, str] = {}
    expiries: dict[str, int] = {}
    path = lp.config_path()
    if path is None:
        return {"names": names, "mults": mults, "exchanges": exchanges, "expiries": expiries}
    try:
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        con.text_factory = lambda raw: raw.decode("gbk", "replace") if isinstance(raw, (bytes, bytearray)) else raw
        for instrument, name, mult, exch, expiry in con.execute(
            "select InstrumentName, InstrumnetNames, volumemul, ExchangeID, ExpireDate from Instrument"
        ):
            if instrument and name:
                names[instrument] = name
            if instrument and mult:
                mults[instrument] = float(mult)
            label = lp.FILL_EXCHANGE.get(str(exch or "").encode(), "")
            if instrument and label:
                exchanges[instrument] = label
            if instrument and expiry:
                expiries[instrument] = int(expiry)
        con.close()
    except sqlite3.Error:
        logging.exception("contract book")
    return {"names": names, "mults": mults, "exchanges": exchanges, "expiries": expiries}


def _held_margin(accounts: list) -> float:
    total = 0.0
    for row in accounts or []:
        try:
            total += float(row.get("margin") or 0)
        except (TypeError, ValueError):
            continue
    return total


def _complete(book: dict) -> bool:
    return bool(book.get("accounts") and book.get("positions"))


def _incomplete_read(accounts: list, positions: list | None) -> bool:
    """Empty 持仓 while the accounts still carry margin is a failed read."""
    return not positions and _held_margin(accounts) > 1


def _is_holiday(day: date) -> bool:
    if _session_rules is None:
        return False
    closed = getattr(_session_rules, "_CLOSED", None)
    return bool(closed) and day in closed


def _calendar_closed(now: datetime | None = None) -> bool:
    """Known shut windows. Night session after midnight stays open until 03:00."""
    now = now or datetime.now()
    day = now.date()
    current = now.time()
    weekday = day.weekday()
    if weekday == 6:
        return True
    if weekday == 5 and current >= clock(3, 0):
        return True
    if _is_holiday(day) and current >= clock(3, 0):
        return True
    tomorrow = day + timedelta(days=1)
    if weekday < 5 and _is_holiday(tomorrow) and current >= clock(15, 5):
        return True
    if weekday < 5 and not _is_holiday(day) and clock(15, 5) <= current < clock(20, 55):
        return True
    if weekday < 5 and not _is_holiday(day) and clock(3, 0) <= current < clock(8, 55):
        return True
    return False


def _ronghang_sleeping(now: float | None = None) -> bool:
    """True when live Ronghang rows have stopped changing."""
    if not _live_moved_at:
        return False
    return (now or time.time()) - _live_moved_at >= SLEEP_AFTER


def _market_closed(now: datetime | None = None) -> bool:
    return _calendar_closed(now) or _ronghang_sleeping()


def _live_fingerprint(accounts: list, positions: list, fills: list, orders: list) -> tuple:
    account_stamp = tuple(
        (
            row.get("account"),
            row.get("equity"),
            row.get("available"),
            row.get("margin"),
            row.get("pos"),
        )
        for row in accounts or []
    )
    position_stamp = tuple(
        (
            row.get("account"),
            row.get("instrument"),
            row.get("side") or row.get("direction"),
            row.get("volume") or row.get("qty"),
            row.get("last_price") or row.get("last") or row.get("price"),
            row.get("day_pnl") if row.get("day_pnl") is not None else (row.get("pnl") or row.get("pos")),
            row.get("trade_pnl"),
            row.get("margin"),
        )
        for row in positions or []
    )
    return (account_stamp, position_stamp, len(fills or []), len(orders or []))


def _refresh_closed_locked() -> None:
    sleeping = _market_closed()
    if sleeping and _complete(_book):
        _book["closed"] = True
        if _book.get("source") == "live":
            _book["source"] = "recorded"
    elif not sleeping and _live_moved_at and _book.get("source") != "settlement":
        _book["closed"] = False
        _book["source"] = "live"


def _query(handler: BaseHTTPRequestHandler) -> dict:
    return urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)


def _request_as_of(handler: BaseHTTPRequestHandler) -> float:
    raw = (_query(handler).get("as_of") or [""])[0]
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def _request_delta(handler: BaseHTTPRequestHandler) -> bool:
    raw = (_query(handler).get("delta") or [""])[0].strip().lower()
    return raw in ("1", "true", "yes")


def _request_group(handler: BaseHTTPRequestHandler) -> str:
    raw = (_query(handler).get("group") or ["all"])[0].strip().lower()
    return raw if raw in ("all", "rc", "rx") else "all"


def _request_after(handler: BaseHTTPRequestHandler) -> int:
    raw = (_query(handler).get("after") or ["0"])[0]
    try:
        return max(0, int(float(raw)))
    except (TypeError, ValueError):
        return 0


def _pos_key(row: dict) -> tuple[str, str, str, str]:
    return (
        str(row.get("account") or ""),
        str(row.get("instrument") or ""),
        str(row.get("side") or row.get("direction") or ""),
        str(row.get("hedge") or ""),
    )


def _row_patch(before: dict | None, row: dict, identity: dict) -> dict | None:
    if before is None:
        return dict(row)
    patch = dict(identity)
    changed = False
    for name, value in row.items():
        if before.get(name) != value:
            patch[name] = value
            changed = True
    return patch if changed else None


def _remember_locked() -> None:
    as_of = float(_book.get("as_of") or 0.0)
    if not as_of or not _complete(_book):
        return
    if _history and abs(float(_history[-1]["as_of"]) - as_of) < 1e-9:
        return
    _history.append({
        "as_of": as_of,
        "accounts": {row.get("account"): dict(row) for row in _book.get("accounts") or []},
        "positions": {_pos_key(row): dict(row) for row in _book.get("positions") or []},
        "fills": list(_book.get("fills") or []),
        "trades": list(_book.get("trades") or []),
        "orders": list(_book.get("orders") or []),
        "local_orders": list(_book.get("local_orders") or []),
    })
    cutoff = time.time() - HISTORY_KEEP
    while len(_history) > 1 and (len(_history) > HISTORY_MAX or float(_history[0]["as_of"]) < cutoff):
        _history.pop(0)


def _delta_locked(want: float) -> dict | None:
    base = None
    for item in _history:
        if abs(float(item["as_of"]) - want) < 1e-6:
            base = item
            break
    if base is None or not _complete(_book):
        return None
    accounts = []
    seen_accounts = set()
    for row in _book.get("accounts") or []:
        account = row.get("account")
        seen_accounts.add(account)
        patch = _row_patch(base["accounts"].get(account), row, {"account": account})
        if patch:
            accounts.append(patch)
    gone_accounts = [account for account in base["accounts"] if account not in seen_accounts]
    positions = []
    seen_positions = set()
    for row in _book.get("positions") or []:
        key = _pos_key(row)
        seen_positions.add(key)
        patch = _row_patch(
            base["positions"].get(key),
            row,
            {
                "account": row.get("account"),
                "instrument": row.get("instrument"),
                "side": row.get("side"),
                "hedge": row.get("hedge"),
            },
        )
        if patch:
            positions.append(patch)
    gone = [
        {"account": key[0], "instrument": key[1], "side": key[2], "hedge": key[3]}
        for key in base["positions"]
        if key not in seen_positions
    ]
    body = {
        "ok": True,
        "delta": True,
        "closed": bool(_book.get("closed") or _market_closed()),
        "as_of": float(_book.get("as_of") or 0.0),
        "elapsed": float(_book.get("elapsed") or 0.0),
        "source": _book.get("source") or "",
        "accounts": accounts,
        "positions": positions,
    }
    if gone:
        body["gone"] = gone
    if gone_accounts:
        body["gone_accounts"] = gone_accounts
    for name in ("fills", "trades", "orders", "local_orders"):
        current = list(_book.get(name) or [])
        if current != base[name]:
            body[name] = current
    return body


def follow_payload() -> dict:
    """Copier links and the lots each follower book still holds.

    跟随报单 on rx222 and rc20 comes from these files. The live Ronghang
    order grid on this server usually has no rx222 rows, so a desk cannot
    rebuild the column from 所有报单 alone.
    """
    links: list[dict] = []
    path = STORE_DIR / "follow_links.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raw = {}
    rows = raw.get("rows") if isinstance(raw, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            sys_id = str(row.get("sys") or "").strip()
            account = str(row.get("account") or "").strip()
            if not sys_id or sys_id in ("-1", "0") or not account:
                continue
            dest = str(row.get("dest") or "rx222").strip() or "rx222"
            links.append({"sys": sys_id, "account": account, "dest": dest})
    books: dict[str, dict] = {}
    if STORE_DIR.is_dir():
        for state_path in sorted(STORE_DIR.glob("follow_*_state.json")):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(state, dict):
                continue
            net = state.get("net")
            books[state_path.stem] = {"net": net if isinstance(net, dict) else {}}
    return {"ok": True, "links": {"rows": links}, "books": books}


def _unchanged_payload() -> dict:
    with _lock:
        _refresh_closed_locked()
        return {
            "ok": True,
            "unchanged": True,
            "closed": bool(_book.get("closed") or _market_closed()),
            "as_of": float(_book.get("as_of") or 0.0),
            "source": _book.get("source") or "",
        }


def _store_payload(book: dict) -> dict:
    return {
        "ok": True,
        "accounts": list(book.get("accounts") or []),
        "positions": list(book.get("positions") or []),
        "fills": list(book.get("fills") or []),
        "trades": list(book.get("trades") or []),
        "orders": list(book.get("orders") or []),
        "local_orders": list(book.get("local_orders") or []),
        "elapsed": float(book.get("elapsed") or 0.0),
        "as_of": float(book.get("as_of") or 0.0),
        "saved_at": time.time(),
        "host": book.get("host") or socket.gethostname(),
        "have_snapshot": True,
        "closed": bool(book.get("closed")),
        "source": book.get("source") or "live",
        "trade_date": book.get("trade_date") or datetime.now().strftime("%Y-%m-%d"),
        "contracts": _plain_maps(book.get("contracts") or {}),
    }


def _write_store(path: Path, book: dict) -> None:
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(_store_payload(book), ensure_ascii=False).encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(gzip.compress(raw, compresslevel=5))
    tmp.replace(path)


def _read_store(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        logging.exception("could not read %s", path)
        return {}
    return payload if isinstance(payload, dict) else {}


def _apply_recorded(payload: dict, source: str) -> None:
    if not _complete(payload):
        return
    _book["accounts"] = list(payload.get("accounts") or [])
    _book["positions"] = list(payload.get("positions") or [])
    _book["fills"] = list(payload.get("fills") or [])
    _book["trades"] = list(payload.get("trades") or [])
    _book["orders"] = list(payload.get("orders") or [])
    _book["local_orders"] = list(payload.get("local_orders") or [])
    if payload.get("contracts"):
        _book["contracts"] = payload["contracts"]
    _book["have_snapshot"] = True
    _book["ok"] = True
    _book["closed"] = True
    _book["source"] = source
    _book["trade_date"] = payload.get("trade_date") or ""
    _book["as_of"] = float(payload.get("as_of") or payload.get("saved_at") or time.time())
    _book["host"] = socket.gethostname()
    _book.pop("error", None)
    _remember_locked()


def _restore_recorded() -> None:
    close_book = _read_store(CLOSE_PATH)
    last_book = _read_store(LAST_PATH)
    chosen = {}
    source = ""
    if _complete(close_book):
        chosen, source = close_book, "recorded"
    elif _complete(last_book):
        chosen, source = last_book, "recorded"
    if not chosen:
        logging.info("no recorded close book on disk")
        return
    with _lock:
        if _complete(_book):
            return
        _apply_recorded(chosen, source)
    logging.info(
        "restored %s book accounts %s positions %s",
        source,
        len(chosen.get("accounts") or []),
        len(chosen.get("positions") or []),
    )


def _persist_locked(force_close: bool = False) -> None:
    global _saved_at
    if _book.get("accounts") and not _book.get("positions"):
        previous = _read_store(LAST_PATH)
        if previous.get("positions"):
            kept = dict(_book)
            kept["positions"] = previous["positions"]
            kept["fills"] = previous.get("fills") or _book.get("fills") or []
            kept["trades"] = previous.get("trades") or _book.get("trades") or []
            try:
                _write_store(LAST_PATH, kept)
            except OSError:
                logging.exception("could not save account book")
        elif _book.get("accounts"):
            try:
                _write_store(LAST_PATH, _book)
            except OSError:
                logging.exception("could not save account book")
        return
    if not _complete(_book) or _book.get("source") == "settlement":
        if force_close and _complete(_book):
            try:
                _write_store(CLOSE_PATH, _book)
                logging.info("saved close book positions %s", len(_book.get("positions") or []))
            except OSError:
                logging.exception("could not save close book")
        return
    now = time.time()
    if not force_close and now - _saved_at < SAVE_EVERY:
        return
    try:
        _write_store(LAST_PATH, _book)
        _saved_at = now
        if force_close or _market_closed():
            _write_store(CLOSE_PATH, _book)
    except OSError:
        logging.exception("could not save live book")


def _keep_lists(payload: dict) -> None:
    """A blank grid after the close must not erase the last complete book."""
    incoming_positions = payload.get("positions") if "positions" in payload else None
    accounts = payload.get("accounts") or _book.get("accounts") or []
    failed = incoming_positions is not None and _incomplete_read(accounts, incoming_positions)
    if failed and _book.get("positions"):
        _book["closed"] = True
        _book["have_snapshot"] = True
        if _book.get("source") not in ("settlement", "recorded"):
            _book["source"] = "recorded"
        return
    if incoming_positions is not None:
        if incoming_positions or not _book.get("positions"):
            _book["positions"] = incoming_positions
            if incoming_positions:
                _book["closed"] = False
                _book["source"] = "live"
    if "fills" in payload:
        _book["have_snapshot"] = True
    if payload.get("fills"):
        _book["fills"] = payload["fills"]
    elif payload.get("fills") is not None and not _book.get("fills"):
        _book["fills"] = payload["fills"]
    if payload.get("trades"):
        _book["trades"] = payload["trades"]
    elif payload.get("trades") is not None and not _book.get("trades"):
        _book["trades"] = payload["trades"]
    if payload.get("orders"):
        _book["orders"] = payload["orders"]
    if payload.get("local_orders"):
        _book["local_orders"] = payload["local_orders"]
    elif payload.get("local_orders") is not None and not _book.get("local_orders"):
        _book["local_orders"] = payload["local_orders"]


def _merge(payload: dict) -> None:
    global _live_stamp, _live_moved_at
    with _lock:
        if payload.get("accounts"):
            _book["accounts"] = payload["accounts"]
        elif not _book.get("accounts"):
            recorded = _read_store(CLOSE_PATH) or _read_store(LAST_PATH)
            if recorded.get("accounts"):
                _book["accounts"] = list(recorded["accounts"])
        _keep_lists(payload)
        # The first account tick can arrive before 持仓明细. Ready means a full
        # snapshot, which is the publish that also carries fills.
        if "fills" in payload:
            _book["have_snapshot"] = True
        _book["elapsed"] = float(payload.get("elapsed") or 0.0)
        if _book["accounts"] and (_book["have_snapshot"] or _book.get("positions")):
            _book["ok"] = True
            _book.pop("error", None)
            stamp = _live_fingerprint(
                _book.get("accounts") or [],
                _book.get("positions") or [],
                _book.get("fills") or [],
                _book.get("orders") or [],
            )
            moved = stamp != _live_stamp
            if moved:
                _live_stamp = stamp
                _live_moved_at = time.time()
                # After 15:05 Ronghang still marks 持盈 to the settlement
                # price. Freezing as_of here left the phone on the last
                # daytime tick, so 合计 sat under the risk client.
                _book["as_of"] = _live_moved_at
                _book["host"] = socket.gethostname()
            _refresh_closed_locked()
            _remember_locked()


def health_payload() -> dict:
    body = snapshot()
    return {
        "ok": True,
        "service": "live-book",
        "host": socket.gethostname(),
        "ready": bool(body.get("ok")),
        "accounts": len(body.get("accounts") or []),
        "positions": len(body.get("positions") or []),
        "closed": bool(body.get("closed")),
        "sleeping": _ronghang_sleeping(),
        "source": body.get("source") or "",
        "as_of": body.get("as_of") or 0,
    }


def snapshot(include_contracts: bool = True) -> dict:
    with _lock:
        _refresh_closed_locked()
        body = dict(_book)
        if include_contracts:
            body["contracts"] = _plain_maps(_book.get("contracts") or {})
        else:
            body.pop("contracts", None)
        if _complete(body):
            body["ok"] = True
            body.pop("error", None)
            return body
        age = time.time() - float(body.get("as_of") or 0)
        if not body.get("ok") or age > STALE_AFTER:
            return {
                "ok": False,
                "error": body.get("error") or "服务器融航还没有数据",
                "as_of": body.get("as_of") or 0,
                "host": body.get("host") or socket.gethostname(),
            }
        return body


def _gzip_json(body: dict, level: int) -> bytes:
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw, compresslevel=level)


def packed_book() -> tuple[bool, bytes]:
    global _pack_key, _pack_bytes
    body = snapshot()
    key = (bool(body.get("ok")), float(body.get("as_of") or 0), str(body.get("error") or ""))
    with _pack_lock:
        if _pack_bytes and _pack_key == key:
            return bool(body.get("ok")), _pack_bytes
    packed = _gzip_json(body, 5)
    with _pack_lock:
        _pack_key = key
        _pack_bytes = packed
    return bool(body.get("ok")), packed


def tick_body() -> dict:
    """Live rows only. The 29k contract map does not change with 最新价."""
    body = snapshot(include_contracts=False)
    body.pop("have_snapshot", None)
    return body


def packed_tick() -> tuple[bool, bytes]:
    global _tick_key, _tick_bytes
    body = tick_body()
    key = (bool(body.get("ok")), float(body.get("as_of") or 0), str(body.get("error") or ""))
    with _pack_lock:
        if _tick_bytes and _tick_key == key:
            return bool(body.get("ok")), _tick_bytes
    packed = _gzip_json(body, TICK_GZIP)
    with _pack_lock:
        _tick_key = key
        _tick_bytes = packed
    return bool(body.get("ok")), packed


def packed_contracts() -> bytes:
    global _contract_stamp, _contract_bytes
    with _lock:
        contracts = _plain_maps(_book.get("contracts") or {})
    stamp = len(contracts.get("names") or {})
    with _pack_lock:
        if _contract_bytes and _contract_stamp == stamp:
            return _contract_bytes
    packed = _gzip_json({"ok": True, "contracts": contracts}, 5)
    with _pack_lock:
        _contract_stamp = stamp
        _contract_bytes = packed
    return packed


def _pack_loop() -> None:
    # Build the gzip the phone will download as soon as the book moves, so the
    # GET itself is only a write of bytes already packed.
    last = None
    while True:
        with _lock:
            key = (
                bool(_book.get("ok")),
                float(_book.get("as_of") or 0),
                str(_book.get("error") or ""),
            )
        if key != last:
            packed_tick()
            last = key
        time.sleep(0.01)


def _persist_loop() -> None:
    # gzip of the recorded book used to sit on the scan thread every few seconds.
    while True:
        time.sleep(SAVE_EVERY)
        with _lock:
            if not _complete(_book) or _book.get("source") == "settlement":
                continue
            payload = dict(_book)
            payload["contracts"] = _plain_maps(_book.get("contracts") or {})
            closed = _market_closed()
        try:
            _write_store(LAST_PATH, payload)
            if closed:
                _write_store(CLOSE_PATH, payload)
        except OSError:
            logging.exception("could not save live book")


def _scan_loop() -> None:
    live_scan.set_sink(_merge)
    while True:
        try:
            logging.info("scan start client %s", lp.find_client())
            live_scan.scan_once()
        except SystemExit as exc:
            logging.error("scan stopped: %s", exc)
            with _lock:
                if _complete(_book):
                    _book["ok"] = True
                    _book["closed"] = True
                    if _book.get("source") != "settlement":
                        _book["source"] = "recorded"
                    _book.pop("error", None)
                else:
                    _book["ok"] = False
                    _book["error"] = str(exc) or "服务器融航读取中断"
        except Exception:
            logging.exception("scan failed")
            with _lock:
                if _complete(_book):
                    _book["ok"] = True
                    _book["closed"] = True
                    if _book.get("source") != "settlement":
                        _book["source"] = "recorded"
                    _book.pop("error", None)
                else:
                    _book["ok"] = False
                    _book["error"] = "服务器融航读取中断"
        time.sleep(2)


def _contract_loop() -> None:
    while True:
        try:
            contracts = load_contracts()
            with _lock:
                _book["contracts"] = contracts
            logging.info("contracts %s", len(contracts.get("names") or {}))
        except Exception:
            logging.exception("contracts failed")
        time.sleep(600)


def _radar_loop() -> None:
    radar.start(STORE_DIR)
    while True:
        try:
            body = snapshot(include_contracts=True)
            if body.get("ok"):
                radar.observe(body)
        except Exception:
            logging.exception("radar failed")
        time.sleep(1.0)


def _heartbeat_loop() -> None:
    # A full deal walk on this server can sit inside one memory region for
    # more than a minute. Keep the last full snapshot available while that runs.
    while True:
        time.sleep(5)
        with _lock:
            _refresh_closed_locked()
            if _book.get("closed"):
                continue
            if _book.get("ok") and _book.get("accounts") and (_book.get("have_snapshot") or _book.get("positions")):
                _book["as_of"] = time.time()
                _book["host"] = socket.gethostname()
                _remember_locked()


def _fetch_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "mom-live-book/1"})
    with urllib.request.urlopen(request, timeout=25) as response:
        raw = response.read()
        encoding = (response.headers.get("Content-Encoding") or "").lower()
    if encoding == "gzip":
        raw = gzip.decompress(raw)
    payload = json.loads(raw.decode("utf-8"))
    return payload if isinstance(payload, dict) else {}


def _contract_key(instrument: str, contracts: dict) -> str:
    names = contracts.get("names") or {}
    mults = contracts.get("mults") or {}
    if instrument in names or instrument in mults:
        return instrument
    want = instrument.lower()
    for key in list(mults) + list(names):
        if str(key).lower() == want:
            return str(key)
    return instrument


def _mult_of(instrument: str, contracts: dict) -> float:
    key = _contract_key(instrument, contracts)
    looked = (contracts.get("mults") or {}).get(key)
    if looked:
        return float(looked)
    found = lp.multiplier(key) or lp.multiplier(instrument) or lp.multiplier(instrument.lower())
    return float(found or 0)


def _add_lot(held: dict, key: tuple, lots: float, price: float, margin: float, market: float, pnl: float, last: float, prev: float, exchange: str) -> None:
    row = held.get(key)
    if row is None:
        held[key] = {
            "volume": lots,
            "cost": price * lots,
            "margin": margin,
            "market_value": market,
            "pnl": pnl,
            "last": last,
            "prev": prev,
            "exchange": exchange,
        }
        return
    row["volume"] += lots
    row["cost"] += price * lots
    row["margin"] += margin
    row["market_value"] += market
    row["pnl"] += pnl
    if last:
        row["last"] = last
    if prev:
        row["prev"] = prev
    if exchange:
        row["exchange"] = exchange


def _rows_from_settlement(futures: list, options: list, contracts: dict) -> list[dict]:
    held: dict[tuple, dict] = {}
    for item in futures or []:
        instrument = _contract_key(str(item.get("contract") or "").strip(), contracts)
        if not instrument or lp._is_option(instrument):
            continue
        account = str(item.get("account") or "").strip()
        hedge = str(item.get("hedgeType") or "").strip() or "投机"
        exchange = str(item.get("exchange") or "").strip()
        prev = float(item.get("prevSettle") or 0)
        long_lots = float(item.get("longLots") or 0)
        short_lots = float(item.get("shortLots") or 0)
        market = float(item.get("positionMv") or 0)
        margin = float(item.get("margin") or 0)
        pnl = float(item.get("positionPnl") or 0)
        if long_lots:
            _add_lot(held, (account, instrument, "买", hedge), long_lots, float(item.get("buyPrice") or 0), margin, market, pnl, 0.0, prev, exchange)
        if short_lots:
            _add_lot(held, (account, instrument, "卖", hedge), short_lots, float(item.get("sellPrice") or 0), margin, market, pnl, 0.0, prev, exchange)
    for item in options or []:
        instrument = _contract_key(str(item.get("contract") or "").strip(), contracts)
        account = str(item.get("account") or "").strip()
        if not instrument or not account:
            continue
        hedge = str(item.get("hedgeType") or "").strip() or "投机"
        exchange = str(item.get("exchange") or "").strip()
        prev = float(item.get("prevSettle") or 0)
        last = float(item.get("todaySettle") or 0)
        long_lots = float(item.get("longLots") or 0)
        short_lots = float(item.get("shortLots") or 0)
        market = abs(float(item.get("marketValue") or 0))
        margin = float(item.get("margin") or 0)
        pnl = float(item.get("floatingPnl") or 0)
        if long_lots:
            _add_lot(held, (account, instrument, "买", hedge), long_lots, float(item.get("buyPrice") or 0), margin, market, pnl, last, prev, exchange)
        if short_lots:
            _add_lot(held, (account, instrument, "卖", hedge), short_lots, float(item.get("sellPrice") or 0), margin, market, pnl, last, prev, exchange)
    rows = []
    for (account, instrument, side, hedge), item in held.items():
        volume = item["volume"]
        if volume <= 0:
            continue
        mult = _mult_of(instrument, contracts)
        last = item["last"]
        market = abs(item["market_value"])
        if not last and market and volume and mult:
            last = market / volume / mult
        if last:
            last = round(last, 4)
        avg = item["cost"] / volume if volume else 0.0
        signed_mv = market if side == "买" else -market
        rows.append({
            "account": account,
            "broker": "",
            "instrument": instrument,
            "side": side,
            "hedge": hedge,
            "volume": int(round(volume)),
            "today": 0,
            "today_known": False,
            "margin": item["margin"],
            "avg_price": avg,
            "trade_avg": avg,
            "day_avg": item["prev"] or avg,
            "last_price": last,
            "market_value": signed_mv if lp._is_option(instrument) else market,
            "pre_settle": item["prev"],
            "day_pnl": item["pnl"],
            "trade_pnl": item["pnl"],
            "exchange": item["exchange"] or (contracts.get("exchanges") or {}).get(instrument) or "",
            "mult": mult,
        })
    rows.sort(key=lambda row: (row["account"], row["instrument"], row["side"], row["hedge"]))
    return rows


def _load_settlement_book() -> tuple[list[dict], str]:
    futures = _fetch_json(FUTURE_URL)
    options = _fetch_json(OPTION_URL)
    if not futures.get("ok") and not options.get("ok"):
        return [], ""
    with _lock:
        contracts = _plain_maps(_book.get("contracts") or {})
    if not contracts.get("mults"):
        contracts = load_contracts()
        with _lock:
            if contracts.get("mults"):
                _book["contracts"] = contracts
    rows = _rows_from_settlement(futures.get("rows") or [], options.get("rows") or [], contracts)
    trade_date = str(options.get("date") or futures.get("date") or "")
    return rows, trade_date


def _accounts_from_settlement(trade_date: str, positions: list[dict]) -> list[dict]:
    payload = _fetch_json(EQUITY_URL)
    pnl: dict[str, float] = {}
    for row in positions or []:
        account = str(row.get("account") or "")
        pnl[account] = pnl.get(account, 0.0) + float(row.get("day_pnl") or 0)
    accounts = []
    for series in payload.get("series") or []:
        days = series.get("data") or []
        chosen = None
        for item in days:
            day = str(item.get("date") or "")[:10]
            if not trade_date or day == trade_date:
                chosen = item
        if chosen is None:
            continue
        equity = float(chosen.get("equity") or 0)
        margin = float(chosen.get("margin") or 0)
        available = max(equity - margin, 0.0)
        account = str(series.get("account") or "").strip()
        if not account:
            continue
        accounts.append({
            "account": account,
            "equity": equity,
            "margin": margin,
            "pos": pnl.get(account, 0.0),
            "close": 0.0,
            "fee": 0.0,
            "frozen_m": 0.0,
            "frozen_f": 0.0,
            "available": available,
            "warn": 0.0,
            "force": 0.0,
            "pre": equity,
            "withdraw": available,
            "cash": equity,
            "cost": 0.0,
        })
    return accounts


def _need_close_fallback() -> bool:
    with _lock:
        source = _book.get("source") or ""
        if _book.get("accounts") and _book.get("positions") and source in ("live", "settlement"):
            return False
        if _book.get("positions") and source == "recorded":
            saved = _read_store(CLOSE_PATH) or _read_store(LAST_PATH)
            saved_at = float(saved.get("saved_at") or 0)
            if saved_at and datetime.fromtimestamp(saved_at).date() == datetime.now().date():
                return False
        accounts = list(_book.get("accounts") or [])
        positions = list(_book.get("positions") or [])
    if positions and not _market_closed():
        return False
    return _market_closed() or _incomplete_read(accounts, positions)


def _close_loop() -> None:
    while True:
        try:
            if _need_close_fallback():
                rows, trade_date = _load_settlement_book()
                if rows:
                    with _lock:
                        live_now = bool(_book.get("positions") and _book.get("source") == "live")
                        recorded_today = False
                        if _book.get("positions") and _book.get("source") == "recorded":
                            saved = _read_store(CLOSE_PATH) or _read_store(LAST_PATH)
                            saved_at = float(saved.get("saved_at") or 0)
                            recorded_today = bool(saved_at and datetime.fromtimestamp(saved_at).date() == datetime.now().date())
                        if not live_now and not recorded_today:
                            _book["positions"] = rows
                            _book["have_snapshot"] = True
                            if not _book.get("accounts"):
                                recorded = _read_store(CLOSE_PATH) or _read_store(LAST_PATH)
                                if recorded.get("accounts"):
                                    _book["accounts"] = list(recorded["accounts"])
                            if not _book.get("accounts"):
                                _book["accounts"] = _accounts_from_settlement(trade_date, rows)
                            _book["ok"] = bool(_book.get("accounts") and _book.get("positions"))
                            _book["closed"] = True
                            _book["source"] = "settlement"
                            _book["trade_date"] = trade_date
                            _book["as_of"] = time.time()
                            _book["host"] = socket.gethostname()
                            _book.pop("error", None)
                            _remember_locked()
                            try:
                                _write_store(CLOSE_PATH, _book)
                            except OSError:
                                logging.exception("could not save settlement close book")
                            logging.info("settlement close %s positions %s", trade_date, len(rows))
        except Exception:
            logging.exception("close book fallback failed")
        time.sleep(20)


def _b64_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _secret() -> bytes:
    raw = SECRET_FILE.read_text(encoding="utf-8").strip()
    if len(raw) < 32:
        raise RuntimeError("quant gate secret is missing")
    return raw.encode("utf-8")


def _token_ok(token: str) -> bool:
    if not token or len(token) > 500 or token.count(".") != 1:
        return False
    body, sig_text = token.split(".", 1)
    try:
        expected = hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest()
        got = _b64_decode(sig_text)
        payload = json.loads(_b64_decode(body))
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError):
        return False
    if not hmac.compare_digest(got, expected):
        return False
    exp = payload.get("exp") if isinstance(payload, dict) else None
    return isinstance(exp, int) and exp > int(time.time())


def _bearer(handler: BaseHTTPRequestHandler) -> str:
    header = handler.headers.get("Authorization") or ""
    if header.startswith("Bearer "):
        return header[7:].strip()
    return ""


def _quant_inner(path: str, query: str) -> str | None:
    """Map /api/quant/api/... onto the localhost quant service."""
    if not path.startswith(QUANT_PREFIX + "/"):
        return None
    inner = path[len(QUANT_PREFIX):]
    if not inner.startswith("/api/") or ".." in inner:
        return None
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./-")
    if any(ch not in allowed for ch in inner):
        return None
    if query:
        if not query.startswith("account=") or any(
            ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" for ch in query[8:]
        ):
            return None
        return inner + "?" + query
    return inner


def _quant_forward(method: str, target: str, body: bytes) -> tuple[int, bytes]:
    headers = {"Accept": "application/json"}
    data = None
    if method == "POST":
        headers["Content-Type"] = "application/json"
        data = body
    request = urllib.request.Request(
        QUANT_UPSTREAM + target,
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            return response.getcode(), response.read(200000)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(200000)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 70

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        packed = gzip.compress(raw, compresslevel=5)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(packed)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(packed)

    def _send_packed(self, code: int, packed: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(packed)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(packed)

    def _send_plain(self, code: int, raw: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_quant_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > QUANT_MAX_BODY:
            raise ValueError("内容太长")
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _quant(self, method: str) -> None:
        path, _, query = self.path.partition("?")
        target = _quant_inner(path, query)
        if target is None:
            self._send(404, {"ok": False, "error": "没有这个接口"})
            return
        try:
            body = self._read_quant_body() if method == "POST" else b""
        except ValueError as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return
        try:
            code, raw = _quant_forward(method, target, body)
        except (urllib.error.URLError, TimeoutError, OSError):
            self._send(502, {"ok": False, "error": "交易服务器没连上"})
            return
        if not raw:
            raw = json.dumps({"ok": False, "error": "交易服务器没连上"}, ensure_ascii=False).encode("utf-8")
        self._send_plain(code, raw)

    def _send_book(self, tick: bool) -> None:
        want = _request_as_of(self)
        want_delta = tick and _request_delta(self)
        with _lock:
            _refresh_closed_locked()
            current = float(_book.get("as_of") or 0.0)
            ready = _complete(_book)
            delta = _delta_locked(want) if want_delta and want and ready else None
        if want and ready and abs(want - current) < 1e-6:
            self._send(200, _unchanged_payload())
            return
        ok, packed = packed_tick() if tick else packed_book()
        if delta is not None:
            packed_delta = _gzip_json(delta, TICK_GZIP)
            if len(packed_delta) < len(packed):
                self._send_packed(200, packed_delta)
                return
        self._send_packed(200 if ok else 503, packed)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send(200, health_payload())
            return
        if path in ("/api/book", "/book"):
            self._send_book(tick=False)
            return
        if path in ("/api/tick", "/tick"):
            self._send_book(tick=True)
            return
        if path in ("/api/contracts", "/contracts"):
            self._send_packed(200, packed_contracts())
            return
        if path in ("/api/radar", "/radar"):
            self._send(200, radar.payload(_request_group(self), _request_after(self)))
            return
        if path in ("/api/radar/wait", "/radar/wait"):
            self._send(200, radar.wait_notify(_request_after(self), RADAR_WAIT))
            return
        if path in ("/api/follow", "/follow"):
            self._send(200, follow_payload())
            return
        self._send(404, {"ok": False, "error": "没有这个接口"})


class PublicHandler(Handler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path.startswith(QUANT_PREFIX + "/"):
            if not _token_ok(_bearer(self)):
                self._send(401, {"ok": False, "error": "请重新登录"})
                return
            self._quant("GET")
            return
        allowed = (
            "/api/health", "/health",
            "/api/book", "/book", "/api/tick", "/tick", "/api/contracts", "/contracts",
            "/api/radar", "/radar", "/api/radar/wait", "/radar/wait",
            "/api/follow", "/follow",
        )
        if path not in allowed:
            self._send(404, {"ok": False, "error": "没有这个接口"})
            return
        if not _token_ok(_bearer(self)):
            self._send(401, {"ok": False, "error": "请重新登录"})
            return
        if path in ("/api/health", "/health"):
            self._send(200, health_payload())
            return
        if path in ("/api/contracts", "/contracts"):
            self._send_packed(200, packed_contracts())
            return
        if path in ("/api/radar", "/radar"):
            self._send(200, radar.payload(_request_group(self), _request_after(self)))
            return
        if path in ("/api/radar/wait", "/radar/wait"):
            self._send(200, radar.wait_notify(_request_after(self), RADAR_WAIT))
            return
        if path in ("/api/follow", "/follow"):
            self._send(200, follow_payload())
            return
        if path in ("/api/tick", "/tick"):
            self._send_book(tick=True)
            return
        self._send_book(tick=False)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if not path.startswith(QUANT_PREFIX + "/"):
            self._send(404, {"ok": False, "error": "没有这个接口"})
            return
        if not _token_ok(_bearer(self)):
            self._send(401, {"ok": False, "error": "请重新登录"})
            return
        self._quant("POST")


class AcmeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        prefix = "/.well-known/acme-challenge/"
        if not path.startswith(prefix):
            self.send_error(404)
            return
        name = path[len(prefix):]
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            self.send_error(404)
            return
        target = ACME_ROOT / ".well-known" / "acme-challenge" / name
        if not target.is_file():
            self.send_error(404)
            return
        raw = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _cert_stamp():
    try:
        return CERT_FILE.stat().st_mtime, KEY_FILE.stat().st_mtime
    except OSError:
        return None


class BookHTTPSServer(ThreadingHTTPServer):
    """Accept TCP first, then finish TLS in the worker thread.

    Wrapping the listening socket makes accept() wait for the TLS handshake.
    A stalled client then fills the small listen queue, and Windows refuses
    every later connection to port 443.
    """

    request_queue_size = 64
    daemon_threads = True

    def __init__(self, server_address, handler, context: ssl.SSLContext):
        self.context = context
        super().__init__(server_address, handler)

    def process_request_thread(self, request, client_address) -> None:
        try:
            request.settimeout(70)
            request = self.context.wrap_socket(request, server_side=True)
            request.settimeout(70)
        except Exception:
            self.shutdown_request(request)
            return
        super().process_request_thread(request, client_address)


def _start_https() -> ThreadingHTTPServer:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(CERT_FILE), str(KEY_FILE))
    server = BookHTTPSServer((PUBLIC_HOST, HTTPS_PORT), PublicHandler, context)
    threading.Thread(target=server.serve_forever, name="https", daemon=True).start()
    return server


def _https_loop() -> None:
    global _https_server, _https_stamp
    while True:
        stamp = _cert_stamp()
        if stamp and stamp != _https_stamp:
            try:
                if _https_server is not None:
                    _https_server.shutdown()
                    _https_server.server_close()
                    _https_server = None
                _https_server = _start_https()
                _https_stamp = stamp
                logging.info("public book https ready")
            except Exception:
                logging.exception("public book https failed")
        time.sleep(5)


def _http_loop() -> None:
    ACME_ROOT.mkdir(parents=True, exist_ok=True)
    (ACME_ROOT / ".well-known" / "acme-challenge").mkdir(parents=True, exist_ok=True)
    try:
        server = ThreadingHTTPServer((PUBLIC_HOST, HTTP_PORT), AcmeHandler)
    except OSError:
        logging.exception("acme http failed")
        return
    logging.info("acme http ready")
    server.serve_forever()


def main() -> None:
    _log_setup()
    logging.info("live book service starting")
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    _restore_recorded()
    threading.Thread(target=_scan_loop, name="scan", daemon=True).start()
    threading.Thread(target=_contract_loop, name="contracts", daemon=True).start()
    threading.Thread(target=_radar_loop, name="radar", daemon=True).start()
    threading.Thread(target=_heartbeat_loop, name="heartbeat", daemon=True).start()
    threading.Thread(target=_close_loop, name="close", daemon=True).start()
    threading.Thread(target=_pack_loop, name="pack", daemon=True).start()
    threading.Thread(target=_persist_loop, name="persist", daemon=True).start()
    threading.Thread(target=_http_loop, name="acme", daemon=True).start()
    threading.Thread(target=_https_loop, name="https-watch", daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
