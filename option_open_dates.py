"""Open dates for 期权持仓明细 from the settlement book.

The risk client keeps 持仓明细, and its open date, only for the account it
last refreshed. The other rows take 实际成交日期 from the same statement the
risk report shows, at https://8.154.33.143/ma/api/mom-analysis/option-positions.
Any computer that can open the site can read it. A local database is only the
fallback when that request fails.

The connection string is DATABASE_URL, one line in database.url, or a
DATABASE_URL line in a market site .env.local. Those files are read from the
desk data folder and from the usual project locations, not from one computer's
folder layout. A URL on 127.0.0.1 opens the SSH tunnel itself.
"""

from __future__ import annotations

import logging

import desk_link

OPTION_URL = "https://8.154.33.143/ma/api/mom-analysis/option-positions"
_MISSING_URL = False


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


def _pack(grouped: dict[tuple, list[tuple[str, int]]]) -> dict:
    book: dict[tuple, dict] = {}
    for key, parts in grouped.items():
        dates = {day for day, _lots_n in parts}
        book[key] = {
            "volume": sum(lots for _day, lots in parts),
            "date": next(iter(dates)) if len(dates) == 1 else "",
            "parts": parts,
        }
    return book


def _group(rows) -> tuple[dict, str]:
    grouped: dict[tuple, list[tuple[str, int]]] = {}
    as_of = ""
    for account, instrument, bought, sold, opened, hedge, statement in rows:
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
    return _pack(grouped), as_of


def _load_site() -> tuple[dict, str]:
    """Settlement open dates from the risk-report site. No local database."""
    import json
    import ssl
    import urllib.request

    request = urllib.request.Request(OPTION_URL, headers={"User-Agent": "mom-live"})
    with urllib.request.urlopen(request, context=ssl._create_unverified_context(), timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or not payload.get("ok"):
        raise RuntimeError("option positions site failed")
    statement = str(payload.get("date") or "")[:10]
    fetched = []
    for row in payload.get("rows") or []:
        if not isinstance(row, dict):
            continue
        fetched.append(
            (
                row.get("account"),
                row.get("contract"),
                row.get("longLots"),
                row.get("shortLots"),
                row.get("tradeDate"),
                row.get("hedgeType"),
                statement,
            )
        )
    return _group(fetched)


def _load_database() -> tuple[dict | None, str]:
    global _MISSING_URL
    url = desk_link.prepare_database()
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
        book, as_of = _group(cur.fetchall())
        cur.close()
    finally:
        conn.close()
    return book, as_of


def load() -> tuple[dict | None, str]:
    """Latest statement, keyed by account, contract, side, hedge.

    None means the book could not be read. An empty dict means the statement
    has no option rows. Each value is volume, one date when every lot shares
    it, and the per-date lot counts.

    The site is first. The local database is only used when the site request fails.
    """
    try:
        return _load_site()
    except Exception:
        logging.exception("option opens site")
    return _load_database()
