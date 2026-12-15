"""Live copies of the two risk-report contribution charts.

The daily pair is 全部品种 and 全部板块 from the risk report, with today's
point replaced by the book in the Ronghang client's memory. The five-minute
pair is that same book, written down every five minutes while this desk is
open. Volatility and correlation stay on the daily model used by the VaR
sandbox (20 days, 252 days).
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
from datetime import datetime, timedelta

import app_paths
from var_page import (
    PROD_SECTOR,
    RiskModel,
    _get_json,
    _prod_label,
    fetch_model,
    js_round,
    live_book,
    load_cached_model,
    marginal_abs,
    save_model,
)

LOG = logging.getLogger("mcr_page")

HISTORY_URL = "https://8.154.33.143/ma/api/mom-analysis/var-mcr-timeseries?volDays=20&corrDays=252"
HISTORY_START = "2025-08-06"
PRODUCT_SOFT = 30.0
PRODUCT_HARD = 50.0
SECTOR_SOFT = 50.0
SECTOR_HARD = 65.0
# RX often stays under both warning lines. Those names are still drawn,
# down to this share, instead of vanishing into one gray "其余" series.
SHOW_FLOOR = 10.0
REST = "其余品种（从未到 30%）"
REST_SECTOR = "其余板块（从未到 50%）"
DROP_ACCOUNT = "665300200077"

PRODUCT_COLORS = {
    "MA": "#1A365D", "EG": "#2B6CB0", "JD": "#DD6B20", "JM": "#C53030",
    "AU": "#B83280", "L": "#6B46C1", "LC": "#2F855A", "SF": "#975A16",
    "M": "#2C7A7B", "RB": "#4A5568", "IM": "#9B2C2C", "AP": "#C05621",
    "CU": "#2B6CB0", "AL": "#6B46C1", "ZN": "#2C7A7B", "NI": "#553C9A",
    "SN": "#744210", "CF": "#9B2C2C", "SR": "#975A16", "RM": "#2F855A",
    "OI": "#B7791F", "P": "#C05621", "Y": "#D69E2E", "A": "#276749",
    "C": "#2F855A", "CS": "#276749", "LH": "#C05621", "I": "#4A5568",
    "HC": "#718096", "J": "#1A202C", "FG": "#3182CE", "SA": "#2C5282",
    "TA": "#2A4365", "PP": "#553C9A", "V": "#44337A", "RU": "#702459",
    "BU": "#1A365D", "FU": "#2C5282", "SC": "#1A365D", "AG": "#718096",
    "IF": "#C53030", "IH": "#9B2C2C", "IC": "#E53E3E", "T": "#2F855A",
    "TF": "#276749", "TL": "#276749", "TS": "#48BB78", "PB": "#4A5568",
    "SS": "#718096", "SP": "#2B6CB0", "EB": "#6B46C1", "PG": "#C05621",
    "UR": "#2C7A7B", "PF": "#B83280", "PK": "#D69E2E", "CJ": "#C05621",
    "SM": "#4A5568", "NR": "#553C9A", "LU": "#2A4365", "EC": "#2C7A7B",
}
FALLBACK_COLORS = (
    "#1A365D", "#2B6CB0", "#DD6B20", "#C53030", "#B83280",
    "#6B46C1", "#2F855A", "#975A16", "#2C7A7B", "#4A5568",
    "#9B2C2C", "#553C9A", "#2C5282",
)
SECTOR_COLORS = {
    "能源化工": "#DD6B20", "有色": "#2B6CB0", "黑色": "#4A5568", "新能源": "#2F855A",
    "股指": "#C53030", "生鲜": "#D69E2E", "农产": "#2C7A7B", "贵金属": "#B83280",
    "国债": "#6B46C1", "航运": "#975A16",
}


def _luma(color: str) -> float:
    text = (color or "").lstrip("#")
    if len(text) < 6:
        return 255.0
    red, green, blue = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _dark(palette: dict) -> bool:
    return _luma(palette.get("BG", "#ffffff")) < 80


def _fit(color: str, palette: dict) -> str:
    """Lift a navy line so it still reads on the dark desk."""
    if not _dark(palette) or _luma(color) >= 120:
        return color
    text = color.lstrip("#")
    red, green, blue = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    red = int(red + (255 - red) * 0.55)
    green = int(green + (255 - green) * 0.55)
    blue = int(blue + (255 - blue) * 0.55)
    return f"#{red:02x}{green:02x}{blue:02x}"


def _gold(palette: dict) -> str:
    return "#e6b15a" if _dark(palette) else "#C9A227"


def _red(palette: dict) -> str:
    return "#f87171" if _dark(palette) else "#C53030"


def _gray(palette: dict) -> str:
    return "#6b7785" if _dark(palette) else "#A0AEC0"


def _round1(value: float) -> float:
    return js_round(value * 10) / 10


def _round2(value: float) -> float:
    return js_round(value * 100) / 100


def trading_day(now: datetime) -> str:
    """Session date. A night session after 20:00 belongs to the next weekday."""
    day = now.date()
    if now.hour >= 20:
        day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day.isoformat()


def bucket_5(now: datetime) -> str:
    floored = now.replace(minute=(now.minute // 5) * 5, second=0, microsecond=0)
    return floored.strftime("%Y-%m-%d %H:%M")


def _history_path():
    return app_paths.data_dir() / "mcr_history.json"


def _bars_path():
    return app_paths.data_dir() / "mcr_bars.json"


class History:
    def __init__(self, dates=None, products=None, distance_product=None, distance_sector=None, sectors=None):
        self.dates = list(dates or [])
        self.products = {code: list(values) for code, values in (products or {}).items()}
        self.sectors = {name: list(values) for name, values in (sectors or {}).items()}
        self.distance_product = list(distance_product or [])
        self.distance_sector = list(distance_sector or [])

    def copy(self) -> "History":
        return History(self.dates, self.products, self.distance_product, self.distance_sector, self.sectors)


class Snap:
    def __init__(self, products: dict[str, float], distance_product: float, distance_sector: float, max_product: float, max_sector: float, sectors: dict[str, float] | None = None):
        self.products = products
        self.sectors = dict(sectors or {})
        self.distance_product = distance_product
        self.distance_sector = distance_sector
        self.max_product = max_product
        self.max_sector = max_sector


class Series:
    def __init__(self, name, color, values, width=1.6, dash=(), legend=None, peak=False, tip=True, dot=True):
        self.name = name
        self.color = color
        self.values = list(values)
        self.width = width
        self.dash = dash
        self.legend = name if legend is None else legend
        self.peak = peak
        self.tip = tip
        self.dot = dot


def report_positions(positions: list[dict]) -> list[dict]:
    """Same account cut as the risk-report series: no 国信, no spreads."""
    kept = []
    for row in positions:
        account = str(row.get("account") or "")
        broker = str(row.get("broker") or "")
        text = account + broker
        upper = text.upper()
        if "GUOXIN" in upper or "GUOSEN" in upper or "国信" in text:
            continue
        if account.strip() == DROP_ACCOUNT:
            continue
        instrument = str(row.get("instrument") or "")
        if "&" in instrument or instrument.count("-") >= 2:
            continue
        kept.append(row)
    return kept


def snapshot(book: list[dict], model: RiskModel) -> Snap | None:
    """Product shares and the two distances, matching the report's rounding."""
    if not book or not model.ready:
        return None
    weights = marginal_abs(book, model)
    product: dict[str, float] = {}
    sector: dict[str, float] = {}
    total = 0.0
    for row, weight in zip(book, weights):
        if weight < 1:
            continue
        code = row["prod"]
        product[code] = product.get(code, 0.0) + weight
        name = PROD_SECTOR.get(code, "其他")
        sector[name] = sector.get(name, 0.0) + weight
        total += weight
    if total <= 0:
        return Snap({}, _round1(PRODUCT_SOFT), _round1(SECTOR_SOFT), 0.0, 0.0, {})
    shares = {code: _round2(weight / total * 100) for code, weight in product.items()}
    sector_pct = {name: _round2(weight / total * 100) for name, weight in sector.items()}
    max_product = max(shares.values(), default=0.0)
    max_sector = max(sector_pct.values(), default=0.0)
    return Snap(
        shares,
        _round1(PRODUCT_SOFT - max_product),
        _round1(SECTOR_SOFT - max_sector),
        max_product,
        max_sector,
        sector_pct,
    )


def _write_point(table: dict, point: dict, index: int, width: int) -> None:
    seen = set(point)
    for key, share in point.items():
        values = table.get(key)
        if values is None:
            values = [0.0] * width
            table[key] = values
        values[index] = share
    for key, values in table.items():
        if key not in seen:
            values[index] = 0.0


def history_url(group: str) -> str:
    """全部 is every account. RC and RX are that prefix on the same report."""
    if group in ("rc", "rx"):
        return HISTORY_URL + "&book=" + group
    return HISTORY_URL


def group_daily(group: str, history: History, day: str, snap: Snap | None) -> History:
    """One book's settlement series. Today is the memory book for that book.

    `history` is already 全部, RC, or RX. The live point replaces today.
    """
    del group
    if snap is None or not day:
        return history
    return with_live(history, day, snap)


def with_live(base: History, day: str, snap: Snap) -> History:
    """Append today, or replace today's settlement point, with the memory book."""
    view = base.copy()
    if not view.dates or view.dates[-1] != day:
        view.dates.append(day)
        for values in view.products.values():
            values.append(0.0)
        for values in view.sectors.values():
            values.append(0.0)
        view.distance_product.append(0.0)
        view.distance_sector.append(0.0)
    index = len(view.dates) - 1
    width = len(view.dates)
    _write_point(view.products, snap.products, index, width)
    _write_point(view.sectors, snap.sectors, index, width)
    view.distance_product[index] = snap.distance_product
    view.distance_sector[index] = snap.distance_sector
    return view


def _sector_shares(products: dict) -> dict[str, float]:
    totals: dict[str, float] = {}
    for code, share in (products or {}).items():
        name = PROD_SECTOR.get(str(code), "其他")
        totals[name] = totals.get(name, 0.0) + float(share or 0.0)
    return {name: _round2(value) for name, value in totals.items()}


def sectors_from_products(products: dict, width: int) -> dict[str, list[float]]:
    totals: dict[str, list[float]] = {}
    for code, values in products.items():
        name = PROD_SECTOR.get(str(code), "其他")
        bucket = totals.setdefault(name, [0.0] * width)
        for index, value in enumerate(values[:width]):
            bucket[index] += float(value or 0.0)
    return {name: [_round2(value) for value in values] for name, values in totals.items()}


def history_from_bars(bars: list[dict]) -> History:
    codes = set()
    for bar in bars:
        codes.update((bar.get("products") or {}).keys())
    products = {code: [] for code in codes}
    distance_product = []
    distance_sector = []
    dates = []
    sector_rows = []
    names: set[str] = set()
    for bar in bars:
        dates.append(str(bar.get("t") or ""))
        distance_product.append(float(bar.get("dp") or 0.0))
        distance_sector.append(float(bar.get("ds") or 0.0))
        held = bar.get("products") or {}
        for code in codes:
            products[code].append(float(held.get(code) or 0.0))
        stored = bar.get("sectors")
        if isinstance(stored, dict) and stored:
            row = {str(name): float(value or 0.0) for name, value in stored.items()}
        else:
            row = _sector_shares(held)
        sector_rows.append(row)
        names.update(row)
    sectors = {name: [] for name in names}
    for row in sector_rows:
        for name in names:
            sectors[name].append(float(row.get(name) or 0.0))
    return History(dates, products, distance_product, distance_sector, sectors)


def _fit_series(values, width: int) -> list[float]:
    try:
        numbers = [float(item) for item in values]
    except (TypeError, ValueError):
        numbers = []
    if len(numbers) >= width:
        return numbers[:width]
    return numbers + [0.0] * (width - len(numbers))


def parse_history(payload: dict) -> History:
    dates = [str(item)[:10] for item in (payload.get("dates") or [])]
    start = next((index for index, day in enumerate(dates) if day >= HISTORY_START), len(dates))
    dates = dates[start:]
    distance_product = _fit_series(payload.get("distanceProduct") or [], len(dates) + start)[start:]
    distance_sector = _fit_series(payload.get("distanceSector") or [], len(dates) + start)[start:]
    # _fit_series on the uncropped list, then slice, keeps the report's alignment.
    raw_products = payload.get("productData") or {}
    products = {}
    full = len(dates) + start
    if isinstance(raw_products, dict):
        for code, series in raw_products.items():
            if not code:
                continue
            products[str(code)] = _fit_series(series, full)[start:]
    width = min(len(dates), len(distance_product), len(distance_sector))
    dates = dates[:width]
    distance_product = distance_product[:width]
    distance_sector = distance_sector[:width]
    for code in list(products):
        products[code] = _fit_series(products[code], width)
    sectors = {}
    raw_sectors = payload.get("sectorData") or {}
    if isinstance(raw_sectors, dict) and raw_sectors:
        for name, series in raw_sectors.items():
            if not name:
                continue
            sectors[str(name)] = _fit_series(_fit_series(series, full)[start:], width)
    else:
        sectors = sectors_from_products(products, width)
    return History(dates, products, distance_product, distance_sector, sectors)


def _history_payload(history: History) -> dict:
    return {
        "ok": True,
        "dates": history.dates,
        "productData": history.products,
        "sectorData": history.sectors,
        "distanceProduct": history.distance_product,
        "distanceSector": history.distance_sector,
    }


def load_histories() -> dict[str, History]:
    """Daily series for 全部, RC, and RX. An older file is the 全部 series."""
    books = {key: History() for key in ("all", "rc", "rx")}
    try:
        payload = json.loads(_history_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return books
    if not isinstance(payload, dict):
        return books
    nested = payload.get("books") if payload.get("version") == 2 else None
    if isinstance(nested, dict):
        for key in books:
            item = nested.get(key)
            if isinstance(item, dict) and item.get("dates"):
                books[key] = parse_history(item)
        return books
    if payload.get("version") == 1:
        books["all"] = parse_history(payload)
    return books


def save_histories(books: dict[str, History]) -> None:
    payload = {
        "version": 2,
        "books": {key: _history_payload(books.get(key) or History()) for key in ("all", "rc", "rx")},
    }
    path = _history_path()
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def load_history() -> History:
    return load_histories()["all"]


def save_history(history: History) -> None:
    books = load_histories()
    books["all"] = history
    save_histories(books)


def _clean_bars(bars) -> list[dict]:
    if not isinstance(bars, list):
        return []
    return [bar for bar in bars if isinstance(bar, dict) and bar.get("t")]


def load_bar_books() -> dict[str, list[dict]]:
    """5-minute bars for 全部, RC, and RX. An older file is the 全部 series."""
    empty = {"all": [], "rc": [], "rx": []}
    try:
        payload = json.loads(_bars_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return empty
    books = payload.get("books")
    if isinstance(books, dict):
        return {key: _clean_bars(books.get(key)) for key in empty}
    empty["all"] = _clean_bars(payload.get("bars"))
    return empty


def save_bar_books(books: dict[str, list[dict]]) -> None:
    path = _bars_path()
    temp = path.with_suffix(".json.tmp")
    payload = {
        "version": 1,
        "bars": list(books.get("all") or []),
        "books": {key: list(books.get(key) or []) for key in ("all", "rc", "rx")},
    }
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def load_bars() -> list[dict]:
    return load_bar_books()["all"]


def save_bars(bars: list[dict]) -> None:
    books = load_bar_books()
    books["all"] = list(bars)
    save_bar_books(books)


def _product_color(code: str, index: int, palette: dict) -> str:
    return _fit(PRODUCT_COLORS.get(code) or FALLBACK_COLORS[index % len(FALLBACK_COLORS)], palette)


def scope_rows(positions: list[dict], group: str) -> list[dict]:
    """RC/RX keep accounts whose name starts with that prefix. 全部 keeps all."""
    if group not in ("rc", "rx"):
        return positions
    return [
        row for row in positions
        if str(row.get("account") or "").strip().lower().startswith(group)
    ]


def _sector_color(name: str, index: int, palette: dict) -> str:
    return _fit(SECTOR_COLORS.get(name) or FALLBACK_COLORS[index % len(FALLBACK_COLORS)], palette)


def _split_ranked(ranked, soft: float):
    """Keep names that crossed the warning.

    When none did, keep the ones at or above 10% (or the largest, if the
    whole book is quieter than that). A one-point RX chart otherwise has
    only gray series, and a gray series with one point is not drawn.
    """
    highlighted = [item for item in ranked if item[2] >= soft]
    others = [item for item in ranked if item[2] < soft]
    if highlighted or not others or others[0][2] <= 0:
        return highlighted, others
    cut = SHOW_FLOOR if others[0][2] >= SHOW_FLOOR else others[0][2]
    promoted = [item for item in others if item[2] >= cut]
    rest = [item for item in others if item[2] < cut]
    return promoted, rest


def product_lines(view: History, palette: dict) -> list[Series]:
    ranked = []
    for code, values in view.products.items():
        peak = max(values) if values else 0.0
        ranked.append((code, values, peak))
    ranked.sort(key=lambda item: item[2], reverse=True)
    highlighted, others = _split_ranked(ranked, PRODUCT_SOFT)
    lines = []
    for index, (code, values, _peak) in enumerate(highlighted):
        lines.append(Series(
            _prod_label(code), _product_color(code, index, palette), values, width=1.7, peak=True,
        ))
    for code, values, _peak in others:
        lines.append(Series(
            _prod_label(code), _gray(palette), values, width=1.0, legend=REST, peak=False, dot=False,
        ))
    count = len(view.dates)
    lines.append(Series(
        f"品种软预警 {int(PRODUCT_SOFT)}%", _gold(palette), [PRODUCT_SOFT] * count,
        width=1.2, dash=(5, 3), peak=False, tip=False, dot=False,
    ))
    lines.append(Series(
        f"品种硬干预 {int(PRODUCT_HARD)}%", _red(palette), [PRODUCT_HARD] * count,
        width=1.3, dash=(1, 3), peak=False, tip=False, dot=False,
    ))
    return lines


def sector_lines(view: History, palette: dict) -> list[Series]:
    ranked = []
    for name, values in view.sectors.items():
        peak = max(values) if values else 0.0
        ranked.append((name, values, peak))
    ranked.sort(key=lambda item: item[2], reverse=True)
    highlighted, others = _split_ranked(ranked, SECTOR_SOFT)
    lines = []
    for index, (name, values, _peak) in enumerate(highlighted):
        lines.append(Series(
            name, _sector_color(name, index, palette), values, width=1.7, peak=True,
        ))
    for name, values, _peak in others:
        lines.append(Series(
            name, _gray(palette), values, width=1.0, legend=REST_SECTOR, peak=False, dot=False,
        ))
    count = len(view.dates)
    lines.append(Series(
        f"板块软预警 {int(SECTOR_SOFT)}%", _gold(palette), [SECTOR_SOFT] * count,
        width=1.2, dash=(5, 3), peak=False, tip=False, dot=False,
    ))
    lines.append(Series(
        f"板块硬干预 {int(SECTOR_HARD)}%", _red(palette), [SECTOR_HARD] * count,
        width=1.3, dash=(1, 3), peak=False, tip=False, dot=False,
    ))
    return lines


def _ticks(low: float, high: float, count: int = 4) -> list[float]:
    span = high - low
    if span <= 0:
        return [low]
    raw = span / count
    mag = 10 ** math.floor(math.log10(max(raw, 1e-9)))
    step = mag
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * mag * 1.001:
            step = factor * mag
            break
    start = math.ceil((low - step * 1e-6) / step) * step
    values = []
    cursor = start
    while cursor <= high + step * 0.01 and len(values) < 8:
        if low - step * 0.05 <= cursor <= high + step * 0.05:
            values.append(round(cursor, 6))
        cursor += step
    return values or [low]


def _tick_text(value: float, kind: str) -> str:
    if abs(value - round(value)) < 0.05:
        text = f"{int(round(value))}"
    else:
        text = f"{value:.1f}"
    return text + "%" if kind == "pct" else text


def _overlap(left, right) -> bool:
    if not left or not right:
        return False
    return not (left[2] < right[0] or right[2] < left[0] or left[3] < right[1] or right[3] < left[1])


class LineChart(tk.Canvas):
    """One time series. Click a legend entry to hide that line."""

    def __init__(self, master, palette: dict):
        super().__init__(
            master, bg=palette["PANEL"], height=240, highlightthickness=1,
            highlightbackground=palette["LINE"], bd=0,
        )
        self.palette = palette
        self.title = ""
        self.labels: list[str] = []
        self.ticks: list[str] = []
        self.series: list[Series] = []
        self.kind = "pp"
        self.zero = False
        self.empty = "暂无数据"
        self._hidden: set[str] = set()
        self._legend: list[tuple] = []
        self._xs: list[float] = []
        self._plot = (0, 0, 0, 0)
        self._y0 = 0.0
        self._y1 = 1.0
        self._painting = False
        self._title_font = tkfont.Font(family="Microsoft YaHei UI", size=10, weight="bold")
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self.bind("<Configure>", lambda _event: self._draw())
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda _event: self.delete("tip"))
        self.bind("<Button-1>", self._click)

    def apply_theme(self, palette: dict) -> None:
        self.palette = palette
        self.configure(bg=palette["PANEL"], highlightbackground=palette["LINE"])
        self._draw()

    def show(self, title: str, labels: list[str], ticks: list[str], series: list[Series], kind: str, zero: bool, empty: str) -> None:
        self.title = title
        self.labels = labels
        self.ticks = ticks or labels
        self.series = series
        self.kind = kind
        self.zero = zero
        self.empty = empty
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

    def _motion(self, event) -> None:
        self.delete("tip")
        if not self._xs or not self.labels:
            return
        left, top, right, bottom = self._plot
        if event.x < left or event.x > right or event.y < top or event.y > bottom:
            return
        slot = abs(self._xs[1] - self._xs[0]) if len(self._xs) > 1 else 24
        index = min(range(len(self._xs)), key=lambda item: abs(self._xs[item] - event.x))
        if abs(self._xs[index] - event.x) > max(slot * 0.75, 10):
            return
        self._tip(index, event.x, event.y, top, bottom)

    def _tip(self, index: int, x: float, y: float, top: float, bottom: float) -> None:
        colors = self.palette
        rows = []
        for series in self.series:
            if not series.tip or series.legend in self._hidden:
                continue
            if index >= len(series.values):
                continue
            value = series.values[index]
            if self.kind == "pct" and value <= 0.5:
                continue
            rows.append((value, series))
        if self.kind == "pct":
            rows.sort(key=lambda item: item[0], reverse=True)
            rows = rows[:12]
        header = self.labels[index] if index < len(self.labels) else ""
        lines = [header]
        for value, series in rows:
            if self.kind == "pct":
                lines.append(f"{series.name}  {value:.2f}%")
            else:
                lines.append(f"{series.name}  {value:.1f} 百分点")
        if len(lines) == 1:
            return
        self.create_line(self._xs[index], top, self._xs[index], bottom, fill=colors["MUTED"], tags="tip")
        width = max(self._font.measure(line) for line in lines) + 12
        line_h = self._font.metrics("linespace")
        height = line_h * len(lines) + 8
        box_x = x + 14
        box_y = y + 14
        if box_x + width > self.winfo_width() - 4:
            box_x = x - width - 14
        if box_y + height > self.winfo_height() - 4:
            box_y = y - height - 14
        box_x = max(4, box_x)
        box_y = max(4, box_y)
        self.create_rectangle(
            box_x, box_y, box_x + width, box_y + height,
            fill=colors["BAR"], outline=colors["LINE"], tags="tip",
        )
        for row, line in enumerate(lines):
            fill = colors["INK"] if row else colors["MUTED"]
            self.create_text(
                box_x + 6, box_y + 4 + row * line_h, text=line, anchor="nw",
                fill=fill, font=self._font, tags="tip",
            )
        self.tag_raise("tip")

    def _draw(self) -> None:
        if self._painting:
            return
        self._painting = True
        try:
            self._render()
        finally:
            self._painting = False

    def _render(self) -> None:
        self.delete("all")
        self._legend = []
        self._xs = []
        colors = self.palette
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        self.create_text(
            width / 2, 8, text=self.title, anchor="n", fill=colors["INK"], font=self._title_font,
        )
        if width < 40 or height < 40:
            return
        legend_bottom = self._legend_row(width)
        if not self.labels:
            self.create_text(
                width / 2, (legend_bottom + height) / 2, text=self.empty,
                fill=colors["MUTED"], font=self._font,
            )
            return
        left, right, bottom = 54, 14, 26
        top = legend_bottom + 6
        plot_h = height - top - bottom
        plot_w = width - left - right
        if plot_h < 40 or plot_w < 20:
            return
        low, high = self._range()
        self._y0, self._y1 = low, high
        self._plot = (left, top, left + plot_w, top + plot_h)

        def y_of(value: float) -> float:
            return top + (high - value) / (high - low) * plot_h

        for tick in _ticks(low, high):
            y = y_of(tick)
            self.create_line(left, y, left + plot_w, y, fill=colors["LINE"], dash=(3, 3))
            self.create_text(
                left - 6, y, text=_tick_text(tick, self.kind), anchor="e",
                fill=colors["MUTED"], font=self._font,
            )
        if self.zero and low <= 0 <= high:
            y = y_of(0)
            self.create_line(left, y, left + plot_w, y, fill=_red(colors))
        count = len(self.labels)
        if count <= 1:
            # One live point (RC/RX daily) sits in the plot, not on the axis.
            self._xs = [left + plot_w / 2]
        else:
            self._xs = [left + plot_w * (index / (count - 1)) for index in range(count)]
        thin = [series for series in self.series if series.width <= 1.05 and not series.dash]
        thick = [series for series in self.series if series not in thin]
        peaks = []
        for series in thin + thick:
            if series.legend in self._hidden:
                continue
            if series.dash and series.values:
                y = y_of(series.values[0])
                self.create_line(left, y, left + plot_w, y, fill=series.color, width=series.width, dash=series.dash)
                continue
            points = []
            last = None
            for index, value in enumerate(series.values[:count]):
                points.extend((self._xs[index], y_of(value)))
                last = (self._xs[index], value)
            if len(points) >= 4:
                self.create_line(*points, fill=series.color, width=series.width)
            if series.dot and last is not None:
                cx, cy = last[0], y_of(last[1])
                self.create_oval(cx - 2.5, cy - 2.5, cx + 2.5, cy + 2.5, fill=series.color, outline=colors["PANEL"])
            if series.peak and series.values:
                best = max(range(min(len(series.values), count)), key=lambda item: series.values[item])
                if series.values[best] > 0:
                    peaks.append((self._xs[best], y_of(series.values[best]), f"{series.name} {int(round(series.values[best]))}%", series.color))
        self._peaks(peaks, top, width)
        self._x_labels(colors)

    def _range(self) -> tuple[float, float]:
        if self.kind == "pct":
            peak = 0.0
            ref = 0.0
            for series in self.series:
                if series.legend in self._hidden or not series.values:
                    continue
                top = max(series.values)
                if series.dash or not series.tip:
                    ref = max(ref, top)
                else:
                    peak = max(peak, top)
            # History that has crossed 30% stays on the 0–90 frame.
            # A quieter book (RX products sit near 20%) uses the warning
            # lines as the top, so those shares are not a stripe on 0%.
            if peak >= PRODUCT_SOFT:
                high = max(90.0, math.ceil((peak + 5) / 10) * 10)
            else:
                span = max(peak, ref, SHOW_FLOOR)
                high = math.ceil((span + 8) / 10) * 10
            return 0.0, float(high)
        low, high = 0.0, 0.0
        seen = False
        for series in self.series:
            if series.legend in self._hidden:
                continue
            for value in series.values:
                low = value if not seen else min(low, value)
                high = value if not seen else max(high, value)
                seen = True
        if not seen:
            return -5.0, 30.0
        if self.zero:
            low = min(low, 0.0)
            high = max(high, 0.0)
        span = high - low or 1.0
        pad = max(span * 0.08, 1.0)
        return low - pad, high + pad

    def _legend_row(self, width: int) -> int:
        colors = self.palette
        seen = []
        swatches = {}
        for series in self.series:
            if series.legend in seen:
                continue
            seen.append(series.legend)
            swatches[series.legend] = series.color
        if not seen:
            return 28
        x = 10
        y = 28
        row_h = 16
        for key in seen:
            text_w = self._font.measure(key)
            item_w = 14 + text_w + 12
            if x + item_w > width - 8 and x > 10:
                x = 10
                y += row_h
            hidden = key in self._hidden
            color = colors["MUTED"] if hidden else swatches[key]
            self.create_line(x, y + 6, x + 10, y + 6, fill=color, width=2)
            self.create_text(x + 14, y + 6, text=key, anchor="w", fill=color, font=self._font)
            self._legend.append((x, y, x + item_w, y + row_h, key))
            x += item_w
        return y + row_h

    def _peaks(self, peaks: list[tuple], top: float, width: int) -> None:
        placed = []
        for x, y, text, color in peaks:
            item = self.create_text(x, max(y - 8, top + 10), text=text, anchor="s", fill=color, font=self._font)
            for _step in range(4):
                box = self.bbox(item)
                if not box or not any(_overlap(box, old) for old in placed):
                    break
                self.move(item, 0, -11)
            box = self.bbox(item)
            if box and box[1] < top:
                self.move(item, 0, top - box[1])
            box = self.bbox(item)
            if box and box[2] > width - 4:
                self.move(item, width - 4 - box[2], 0)
            box = self.bbox(item)
            if box and box[0] < 4:
                self.move(item, 4 - box[0], 0)
            box = self.bbox(item)
            if box:
                placed.append(box)

    def _x_labels(self, colors: dict) -> None:
        count = len(self.ticks)
        if not count or not self._xs:
            return
        left, _top, right, bottom = self._plot
        y = bottom + 4
        sample = max((self._font.measure(text) for text in self.ticks), default=40)
        slot = (right - left) / max(count - 1, 1)
        stride = max(1, math.ceil((sample + 8) / max(slot, 1)))
        order = [count - 1, 0]
        order.extend(index for index in range(0, count, stride) if index not in (0, count - 1))
        placed = []
        canvas_w = max(self.winfo_width(), 1)
        for index in order:
            text = self.ticks[index]
            center = self._xs[index]
            half = self._font.measure(text) / 2
            draw_x = min(max(center, half + 2), canvas_w - half - 2)
            span = (draw_x - half - 3, draw_x + half + 3)
            if any(span[1] > other[0] and span[0] < other[1] for other in placed):
                continue
            self.create_text(draw_x, y, text=text, anchor="n", fill=colors["MUTED"], font=self._font)
            placed.append(span)


def _day_tick(day: str) -> str:
    return day[2:] if len(day) >= 10 else day


def _bar_tick(stamp: str, many_days: bool) -> str:
    if len(stamp) < 16:
        return stamp
    clock = stamp[11:16]
    if not many_days:
        return clock
    return stamp[5:10] + " " + clock


class McrPage(tk.Frame):
    def __init__(self, master, palette: dict, start_network: bool = True):
        super().__init__(master, bg=palette["BG"])
        self.palette = dict(palette)
        self.model = load_cached_model() or RiskModel()
        self._histories = load_histories()
        self._history = self._histories["all"]
        self._bars_of = load_bar_books()
        self._group = "all"
        self._bars = self._bars_of["all"]
        self._live_of: dict[str, Snap] = {}
        self._live: Snap | None = None
        self._ready = False
        self._flat = False
        self._have_live = False
        self._day = ""
        self._history_error = ""
        self._history_errors: dict[str, str] = {}
        self._model_error = ""
        self._saved_at = 0.0
        self._dirty = True
        self._shown: dict[str, tuple] = {}
        self._inbox: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._charts: dict[str, LineChart] = {}
        self._notes: dict[str, tk.Label] = {}
        self._cards: list[tk.Frame] = []
        self._note_text: dict[str, str] = {}
        self._titles_of: dict[str, str] = {}
        self._build()
        if start_network:
            threading.Thread(target=self._worker, name="mcr-history", daemon=True).start()
        self.after(400, self._drain)

    def _build(self) -> None:
        colors = self.palette
        head = tk.Frame(self, bg=colors["BAR"])
        head.pack(fill="x")
        self._head = head
        strip = tk.Frame(head, bg=colors["TEAL"], width=3)
        strip.pack(side="left", fill="y")
        self._strip = strip
        titles = tk.Frame(head, bg=colors["BAR"])
        titles.pack(side="left", fill="x", expand=True, padx=10, pady=8)
        self._titles = titles
        self._title = tk.Label(
            titles, text="边际波动贡献", bg=colors["BAR"], fg=colors["INK"],
            font=("Microsoft YaHei UI", 12, "bold"), anchor="w",
        )
        self._title.pack(anchor="w")
        self._subtitle = tk.Label(
            titles,
            text="日频沿用风险报告的结算序列，最后一个点改为融航内存持仓。5 分钟从本机打开起每 5 分钟记一次内存持仓。波动和相关仍是日频 20 日 / 252 日，和组合 VaR 同一套。",
            bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 9),
            anchor="w", justify="left", wraplength=960,
        )
        self._subtitle.pack(anchor="w", fill="x")
        self._status = tk.Label(
            titles, text="", bg=colors["BAR"], fg=colors["MUTED"],
            font=("Microsoft YaHei UI", 8), anchor="w", justify="left", wraplength=960,
        )
        self._status.pack(anchor="w", pady=(2, 0), fill="x")

        body = tk.Frame(self, bg=colors["BG"])
        body.pack(fill="both", expand=True, padx=8, pady=8)
        self._body = body
        self._note_text = {
            "day_products": "彩色线是 2025-08-06 以来到过 30% 的品种。金色虚线 30%，红色点线 50%。最后一个点用融航内存现算。",
            "min_products": "和左边同一口径。彩色线是这些 5 分钟里到过 30% 的品种。本机没开着的时段不会补。",
            "day_sectors": "彩色线是 2025-08-06 以来到过 50% 的板块。金色虚线 50%，红色点线 65%。最后一个点用融航内存现算。",
            "min_sectors": "和左边同一口径。彩色线是这些 5 分钟里到过 50% 的板块。本机没开着的时段不会补。",
        }
        self._titles_of = {
            "day_products": "全部品种的边际波动贡献占比 · 日频",
            "min_products": "全部品种的边际波动贡献占比 · 5分钟",
            "day_sectors": "全部板块的边际波动贡献占比 · 日频",
            "min_sectors": "全部板块的边际波动贡献占比 · 5分钟",
        }
        notes = self._note_text
        titles_of = self._titles_of
        slots = (
            ("day_products", 0, 0),
            ("min_products", 0, 1),
            ("day_sectors", 1, 0),
            ("min_sectors", 1, 1),
        )
        for key, row, column in slots:
            card = tk.Frame(body, bg=colors["PANEL"])
            card.grid(row=row, column=column, sticky="nsew", padx=4, pady=4)
            chart = LineChart(card, colors)
            chart.pack(fill="both", expand=True)
            chart.title = titles_of[key]
            note = tk.Label(
                card, text=notes[key], bg=colors["PANEL"], fg=colors["MUTED"],
                font=("Microsoft YaHei UI", 8), anchor="w", justify="left", wraplength=480,
            )
            note.pack(fill="x", padx=8, pady=(2, 6))
            self._charts[key] = chart
            self._notes[key] = note
            self._cards.append(card)
            self._titles_of = titles_of
        body.grid_rowconfigure(0, weight=1)
        body.grid_rowconfigure(1, weight=1)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        self.bind("<Configure>", self._wrap)

    def _wrap(self, _event=None) -> None:
        width = max(self.winfo_width() - 48, 240)
        self._subtitle.configure(wraplength=width)
        self._status.configure(wraplength=width)
        half = max((self.winfo_width() - 48) // 2, 200)
        for note in self._notes.values():
            note.configure(wraplength=half)

    def set_group(self, group: str) -> None:
        """Switch the live book. RC and RX keep their own 5-minute series."""
        group = group if group in ("rc", "rx") else "all"
        if group == self._group:
            return
        self._group = group
        self._bars = self._bars_of.setdefault(group, [])
        self._live = self._live_of.get(group)
        self._have_live = self._live is not None
        self._shown.clear()
        self._dirty = True
        self._apply_group_copy()
        if self.winfo_ismapped():
            self.after_idle(lambda: self._paint(force=True))

    def _apply_group_copy(self) -> None:
        grouped = self._group in ("rc", "rx")
        name = self._group.upper()
        if grouped:
            self._subtitle.configure(
                text=(
                    f"{name} 账户。日频是这组账户自己的结算序列，和全部同一套算法，最后一个点改为这组的融航内存持仓。"
                    "5 分钟从本机打开起每 5 分钟记一次这组持仓，三组各记各的。"
                    "波动和相关仍是日频 20 日 / 252 日，和组合 VaR 同一套。"
                )
            )
            day = ""
            minute = ""
        else:
            self._subtitle.configure(
                text="日频沿用风险报告的结算序列，最后一个点改为融航内存持仓。5 分钟从本机打开起每 5 分钟记一次内存持仓。波动和相关仍是日频 20 日 / 252 日，和组合 VaR 同一套。"
            )
            day = ""
            minute = ""
        texts = {
            "day_products": day or self._note_text["day_products"],
            "min_products": minute or self._note_text["min_products"],
            "day_sectors": day or self._note_text["day_sectors"],
            "min_sectors": minute or self._note_text["min_sectors"],
        }
        for key, note in self._notes.items():
            note.configure(text=texts.get(key, ""))

    def notify_shown(self) -> None:
        self._dirty = True
        self.after(50, self._wrap)
        self.after(80, lambda: self._paint(force=True))

    def shutdown(self) -> None:
        self._stop.set()
        try:
            save_bar_books(self._bars_of)
        except OSError:
            LOG.exception("could not save 5-minute bars")

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        colors = self.palette
        self.configure(bg=colors["BG"])
        self._head.configure(bg=colors["BAR"])
        self._titles.configure(bg=colors["BAR"])
        self._strip.configure(bg=colors["TEAL"])
        self._body.configure(bg=colors["BG"])
        for label in (self._title,):
            label.configure(bg=colors["BAR"], fg=colors["INK"])
        for label in (self._subtitle, self._status):
            label.configure(bg=colors["BAR"], fg=colors["MUTED"])
        for card in self._cards:
            card.configure(bg=colors["PANEL"])
        for note in self._notes.values():
            note.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        for chart in self._charts.values():
            chart.apply_theme(colors)
        self._dirty = True
        self._paint(force=True)

    def feed(self, positions: list[dict], ready: bool = False) -> None:
        """Fold every book's memory positions into today and the open 5-minute bar.

        The desk passes the whole list. 全部, RC, and RX are written on each
        read, so switching group does not start the minute series over.
        """
        self._ready = ready
        rows = report_positions(positions)
        visible = live_book(scope_rows(rows, self._group))
        self._flat = ready and not visible
        if not self.model.ready:
            self._dirty = True
            return
        self._day = trading_day(datetime.now())
        closed = False
        for group in ("all", "rc", "rx"):
            book = live_book(rows if group == "all" else scope_rows(rows, group))
            if not book:
                continue
            snap = snapshot(book, self.model)
            if snap is None:
                continue
            self._live_of[group] = snap
            if group == self._group:
                self._live = snap
                self._have_live = True
            if self._remember(group, snap):
                closed = True
        now = time.time()
        if closed or now - self._saved_at > 30:
            try:
                save_bar_books(self._bars_of)
                self._saved_at = now
            except OSError:
                LOG.exception("could not save 5-minute bars")
        self._dirty = True

    def _remember(self, group: str, snap: Snap) -> bool:
        bars = self._bars_of.setdefault(group, [])
        key = bucket_5(datetime.now())
        bar = {
            "t": key,
            "dp": snap.distance_product,
            "ds": snap.distance_sector,
            "products": snap.products,
            "sectors": snap.sectors,
        }
        closed = bool(bars) and bars[-1].get("t") != key
        if bars and bars[-1].get("t") == key:
            bars[-1] = bar
        else:
            bars.append(bar)
            self._trim_bars(bars)
        if group == self._group:
            self._bars = bars
        return closed

    def _trim_bars(self, bars: list[dict] | None = None) -> None:
        target = self._bars if bars is None else bars
        cutoff = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d")
        kept = [bar for bar in target if str(bar.get("t") or "")[:10] >= cutoff]
        if len(kept) > 2500:
            kept = kept[-2500:]
        # Slice so this group's list stays the one stored on _bars_of.
        target[:] = kept

    def _worker(self) -> None:
        while not self._stop.is_set():
            wait = 30 * 60
            try:
                model = fetch_model()
                save_model(model)
                self._inbox.put(("model", model))
            except Exception as exc:
                LOG.warning("mcr model: %s", exc)
                self._inbox.put(("model_error", str(exc)))
                wait = 60
            disk = load_histories()
            # RX first: that is the book people compare with 全部.
            for group in ("rx", "all", "rc"):
                if self._stop.is_set():
                    return
                try:
                    payload = _get_json(history_url(group), 180)
                    if not payload.get("ok"):
                        raise RuntimeError(payload.get("error") or "history failed")
                    history = parse_history(payload)
                    if not history.dates:
                        raise RuntimeError("history was empty")
                    disk[group] = history
                    save_histories(disk)
                    self._inbox.put(("history", (group, history)))
                    LOG.info(
                        "mcr history %s %s to %s (%s)",
                        group, history.dates[0], history.dates[-1], len(history.dates),
                    )
                except Exception as exc:
                    LOG.warning("mcr history %s: %s", group, exc)
                    self._inbox.put(("history_error", (group, str(exc))))
                    wait = min(wait, 120)
            if self._stop.wait(wait):
                return

    def _drain(self) -> None:
        if self._stop.is_set() or not self.winfo_exists():
            return
        try:
            while True:
                kind, payload = self._inbox.get_nowait()
                if kind == "model":
                    self.model = payload
                    self._model_error = ""
                    self._dirty = True
                elif kind == "model_error" and not self.model.ready:
                    self._model_error = payload
                    self._dirty = True
                elif kind == "history":
                    group, history = payload
                    self._histories[group] = history
                    if group == "all":
                        self._history = history
                    self._history_errors.pop(group, None)
                    self._history_error = ""
                    self._dirty = True
                elif kind == "history_error":
                    group, message = payload
                    held = self._histories.get(group) or History()
                    if not held.dates:
                        self._history_errors[group] = message
                        self._history_error = message
                        self._dirty = True
        except queue.Empty:
            pass
        if self._dirty and self.winfo_ismapped():
            self._paint()
        self.after(400, self._drain)

    def _daily(self) -> History:
        history = self._histories.get(self._group) or History()
        return group_daily(self._group, history, self._day, self._live)

    def _status_text(self) -> str:
        parts = []
        if self._group in ("rc", "rx"):
            parts.append(self._group.upper())
        if not self._ready and not self._have_live:
            parts.append("正在读取融航内存")
        elif self._flat and self._live is None:
            parts.append("暂无期货持仓")
        elif self._have_live:
            parts.append("内存 " + time.strftime("%H:%M:%S"))
        if self.model.ready:
            parts.append(f"波动{self.model.vol_days}日 · 相关{self.model.corr_days}日 · 模型 {self.model.as_of or '—'}")
        elif self._model_error:
            parts.append("波动模型暂不可用")
        else:
            parts.append("正在读取波动模型")
        history = self._histories.get(self._group) or History()
        if history.dates:
            parts.append(f"日频 {history.dates[0]} 至 {history.dates[-1]}")
        elif self._history_errors.get(self._group):
            parts.append("日频历史暂不可用")
        else:
            parts.append("正在读取日频历史")
        parts.append(f"5分钟 {len(self._bars)} 点" if self._bars else "5分钟从这一笔开始记")
        return " · ".join(parts)

    def _paint(self, force: bool = False) -> None:
        self._dirty = False
        try:
            self._status.configure(text=self._status_text())
        except tk.TclError:
            return
        daily = self._daily()
        minutes = history_from_bars(self._bars)
        many_days = len({bar.get("t", "")[:10] for bar in self._bars}) > 1
        day_empty = "正在读取日频历史…"
        minute_empty = "打开后开始记录，每 5 分钟一个点"
        views = {
            "day_products": (daily, "product", day_empty),
            "min_products": (minutes, "product", minute_empty),
            "day_sectors": (daily, "sector", day_empty),
            "min_sectors": (minutes, "sector", minute_empty),
        }
        prefix = "" if self._group == "all" else self._group.upper() + " · "
        for key, (view, kind, empty) in views.items():
            signature = (
                self._group,
                tuple(view.dates),
                tuple(sorted((code, tuple(values)) for code, values in view.products.items())),
                tuple(sorted((name, tuple(values)) for name, values in view.sectors.items())),
                id(self.palette),
            )
            if not force and self._shown.get(key) == signature:
                continue
            self._shown[key] = signature
            if kind == "sector":
                series = sector_lines(view, self.palette) if view.dates else []
            else:
                series = product_lines(view, self.palette) if view.dates else []
            ticks = [_day_tick(day) if key.startswith("day") else _bar_tick(day, many_days) for day in view.dates]
            self._charts[key].show(prefix + self._titles_of[key], list(view.dates), ticks, series, "pct", False, empty)


def check() -> None:
    model = RiskModel()
    model.sigma = {"AP": 0.02, "CU": 0.015, "M": 0.01}
    model.pairs[("AP", "CU")] = 0.3
    model.pairs[("AP", "M")] = 0.1
    model.pairs[("CU", "M")] = 0.2
    model.ready = True
    book = [
        {"prod": "AP", "mv": 5_000_000, "lots": 100},
        {"prod": "CU", "mv": -2_000_000, "lots": -40},
        {"prod": "M", "mv": 1_000_000, "lots": 80},
    ]
    snap = snapshot(book, model)
    assert snap is not None
    assert abs(sum(snap.products.values()) - 100) < 0.25
    assert abs(sum(snap.sectors.values()) - 100) < 0.25
    assert snap.distance_product == _round1(PRODUCT_SOFT - snap.max_product)
    assert snap.distance_sector == _round1(SECTOR_SOFT - snap.max_sector)
    base = History(
        ["2026-12-11", "2026-12-12"],
        {"AP": [10.0, 20.0], "CU": [5.0, 6.0]},
        [20.0, 10.0],
        [40.0, 30.0],
        {"生鲜": [10.0, 20.0], "有色": [5.0, 6.0]},
    )
    live = with_live(base, "2026-12-14", snap)
    assert live.dates == ["2026-12-11", "2026-12-12", "2026-12-14"]
    assert live.products["AP"][0] == 10.0
    assert live.products["AP"][-1] == snap.products["AP"]
    assert live.products["CU"][-1] == snap.products["CU"]
    assert "M" in live.products and live.products["M"][0] == 0.0
    assert live.sectors["生鲜"][0] == 10.0
    assert live.sectors["生鲜"][-1] == snap.sectors["生鲜"]
    assert live.sectors["农产"][0] == 0.0
    again = with_live(live, "2026-12-14", snap)
    assert len(again.dates) == 3
    assert trading_day(datetime(2026, 12, 14, 10, 0)) == "2026-12-14"
    assert trading_day(datetime(2026, 12, 14, 21, 30)) == "2026-12-15"
    assert trading_day(datetime(2026, 12, 11, 21, 5)) == "2026-12-14"
    assert trading_day(datetime(2026, 12, 15, 1, 0)) == "2026-12-15"
    assert bucket_5(datetime(2026, 12, 14, 10, 7, 40)) == "2026-12-14 10:05"
    parsed = parse_history({
        "dates": ["2025-08-01", "2025-08-06", "2025-08-07"],
        "distanceProduct": [1, 2, 3],
        "distanceSector": [4, 5, 6],
        "productData": {"AP": [9, 8, 7]},
        "sectorData": {"生鲜": [9, 8, 7], "有色": [1, 2, 3]},
    })
    assert parsed.dates == ["2025-08-06", "2025-08-07"]
    assert parsed.products["AP"] == [8.0, 7.0]
    assert parsed.sectors["生鲜"] == [8.0, 7.0]
    assert parsed.sectors["有色"] == [2.0, 3.0]
    assert parsed.distance_product == [2.0, 3.0]
    derived = parse_history({
        "dates": ["2025-08-06", "2025-08-07"],
        "distanceProduct": [2, 3],
        "distanceSector": [5, 6],
        "productData": {"AP": [40, 10], "CU": [10, 30]},
    })
    assert derived.sectors["生鲜"] == [40.0, 10.0]
    assert derived.sectors["有色"] == [10.0, 30.0]
    kept = report_positions([
        {"account": "a", "broker": "", "instrument": "ap605"},
        {"account": "GUOXIN01", "broker": "", "instrument": "cu2601"},
        {"account": "b", "broker": "国信期货", "instrument": "m2605"},
        {"account": DROP_ACCOUNT, "broker": "", "instrument": "rb2605"},
        {"account": "c", "broker": "", "instrument": "SP a2501&a2505"},
    ])
    assert [row["instrument"] for row in kept] == ["ap605"]
    bars = history_from_bars([
        {"t": "2026-12-14 10:00", "dp": 1, "ds": 2, "products": {"AP": 40}},
        {"t": "2026-12-14 10:05", "dp": 3, "ds": 4, "products": {"CU": 10}},
    ])
    assert bars.products["AP"] == [40.0, 0.0]
    assert bars.products["CU"] == [0.0, 10.0]
    assert bars.sectors["生鲜"] == [40.0, 0.0]
    assert bars.sectors["有色"] == [0.0, 10.0]
    assert bars.distance_sector == [2.0, 4.0]
    stored = history_from_bars([
        {"t": "2026-12-14 10:00", "dp": 1, "ds": 2, "products": {"AP": 40}, "sectors": {"生鲜": 40}},
        {"t": "2026-12-14 10:05", "dp": 3, "ds": 4, "products": {"CU": 10}, "sectors": {"有色": 10}},
    ])
    assert stored.sectors["生鲜"] == [40.0, 0.0]
    assert stored.sectors["有色"] == [0.0, 10.0]
    scoped = group_daily("rx", base, "2026-12-14", snap)
    assert scoped.dates[0] == "2026-12-11" and scoped.dates[-1] == "2026-12-14"
    assert scoped.products["AP"][0] == 10.0
    assert scoped.products["AP"][-1] == snap.products["AP"]
    whole = group_daily("all", base, "2026-12-14", snap)
    assert whole.dates == scoped.dates
    assert group_daily("rc", History(), "", None).dates == []
    assert history_url("rx").endswith("&book=rx")
    assert history_url("all") == HISTORY_URL
    assert [row["account"] for row in scope_rows(
        [{"account": "rx330"}, {"account": "RC01"}, {"account": "rx000"}], "rx",
    )] == ["rx330", "rx000"]
    quiet = History(
        ["2026-12-15"],
        {"MA": [21.48], "AP": [18.99], "P": [11.96], "CU": [2.81]},
        [8.5],
        [1.5],
        {"能源化工": [48.5], "生鲜": [22.44], "农产": [18.9], "有色": [4.34]},
    )
    palette = {"BG": "#ffffff"}
    named = [series.name for series in product_lines(quiet, palette) if series.peak]
    assert named == [_prod_label("MA"), _prod_label("AP"), _prod_label("P")]
    faded = [series for series in product_lines(quiet, palette) if series.legend == REST]
    assert len(faded) == 1 and faded[0].name == _prod_label("CU") and not faded[0].dot
    sectors = [series.name for series in sector_lines(quiet, palette) if series.peak]
    assert sectors == ["能源化工", "生鲜", "农产"]
    loud = History(["2026-12-15"], {"M": [51.0], "CU": [3.0]}, [0.0], [0.0], {"农产": [64.0]})
    loud_names = [series.name for series in product_lines(loud, palette) if series.peak]
    assert loud_names == [_prod_label("M")]
