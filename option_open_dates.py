"""Open dates for 期权持仓明细 from the settlement book.

The risk client keeps 持仓明细, and its open date, only for the account it
last refreshed. These option rows are not that account. The dates live in
mom_options_position_details on the system Postgres (8.154.33.143), reached
from this PC through the local tunnel.

The connection string is DATABASE_URL, or one line in database.url next to
the desk data, or the market site's .env.local on this machine.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import app_paths

_MISSING_URL = False


def _url() -> str:
    env = os.environ.get("DATABASE_URL", "").strip()
    if env:
        return env
    local = app_paths.data_dir() / "database.url"
    try:
        if local.is_file():
            line = local.read_text(encoding="utf-8").strip().splitlines()[0].strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        logging.exception("option opens url file")
    sibling = Path(__file__).resolve().parent.parent / "market_website" / ".env.local"
    try:
        if sibling.is_file():
            for line in sibling.read_text(encoding="utf-8").splitlines():
                if line.startswith("DATABASE_URL="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        logging.exception("option opens env file")
    return ""


def _lots(text) -> int:
    raw = str(text or "").strip().replace(",", "")
    if not raw or raw in {"--", "-"}:
        return 0
    try:
        value = float(raw)
    except ValueError:
        return 0
    if value <= 0 or abs(value - round(value)) > 1e-6:
        return 0
    return int(round(value))


def _day(text) -> str:
    digits = "".join(ch for ch in str(text or "") if ch.isdigit())
    if len(digits) < 8 or not digits.startswith("20"):
        return ""
    head = digits[:8]
    return f"{head[:4]}-{head[4:6]}-{head[6:8]}"


def load() -> tuple[dict | None, str]:
    """Latest statement, keyed by account, contract, side, hedge.

    None means the book could not be read. An empty dict means the statement
    has no option rows. Each value is volume, one date when every lot shares
    it, and the per-date lot counts.
    """
    global _MISSING_URL
    url = _url()
    if not url:
        if not _MISSING_URL:
            logging.info("option opens: no database url")
            _MISSING_URL = True
        return None, ""
    try:
        import psycopg2
    except ImportError:
        logging.exception("option opens")
        return None, ""
    try:
        conn = psycopg2.connect(url, connect_timeout=4)
    except Exception:
        logging.exception("option opens")
        return None, ""
    try:
        conn.set_session(readonly=True, autocommit=True)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT "账户", "合约", "买持仓", "卖持仓", "实际成交日期", "投机/套保", "交易日期"
            FROM mom_options_position_details
            WHERE "交易日期" = (SELECT MAX("交易日期") FROM mom_options_position_details)
            """
        )
        grouped: dict[tuple, list[tuple[str, int]]] = {}
        as_of = ""
        for account, instrument, bought, sold, opened, hedge, statement in cur.fetchall():
            if statement and not as_of:
                as_of = statement.isoformat() if hasattr(statement, "isoformat") else str(statement)[:10]
            long_lots = _lots(bought)
            short_lots = _lots(sold)
            if long_lots and short_lots:
                continue
            if long_lots:
                side, lots = "买", long_lots
            elif short_lots:
                side, lots = "卖", short_lots
            else:
                continue
            day = _day(opened)
            if not day or not account or not instrument:
                continue
            key = (str(account).strip(), str(instrument).strip(), side, str(hedge or "").strip())
            grouped.setdefault(key, []).append((day, lots))
        cur.close()
    finally:
        conn.close()
    book: dict[tuple, dict] = {}
    for key, parts in grouped.items():
        dates = {day for day, _lots_n in parts}
        book[key] = {
            "volume": sum(lots for _day, lots in parts),
            "date": next(iter(dates)) if len(dates) == 1 else "",
            "parts": parts,
        }
    return book, as_of
