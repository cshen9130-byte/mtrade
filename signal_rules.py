# -*- coding: utf-8 -*-
"""Parse a metal-pair signal and decide when it may be sent.

The sentence is one long leg and one short leg on SHFE base metals.
The written date is the day session. That session starts at 21:00 the
previous weekday night, so a Friday date opens Thursday night and a
Monday date opens Friday night. Saturday and Sunday have no day session.
Nothing here talks to the exchange.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

HOST = "127.0.0.1"
PORT = 8771

PRODUCTS = ("CU", "AL", "ZN", "PB", "NI", "SN")
NAMES = {"CU": "铜", "AL": "铝", "ZN": "锌", "PB": "铅", "NI": "镍", "SN": "锡"}
TICKS = {"CU": 10.0, "AL": 5.0, "ZN": 5.0, "PB": 5.0, "NI": 10.0, "SN": 10.0}
MAX_LOTS = 100

OPEN_LATE = timedelta(minutes=1)
CLOSE_EARLY = timedelta(seconds=10)
CLOSE_LATE = timedelta(seconds=2)
PREP_OPEN = timedelta(seconds=180)
PREP_CLOSE = timedelta(seconds=180)

# 下单信号 is the same date label as 交易日期. A line that already says
# 交易日期 is left alone, because the date does not follow 下单信号 there.
_ORDER_AS_DATE = re.compile(r"下单信号(\s*[:：]\s*)(?=\d{4}-\d{2}-\d{2})")
_SIGNAL = re.compile(
    r"(?:交易日期|下单信号)\s*[:：]\s*(?P<date>\d{4}-\d{2}-\d{2})"
    r"\s*多头\s*[:：]\s*(?P<long_lots>\d+(?:\.\d+)?)\s*手\s*(?P<long>[A-Za-z]+\d+)"
    r"\s*空头\s*[:：]\s*(?P<short_lots>\d+(?:\.\d+)?)\s*手\s*(?P<short>[A-Za-z]+\d+)",
    re.S,
)
_WEEK = "一二三四五六日"

# Day sessions that do not run. Sunday is already excluded by the weekday check.
# 2026 dates are 上期所公告〔2025〕157号, including Saturdays marked 休市 or 周末休市.
# 2027 dates are 国办发明电〔2026〕10号. The exchange has not published its own
# 2027 notice yet, so extra 周末休市 Saturdays are not guessed.
_CALENDAR_FROM = date(2026, 1, 1)
_CALENDAR_TO = date(2027, 12, 31)
_CLOSED_RANGES = (
    ("2026-01-01", "2026-01-03"),
    ("2026-02-14", "2026-02-23"),
    ("2026-02-28", "2026-02-28"),
    ("2026-04-04", "2026-04-06"),
    ("2026-05-01", "2026-05-05"),
    ("2026-05-09", "2026-05-09"),
    ("2026-06-19", "2026-06-21"),
    ("2026-09-25", "2026-09-27"),
    ("2026-10-01", "2026-10-07"),
    ("2026-10-10", "2026-10-10"),
    ("2027-01-01", "2027-01-02"),
    ("2027-02-05", "2027-02-13"),
    ("2027-04-03", "2027-04-05"),
    ("2027-05-01", "2027-05-05"),
    ("2027-06-09", "2027-06-09"),
    ("2027-09-15", "2027-09-15"),
    ("2027-10-01", "2027-10-07"),
)


def _range(start: str, end: str):
    day = date.fromisoformat(start)
    last = date.fromisoformat(end)
    while day <= last:
        yield day
        day += timedelta(days=1)


_CLOSED = {day for start, end in _CLOSED_RANGES for day in _range(start, end)}


def weekday_name(moment: datetime) -> str:
    return "周" + _WEEK[moment.weekday()]


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def parse_when(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")


def _lots(text: str) -> int:
    value = float(text)
    if abs(value - round(value)) > 1e-6:
        raise ValueError("手数要是整数")
    lots = int(round(value))
    if lots < 1 or lots > MAX_LOTS:
        raise ValueError("手数要在 1 到 %s 之间" % MAX_LOTS)
    return lots


def _contract(token: str) -> dict:
    match = re.fullmatch(r"([A-Za-z]+)(\d{3,4})", token.strip())
    if match is None:
        raise ValueError("合约看不懂：%s" % token)
    product = match.group(1).upper()
    if product not in PRODUCTS:
        raise ValueError("%s 不是上期所有色" % product)
    return {
        "product": product,
        "name": NAMES[product],
        "instrument": (product + match.group(2)).lower(),
        "display": product + match.group(2),
        "tick": TICKS[product],
    }


def day_session(day) -> bool:
    """Monday to Friday, excluding a listed holiday. Saturday and Sunday do not trade."""
    return day.weekday() < 5 and day not in _CLOSED


def night_of(trade_date):
    """The calendar date of the 21:00 that opens this day session.

    Monday opens Friday night. Weekends are skipped. If the previous
    weekday is a holiday, that session has no night.
    """
    if not day_session(trade_date):
        return None
    evening = trade_date - timedelta(days=1)
    while True:
        if evening.weekday() < 5:
            if evening in _CLOSED:
                return None
            return evening
        evening -= timedelta(days=1)
        if (trade_date - evening).days > 14:
            return None


def schedule_for(trade_date):
    evening = night_of(trade_date)
    if evening is None:
        raise ValueError("%s 没有可下单的夜盘" % trade_date.isoformat())
    open_at = datetime.combine(evening, datetime.min.time()).replace(hour=21)
    close_at = datetime.combine(trade_date, datetime.min.time()).replace(hour=14, minute=55)
    return open_at, close_at


def mode_for(now: datetime, open_at: datetime, close_at: datetime) -> str:
    if now > close_at + CLOSE_LATE:
        return "expired"
    if now <= open_at + OPEN_LATE:
        return "full"
    return "close-only"


def normalize(text: str) -> str:
    """Rewrite a 下单信号 date label to 交易日期.

    The trading server still looks for 交易日期. A line that already has
    that word is unchanged.
    """
    return _ORDER_AS_DATE.sub(r"交易日期\1", text or "")


def parse_signals(text: str) -> list[dict]:
    found = []
    errors = []
    for match in _SIGNAL.finditer(text or ""):
        try:
            trade_date = datetime.strptime(match.group("date"), "%Y-%m-%d").date()
        except ValueError:
            errors.append("日期无效")
            continue
        if trade_date.weekday() >= 5:
            errors.append("%s 不是交易日，周六周日没有日盘" % match.group("date"))
            continue
        if trade_date < _CALENDAR_FROM or trade_date > _CALENDAR_TO:
            errors.append("%s 不在已录入的休市安排里，不会猜交易日" % match.group("date"))
            continue
        if not day_session(trade_date):
            errors.append("%s 休市，没有这一日盘" % match.group("date"))
            continue
        if night_of(trade_date) is None:
            errors.append("%s 的夜盘不开，节后第一个交易日晚上才恢复，不会下单" % match.group("date"))
            continue
        try:
            long_leg = _contract(match.group("long"))
            short_leg = _contract(match.group("short"))
            long_leg["lots"] = _lots(match.group("long_lots"))
            short_leg["lots"] = _lots(match.group("short_lots"))
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if long_leg["product"] == short_leg["product"]:
            errors.append("%s 两腿是同一品种" % match.group("date"))
            continue
        open_at, close_at = schedule_for(trade_date)
        found.append(
            {
                "trade_date": trade_date.isoformat(),
                "open_at": stamp(open_at),
                "close_at": stamp(close_at),
                "long": long_leg,
                "short": short_leg,
            }
        )
    if not found and errors:
        raise ValueError(errors[0])
    return found


def interpret(text: str, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    try:
        found = parse_signals(text)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "chosen": None, "others": []}
    if not found:
        if (text or "").strip():
            return {"ok": False, "error": "没有识别到信号。需要交易日期、多头、空头。", "chosen": None, "others": []}
        return {"ok": False, "error": "先贴入下单信号。", "chosen": None, "others": []}
    stamped = []
    for item in found:
        open_at = parse_when(item["open_at"])
        close_at = parse_when(item["close_at"])
        row = dict(item)
        row["mode"] = mode_for(now, open_at, close_at)
        stamped.append(row)
    waiting = [row for row in stamped if row["mode"] == "full"]
    holding = [row for row in stamped if row["mode"] == "close-only"]
    if waiting:
        waiting.sort(key=lambda row: row["trade_date"])
        chosen = waiting[0]
    elif holding:
        holding.sort(key=lambda row: row["close_at"])
        chosen = holding[0]
    else:
        chosen = None
    others = []
    for row in stamped:
        if chosen is not None and row is chosen:
            continue
        if row["mode"] == "expired":
            reason = "已过期，不追单"
        elif row["mode"] == "full":
            reason = "本次只提交最先到期的一组"
        else:
            reason = "本次不提交"
        others.append({"trade_date": row["trade_date"], "reason": reason, "mode": row["mode"]})
    if chosen is None:
        return {"ok": False, "error": "这些信号的开仓和平仓时间都过了，不会补单。", "chosen": None, "others": others}
    return {"ok": True, "error": "", "chosen": chosen, "others": others}


def scale_lots(signal: dict, scale: int) -> dict:
    """Copy a signal with both legs multiplied. The written signal is unchanged."""
    factor = int(scale)
    if factor < 1:
        raise ValueError("倍数至少是 1")
    scaled = dict(signal)
    for key in ("long", "short"):
        leg = dict(signal[key])
        lots = int(leg["lots"]) * factor
        if lots > MAX_LOTS:
            raise ValueError("%s 放大到 %s 手，超过 %s" % (leg["display"], lots, MAX_LOTS))
        leg["lots"] = lots
        scaled[key] = leg
    return scaled


def leg_orders(signal: dict) -> list[dict]:
    """The two open orders a signal is allowed to become. A repeat is the same two."""
    return [
        {
            "instrument": signal["long"]["instrument"],
            "side": "buy",
            "offset": "open",
            "lots": signal["long"]["lots"],
        },
        {
            "instrument": signal["short"]["instrument"],
            "side": "sell",
            "offset": "open",
            "lots": signal["short"]["lots"],
        },
    ]


def align_tick(price: float, tick: float) -> float:
    steps = int(round(float(price) / float(tick)))
    value = steps * float(tick)
    if float(tick) >= 1:
        return float(int(round(value)))
    return round(value, 6)


def market_price(side: str, bid: float, ask: float, tick: float) -> float | None:
    """Close at the price that trades now. A buy lifts the ask. A sell hits the bid."""
    if tick <= 0:
        return None
    if side == "buy":
        raw = float(ask) if ask and float(ask) > 0 else 0.0
    elif side == "sell":
        raw = float(bid) if bid and float(bid) > 0 else 0.0
    else:
        return None
    if raw <= 0:
        return None
    return align_tick(raw, tick)


def touch_price(side: str, bid: float, ask: float, last: float) -> float:
    bid = bid if bid and bid > 0 else 0.0
    ask = ask if ask and ask > 0 else 0.0
    last = last if last and last > 0 else 0.0
    if side == "buy":
        if ask and last:
            return min(ask, last)
        return ask or last
    if bid and last:
        return max(bid, last)
    return bid or last


def limit_allowed(limit: float, touch: float, tick: float) -> bool:
    if limit <= 0 or touch <= 0 or tick <= 0:
        return False
    return abs(float(limit) - float(touch)) <= 3.0 * float(tick) + 1e-6


def limit_price(side: str, touch: float, tick: float, ticks_away: int) -> float | None:
    """One tick through the touch, then one more. Never more than three."""
    if ticks_away < 1 or ticks_away > 2:
        return None
    if touch <= 0 or tick <= 0:
        return None
    if side == "buy":
        raw = float(touch) + ticks_away * float(tick)
    elif side == "sell":
        raw = float(touch) - ticks_away * float(tick)
    else:
        return None
    price = align_tick(raw, tick)
    if not limit_allowed(price, touch, tick):
        return None
    return price


def initial_open_allowed(now: datetime, open_at: datetime) -> bool:
    return open_at <= now <= open_at + OPEN_LATE


def initial_close_allowed(now: datetime, close_at: datetime) -> bool:
    return close_at - CLOSE_EARLY <= now <= close_at


def launch_action(run: dict, now: datetime) -> str | None:
    """What the scheduler should do for one run. It never launches twice."""
    if run.get("status") != "running":
        return None
    worker = run.get("worker") or {}
    if worker.get("pid"):
        return None
    signal = run.get("signal")
    if not signal:
        return None
    open_at = parse_when(signal["open_at"])
    close_at = parse_when(signal["close_at"])
    if run.get("open_state") == "pending":
        if open_at - PREP_OPEN <= now <= open_at + OPEN_LATE:
            if int(run.get("attempts") or 0) < 2:
                return "open"
        if now > open_at + OPEN_LATE:
            return "open-missed"
    if run.get("open_state") in ("sent", "skipped", "already") and run.get("close_state") == "pending":
        if close_at - PREP_CLOSE <= now <= close_at + CLOSE_LATE:
            if int(run.get("close_attempts") or 0) < 2:
                return "close"
        if now > close_at + CLOSE_LATE:
            return "close-missed"
    return None
