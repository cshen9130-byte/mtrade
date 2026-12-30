"""Where the desk reads the live Ronghang book.

本地 is this computer's risk-client memory. 服务器 is the same book from
the Ronghang client on 47.102.251.152. The desk reads that tick directly.
"""

from __future__ import annotations

import gzip
import json
import logging
import urllib.error
import urllib.request

import app_paths
import desk_auth

SOURCE_FILE = app_paths.data_dir() / "desk_source.json"
BOOK_API = "https://47.102.251.152/api/tick"
BOOK_FULL_API = "https://47.102.251.152/api/book"
HEALTH_API = "https://47.102.251.152/api/health"
CONTRACT_API = "https://47.102.251.152/api/contracts"
FOLLOW_API = "https://47.102.251.152/api/follow"
LOCAL = "local"
SERVER = "server"
SOURCES = (LOCAL, SERVER)
_last_as_of = 0.0
_local: dict | None = None
_contracts: dict | None = None


def load() -> str:
    try:
        saved = json.loads(SOURCE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return LOCAL
    name = saved.get("source") if isinstance(saved, dict) else ""
    return name if name in SOURCES else LOCAL


def save(name: str) -> None:
    if name not in SOURCES:
        raise ValueError(name)
    SOURCE_FILE.write_text(
        json.dumps({"source": name}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def label(name: str) -> str:
    return "服务器" if name == SERVER else "本地"


def _pos_key(row: dict) -> tuple:
    return (
        row.get("account"),
        row.get("instrument"),
        row.get("side") or row.get("direction"),
        row.get("hedge"),
    )


def _merge_rows(current: list, patches: list, key_fn) -> list:
    rows = [dict(row) for row in current]
    index = {key_fn(row): i for i, row in enumerate(rows)}
    for patch in patches or []:
        key = key_fn(patch)
        found = index.get(key)
        if found is None:
            index[key] = len(rows)
            rows.append(dict(patch))
        else:
            merged = dict(rows[found])
            merged.update(patch)
            rows[found] = merged
    return rows


def _apply_delta(payload: dict) -> dict | None:
    global _local
    if not _local or not _local.get("accounts"):
        return None
    book = dict(_local)
    accounts = list(book.get("accounts") or [])
    gone_accounts = set(payload.get("gone_accounts") or [])
    if gone_accounts:
        accounts = [row for row in accounts if row.get("account") not in gone_accounts]
    book["accounts"] = _merge_rows(accounts, payload.get("accounts") or [], lambda row: row.get("account"))
    positions = list(book.get("positions") or [])
    gone = {_pos_key(row) for row in payload.get("gone") or []}
    if gone:
        positions = [row for row in positions if _pos_key(row) not in gone]
    book["positions"] = _merge_rows(positions, payload.get("positions") or [], _pos_key)
    for name in ("fills", "trades", "orders", "local_orders"):
        if name in payload:
            book[name] = list(payload.get(name) or [])
    book["ok"] = True
    book["closed"] = bool(payload.get("closed"))
    book["as_of"] = float(payload.get("as_of") or 0.0)
    book["elapsed"] = float(payload.get("elapsed") or book.get("elapsed") or 0.0)
    book["source"] = payload.get("source") or book.get("source") or ""
    if _contracts:
        book["contracts"] = _contracts
    _local = book
    return dict(book)


def _store_full(payload: dict) -> dict:
    global _local
    book = dict(payload)
    if _contracts and not book.get("contracts"):
        book["contracts"] = _contracts
    _local = book
    return dict(book)


def _get(url: str, token: str, timeout: float) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": "mom-live-desk/1",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(desk_auth._NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
            encoding = (response.headers.get("Content-Encoding") or "").lower()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        encoding = (exc.headers.get("Content-Encoding") or "").lower() if exc.headers else ""
        payload = _decode(raw, encoding)
        if payload:
            return payload
        if exc.code == 401:
            return {"ok": False, "error": "请重新登录"}
        return {"ok": False, "error": "交易服务器没连上"}
    except (urllib.error.URLError, TimeoutError, OSError):
        logging.info("server book unreachable")
        return {"ok": False, "error": "交易服务器没连上"}
    payload = _decode(raw, encoding)
    if not payload:
        return {"ok": False, "error": "服务器融航还没有数据"}
    return payload


def _ensure_contracts(token: str, timeout: float) -> None:
    global _contracts
    if _contracts:
        return
    payload = _get(CONTRACT_API, token, timeout)
    contracts = payload.get("contracts") if isinstance(payload, dict) else None
    if isinstance(contracts, dict) and contracts.get("names"):
        _contracts = contracts


def fetch_health(timeout: float = 10) -> dict:
    token = desk_auth.desk_token()
    if not token:
        return {"ok": False, "error": "请重新登录"}
    return _get(HEALTH_API, token, timeout)


def fetch_account_positions(account: str, timeout: float = 15) -> list[dict]:
    """Positions for one account from the trading-server book. Does not move the tick cursor."""
    return fetch_accounts_positions([account], timeout)


def fetch_accounts_positions(accounts: list[str], timeout: float = 15) -> list[dict]:
    """Positions for the named accounts from one trading-server book read."""
    token = desk_auth.desk_token()
    names = {str(account or "").strip().lower() for account in accounts if str(account or "").strip()}
    if not token or not names:
        return []
    payload = _get(BOOK_FULL_API, token, timeout)
    rows = payload.get("positions") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    return [
        row for row in rows
        if isinstance(row, dict) and str(row.get("account") or "").strip().lower() in names
    ]


def fetch_follow(timeout: float = 10) -> dict:
    """Copier links and open follower lots. Same login token as the live book."""
    token = desk_auth.desk_token()
    if not token:
        return {"ok": False, "error": "请重新登录"}
    return _get(FOLLOW_API, token, timeout)


def fetch_book(timeout: float = 20, retry: bool = True) -> dict:
    """Latest book from the trading server. Same fields as a scanner publish."""
    global _last_as_of, _local
    token = desk_auth.desk_token()
    if not token:
        return {"ok": False, "error": "请重新登录"}
    _ensure_contracts(token, timeout)
    url = BOOK_API + "?delta=1"
    if _last_as_of and _local and _local.get("accounts"):
        url += "&as_of=" + str(_last_as_of)
    payload = _get(url, token, timeout)
    if not payload.get("ok"):
        return payload
    as_of = float(payload.get("as_of") or 0)
    if payload.get("unchanged"):
        if as_of:
            _last_as_of = as_of
        if _contracts:
            payload = dict(payload)
            payload["contracts"] = _contracts
        return payload
    if payload.get("delta"):
        merged = _apply_delta(payload)
        if merged is None:
            _last_as_of = 0.0
            _local = None
            if retry:
                return fetch_book(timeout, retry=False)
            return {"ok": False, "error": "服务器融航还没有数据"}
        if as_of:
            _last_as_of = as_of
        return merged
    if payload.get("accounts"):
        stored = _store_full(payload)
        if as_of:
            _last_as_of = as_of
        return stored
    return payload


def _decode(raw: bytes, encoding: str) -> dict:
    if encoding == "gzip":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}
