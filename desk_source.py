"""Where the desk reads the live Ronghang book.

本地 is this computer's risk-client memory. 服务器 is the same book from
the Ronghang client on 47.102.251.152, carried through the website gate.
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
BOOK_API = desk_auth.QUANT_API + "/book"
LOCAL = "local"
SERVER = "server"
SOURCES = (LOCAL, SERVER)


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


def fetch_book(timeout: float = 20) -> dict:
    """Latest book from the trading server. Same fields as a scanner publish."""
    token = desk_auth.desk_token()
    if not token:
        return {"ok": False, "error": "请重新登录"}
    request = urllib.request.Request(
        BOOK_API,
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
