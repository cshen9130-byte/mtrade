"""子层观测 · 净值曲线.

Historical points come from the site at https://8.154.33.143, the same
series as 盘手收益曲线: /ma/api/mom-analysis/equity-curve for 当日盈亏,
保证金, 权益 and 名义本金, and /benchmark for the 南华指数. Any computer
that can open the site can draw the curves. The last point is the current
trading day, and it moves with this PC's Ronghang memory when the client
is open: 当日盈亏 is 平盈 + 持盈, 保证金 and 权益 are the live account row.

今日 draws those five charts from that same memory, one point per minute
for the current trading day, night session after 20:00 included. The
client only holds the current row, so the path starts when this desk is
open and is kept in nav_intraday.json until the session date changes.
Volatility there is the 20-minute return, annualised as a 240-minute
session, in place of the 20-day settlement vol.

The five charts match the 盘手收益曲线 page: return, volatility,
drawdown, margin yield, and margin utilisation.
"""

from __future__ import annotations

import json
import logging
import math
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import tkinter.ttk as ttk
from datetime import datetime, timedelta
from pathlib import Path

import app_paths
import desk_link

LOG = logging.getLogger("nav_page")

INITIAL_CAPITAL = 10_000_000.0
VOL_WIN = 20
# One-minute pnl changes. 240 minutes stands in for a futures session so
# the annualised figure sits on the same scale as the 20-day chart.
MINUTE_YEAR = 252 * 240

BENCHMARKS = (
    ("none", "无基准"),
    ("NHCI.NH", "南华商品指数"),
    ("NHAI.NH", "南华农产品指数"),
    ("NHECI.NH", "南华能化指数"),
    ("NHFI.NH", "南华黑色指数"),
    ("NHPMI.NH", "南华贵金属指数"),
    ("NHNEI.NH", "南华新能源指数"),
    ("NHNFI.NH", "南华有色金属指数"),
)
BENCH_NAME = dict(BENCHMARKS)
BENCH_CODES = [code for code, _name in BENCHMARKS if code != "none"]
EQUITY_URL = "https://8.154.33.143/ma/api/mom-analysis/equity-curve"
BENCH_URL = (
    "https://8.154.33.143/ma/api/mom-analysis/benchmark?from=2020-01-01&codes="
    + ",".join(BENCH_CODES)
)

RANGES = (
    ("today", "今日"),
    ("week", "近一周"),
    ("month", "近一月"),
    ("quarter", "近一季度"),
    ("year", "近一年"),
    ("all", "全部"),
)

LINE_COLORS = (
    "#ef4444", "#3b82f6", "#22c55e", "#f59e0b", "#a855f7",
    "#06b6d4", "#f97316", "#ec4899", "#14b8a6", "#8b5cf6",
    "#84cc16", "#0ea5e9", "#d946ef", "#fb923c", "#6366f1",
)
BLUE = "#3b82f6"
ORANGE = "#f97316"
PURPLE = "#8b5cf6"
TEAL_LINE = "#0d9488"
AMBER = "#d97706"
RED = "#ef4444"

REPORT_SQL = """
SELECT DISTINCT ON ("账户", "交易日期")
       btrim("账户") AS account,
       "交易日期"::text AS trade_date,
       NULLIF(REPLACE(REPLACE(COALESCE("当日盈亏", ''), ',', ''), ' ', ''), '') AS daily_pnl,
       NULLIF(REPLACE(REPLACE(COALESCE("保证金占用"::text, ''), ',', ''), ' ', ''), '') AS margin,
       COALESCE(
         NULLIF(REPLACE(REPLACE(COALESCE("客户权益"::text, ''), ',', ''), ' ', ''), ''),
         NULLIF(REPLACE(REPLACE(COALESCE("当日结存"::text, ''), ',', ''), ' ', ''), '')
       ) AS equity
FROM mom_daily_reports
WHERE "交易日期" IS NOT NULL
ORDER BY "账户", "交易日期", id DESC
"""

ADVISOR_SQL = """
SELECT UPPER(TRIM(account_code)) AS account,
       COALESCE(equity_wan::text, '0') AS equity_wan
FROM mom_advisor_info
"""

BENCH_SQL = """
SELECT trade_date::text, code, close
FROM raw_nanhua_indices_daily
WHERE code = ANY(%s)
  AND close IS NOT NULL
  AND close > 0
  AND trade_date >= DATE '2020-01-01'
ORDER BY trade_date, code
"""


class Day:
    __slots__ = ("date", "cum", "pnl", "margin", "equity")

    def __init__(self, date: str, cum: float, pnl: float, margin: float, equity: float):
        self.date = date
        self.cum = cum
        self.pnl = pnl
        self.margin = margin
        self.equity = equity


class Account:
    __slots__ = ("name", "nominal", "days")

    def __init__(self, name: str, nominal: float | None, days: list[Day]):
        self.name = name
        self.nominal = nominal
        self.days = days


class Book:
    def __init__(self, accounts: dict[str, Account] | None = None, benchmarks: dict | None = None):
        self.accounts = dict(accounts or {})
        self.benchmarks = {code: list(points) for code, points in (benchmarks or {}).items()}

    def copy(self) -> "Book":
        accounts = {
            name: Account(item.name, item.nominal, list(item.days))
            for name, item in self.accounts.items()
        }
        return Book(accounts, self.benchmarks)


class Line:
    def __init__(self, name: str, color: str, values: list, width: float = 1.8, dash=()):
        self.name = name
        self.color = color
        self.values = list(values)
        self.width = width
        self.dash = dash


def trading_day(now: datetime | None = None) -> str:
    """Session date. A night session after 20:00 belongs to the next weekday."""
    moment = now or datetime.now()
    day = moment.date()
    if moment.hour >= 20:
        day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day.isoformat()


def _cache_path() -> Path:
    return app_paths.data_dir() / "nav_history.json"


def database_url() -> str:
    return desk_link.database_url()


def parse_num(value) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        number = float(value)
        return 0.0 if math.isnan(number) or math.isinf(number) else number
    text = str(value).replace(",", "").replace("%", "").replace(" ", "").strip()
    if not text:
        return 0.0
    try:
        number = float(text)
    except ValueError:
        return 0.0
    return 0.0 if math.isnan(number) or math.isinf(number) else number


def _day_text(value) -> str:
    text = str(value or "")[:10]
    return text if len(text) == 10 and text[4] == "-" else ""


def build_book(rows, nominals: dict[str, float], benchmarks: dict) -> Book:
    """One point per account per day. A repeated settlement keeps the last row."""
    latest: dict[str, dict[str, tuple]] = {}
    for account, trade_date, pnl, margin, equity in rows:
        name = str(account or "").strip().lower()
        day = _day_text(trade_date)
        if not name or not day:
            continue
        latest.setdefault(name, {})[day] = (parse_num(pnl), parse_num(margin), parse_num(equity))
    accounts = {}
    for name, by_day in latest.items():
        cum = 0.0
        days = []
        for day in sorted(by_day):
            pnl, margin, equity = by_day[day]
            cum += pnl
            days.append(Day(day, cum, pnl, margin, equity))
        nominal = nominals.get(name)
        accounts[name] = Account(name, nominal, days)
    clean = {}
    for code, points in benchmarks.items():
        kept = []
        seen = set()
        for trade_date, close in points:
            day = _day_text(trade_date)
            price = parse_num(close)
            if not day or price <= 0 or day in seen:
                continue
            seen.add(day)
            kept.append((day, price))
        kept.sort()
        if kept:
            clean[code] = kept
    return Book(accounts, clean)


def splice(days: list[Day], day: str, pnl: float, margin: float, equity: float) -> list[Day]:
    """Replace the current trading day, or append it. Never rewrite an older day."""
    if not day:
        return list(days)
    if days and days[-1].date > day:
        return list(days)
    if days and days[-1].date == day:
        prev = days[-2].cum if len(days) > 1 else 0.0
        return [*days[:-1], Day(day, prev + pnl, pnl, margin, equity)]
    prev = days[-1].cum if days else 0.0
    return [*days, Day(day, prev + pnl, pnl, margin, equity)]


def window(days: list[Day], start: str) -> list[Day]:
    """Cumulative PnL restarts at the first day inside the range, as the site does."""
    cum = 0.0
    out = []
    for day in days:
        if day.date < start:
            continue
        cum += day.pnl
        out.append(Day(day.date, cum, day.pnl, day.margin, day.equity))
    return out


def rebase(days: list[Day]) -> list[Day]:
    if not days or days[0].cum == 0:
        return list(days)
    base = days[0].cum
    return [Day(day.date, day.cum - base, day.pnl, day.margin, day.equity) for day in days]


def minute_stamp(now: datetime) -> str:
    return now.replace(second=0, microsecond=0).strftime("%Y-%m-%d %H:%M")


def clock_label(stamp: str, with_day: bool = False) -> str:
    text = str(stamp or "")
    if len(text) >= 16 and text[10] == " ":
        return text[5:16] if with_day else text[11:16]
    return text


def in_session(stamp: str, day: str) -> bool:
    try:
        moment = datetime.strptime(str(stamp), "%Y-%m-%d %H:%M")
    except ValueError:
        return False
    return trading_day(moment) == day


def write_sample(series: list, stamp: str, pnl: float, margin: float, equity: float) -> bool:
    """One row per minute. The open minute is replaced as memory moves."""
    point = (stamp, float(pnl), float(margin), float(equity))
    if series and series[-1][0] == stamp:
        if series[-1] == point:
            return False
        series[-1] = point
        return True
    for index, old in enumerate(series):
        if old[0] == stamp:
            if old == point:
                return False
            series[index] = point
            return True
    series.append(point)
    return True


def samples_to_days(series: list) -> list[Day]:
    """Cum is that minute's 当日盈亏. It is a level, not an increment to add."""
    ordered = sorted(series, key=lambda row: row[0])
    return [
        Day(str(stamp), float(pnl), float(pnl), float(margin), float(equity))
        for stamp, pnl, margin, equity in ordered
    ]


def range_start(key: str, today: str) -> str:
    year, month, day = (int(part) for part in today.split("-"))
    if key == "today":
        return today
    if key == "week":
        return (datetime(year, month, day) - timedelta(days=7)).date().isoformat()
    shift = {"month": 1, "quarter": 3, "year": 12}.get(key, 0)
    if not shift:
        return "2000-01-01"
    month -= shift
    while month <= 0:
        month += 12
        year -= 1
    if month == 12:
        nxt = datetime(year + 1, 1, 1)
    else:
        nxt = datetime(year, month + 1, 1)
    last_day = (nxt - timedelta(days=1)).day
    return datetime(year, month, min(day, last_day)).date().isoformat()


def capital_of(nominal: float | None, mode: str) -> float:
    if mode == "nominal" and nominal is not None and nominal > 0:
        return float(nominal)
    return INITIAL_CAPITAL


def fmt_wan(yuan: float) -> str:
    wan = yuan / 10000.0
    if abs(wan - round(wan)) < 1e-6:
        return f"{int(round(wan))}万"
    return f"{wan:.1f}万"


def compute_vol(days: list[Day], capital: float, win: int = VOL_WIN, annual: float = 252) -> list[tuple[str, float]]:
    if capital <= 0 or len(days) <= win or annual <= 0:
        return []
    out = []
    for index in range(win, len(days)):
        chunk = days[index - win: index + 1]
        rets = [(chunk[pos + 1].cum - chunk[pos].cum) / capital for pos in range(win)]
        mean = sum(rets) / len(rets)
        var = sum((item - mean) ** 2 for item in rets) / (len(rets) - 1)
        out.append((days[index].date, math.sqrt(var * annual) * 100.0))
    return out


def compute_drawdown(days: list[Day], capital: float, from_first: bool) -> list[tuple[str, float]]:
    if not days or capital <= 0:
        return []
    peak = capital + days[0].cum if from_first else capital
    if peak <= 0:
        peak = capital
    out = []
    for day in days:
        value = capital + day.cum
        if value > peak:
            peak = value
        out.append((day.date, ((value - peak) / peak) * 100.0 if peak > 0 else 0.0))
    return out


def compute_yield(days: list[Day]) -> list[tuple[str, float]]:
    if not any(day.margin > 0 for day in days):
        return []
    total = 0.0
    count = 0
    out = []
    for day in days:
        if day.margin > 0:
            total += day.margin
            count += 1
        average = total / count if count else 0.0
        out.append((day.date, (day.cum / average) * 100.0 if average > 0 else 0.0))
    return out


def compute_util(days: list[Day], capital: float) -> list[tuple[str, float]]:
    fallback = capital if capital > 0 else INITIAL_CAPITAL
    out = []
    for day in days:
        denom = day.equity if day.equity > 0 else fallback
        out.append((day.date, (day.margin / denom) * 100.0 if denom > 0 else 0.0))
    return out


def benchmark_return(points: list[tuple[str, float]], start: str) -> list[tuple[str, float]]:
    trimmed = [item for item in points if item[0] >= start] if start else list(points)
    if not trimmed:
        return []
    base = trimmed[0][1]
    if base <= 0:
        return []
    return [(day, (close - base) / base * 100.0) for day, close in trimmed]


def benchmark_drawdown(points: list[tuple[str, float]], start: str) -> list[tuple[str, float]]:
    trimmed = [item for item in points if item[0] >= start] if start else list(points)
    if not trimmed:
        return []
    peak = trimmed[0][1]
    out = []
    for day, close in trimmed:
        if close > peak:
            peak = close
        out.append((day, (close - peak) / peak * 100.0 if peak > 0 else 0.0))
    return out


def align_to(dates: list[str], points: list[tuple[str, float]]) -> list:
    lookup = {day: value for day, value in points}
    return [lookup.get(day) for day in dates]


def _luma(color: str) -> float:
    text = (color or "").lstrip("#")
    if len(text) < 6:
        return 255.0
    red, green, blue = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _mix(base: str, tint: str, amount: float) -> str:
    def channel(color: str, index: int) -> int:
        text = color.lstrip("#")
        return int(text[index: index + 2], 16)
    out = []
    for index in (0, 2, 4):
        value = channel(base, index) * (1 - amount) + channel(tint, index) * amount
        out.append(max(0, min(255, int(round(value)))))
    return f"#{out[0]:02x}{out[1]:02x}{out[2]:02x}"


def _on_teal(palette: dict) -> str:
    return "#06221c" if _luma(palette.get("BG", "#ffffff")) < 80 else "#ffffff"


def _safe_error(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
    if "://" in text or "password" in text.lower():
        return exc.__class__.__name__
    return text[:180]


def _pnl_text(value: float) -> str:
    sign = "+" if value > 0 else "-" if value < 0 else ""
    return sign + f"{abs(value):,.0f}"


def _axis_text(value: float, kind: str) -> str:
    if kind == "pnl":
        if abs(value) >= 10000:
            wan = value / 10000.0
            return f"{wan:.0f}万" if abs(wan) >= 10 else f"{wan:.1f}万"
        return f"{value:.0f}"
    digits = 0 if kind in ("vol", "dd") else 1
    text = f"{value:.{digits}f}"
    if text in ("-0", "-0.0"):
        text = "0" if digits == 0 else "0.0"
    return text + "%"


def _tip_text(value: float, kind: str) -> str:
    if kind == "pnl":
        return _pnl_text(value)
    if kind == "vol":
        return f"{value:.1f}%"
    if kind in ("return", "yield"):
        return f"{value:+.2f}%"
    return f"{value:.2f}%"


def _series_label(name: str) -> str:
    return name.upper() if name.isascii() else name


def _ticks(low: float, high: float, count: int = 5) -> list[float]:
    if high <= low:
        high = low + 1
    span = high - low
    step = 10 ** math.floor(math.log10(span / count))
    for mult in (1, 2, 2.5, 5, 10):
        if span / (step * mult) <= count + 1:
            step *= mult
            break
    start = math.ceil((low - step * 0.001) / step) * step
    values = []
    cursor = start
    while cursor <= high + step * 0.01 and len(values) < 8:
        if low - step * 0.05 <= cursor <= high + step * 0.05:
            values.append(0.0 if abs(cursor) < step * 0.02 else cursor)
        cursor += step
    return values or [low, high]


def _limits(kind: str, values: list[float]) -> tuple[float, float]:
    if not values:
        return (-1.0, 1.0)
    low = min(values)
    high = max(values)
    if kind == "dd":
        high = 0.0
        low = min(low, 0.0)
        if high - low < 1:
            low = -5.0
        pad = max((high - low) * 0.08, 0.4)
        return low - pad, 0.0
    if kind in ("vol", "util"):
        high = max(high, 1.0)
        pad = max(high * 0.08, 0.4)
        return 0.0, high + pad
    low = min(low, 0.0)
    high = max(high, 0.0)
    span = high - low or 1.0
    pad = max(span * 0.08, 0.4 if kind != "pnl" else span * 0.02)
    return low - pad, high + pad


def load_cache() -> Book:
    path = _cache_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Book()
    if not isinstance(raw, dict) or raw.get("v") != 1:
        return Book()
    nominals = {}
    rows = []
    for name, item in (raw.get("accounts") or {}).items():
        if not isinstance(item, dict):
            continue
        nominal = item.get("nominal")
        if isinstance(nominal, (int, float)) and nominal > 0:
            nominals[str(name).lower()] = float(nominal)
        for row in item.get("days") or []:
            if isinstance(row, list) and len(row) >= 4:
                rows.append((name, row[0], row[1], row[2], row[3]))
    benchmarks = {}
    for code, points in (raw.get("benchmarks") or {}).items():
        if isinstance(points, list):
            benchmarks[code] = [(item[0], item[1]) for item in points if isinstance(item, list) and len(item) >= 2]
    return build_book(rows, nominals, benchmarks)


def _tape_path() -> Path:
    return app_paths.data_dir() / "nav_intraday.json"


def load_tape() -> tuple[str, dict[str, list]]:
    """Minute rows for the current trading day. Older sessions are dropped."""
    day = trading_day()
    try:
        raw = json.loads(_tape_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return day, {}
    if not isinstance(raw, dict) or raw.get("v") != 1:
        return day, {}
    accounts: dict[str, list] = {}
    for name, rows in (raw.get("accounts") or {}).items():
        if not isinstance(rows, list):
            continue
        series = []
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) < 4:
                continue
            stamp = str(row[0])
            if not in_session(stamp, day):
                continue
            try:
                series.append((stamp, float(row[1]), float(row[2]), float(row[3])))
            except (TypeError, ValueError):
                continue
        if series:
            accounts[str(name).strip().lower()] = series
    return day, accounts


def save_tape(day: str, tape: dict[str, list]) -> None:
    if not any(tape.values()):
        return
    path = _tape_path()
    payload = {
        "v": 1,
        "day": day,
        "accounts": {
            name: [list(row) for row in series]
            for name, series in tape.items()
            if series
        },
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def save_cache(book: Book) -> None:
    path = _cache_path()
    payload = {
        "v": 1,
        "accounts": {
            name: {
                "nominal": item.nominal,
                "days": [[day.date, day.pnl, day.margin, day.equity] for day in item.days],
            }
            for name, item in book.accounts.items()
        },
        "benchmarks": book.benchmarks,
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def _get_json(url: str, timeout: float) -> dict:
    import ssl
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": "mom-live"})
    with urllib.request.urlopen(request, context=ssl._create_unverified_context(), timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("核算日报接口返回的不是对象")
    return payload


def book_from_api(equity: dict, benchmark: dict | None) -> Book:
    """Settlement series from the site, in the same shape as the local query."""
    if not equity.get("ok"):
        raise RuntimeError(str(equity.get("error") or "核算日报接口失败"))
    rows = []
    nominals: dict[str, float] = {}
    for item in equity.get("series") or []:
        if not isinstance(item, dict):
            continue
        account = item.get("account")
        name = str(account or "").strip().lower()
        nominal = item.get("nominalCapital")
        if name and isinstance(nominal, (int, float)) and not isinstance(nominal, bool) and nominal > 0:
            nominals[name] = float(nominal)
        by_day: dict[str, dict] = {}
        order: list[str] = []
        for point in item.get("data") or []:
            if not isinstance(point, dict):
                continue
            day = _day_text(point.get("date"))
            if not day:
                continue
            if day not in by_day:
                order.append(day)
            by_day[day] = point
        prev = 0.0
        for day in order:
            point = by_day[day]
            cum = parse_num(point.get("cumPnl"))
            rows.append((account, day, cum - prev, point.get("margin"), point.get("equity")))
            prev = cum
    benchmarks: dict[str, list] = {}
    if isinstance(benchmark, dict) and benchmark.get("ok"):
        for series in benchmark.get("series") or []:
            if not isinstance(series, dict):
                continue
            code = str(series.get("code") or "")
            points = []
            for point in series.get("data") or []:
                if isinstance(point, dict):
                    points.append((point.get("date"), point.get("close")))
            if code and points:
                benchmarks[code] = points
    book = build_book(rows, nominals, benchmarks)
    if not book.accounts:
        raise RuntimeError("核算日报是空的")
    return book


def fetch_remote() -> Book:
    equity = _get_json(EQUITY_URL, 120)
    try:
        benchmark = _get_json(BENCH_URL, 60)
    except Exception:
        LOG.warning("nav benchmark unavailable", exc_info=True)
        benchmark = None
    return book_from_api(equity, benchmark)


def fetch_book(url: str | None = None) -> Book:
    """History from the site. A connection string is only a fallback."""
    if url is None:
        try:
            return fetch_remote()
        except Exception:
            target = desk_link.prepare_database()
            if not target:
                raise
            LOG.warning("nav site history failed, trying the local database", exc_info=True)
    else:
        target = url
    if not target:
        raise RuntimeError("没有数据库地址")
    import psycopg2

    conn = psycopg2.connect(target, connect_timeout=8)
    try:
        conn.set_session(readonly=True, autocommit=True)
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '90s'")
        cur.execute(REPORT_SQL)
        rows = cur.fetchall()
        nominals: dict[str, float] = {}
        try:
            cur.execute(ADVISOR_SQL)
            for account, wan in cur.fetchall():
                name = str(account or "").strip().lower()
                value = parse_num(wan) * 10000.0
                if name and value > 0:
                    nominals[name] = value
        except Exception:
            LOG.warning("nav advisor info unavailable", exc_info=True)
        benchmarks: dict[str, list] = {}
        try:
            cur.execute(BENCH_SQL, (BENCH_CODES,))
            grouped: dict[str, list] = {}
            for trade_date, code, close in cur.fetchall():
                grouped.setdefault(str(code), []).append((trade_date, close))
            benchmarks = grouped
        except Exception:
            LOG.warning("nav benchmark unavailable", exc_info=True)
        book = build_book(rows, nominals, benchmarks)
        if not book.accounts:
            raise RuntimeError("核算日报是空的")
        return book
    finally:
        conn.close()


def check() -> None:
    """Guards for the site's formulas. Raises AssertionError on drift."""
    days = [Day("2026-12-11", 100, 100, 100, 1000), Day("2026-12-12", 140, 40, 300, 1100)]
    replaced = splice(days, "2026-12-12", 50, 60, 1200)
    assert len(replaced) == 2 and replaced[-1].cum == 150 and replaced[-1].margin == 60
    added = splice(days, "2026-12-15", 10, 70, 1040)
    assert [day.date for day in added] == ["2026-12-11", "2026-12-12", "2026-12-15"]
    assert added[-1].cum == 150
    assert splice(days, "2026-12-10", 999, 1, 1)[-1].cum == 140
    opened = window(days, "2026-12-12")
    assert len(opened) == 1 and opened[0].cum == 40
    zeroed = rebase(days)
    assert zeroed[0].cum == 0 and abs(zeroed[1].cum - 40) < 1e-9
    draw = compute_drawdown([Day("a", 0, 0, 0, 0), Day("b", 100, 100, 0, 0), Day("c", 50, -50, 0, 0)], 1000, False)
    assert draw[0][1] == 0 and draw[1][1] == 0
    assert abs(draw[2][1] - (1050 - 1100) / 1100 * 100) < 1e-9
    earned = compute_yield(days)
    assert abs(earned[0][1] - 100) < 1e-9
    assert abs(earned[1][1] - 70) < 1e-9
    used = compute_util([Day("a", 0, 0, 25, 100), Day("b", 0, 0, 10, 0)], 200)
    assert used[0][1] == 25 and used[1][1] == 5
    flat = [Day(f"2026-01-{index + 1:02d}", 0, 0, 1, 1) for index in range(25)]
    assert compute_vol(flat, 1000)[-1][1] == 0
    curve = benchmark_return([("2026-01-01", 100), ("2026-01-02", 110)], "2026-01-01")
    assert curve[0][1] == 0 and abs(curve[1][1] - 10) < 1e-9
    assert capital_of(None, "nominal") == INITIAL_CAPITAL
    assert capital_of(5_000_000, "nominal") == 5_000_000
    assert range_start("all", "2026-12-14") == "2000-01-01"
    assert range_start("today", "2026-12-14") == "2026-12-14"
    assert trading_day(datetime(2026, 12, 14, 21, 0)) == "2026-12-15"
    assert trading_day(datetime(2026, 12, 18, 21, 0)) == "2026-12-21"
    sample = book_from_api(
        {
            "ok": True,
            "series": [{
                "account": "rx000",
                "nominalCapital": 5_000_000,
                "data": [
                    {"date": "2026-12-11", "cumPnl": 100, "margin": 100, "equity": 1000},
                    {"date": "2026-12-11", "cumPnl": 130, "margin": 110, "equity": 1030},
                    {"date": "2026-12-12", "cumPnl": 170, "margin": 300, "equity": 1100},
                ],
            }],
        },
        {"ok": True, "series": [{"code": "NHCI.NH", "data": [{"date": "2026-01-01", "close": 100}]}]},
    )
    assert sample.accounts["rx000"].nominal == 5_000_000
    assert [day.pnl for day in sample.accounts["rx000"].days] == [130, 40]
    assert sample.accounts["rx000"].days[-1].cum == 170
    assert sample.benchmarks["NHCI.NH"][0] == ("2026-01-01", 100.0)
    assert minute_stamp(datetime(2026, 12, 15, 10, 42, 24)) == "2026-12-15 10:42"
    assert clock_label("2026-12-15 10:42") == "10:42"
    assert clock_label("2026-12-14 21:05", with_day=True) == "12-14 21:05"
    assert in_session("2026-12-14 21:05", "2026-12-15")
    assert not in_session("2026-12-14 15:00", "2026-12-15")
    assert in_session("2026-12-18 21:00", "2026-12-21")
    series = []
    assert write_sample(series, "2026-12-15 10:42", 1, 2, 3)
    assert not write_sample(series, "2026-12-15 10:42", 1, 2, 3)
    assert write_sample(series, "2026-12-15 10:42", 4, 2, 3)
    assert series == [("2026-12-15 10:42", 4.0, 2.0, 3.0)]
    assert write_sample(series, "2026-12-15 10:43", 5, 2, 3)
    assert [row[0] for row in series] == ["2026-12-15 10:42", "2026-12-15 10:43"]
    path = samples_to_days([
        ("2026-12-15 09:00", 4, 5, 6),
        ("2026-12-14 21:05", 1, 2, 3),
    ])
    assert [day.date for day in path] == ["2026-12-14 21:05", "2026-12-15 09:00"]
    assert [day.cum for day in path] == [1.0, 4.0]
    assert [day.pnl for day in path] == [1.0, 4.0]
    levels = []
    total = 0.0
    for index in range(25):
        total += index
        levels.append(total)
    moving = [Day(f"t{index}", levels[index], levels[index], 1, 1) for index in range(25)]
    slow = compute_vol(moving, 1000)[-1][1]
    fast = compute_vol(moving, 1000, annual=MINUTE_YEAR)[-1][1]
    assert slow > 0 and abs(fast / slow - math.sqrt(MINUTE_YEAR / 252)) < 1e-6


class CurveChart(tk.Canvas):
    """One time-series panel. Click a legend swatch to hide that line.

    Linked charts share one cursor: the same date draws a vertical line
    and a value label on every chart.
    """

    def __init__(self, master, palette: dict):
        super().__init__(
            master, bg=palette["PANEL"], highlightthickness=1,
            highlightbackground=palette["LINE"], bd=0,
        )
        self.palette = dict(palette)
        self.title = ""
        self.dates: list[str] = []
        self.series: list[Line] = []
        self.kind = "return"
        self.fill_name = ""
        self.empty = "暂无数据"
        self._hidden: set[str] = set()
        self._legend: list[tuple] = []
        self._xs: list[float] = []
        self._plot = (0, 0, 0, 0)
        self._painting = False
        self._ready = False
        self._group: list[CurveChart] = [self]
        self._cursor_index: int | None = None
        self._cursor_frac = 0.0
        self._gutter = 0
        self._used_gutter = 0
        self._forced_gutter = 0
        self._title_font = tkfont.Font(family="Microsoft YaHei UI", size=10, weight="bold")
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self.bind("<Configure>", lambda _event: self._draw())
        self.bind("<Motion>", self._motion)
        self.bind("<Enter>", self._motion)
        self.bind("<Leave>", self._leave)
        self.bind("<Button-1>", self._click)

    def link(self, charts: list) -> None:
        self._group = charts

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        self.configure(bg=palette["PANEL"], highlightbackground=palette["LINE"])
        self._draw()

    def show(self, title: str, dates: list[str], series: list[Line], kind: str, fill_name: str, empty: str) -> None:
        self.title = title
        self.dates = list(dates)
        self.series = series
        self.kind = kind
        self.fill_name = fill_name
        self.empty = empty
        known = {line.name for line in series}
        self._hidden = {name for name in self._hidden if name in known}
        self._ready = True
        self._draw()

    def _click(self, event) -> None:
        for x0, y0, x1, y1, key in self._legend:
            if x0 <= event.x <= x1 and y0 <= event.y <= y1:
                if key in self._hidden:
                    self._hidden.discard(key)
                else:
                    self._hidden.add(key)
                self._draw()
                return

    def align_gutter(self, left: int) -> None:
        """Use one left axis width so stacked charts share the same date x."""
        self._forced_gutter = left
        if self._gutter and self._used_gutter != left:
            self._draw()

    def _index_at(self, x: float, y: float) -> int | None:
        if not self._xs or not self.dates:
            return None
        left, top, right, bottom = self._plot
        if x < left or x > right or y < top or y > bottom:
            return None
        slot = abs(self._xs[1] - self._xs[0]) if len(self._xs) > 1 else 24
        index = min(range(len(self._xs)), key=lambda item: abs(self._xs[item] - x))
        if abs(self._xs[index] - x) > max(slot * 0.75, 14):
            return None
        return index

    def _y_frac(self, y: float) -> float:
        _left, top, _right, bottom = self._plot
        span = bottom - top
        if span <= 0:
            return 0.0
        return min(1.0, max(0.0, (y - top) / span))

    def _motion(self, event) -> None:
        index = self._index_at(event.x, event.y)
        if index is None:
            if any(chart._cursor_index is not None for chart in self._group):
                for chart in self._group:
                    chart.clear_cursor()
            return
        frac = self._y_frac(event.y)
        for chart in self._group:
            chart.show_cursor(index, frac)

    def _leave(self, _event) -> None:
        try:
            hovered = self.winfo_containing(*self.winfo_pointerxy())
        except tk.TclError:
            hovered = None
        if hovered in self._group:
            return
        for chart in self._group:
            chart.clear_cursor()

    def show_cursor(self, index: int, y_frac: float) -> None:
        self._cursor_index = index
        self._cursor_frac = y_frac
        if self._painting:
            return
        self.delete("tip")
        self._paint_tip(index, y_frac)

    def clear_cursor(self) -> None:
        self._cursor_index = None
        self.delete("tip")

    def _paint_tip(self, index: int, y_frac: float) -> None:
        if not self._xs or not self.dates:
            return
        if index < 0 or index >= len(self._xs) or index >= len(self.dates):
            return
        colors = self.palette
        rows = []
        for line in self.series:
            if line.name in self._hidden or index >= len(line.values):
                continue
            value = line.values[index]
            if value is None:
                continue
            rows.append((value, line))
        if self.kind in ("return", "pnl", "yield"):
            rows.sort(key=lambda item: item[0], reverse=True)
        lines = [self.dates[index]]
        colors_of = []
        for value, line in rows:
            lines.append(f"{_series_label(line.name)}  {_tip_text(value, self.kind)}")
            colors_of.append(line.color)
        box_w = max(self._font.measure(line) for line in lines) + 16
        line_h = self._font.metrics("linespace")
        box_h = line_h * len(lines) + 8
        left, top, _right, bottom = self._plot
        x = self._xs[index]
        span = bottom - top
        y = top + (0.0 if span <= 0 else min(1.0, max(0.0, y_frac)) * span)
        box_x = x + 14
        box_y = y + 14
        if box_x + box_w > self.winfo_width() - 4:
            box_x = x - box_w - 14
        if box_y + box_h > self.winfo_height() - 4:
            box_y = y - box_h - 14
        box_x = max(4, box_x)
        box_y = max(4, box_y)
        self.create_line(x, top, x, bottom, fill=colors["INK"], tags="tip")
        self.create_rectangle(box_x, box_y, box_x + box_w, box_y + box_h, fill=colors["BAR"], outline=colors["LINE"], tags="tip")
        for row, text in enumerate(lines):
            fill = colors["MUTED"] if row == 0 else colors_of[row - 1]
            self.create_text(box_x + 8, box_y + 4 + row * line_h, text=text, anchor="nw", fill=fill, font=self._font, tags="tip")
        self.tag_raise("tip")

    def _draw(self) -> None:
        if self._painting or not self._ready:
            return
        self._painting = True
        try:
            self._render()
        finally:
            self._painting = False

    def _legend_row(self, width: int, top: int) -> int:
        seen = []
        for line in self.series:
            if line.name not in seen:
                seen.append(line.name)
        if len(seen) < 2:
            return top
        colors = self.palette
        if len(seen) > 8:
            self.create_text(12, top + 6, text=f"{len(seen)} 条曲线", anchor="w", fill=colors["MUTED"], font=self._font)
            return top + 16
        x = 12
        y = top
        row_h = 16
        for name in seen:
            label = _series_label(name)
            item_w = 14 + self._font.measure(label) + 12
            if x + item_w > width - 8 and x > 12:
                x = 12
                y += row_h
            color = colors["MUTED"] if name in self._hidden else next(line.color for line in self.series if line.name == name)
            self.create_line(x, y + 6, x + 10, y + 6, fill=color, width=2)
            self.create_text(x + 14, y + 6, text=label, anchor="w", fill=color, font=self._font)
            self._legend.append((x, y, x + item_w, y + row_h, name))
            x += item_w
        return y + row_h + 2

    def _render(self) -> None:
        self.delete("all")
        self._legend = []
        self._xs = []
        self._gutter = 0
        colors = self.palette
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        self.create_text(12, 8, text=self.title, anchor="nw", fill=colors["INK"], font=self._title_font)
        if width < 40 or height < 40:
            return
        legend_top = 28
        legend_bottom = self._legend_row(width, legend_top)
        visible = [line for line in self.series if line.name not in self._hidden and any(value is not None for value in line.values)]
        if not self.dates or not visible:
            self.create_text(width / 2, (legend_bottom + height) / 2, text=self.empty, fill=colors["MUTED"], font=self._font)
            return
        values = [value for line in visible for value in line.values if value is not None]
        low, high = _limits(self.kind, values)
        ticks = _ticks(low, high)
        labels = [_axis_text(tick, self.kind) for tick in ticks]
        measured = max(self._font.measure(text) for text in labels) + 14
        measured = max(46, min(measured, 78))
        self._gutter = measured
        left = max(measured, self._forced_gutter)
        self._used_gutter = left
        right = 12
        bottom = 26
        top = legend_bottom + 8
        plot_w = width - left - right
        plot_h = height - top - bottom
        if plot_w < 20 or plot_h < 30:
            return
        self._plot = (left, top, left + plot_w, top + plot_h)

        def y_of(value: float) -> float:
            return top + (high - value) / (high - low) * plot_h

        for tick in ticks:
            y = y_of(tick)
            self.create_line(left, y, left + plot_w, y, fill=colors["LINE"], dash=(3, 3))
            self.create_text(left - 6, y, text=_axis_text(tick, self.kind), anchor="e", fill=colors["MUTED"], font=self._font)
        count = len(self.dates)
        self._xs = [left + plot_w * (index / max(count - 1, 1)) for index in range(count)]
        for line in visible:
            self._paint_line(line, y_of, colors, stroke=False)
        if self.kind in ("return", "pnl", "yield", "dd") and low <= 0 <= high:
            y = y_of(0)
            self.create_line(left, y, left + plot_w, y, fill=colors["MUTED"])
        for line in visible:
            self._paint_line(line, y_of, colors, stroke=True)
        self._x_labels(colors)
        if self._cursor_index is not None:
            self._paint_tip(self._cursor_index, self._cursor_frac)

    def _paint_line(self, line: Line, y_of, colors: dict, stroke: bool) -> None:
        runs = []
        current = []
        for index, value in enumerate(line.values[: len(self._xs)]):
            if value is None:
                if current:
                    runs.append(current)
                    current = []
                continue
            current.append((self._xs[index], value))
        if current:
            runs.append(current)
        if not stroke:
            if line.name == self.fill_name and not line.dash:
                fill = _mix(colors["PANEL"], line.color, 0.16)
                for run in runs:
                    self._fill(run, y_of, fill)
            return
        for run in runs:
            pixels = [(x, y_of(value)) for x, value in run]
            if len(pixels) >= 2:
                flat = [coord for point in pixels for coord in point]
                self.create_line(*flat, fill=line.color, width=line.width, dash=line.dash, smooth=False)
            if len(pixels) == 1 or (not line.dash and run is runs[-1]):
                cx, cy = pixels[-1]
                self.create_oval(cx - 2.4, cy - 2.4, cx + 2.4, cy + 2.4, fill=line.color, outline=colors["PANEL"])

    def _fill(self, run: list[tuple[float, float]], y_of, color: str) -> None:
        if len(run) < 2:
            return
        piece = []
        pieces = []

        def close() -> None:
            if len(piece) >= 2:
                pieces.append(piece[:])
            piece.clear()

        previous = None
        for x, value in run:
            if previous is not None:
                px, pv = previous
                crossed = pv != 0 and value != 0 and (pv > 0) != (value > 0)
                if crossed:
                    span = abs(pv) + abs(value)
                    zx = px + (x - px) * (abs(pv) / span)
                    piece.append((zx, y_of(0.0)))
                    close()
                    piece.append((zx, y_of(0.0)))
            piece.append((x, y_of(value)))
            previous = (x, value)
        close()
        baseline = y_of(0.0)
        for item in pieces:
            if all(abs(point[1] - baseline) < 0.5 for point in item):
                continue
            coords = [coord for point in item for coord in point]
            coords.extend((item[-1][0], baseline, item[0][0], baseline))
            self.create_polygon(*coords, fill=color, outline="")

    def _x_labels(self, colors: dict) -> None:
        count = len(self.dates)
        if count < 1:
            return
        left, _top, right, bottom = self._plot
        y = bottom + 4
        sample = max(self._font.measure(self.dates[0]), self._font.measure("2026-12-14"))
        slot = (right - left) / max(count - 1, 1)
        stride = max(1, math.ceil((sample + 36) / max(slot, 1)))
        order = [count - 1, 0]
        order.extend(index for index in range(0, count, stride) if index not in (0, count - 1))
        placed = []
        canvas_w = max(self.winfo_width(), 1)
        for index in order:
            text = self.dates[index]
            center = self._xs[index]
            half = self._font.measure(text) / 2
            draw_x = min(max(center, half + 2), canvas_w - half - 2)
            span = (draw_x - half - 3, draw_x + half + 3)
            if any(span[1] > other[0] and span[0] < other[1] for other in placed):
                continue
            self.create_text(draw_x, y, text=text, anchor="n", fill=colors["MUTED"], font=self._font)
            placed.append(span)


class NavPage(tk.Frame):
    def __init__(self, master, palette: dict, start_network: bool = True):
        super().__init__(master, bg=palette["BG"])
        self.palette = dict(palette)
        self._book = load_cache()
        self._group = "all"
        self._live: dict[str, tuple[float, float, float]] = {}
        self._live_at = ""
        self._day = ""
        self._tape_day, self._tape = load_tape()
        self._tape_rev = 0
        self._tape_saved = 0.0
        self._ready = False
        self._error = ""
        self._picked = False
        self._suspend = False
        self._dirty = True
        self._shown = None
        self._inbox: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._charts: dict[str, CurveChart] = {}
        self._build()
        if start_network:
            threading.Thread(target=self._worker, name="nav-history", daemon=True).start()
        self.after(400, self._drain)

    def _build(self) -> None:
        colors = self.palette
        head = tk.Frame(self, bg=colors["BAR"])
        head.pack(fill="x")
        self._head = head
        strip = tk.Frame(head, bg=colors["TEAL"], width=3)
        strip.pack(side="left", fill="y")
        self._strip = strip
        block = tk.Frame(head, bg=colors["BAR"])
        block.pack(side="left", fill="x", expand=True, padx=10, pady=6)
        self._block = block
        self._title = tk.Label(
            block, text="净值曲线", bg=colors["BAR"], fg=colors["INK"],
            font=("Microsoft YaHei UI", 12, "bold"), anchor="w",
        )
        self._title.pack(anchor="w")
        self._subtitle = tk.Label(
            block,
            text="历史用核算日报的当日盈亏、保证金和权益。当天最后一个点用融航内存的平盈 + 持盈、保证金和动态权益，随行情移动。点「今日」改画当天的分钟路径，从本机打开起每分钟记一次内存。",
            bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 9),
            anchor="w", justify="left",
        )
        self._subtitle.pack(anchor="w", fill="x")

        controls = tk.Frame(block, bg=colors["BAR"])
        controls.pack(anchor="w", fill="x", pady=(6, 0))
        self._controls = controls
        self._mode = tk.StringVar(value="return")
        self._capital = tk.StringVar(value="nominal")
        self._range = tk.StringVar(value="all")
        self._account = tk.StringVar(value="RX000")
        self._compare = tk.StringVar(value="无")
        self._bench = tk.StringVar(value="南华商品指数")
        self._align = tk.BooleanVar(value=False)
        self._mode.trace_add("write", self._on_filter)
        self._capital.trace_add("write", self._on_filter)
        self._range.trace_add("write", self._on_filter)
        self._compare.trace_add("write", self._on_filter)
        self._bench.trace_add("write", self._on_filter)
        self._align.trace_add("write", self._on_filter)
        self._account.trace_add("write", self._on_account_var)
        self._mode_buttons = self._segment(controls, (("收益率", "return"), ("盈亏", "pnl")), self._mode)
        self._capital_buttons = self._segment(controls, (("1000万", "fixed"), ("名义本金", "nominal")), self._capital)
        self._hint = tk.Label(controls, text="", bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 8))
        self._hint.pack(side="left", padx=(4, 8))
        self._account_choices = ["全部"]
        self._compare_choices = ["无"]
        self._search_pop = None
        self._search_entry = None
        self._search_list = None
        self._search_shown: list[str] = []
        self._search_var: tk.StringVar | None = None
        self._search_key = ""
        self._search_button: tk.Label | None = None
        self._search_click = None
        self._search_placeholder = False
        self._prev_account = None
        self._next_account = None
        self._account_btn = self._search_picker(controls, "账户", self._account, "account")
        self._compare_btn = self._search_picker(controls, "对比", self._compare, "compare")
        self._prev_account = self._step_chip(controls, "\u25c0", -1)
        self._next_account = self._step_chip(controls, "\u25b6", 1)
        more = tk.Frame(block, bg=colors["BAR"])
        more.pack(anchor="w", fill="x", pady=(4, 0))
        self._more = more
        self._range_buttons = self._segment(more, tuple((label, key) for key, label in RANGES), self._range)
        self._bench_btn, self._bench_menu = self._picker(more, "基准")
        for _code, name in BENCHMARKS:
            self._bench_menu.add_radiobutton(label=name, value=name, variable=self._bench)
        self._align_chip = tk.Label(
            more, text="起点对齐", padx=8, pady=2,
            font=("Microsoft YaHei UI", 9), cursor="hand2",
        )
        self._align_chip.pack(side="left", padx=(8, 0))
        self._align_chip.bind("<Button-1>", self._toggle_align)
        self._reset_chip = tk.Label(
            more, text="重置", padx=8, pady=2,
            font=("Microsoft YaHei UI", 9), cursor="hand2",
        )
        self._reset_chip.pack(side="left", padx=(8, 0))
        self._reset_chip.bind("<Button-1>", self._reset)
        self._status = tk.Label(
            block, text="", bg=colors["BAR"], fg=colors["MUTED"],
            font=("Microsoft YaHei UI", 8), anchor="w", justify="left",
        )
        self._status.pack(anchor="w", fill="x", pady=(4, 0))

        body = tk.Frame(self, bg=colors["BG"])
        body.pack(fill="both", expand=True, padx=8, pady=8)
        self._body = body
        slots = (
            ("equity", 0, 0, 2, 1),
            ("vol", 0, 1, 1, 1),
            ("dd", 1, 1, 1, 1),
            ("yield", 2, 0, 1, 1),
            ("util", 2, 1, 1, 1),
        )
        for key, row, column, rowspan, columnspan in slots:
            chart = CurveChart(body, colors)
            chart.grid(row=row, column=column, rowspan=rowspan, columnspan=columnspan, sticky="nsew", padx=4, pady=4)
            self._charts[key] = chart
        linked = list(self._charts.values())
        for chart in linked:
            chart.link(linked)
        body.grid_rowconfigure(0, weight=3)
        body.grid_rowconfigure(1, weight=3)
        body.grid_rowconfigure(2, weight=4)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        self._fill_accounts()
        self._restyle()
        self.bind("<Configure>", self._wrap)

    def _segment(self, parent, pairs, variable: tk.StringVar) -> list[tuple[tk.Label, str]]:
        box = tk.Frame(parent, bg=self.palette["BAR"])
        box.pack(side="left", padx=(0, 8))
        chips = []
        for label, value in pairs:
            chip = tk.Label(
                box, text=label, padx=8, pady=2,
                font=("Microsoft YaHei UI", 9), cursor="hand2",
            )
            chip.pack(side="left", padx=1)
            chip.bind("<Button-1>", lambda _event, picked=value, var=variable: self._choose(var, picked))
            chips.append((chip, value))
        return chips

    def _search_picker(self, parent, caption: str, variable: tk.StringVar, key: str) -> tk.Label:
        colors = self.palette
        tk.Label(
            parent, text=caption, bg=colors["BAR"], fg=colors["MUTED"],
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left")
        button = tk.Label(
            parent, text="", padx=8, pady=2, anchor="w",
            font=("Microsoft YaHei UI", 9), cursor="hand2",
            highlightthickness=1,
        )
        button.pack(side="left", padx=(4, 8))
        button.bind(
            "<Button-1>",
            lambda _event, widget=button, var=variable, name=key: self._open_search(widget, var, name),
        )
        return button

    def _step_chip(self, parent, text: str, delta: int) -> tk.Label:
        chip = tk.Label(
            parent, text=text, padx=6, pady=2,
            font=("Segoe UI Symbol", 9), cursor="hand2",
            highlightthickness=1,
        )
        chip.pack(side="left", padx=(0, 2) if delta < 0 else (0, 0))
        chip.bind("<Button-1>", lambda _event, step=delta: self._step_account(step))
        return chip

    def _step_account(self, delta: int) -> str:
        """Move to the previous or next account in the current list."""
        self._close_search()
        choices = list(self._account_choices)
        if not choices:
            return "break"
        current = self._account.get().strip().lower()
        index = next((i for i, item in enumerate(choices) if item.strip().lower() == current), None)
        if index is None:
            index = 0 if delta > 0 else len(choices) - 1
        else:
            index = (index + delta) % len(choices)
        picked = choices[index]
        if self._account.get() != picked:
            self._account.set(picked)
        return "break"

    def _picker(self, parent, caption: str) -> tuple[tk.Label, tk.Menu]:
        colors = self.palette
        tk.Label(
            parent, text=caption, bg=colors["BAR"], fg=colors["MUTED"],
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left")
        button = tk.Label(
            parent, text="", padx=8, pady=2, anchor="w",
            font=("Microsoft YaHei UI", 9), cursor="hand2",
            highlightthickness=1,
        )
        button.pack(side="left", padx=(4, 8))
        menu = tk.Menu(button, tearoff=0)
        self._paint_menu(menu)
        button.bind("<Button-1>", lambda _event, widget=button, popup=menu: self._popup(widget, popup))
        return button, menu

    def _choice_list(self, key: str) -> list[str]:
        if key == "account":
            return list(self._account_choices)
        if key == "compare":
            return list(self._compare_choices)
        return [name for _code, name in BENCHMARKS]

    def _open_search(self, button: tk.Label, variable: tk.StringVar, key: str) -> str:
        if self._search_pop is not None:
            same = self._search_button is button
            self._close_search()
            if same:
                return "break"
        self.after_idle(lambda: self._show_search(button, variable, key))
        return "break"

    def _show_search(self, button: tk.Label, variable: tk.StringVar, key: str) -> None:
        if self._search_pop is not None or not self.winfo_exists():
            return
        try:
            if not button.winfo_exists():
                return
        except tk.TclError:
            return
        colors = self.palette
        pop = tk.Toplevel(self)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.configure(bg=colors["LINE"])
        try:
            pop.attributes("-topmost", True)
        except tk.TclError:
            pass
        shell = tk.Frame(pop, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        shell.pack(fill="both", expand=True)
        entry = tk.Entry(
            shell, font=("Microsoft YaHei UI", 9),
            bg=colors["FIELD"], fg=colors["INK"], insertbackground=colors["TEAL"],
            relief="flat", highlightthickness=1,
            highlightbackground=colors["LINE"], highlightcolor=colors["TEAL"],
        )
        entry.pack(fill="x", padx=6, pady=(6, 4))
        row = tk.Frame(shell, bg=colors["PANEL"])
        row.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        listed = tk.Listbox(
            row, font=("Microsoft YaHei UI", 9),
            bg=colors["FIELD"], fg=colors["INK"],
            selectbackground=colors["PICK"], selectforeground=colors["INK"],
            relief="flat", highlightthickness=0, activestyle="none",
            height=8, width=16, exportselection=False,
        )
        scroll = ttk.Scrollbar(row, command=listed.yview)
        listed.configure(yscrollcommand=scroll.set)
        listed.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._search_pop = pop
        self._search_entry = entry
        self._search_list = listed
        self._search_var = variable
        self._search_key = key
        self._search_button = button
        self._search_placeholder = True
        entry.insert(0, "搜索账户" if key == "account" else "搜索对比")
        entry.configure(fg=colors["MUTED"])
        entry.bind("<KeyPress>", self._search_keypress)
        entry.bind("<KeyRelease>", self._refill_search)
        entry.bind("<Down>", self._search_down)
        entry.bind("<Return>", self._pick_search)
        entry.bind("<Escape>", lambda _event: self._close_search())
        entry.bind("<MouseWheel>", self._search_wheel)
        listed.bind("<Escape>", lambda _event: self._close_search())
        listed.bind("<Return>", self._pick_search)
        listed.bind("<Up>", self._search_up)
        listed.bind("<ButtonRelease-1>", self._pick_search)
        listed.bind("<MouseWheel>", self._search_wheel)
        self._refill_search()
        pop.update_idletasks()
        width = max(button.winfo_width(), 168)
        height = min(pop.winfo_reqheight(), 236)
        x = button.winfo_rootx()
        y = button.winfo_rooty() + button.winfo_height()
        if y + height > pop.winfo_screenheight() - 8:
            y = max(0, button.winfo_rooty() - height)
        pop.geometry(f"{width}x{height}+{x}+{y}")
        pop.deiconify()
        entry.focus_set()
        self._search_click = self.winfo_toplevel().bind("<Button-1>", self._search_outside, add="+")

    def _search_keypress(self, event) -> str | None:
        if not self._search_placeholder or self._search_entry is None:
            return None
        if event.keysym in ("BackSpace", "Escape", "Return", "Tab", "Up", "Down", "Left", "Right"):
            return "break"
        if not event.char or not event.char.isprintable():
            return None
        self._search_entry.delete(0, "end")
        self._search_entry.configure(fg=self.palette["INK"])
        self._search_placeholder = False
        return None

    def _search_wheel(self, event) -> str:
        box = self._search_list
        if box is not None:
            step = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
            box.yview_scroll(step, "units")
        return "break"

    def _search_down(self, _event=None) -> str:
        box = self._search_list
        if box is None or not self._search_shown:
            return "break"
        box.focus_set()
        box.selection_clear(0, "end")
        box.selection_set(0)
        box.activate(0)
        box.see(0)
        return "break"

    def _search_up(self, _event=None):
        box = self._search_list
        if box is None:
            return "break"
        picked = box.curselection()
        if not picked or picked[0] == 0:
            if self._search_entry is not None:
                self._search_entry.focus_set()
            return "break"

    def _refill_search(self, _event=None) -> None:
        box = self._search_list
        field = self._search_entry
        if box is None or field is None:
            return
        typed = "" if self._search_placeholder else field.get().strip().lower()
        choices = self._choice_list(self._search_key)
        if typed:
            names = [name for name in choices if typed in name.lower()]
        else:
            names = choices
        box.delete(0, "end")
        for name in names:
            box.insert("end", name)
        self._search_shown = names
        current = self._search_var.get() if self._search_var is not None else ""
        if current in names:
            index = names.index(current)
        elif names:
            index = 0
        else:
            index = None
        if index is not None:
            box.selection_clear(0, "end")
            box.selection_set(index)
            box.activate(index)
            box.see(index)

    def _pick_search(self, event=None) -> str:
        box = self._search_list
        variable = self._search_var
        if box is None or variable is None:
            return "break"
        if event is not None and getattr(event, "widget", None) is box:
            box.selection_clear(0, "end")
            box.selection_set(box.nearest(event.y))
        names = list(self._search_shown)
        picked = box.curselection()
        if picked and picked[0] < len(names):
            name = names[picked[0]]
        elif len(names) == 1:
            name = names[0]
        else:
            return "break"
        self._close_search()
        if variable.get() != name:
            variable.set(name)
        return "break"

    def _search_outside(self, event) -> None:
        pop = self._search_pop
        if pop is None:
            return
        path = str(event.widget)
        pop_path = str(pop)
        if path == pop_path or path.startswith(pop_path + "."):
            return
        button = self._search_button
        if button is not None:
            try:
                left, top = button.winfo_rootx(), button.winfo_rooty()
                if left <= event.x_root <= left + button.winfo_width() and top <= event.y_root <= top + button.winfo_height():
                    return
            except tk.TclError:
                pass
        self._close_search()

    def _close_search(self) -> None:
        click = self._search_click
        self._search_click = None
        if click:
            try:
                self.winfo_toplevel().unbind("<Button-1>", click)
            except tk.TclError:
                pass
        pop = self._search_pop
        self._search_pop = None
        self._search_entry = None
        self._search_list = None
        self._search_shown = []
        self._search_var = None
        self._search_key = ""
        self._search_button = None
        self._search_placeholder = False
        if pop is not None:
            try:
                pop.destroy()
            except tk.TclError:
                pass

    def _paint_menu(self, menu: tk.Menu) -> None:
        colors = self.palette
        menu.configure(
            bg=colors["BAR"], fg=colors["INK"],
            activebackground=colors["PICK"], activeforeground=colors["INK"], bd=0,
        )

    def _popup(self, button: tk.Label, menu: tk.Menu) -> None:
        if menu is self._bench_menu and self._mode.get() == "pnl":
            return
        try:
            if menu.index("end") is None:
                return
        except tk.TclError:
            return
        # Post after this click finishes. Opening inside the press makes
        # Windows treat the mouse-up as a click outside, and the list vanishes.
        self.after_idle(lambda: self._popup_now(button, menu))

    def _popup_now(self, button: tk.Label, menu: tk.Menu) -> None:
        try:
            if not button.winfo_exists():
                return
            menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
        except tk.TclError:
            return
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _choose(self, variable: tk.StringVar, value: str) -> str:
        if variable.get() != value:
            variable.set(value)
        return "break"

    def _toggle_align(self, _event=None) -> str:
        self._align.set(not self._align.get())
        return "break"

    def _reset(self, _event=None) -> str:
        """Back to 收益率, 名义本金, RX000, 无对比, 全部, 南华商品指数."""
        self._close_search()
        names = self._names()
        if "rx000" in names:
            account = "RX000"
        elif names:
            account = names[0].upper()
        elif self._group == "all":
            account = "RX000"
        else:
            account = self._all_label()
        self._suspend = True
        try:
            self._mode.set("return")
            self._capital.set("nominal")
            self._range.set("all")
            self._account.set(account)
            self._compare.set("无")
            self._bench.set("南华商品指数")
            self._align.set(False)
            self._picked = True
        finally:
            self._suspend = False
        self._changed()
        return "break"

    def _on_filter(self, *_args) -> None:
        if not self._suspend:
            self._changed()

    def _on_account_var(self, *_args) -> None:
        if self._suspend:
            return
        self._picked = True
        self._changed()

    def _changed(self) -> None:
        self._restyle()
        self._dirty = True
        self._shown = None
        LOG.info(
            "nav filter mode=%s capital=%s range=%s account=%s compare=%s bench=%s align=%s",
            self._mode.get(), self._capital.get(), self._range.get(),
            self._account.get(), self._compare.get(), self._bench.get(),
            int(self._align.get()),
        )
        if self.winfo_ismapped():
            self._paint(force=True)

    def _restyle(self) -> None:
        colors = self.palette
        on = _on_teal(colors)
        groups = (
            (self._mode_buttons, self._mode.get()),
            (self._capital_buttons, self._capital.get()),
            (self._range_buttons, self._range.get()),
        )
        for chips, current in groups:
            for chip, value in chips:
                if value == current:
                    chip.configure(bg=colors["TEAL"], fg=on)
                else:
                    chip.configure(bg=colors["FIELD"], fg=colors["MUTED"])
        locked = self._mode.get() == "pnl"
        for button, text in (
            (self._account_btn, self._account.get()),
            (self._compare_btn, self._compare.get()),
            (self._bench_btn, self._bench.get()),
        ):
            button.configure(
                text=f"{text}  ▾",
                bg=colors["FIELD"],
                fg=colors["MUTED"] if button is self._bench_btn and locked else colors["INK"],
                highlightbackground=colors["LINE"],
                highlightcolor=colors["LINE"],
            )
        if self._align.get():
            self._align_chip.configure(bg=colors["TEAL"], fg=on)
        else:
            self._align_chip.configure(bg=colors["FIELD"], fg=colors["MUTED"])
        self._reset_chip.configure(bg=colors["FIELD"], fg=colors["MUTED"])
        for chip in (self._prev_account, self._next_account):
            if chip is not None:
                chip.configure(
                    bg=colors["FIELD"], fg=colors["INK"],
                    highlightbackground=colors["LINE"],
                    highlightcolor=colors["LINE"],
                )

    def _wrap(self, _event=None) -> None:
        width = max(self.winfo_width() - 36, 240)
        self._subtitle.configure(wraplength=width)
        self._status.configure(wraplength=width)

    def notify_shown(self) -> None:
        self._dirty = True
        self._shown = None
        self.after(50, self._wrap)
        self.after(80, lambda: self._paint(force=True))

    def shutdown(self) -> None:
        self._stop.set()
        self._close_search()
        self._save_tape(force=True)

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        colors = palette
        self.configure(bg=colors["BG"])
        self._head.configure(bg=colors["BAR"])
        self._strip.configure(bg=colors["TEAL"])
        self._block.configure(bg=colors["BAR"])
        self._controls.configure(bg=colors["BAR"])
        self._more.configure(bg=colors["BAR"])
        self._body.configure(bg=colors["BG"])
        self._title.configure(bg=colors["BAR"], fg=colors["INK"])
        for label in (self._subtitle, self._hint, self._status):
            label.configure(bg=colors["BAR"], fg=colors["MUTED"])
        for row in (self._controls, self._more):
            for child in row.winfo_children():
                if isinstance(child, tk.Label):
                    child.configure(bg=colors["BAR"], fg=colors["MUTED"])
                elif isinstance(child, tk.Frame):
                    child.configure(bg=colors["BAR"])
        self._close_search()
        self._paint_menu(self._bench_menu)
        self._restyle()
        for chart in self._charts.values():
            chart.apply_theme(colors)
        self._dirty = True
        self._shown = None
        self._paint(force=True)

    def set_group(self, group: str) -> None:
        """Limit the account list to RC or RX. 全部 keeps every account."""
        group = group if group in ("rc", "rx") else "all"
        if group == self._group:
            return
        self._group = group
        self._fill_accounts()
        self._dirty = True
        self._shown = None
        if self.winfo_ismapped():
            self.after_idle(lambda: self._paint(force=True))

    def _in_group(self, name: str) -> bool:
        if self._group not in ("rc", "rx"):
            return True
        return str(name or "").strip().lower().startswith(self._group)

    def _all_label(self) -> str:
        return {"rc": "全部RC", "rx": "全部RX"}.get(self._group, "全部")

    def _is_all(self, value: str) -> bool:
        return str(value or "").strip() in ("全部", "全部RC", "全部RX")

    def feed(self, accounts: list[dict], ready: bool = False) -> None:
        """Fold the latest 操作账户 rows into today's point."""
        self._ready = ready
        if not ready:
            self._dirty = True
            return
        live = {}
        for row in accounts or []:
            raw = row.get("raw") if isinstance(row, dict) and isinstance(row.get("raw"), dict) else row
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("account") or "").strip().lower()
            if not name or name.startswith("合计"):
                continue
            try:
                pnl = float(raw.get("pos") or 0) + float(raw.get("close") or 0)
                margin = float(raw.get("margin") or 0)
                equity = float(raw.get("equity") or 0)
            except (TypeError, ValueError):
                continue
            live[name] = (pnl, margin, equity)
        self._live = live
        self._live_at = time.strftime("%H:%M:%S")
        self._day = trading_day()
        self._note_tape(live)
        self._dirty = True
        if self._search_pop is None:
            known = {item.strip().lower() for item in self._account_choices if not self._is_all(item)}
            if known != set(self._names()):
                self._fill_accounts()

    def _note_tape(self, live: dict) -> None:
        """Fold the current memory row into this trading day's minute path."""
        day = self._day or trading_day()
        if self._tape_day != day:
            self._tape = {}
            self._tape_day = day
            self._tape_rev += 1
            LOG.info("nav intraday session %s", day)
        stamp = minute_stamp(datetime.now())
        changed = False
        for name, values in live.items():
            try:
                pnl, margin, equity = (round(float(values[0]), 2), round(float(values[1]), 2), round(float(values[2]), 2))
            except (TypeError, ValueError, IndexError):
                continue
            series = self._tape.setdefault(name, [])
            if write_sample(series, stamp, pnl, margin, equity):
                changed = True
            if len(series) > 1500:
                del series[:-1500]
        if changed:
            self._tape_rev += 1
            self._save_tape()

    def _save_tape(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._tape_saved < 30:
            return
        try:
            save_tape(self._tape_day, self._tape)
            self._tape_saved = now
        except OSError:
            LOG.exception("could not save nav intraday")

    def _names(self) -> list[str]:
        names = set(self._book.accounts) | set(self._live)
        return sorted(name for name in names if self._in_group(name))

    def _fill_accounts(self) -> None:
        names = self._names()
        shown = [name.upper() for name in names]
        label = self._all_label()
        self._account_choices = [label, *shown]
        self._compare_choices = ["无", *shown]
        self._suspend = True
        try:
            current = self._account.get().strip()
            current_key = current.lower()
            if self._is_all(current):
                self._account.set(label)
            elif not self._picked:
                if "rx000" in names and self._group != "rc":
                    self._account.set("RX000")
                elif names:
                    self._account.set(names[0].upper())
                elif self._group == "all":
                    self._account.set("RX000")
                else:
                    self._account.set(label)
            elif current_key not in names and names:
                self._account.set("RX000" if "rx000" in names else names[0].upper())
            elif current_key not in names:
                self._account.set(label)
            compare = self._compare.get().strip().lower()
            if compare and compare != "无" and compare not in names:
                self._compare.set("无")
        finally:
            self._suspend = False
        if self._search_pop is not None:
            self._refill_search()

    def _worker(self) -> None:
        while not self._stop.is_set():
            wait = 30 * 60
            try:
                book = fetch_book()
                try:
                    save_cache(book)
                except OSError:
                    LOG.exception("could not save nav history")
                self._inbox.put(("history", book))
                LOG.info(
                    "nav history %s accounts, benchmark %s",
                    len(book.accounts),
                    ",".join(f"{code}:{len(points)}" for code, points in book.benchmarks.items()),
                )
            except Exception as exc:
                LOG.warning("nav history: %s", _safe_error(exc))
                self._inbox.put(("error", _safe_error(exc)))
                wait = 120
            if self._stop.wait(wait):
                return

    def _drain(self) -> None:
        if self._stop.is_set() or not self.winfo_exists():
            return
        try:
            while True:
                kind, payload = self._inbox.get_nowait()
                if kind == "history":
                    self._book = payload
                    self._error = ""
                    self._fill_accounts()
                    self._dirty = True
                    self._shown = None
                elif kind == "error" and not self._book.accounts:
                    self._error = payload
                    self._dirty = True
        except queue.Empty:
            pass
        if self._dirty and self.winfo_ismapped():
            self._paint()
        self.after(400, self._drain)

    def _bench_code(self) -> str:
        label = self._bench.get().strip()
        for code, name in BENCHMARKS:
            if label in (code, name):
                return code
        return "NHCI.NH"

    def _selected(self) -> list[str]:
        picked = self._account.get().strip().lower()
        names = self._names()
        if self._is_all(self._account.get()):
            return names
        chosen = [picked] if picked in names else []
        compare = self._compare.get().strip().lower()
        if compare and compare not in ("无", picked) and compare in names:
            chosen.append(compare)
        return chosen

    def _days_for(self, name: str) -> list[Day]:
        item = self._book.accounts.get(name)
        days = list(item.days) if item else []
        live = self._live.get(name)
        if live and self._day:
            days = splice(days, self._day, *live)
        return days

    def _status_text(self, names: list[str]) -> str:
        parts = []
        focus = names[0] if len(names) == 1 else ""
        if focus and focus in self._book.accounts and self._book.accounts[focus].days:
            series = self._book.accounts[focus]
            parts.append(f"{focus.upper()} 核算日报 {series.days[0].date} 至 {series.days[-1].date}")
        elif self._book.accounts:
            count = sum(1 for name in self._book.accounts if self._in_group(name))
            if count:
                parts.append(f"核算日报 {count} 户")
            elif self._group in ("rc", "rx"):
                parts.append(f"核算日报里没有{self._group.upper()}账户")
            else:
                parts.append(f"核算日报 {len(self._book.accounts)} 户")
        elif self._error:
            parts.append("核算日报暂不可用")
        else:
            parts.append("正在读取核算日报")
        bench_code = self._bench_code()
        if self._mode.get() == "return" and bench_code != "none" and self._range.get() != "today":
            points = self._book.benchmarks.get(bench_code) or []
            if points:
                parts.append(f"{BENCH_NAME.get(bench_code, bench_code)} 至 {points[-1][0]}")
            elif self._book.accounts:
                parts.append("基准暂不可用")
        if not self._ready and not self._live:
            parts.append("正在读取融航")
        elif len(names) > 1:
            hit = sum(1 for name in names if name in self._live)
            parts.append(f"内存 {hit} 户" if hit else "内存里没有这些账户")
            if self._live_at:
                parts.append(self._live_at)
        elif focus and focus in self._live:
            pnl = self._live[focus][0]
            parts.append(f"当天平盈+持盈 {_pnl_text(pnl)}")
            parts.append(f"内存 {self._live_at}")
        elif self._ready:
            parts.append("内存里没有这个账户")
        if self._range.get() == "today":
            stamps = [row[0] for name in names for row in (self._tape.get(name) or [])]
            if stamps:
                stamps.sort()
                parts.append(f"日内 {clock_label(stamps[0])}–{clock_label(stamps[-1])} · {len(set(stamps))} 分钟")
            else:
                parts.append("日内从这一笔开始记")
        mode = "盈亏" if self._mode.get() == "pnl" else "收益率"
        capital = "名义本金" if self._capital.get() == "nominal" else "1000万"
        span = dict(RANGES).get(self._range.get(), "全部")
        parts.append(f"{mode} · {capital} · {span}")
        return "  ·  ".join(parts)

    def _hint_text(self, names: list[str]) -> str:
        if self._capital.get() != "nominal":
            return ""
        if len(names) != 1:
            return "各账户按自身名义本金"
        item = self._book.accounts.get(names[0])
        nominal = item.nominal if item else None
        if nominal and nominal > 0:
            return f"起始资金 {fmt_wan(nominal)}（名义本金）"
        return "无名义本金，已用 1000 万"

    def _paint(self, force: bool = False) -> None:
        names = self._selected()
        signature = (
            tuple(names),
            self._mode.get(),
            self._capital.get(),
            self._range.get(),
            self._bench.get(),
            bool(self._align.get()),
            self._day,
            tuple((name, self._live.get(name)) for name in names),
            self._tape_rev if self._range.get() == "today" else 0,
            tuple((name, len(item.days), item.days[-1].date if item.days else "") for name, item in self._book.accounts.items()),
        )
        self._dirty = False
        try:
            self._status.configure(text=self._status_text(names))
            self._hint.configure(text=self._hint_text(names))
        except tk.TclError:
            return
        if not force and signature == self._shown:
            return
        try:
            self._draw_charts(names)
        except tk.TclError:
            return
        except Exception:
            LOG.exception("nav paint failed")
            self._shown = None
            self._dirty = True
            return
        self._shown = signature

    def _draw_charts(self, names: list[str]) -> None:
        today = self._range.get() == "today"
        start = range_start(self._range.get(), self._day or trading_day())
        mode = self._mode.get()
        capital_mode = self._capital.get()
        align = bool(self._align.get())
        show_all = self._is_all(self._account.get())
        compare = ""
        if len(names) == 2:
            compare = names[1]
        prepared = []
        for name in names:
            item = self._book.accounts.get(name)
            nominal = item.nominal if item else None
            if today:
                opened = samples_to_days(self._tape.get(name) or [])
            else:
                opened = window(self._days_for(name), start)
            if opened:
                prepared.append((name, nominal, opened))
        align_date = ""
        if align and prepared:
            align_date = max(days[0].date for _name, _nominal, days in prepared)
        display = []
        for name, nominal, opened in prepared:
            shown = [day for day in opened if not align_date or day.date >= align_date]
            if shown:
                display.append((name, nominal, opened, rebase(shown) if align else shown))
        account_start = ""
        if align_date:
            account_start = align_date
        elif display:
            account_start = min(shown[0].date for _name, _nominal, _opened, shown in display if shown)
        bench_code = "none" if today or mode != "return" else self._bench_code()
        bench_points = self._book.benchmarks.get(bench_code) or []
        bench_label = BENCH_NAME.get(bench_code, "")
        dates = sorted({day.date for _n, _c, _o, shown in display for day in shown})
        crossed = today and len({item[:10] for item in dates}) > 1
        axis = [clock_label(item, with_day=crossed) for item in dates] if today else dates
        if not dates and today:
            empty = "正在读取融航…" if not self._ready and not self._live else "打开后开始记录，每分钟一个点"
        elif not dates and not self._book.accounts and not self._error:
            empty = "正在读取核算日报…"
        elif not dates and self._error and not self._book.accounts:
            empty = "核算日报暂不可用"
        elif not dates:
            empty = "这段日期里没有数据"
        else:
            empty = "暂无数据"

        def color_of(name: str, index: int, single: str) -> str:
            if show_all:
                return LINE_COLORS[index % len(LINE_COLORS)]
            if name == compare:
                return PURPLE
            return single

        title_name = self._all_label() if show_all else (names[0].upper() if names else "")
        return_title = f"盘手{'收益率' if mode == 'return' else '盈亏'}曲线（{title_name}）"
        equity_lines = []
        for index, (name, nominal, _opened, shown) in enumerate(display):
            capital = capital_of(nominal, capital_mode)
            if mode == "return":
                values = [(day.date, day.cum / capital * 100.0) for day in shown]
            else:
                values = [(day.date, day.cum) for day in shown]
            equity_lines.append(Line(name.upper(), color_of(name, index, BLUE), align_to(dates, values), 1.5 if show_all else 2.0))
        if bench_label and bench_points and account_start:
            equity_lines.append(Line(bench_label, ORANGE, align_to(dates, benchmark_return(bench_points, account_start)), 1.5, dash=(4, 3)))
        fill = "" if show_all or compare or len(display) != 1 else display[0][0].upper()
        self._charts["equity"].show(return_title, axis, equity_lines, "return" if mode == "return" else "pnl", fill, empty)

        vol_lines = []
        for index, (name, nominal, opened, shown) in enumerate(display):
            points = compute_vol(opened, capital_of(nominal, capital_mode), annual=MINUTE_YEAR if today else 252)
            if align_date:
                points = [item for item in points if item[0] >= align_date]
            vol_lines.append(Line(name.upper(), color_of(name, index, BLUE), align_to(dates, points), 1.5 if show_all else 1.8))
        if not dates:
            vol_empty = empty
        elif today:
            vol_empty = "不足 21 分钟"
        else:
            vol_empty = "不足 21 个交易日"
        vol_title = "滚动波动率（20分钟年化）" if today else "滚动波动率（20日年化）"
        self._charts["vol"].show(vol_title, axis, vol_lines, "vol", "", vol_empty)

        dd_lines = []
        for index, (name, nominal, _opened, shown) in enumerate(display):
            points = compute_drawdown(shown, capital_of(nominal, capital_mode), align)
            dd_lines.append(Line(name.upper(), color_of(name, index, RED), align_to(dates, points), 1.5 if show_all else 1.8))
        if bench_label and bench_points and account_start:
            dd_lines.append(Line(bench_label, ORANGE, align_to(dates, benchmark_drawdown(bench_points, account_start)), 1.5, dash=(4, 3)))
        dd_fill = "" if show_all or compare or len(display) != 1 else display[0][0].upper()
        self._charts["dd"].show("最大回撤曲线", axis, dd_lines, "dd", dd_fill, empty)

        yield_lines = []
        for index, (name, _nominal, _opened, shown) in enumerate(display):
            yield_lines.append(Line(name.upper(), color_of(name, index, TEAL_LINE), align_to(dates, compute_yield(shown)), 1.5 if show_all else 1.8))
        yield_fill = "" if show_all or compare or len(display) != 1 else display[0][0].upper()
        yield_empty = "没有保证金占用" if dates else empty
        self._charts["yield"].show(f"保证金收益率（累计盈亏 / 日均占用）（{title_name}）", axis, yield_lines, "yield", yield_fill, yield_empty)

        util_lines = []
        for index, (name, nominal, _opened, shown) in enumerate(display):
            points = compute_util(shown, capital_of(nominal, capital_mode))
            util_lines.append(Line(name.upper(), color_of(name, index, AMBER), align_to(dates, points), 1.5 if show_all else 1.8))
        util_fill = "" if show_all or compare or len(display) != 1 else display[0][0].upper()
        self._charts["util"].show(f"保证金使用率（占用 / 权益）（{title_name}）", axis, util_lines, "util", util_fill, empty)
        self._sync_plot_gutters()

    def _sync_plot_gutters(self) -> None:
        gutters = [chart._gutter for chart in self._charts.values() if chart._gutter]
        if not gutters:
            return
        used = max(gutters)
        for chart in self._charts.values():
            chart.align_gutter(used)
