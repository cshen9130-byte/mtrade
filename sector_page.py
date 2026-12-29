"""母层观测 · 板块持仓.

The same four readings as the risk report's 板块持仓分析, recomputed from
the Ronghang book on each scan.

多头市值 is the sum of buy notionals in the sector. 空头市值 is the sum of
sell notionals, shown positive. 直接轧差 is long minus short. The total row
adds the absolute nets, it does not net the sectors again. Every ratio is
that amount over the product's cumulative capital, so the rows can add up
past 100%.

相关轧差 nets each product first, then folds the product nets with the
252-day correlation. The sign follows whichever side, long or short, has
the larger absolute marginal variance. 风险贡献 is that same marginal
variance, absolute values added inside the sector, divided by the book.
持仓波动 is the annualised volatility of an absolute-market-value weighted
basket, using the VaR model's 20-day vol and 252-day correlation. 市场波动
is the sector index, 20-day vol times √252, and does not depend on the book.

Futures only. 国信, the dropped account, and spread instruments stay out,
the same cut as the risk-report series. Options stay out.
"""

from __future__ import annotations

import logging
import math
import queue
import threading
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass, field

from mcr_page import report_positions
from var_page import (
    PROD_NAMES,
    PROD_SECTOR,
    RiskModel,
    _get_json,
    _signed_position,
    fetch_model,
    js_round,
    load_cached_model,
    marginal_abs,
    save_model,
)

LOG = logging.getLogger("sector_page")

MKT_URL = "https://8.154.33.143/ma/api/futures/sector-market-vol"
YEAR = math.sqrt(252.0)
DUST = 1000

SECTOR_ORDER = ["农产", "生鲜", "贵金属", "有色", "新能源", "黑色", "能源化工", "航运", "股指", "国债", "其他"]
LONG_COLOR = "#dc2626"
SHORT_COLOR = "#3b82f6"
NET_LONG = "#f97316"
NET_SHORT = "#3b82f6"

COLUMNS = (
    ("sector", 72),
    ("long_mv", 118),
    ("long_pct", 72),
    ("short_mv", 118),
    ("short_pct", 72),
    ("net", 124),
    ("net_pct", 80),
    ("mkt", 88),
    ("hold", 80),
    ("risk", 80),
)


@dataclass
class Holding:
    instrument: str
    product: str
    side: str
    lots: float = 0.0
    mv: float = 0.0
    pnl: float = 0.0


@dataclass
class AccountLine:
    account: str
    pnl: float = 0.0
    long_mv: float = 0.0
    short_mv: float = 0.0
    holdings: list[Holding] = field(default_factory=list)


@dataclass
class SectorLine:
    sector: str
    code: str = ""
    long_mv: float = 0.0
    short_mv: float = 0.0
    long_pnl: float = 0.0
    short_pnl: float = 0.0
    products: dict[str, float] = field(default_factory=dict)
    accounts: dict[str, AccountLine] = field(default_factory=dict)
    direct: float = 0.0
    corr: float | None = None
    market: float | None = None
    hold: float | None = None
    avg: float | None = None
    risk: float | None = None

    @property
    def pnl(self) -> float:
        return self.long_pnl + self.short_pnl


@dataclass
class BookView:
    sectors: list[SectorLine]
    capital: float
    ready: bool


def _ratio(value: float, capital: float) -> float | None:
    if capital <= 0:
        return None
    return value / capital * 100.0


def _money(value: float) -> str:
    return f"{js_round(value):,}"


def _pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}%"


def _coeff(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"


def _wan(value: float) -> str:
    text = f"{value / 10000.0:.1f}"
    if text == "-0.0":
        text = "0.0"
    return text + "万"


def _sector_of(product: str) -> str:
    return PROD_SECTOR.get(product, "其他")


def _kept_products(line: SectorLine) -> list[tuple[str, int]]:
    kept = []
    for product, mv in line.products.items():
        rounded = js_round(mv)
        if abs(rounded) > DUST:
            kept.append((product, rounded))
    kept.sort(key=lambda item: item[0])
    return kept


def collect(positions: list[dict]) -> list[SectorLine]:
    """Gross long, gross short, day pnl and per-account pieces, by sector."""
    found: dict[str, SectorLine] = {}
    for row in report_positions(positions):
        signed = _signed_position(row)
        if signed is None:
            continue
        product, mv, _lots = signed
        pnl = float(row.get("day_pnl") or 0.0)
        if not mv and not pnl:
            continue
        sector = _sector_of(product)
        line = found.get(sector)
        if line is None:
            line = SectorLine(sector)
            found[sector] = line
        side = row.get("side")
        is_long = side == "买" or (side != "卖" and mv > 0)
        if is_long:
            line.long_mv += max(mv, 0.0)
            line.long_pnl += pnl
        else:
            line.short_mv += abs(mv)
            line.short_pnl += pnl
        line.products[product] = line.products.get(product, 0.0) + mv
        account = str(row.get("account") or "").strip() or "—"
        piece = line.accounts.get(account)
        if piece is None:
            piece = AccountLine(account)
            line.accounts[account] = piece
        piece.pnl += pnl
        if is_long:
            piece.long_mv += max(mv, 0.0)
        else:
            piece.short_mv += abs(mv)
        _add_holding(piece, str(row.get("instrument") or product), product, is_long, abs(_lots), abs(mv), pnl)
    lines = list(found.values())
    for line in lines:
        line.direct = line.long_mv - line.short_mv
        for piece in line.accounts.values():
            piece.holdings.sort(key=lambda item: (-abs(item.mv), item.instrument, item.side))
    lines.sort(key=lambda line: SECTOR_ORDER.index(line.sector) if line.sector in SECTOR_ORDER else 99)
    return lines


def _add_holding(piece: AccountLine, instrument: str, product: str, is_long: bool, lots: float, mv: float, pnl: float) -> None:
    side = "多" if is_long else "空"
    for item in piece.holdings:
        if item.instrument == instrument and item.side == side:
            item.lots += lots
            item.mv += mv
            item.pnl += pnl
            return
    piece.holdings.append(Holding(instrument, product, side, lots, mv, pnl))


def _book_rows(lines: list[SectorLine]) -> list[dict]:
    rows = []
    for line in lines:
        for product, mv in _kept_products(line):
            rows.append({"prod": product, "mv": mv, "sector": line.sector})
    return rows


def _quadratic(products: list[tuple[str, int]], model: RiskModel) -> float:
    total = 0.0
    for left, left_mv in products:
        for right, right_mv in products:
            total += left_mv * right_mv * model.corr(left, right)
    return total


def correlation_net(products: list[tuple[str, int]], weights: dict[str, float], model: RiskModel) -> float | None:
    """Correlation-adjusted net market value of one sector. None when it is empty."""
    if not products or not model.ready:
        return None
    magnitude = math.sqrt(max(_quadratic(products, model), 0.0))
    long_risk = 0.0
    short_risk = 0.0
    net = 0.0
    for product, mv in products:
        weight = abs(weights.get(product, 0.0))
        net += mv
        if mv > 0:
            long_risk += weight
        elif mv < 0:
            short_risk += weight
    gap = long_risk - short_risk
    if abs(gap) > 1e-9:
        sign = 1.0 if gap > 0 else -1.0
    elif net != 0:
        sign = 1.0 if net > 0 else -1.0
    else:
        sign = 1.0
    return sign * magnitude


def holding_vol(products: list[tuple[str, int]], model: RiskModel) -> float | None:
    """Annualised vol of the absolute-market-value weighted basket, in percent."""
    if not model.ready:
        return None
    weights = []
    for product, mv in products:
        sigma = model.sigma.get(product) or 0.0
        if sigma > 0 and mv:
            weights.append((product, abs(mv), sigma))
    gross = sum(weight for _product, weight, _sigma in weights)
    if gross <= 0:
        return None
    variance = 0.0
    for left, left_w, left_sigma in weights:
        for right, right_w, right_sigma in weights:
            variance += (left_w / gross) * (right_w / gross) * left_sigma * right_sigma * model.corr(left, right)
    if variance < 0:
        variance = 0.0
    return math.sqrt(variance) * YEAR * 100.0


def average_corr(products: list[tuple[str, int]], model: RiskModel) -> float | None:
    """|MV|-weighted mean pairwise correlation. None when a pair does not exist."""
    if not model.ready or len(products) < 2:
        return None
    weighted = 0.0
    mass = 0.0
    for index, (left, left_mv) in enumerate(products):
        for right, right_mv in products[index + 1:]:
            pair = abs(left_mv) * abs(right_mv)
            if pair <= 0:
                continue
            weighted += pair * model.corr(left, right)
            mass += pair
    if mass <= 0:
        return None
    return weighted / mass


def _product_label(code: str) -> str:
    name = PROD_NAMES.get(code, "")
    return f"{code} {name}".strip() if name else code


def collect_products(positions: list[dict]) -> list[SectorLine]:
    """Same gross long, short, pnl and accounts as a sector, keyed by product."""
    found: dict[str, SectorLine] = {}
    for row in report_positions(positions):
        signed = _signed_position(row)
        if signed is None:
            continue
        product, mv, lots = signed
        pnl = float(row.get("day_pnl") or 0.0)
        if not mv and not pnl:
            continue
        line = found.get(product)
        if line is None:
            line = SectorLine(_product_label(product), code=product)
            found[product] = line
        side = row.get("side")
        is_long = side == "买" or (side != "卖" and mv > 0)
        if is_long:
            line.long_mv += max(mv, 0.0)
            line.long_pnl += pnl
        else:
            line.short_mv += abs(mv)
            line.short_pnl += pnl
        line.products[product] = line.products.get(product, 0.0) + mv
        account = str(row.get("account") or "").strip() or "—"
        piece = line.accounts.get(account)
        if piece is None:
            piece = AccountLine(account)
            line.accounts[account] = piece
        piece.pnl += pnl
        if is_long:
            piece.long_mv += max(mv, 0.0)
        else:
            piece.short_mv += abs(mv)
        _add_holding(piece, str(row.get("instrument") or product), product, is_long, abs(lots), abs(mv), pnl)
    lines = list(found.values())
    for line in lines:
        line.direct = line.long_mv - line.short_mv
        for piece in line.accounts.values():
            piece.holdings.sort(key=lambda item: (-abs(item.mv), item.instrument, item.side))
    return lines


def build_product_view(positions: list[dict], model: RiskModel, limit: int = 10) -> BookView:
    """Top products by risk contribution. Shares are of the whole futures book."""
    lines = collect_products(positions)
    capital = float(model.net_capital or 0.0)
    rows = []
    for line in lines:
        for product, mv in _kept_products(line):
            rows.append({"prod": product, "mv": mv, "sector": line.sector})
    weights: dict[str, float] = {}
    if rows and model.ready:
        raw = marginal_abs(rows, model)
        total = math.fsum(raw)
        if total > 0:
            for row, weight in zip(rows, raw):
                weights[row["prod"]] = weight / total * 100.0
    kept = []
    for line in lines:
        products = _kept_products(line)
        if model.ready:
            line.corr = correlation_net(products, weights, model)
            line.hold = holding_vol(products, model)
            sigma = model.sigma.get(line.code) or 0.0
            line.market = sigma * YEAR * 100.0 if sigma > 0 else None
            line.risk = weights.get(line.code, 0.0) if weights else None
        if abs(line.long_mv) < 0.5 and abs(line.short_mv) < 0.5 and abs(line.pnl) < 0.5 and not line.risk:
            continue
        kept.append(line)

    def rank(line: SectorLine):
        gross = abs(line.long_mv) + abs(line.short_mv)
        if line.risk:
            return (0, -line.risk, -gross, line.code)
        return (1, -gross, line.code)

    kept.sort(key=rank)
    return BookView(kept[:limit], capital, bool(model.ready))


def build_view(positions: list[dict], model: RiskModel, market: dict[str, float]) -> BookView:
    lines = collect(positions)
    capital = float(model.net_capital or 0.0)
    rows = _book_rows(lines) if model.ready else []
    weights: dict[str, float] = {}
    if rows:
        raw = marginal_abs(rows, model)
        total = math.fsum(raw)
        if total > 0:
            for row, weight in zip(rows, raw):
                weights[row["prod"]] = weight / total * 100.0
    by_sector: dict[str, list[tuple[str, int]]] = {}
    risk: dict[str, float] = {}
    for row in rows:
        by_sector.setdefault(row["sector"], []).append((row["prod"], row["mv"]))
        if row["prod"] in weights:
            risk[row["sector"]] = risk.get(row["sector"], 0.0) + weights[row["prod"]]
    kept = []
    for line in lines:
        products = by_sector.get(line.sector, [])
        line.market = market.get(line.sector)
        if model.ready:
            line.corr = correlation_net(products, weights, model)
            line.hold = holding_vol(products, model)
            line.avg = average_corr(products, model)
            line.risk = risk.get(line.sector, 0.0) if weights else None
        if abs(line.long_mv) < 0.5 and abs(line.short_mv) < 0.5 and abs(line.pnl) < 0.5 and not line.risk:
            continue
        kept.append(line)
    return BookView(kept, capital, bool(model.ready))


def market_vol_from_payload(payload: dict) -> tuple[str, dict[str, float]]:
    dates = payload.get("dates") or []
    as_of = str(payload.get("asOf") or (dates[-1] if dates else "") or "")
    found: dict[str, float] = {}
    sector = payload.get("sector") or {}
    if not isinstance(sector, dict):
        return as_of, found
    for name, series in sector.items():
        if not isinstance(series, list):
            continue
        value = None
        for item in reversed(series):
            if item is None:
                continue
            try:
                value = float(item)
            except (TypeError, ValueError):
                continue
            break
        if value is not None:
            found[str(name)] = value
    return as_of, found


def contributing(lines: list[SectorLine], count: int = 3) -> tuple[list[SectorLine], list[SectorLine]]:
    """Top profit sectors and top loss sectors, each with accounts ordered by pnl."""
    profit = sorted((line for line in lines if line.pnl > 0.5), key=lambda line: (-line.pnl, line.sector))[:count]
    loss = sorted((line for line in lines if line.pnl < -0.5), key=lambda line: (line.pnl, line.sector))[:count]
    return profit, loss


def _account_rows(line: SectorLine, loss: bool) -> list[AccountLine]:
    rows = [
        row for row in line.accounts.values()
        if abs(row.pnl) >= 0.5 or abs(row.long_mv) >= 0.5 or abs(row.short_mv) >= 0.5
    ]
    rows.sort(key=lambda row: (row.pnl if loss else -row.pnl, row.account.upper()))
    return rows


def _ticks(low: float, high: float, count: int = 4) -> list[float]:
    if high <= low:
        high = low + 1.0
    span = high - low
    raw = span / max(count, 1)
    if raw <= 0:
        return [low, high]
    mag = 10 ** math.floor(math.log10(raw))
    step = mag
    for factor in (1, 2, 2.5, 5, 10):
        if factor * mag >= raw - 1e-9:
            step = factor * mag
            break
    start = math.floor(low / step) * step
    values = []
    cursor = start
    guard = 0
    while cursor <= high + step * 0.01 and guard < 12:
        if cursor >= low - step * 0.01:
            values.append(cursor)
        cursor += step
        guard += 1
    return values or [low, high]


class BarChart(tk.Canvas):
    def __init__(self, master, palette: dict):
        super().__init__(master, bg=palette["PANEL"], highlightthickness=0, bd=0, height=220)
        self.palette = palette
        self._spec: dict | None = None
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self._title_font = tkfont.Font(family="Microsoft YaHei UI", size=10, weight="bold")
        self.bind("<Configure>", lambda _event: self._render())

    def apply_theme(self, palette: dict) -> None:
        self.palette = palette
        self.configure(bg=palette["PANEL"])
        self._render()

    def show(self, spec: dict) -> None:
        self._spec = spec
        self._render()

    def _render(self) -> None:
        self.delete("all")
        spec = self._spec
        colors = self.palette
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        if spec is None or width < 40 or height < 40:
            return
        title = spec.get("title") or ""
        if title:
            self.create_text(12, 14, text=title, anchor="w", fill=colors["INK"], font=self._title_font)
        legend = spec.get("legend") or []
        cursor = width - 12
        for name, color in reversed(legend):
            text_w = self._font.measure(name)
            cursor -= text_w
            self.create_text(cursor, 14, text=name, anchor="w", fill=colors["MUTED"], font=self._font)
            cursor -= 16
            self.create_rectangle(cursor, 8, cursor + 10, 18, fill=color, outline=color)
            cursor -= 10
        categories = spec.get("categories") or []
        series = spec.get("series") or []
        if not categories or not series:
            self.create_text(width / 2, height / 2, text=spec.get("empty") or "", fill=colors["MUTED"], font=self._font)
            return
        signed = bool(spec.get("signed"))
        values = [float(value or 0.0) for item in series for value in item.get("values") or []]
        if not values:
            return
        top = max(values)
        bottom = min(values) if signed else 0.0
        if top < 0:
            top = 0.0
        if bottom > 0:
            bottom = 0.0
        if abs(top - bottom) < 1e-9:
            top = bottom + 1.0
        pad = (top - bottom) * 0.28
        y_max = top + pad
        y_min = bottom - (pad if signed and bottom < 0 else 0.0)
        left = 56
        right = 12
        plot_top = 40 if title else 28
        categories = spec.get("categories") or []
        slot_guess = (width - left - right) / max(len(categories), 1)
        widest = max((self._font.measure(name) for name in categories), default=0)
        plot_bottom = height - (52 if widest > slot_guess - 6 else 32)
        if plot_bottom <= plot_top + 10:
            return
        span = y_max - y_min

        def y_of(value: float) -> float:
            return plot_bottom - (value - y_min) / span * (plot_bottom - plot_top)

        for tick in _ticks(bottom, top):
            y = y_of(tick)
            if y < plot_top - 1 or y > plot_bottom + 1:
                continue
            self.create_line(left, y, width - right, y, fill=colors["LINE"])
            label = spec["axis"](tick)
            self.create_text(left - 6, y, text=label, anchor="e", fill=colors["MUTED"], font=self._font)
        zero = y_of(0.0)
        self.create_line(left, zero, width - right, zero, fill=colors["MUTED"])
        count = len(categories)
        slot = (width - left - right) / max(count, 1)
        bars = max(len(series), 1)
        bar_w = min(slot * 0.72 / bars, 28)
        widest = max((self._font.measure(name) for name in categories), default=0)
        rotate = widest > slot - 6
        label_jobs: list[tuple[float, float, float, str]] = []
        for index, name in enumerate(categories):
            center = left + slot * (index + 0.5)
            origin = center - bar_w * bars / 2
            for series_index, item in enumerate(series):
                raw = item["values"][index] if index < len(item["values"]) else 0.0
                value = float(raw or 0.0)
                color = item["color"]
                if isinstance(color, list):
                    color = color[index] if index < len(color) else LONG_COLOR
                x0 = origin + series_index * bar_w
                y = y_of(value)
                self.create_rectangle(x0 + 1, min(y, zero), x0 + bar_w - 2, max(y, zero), fill=color, outline=color)
                label = ""
                labels = item.get("labels")
                if labels and index < len(labels):
                    label = labels[index]
                if label and abs(y - zero) > 12:
                    label_jobs.append((x0 + bar_w / 2, y, value, label))
            if rotate:
                self.create_text(center, plot_bottom + 8, text=name, anchor="e", angle=35, fill=colors["MUTED"], font=self._font)
            else:
                self.create_text(center, height - 16, text=name, anchor="n", fill=colors["MUTED"], font=self._font)
        placed: list[tuple[float, float, float]] = []
        label_jobs.sort(key=lambda item: item[1] if item[2] >= 0 else -item[1])
        for x, y, value, label in label_jobs:
            width = self._font.measure(label)
            anchor_y = y - 2 if value >= 0 else y + 2
            guard = 0
            while guard < 8 and any(abs(px - x) < (pw + width) / 2 + 2 and abs(py - anchor_y) < 12 for px, py, pw in placed):
                anchor_y += -12 if value >= 0 else 12
                guard += 1
            if value >= 0:
                anchor_y = max(anchor_y, plot_top + 10)
            self.create_text(x, anchor_y, text=label, anchor="s" if value >= 0 else "n", fill=colors["INK"], font=self._font)
            placed.append((x, anchor_y, width))


class SectorPage(tk.Frame):
    def __init__(self, master, palette: dict, start_network: bool = True, kind: str = "sector"):
        super().__init__(master, bg=palette["BG"])
        self._kind = "product" if kind == "product" else "sector"
        self.palette = dict(palette)
        self.model = load_cached_model() or RiskModel()
        self._market: dict[str, float] = {}
        self._market_as_of = ""
        self._market_error = ""
        self._model_error = ""
        self._positions: list[dict] = []
        self._ready = False
        self._group = "all"
        self._net_mode = "direct"
        self._vol_mode = "market"
        self._pnl_mode = "total"
        self._sort = ("risk", True) if self._kind == "product" else ("long_mv", True)
        self._view: BookView | None = None
        self._signature: tuple | None = None
        self._inbox: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self._small = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self._head_font = tkfont.Font(family="Microsoft YaHei UI", size=9, weight="bold")
        self._title_font = tkfont.Font(family="Microsoft YaHei UI", size=12, weight="bold")
        self._hits: list[tuple[int, int, int, int, str]] = []
        self._account_hits: list[tuple[float, float, str, str]] = []
        self._open_accounts: set[tuple[str, str]] = set()
        self._build()
        if start_network:
            name = "product-model" if self._kind == "product" else "sector-model"
            threading.Thread(target=self._worker, name=name, daemon=True).start()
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
        title = "品种持仓" if self._kind == "product" else "板块持仓"
        if self._kind == "product":
            subtitle = "按风险贡献取前10个品种。买卖市值、轧差、当日盈亏和风险贡献随融航内存变。风险占比是该品种在整本期货里的份额，前10名加起来可以不到100%。总规模仍是整本产品的累计资本。品种波动是模型里的20日波动年化。"
        else:
            subtitle = "买卖市值、轧差、当日盈亏和风险贡献随融航内存变，口径和风险报告的板块持仓一样。总规模是整本产品的累计资本。持仓波动按绝对市值加权，用 20 日波动和 252 日相关。"
        self._title = tk.Label(
            titles, text=title, bg=colors["BAR"], fg=colors["INK"],
            font=self._title_font, anchor="w",
        )
        self._title.pack(anchor="w")
        self._subtitle = tk.Label(
            titles,
            text=subtitle,
            bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 9),
            anchor="w", justify="left", wraplength=980,
        )
        self._subtitle.pack(anchor="w", fill="x")
        self._status = tk.Label(
            titles, text="", bg=colors["BAR"], fg=colors["MUTED"],
            font=("Microsoft YaHei UI", 8), anchor="w", justify="left", wraplength=980,
        )
        self._status.pack(anchor="w", pady=(2, 0), fill="x")

        body = tk.Frame(self, bg=colors["BG"])
        body.pack(fill="both", expand=True, padx=8, pady=8)
        self._body = body
        table = self._card(body)
        table.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        self._table_card = table
        tools = tk.Frame(table, bg=colors["PANEL"])
        tools.pack(fill="x", padx=8, pady=(8, 0))
        self._table_tools = tools
        self._net_chips = self._chips(tools, (("direct", "直接轧差"), ("corr", "相关轧差")), self._net_mode, self._set_net)
        gap = tk.Frame(tools, bg=colors["PANEL"], width=8)
        gap.pack(side="left")
        self._tool_gap = gap
        self._vol_chips = self._chips(tools, (("market", "市场波动"), ("corr", "平均相关")), self._vol_mode, self._set_vol)
        self._capital = tk.Label(tools, text="", bg=colors["PANEL"], fg=colors["MUTED"], font=self._small)
        self._capital.pack(side="right")
        table_wrap = tk.Frame(table, bg=colors["PANEL"])
        table_wrap.pack(fill="both", expand=True, padx=4, pady=(4, 6))
        self._table_wrap = table_wrap
        self._table = tk.Canvas(table_wrap, bg=colors["PANEL"], highlightthickness=0, bd=0, height=80)
        table_y = tk.Scrollbar(table_wrap, orient="vertical", command=self._table.yview)
        table_x = tk.Scrollbar(table_wrap, orient="horizontal", command=self._table.xview)
        self._table.configure(yscrollcommand=table_y.set, xscrollcommand=table_x.set)
        self._table.grid(row=0, column=0, sticky="nsew")
        table_y.grid(row=0, column=1, sticky="ns")
        table_x.grid(row=1, column=0, sticky="ew")
        table_wrap.grid_rowconfigure(0, weight=1)
        table_wrap.grid_columnconfigure(0, weight=1)
        self._table_scroll_y = table_y
        self._table_scroll_x = table_x
        self._table.bind("<Configure>", lambda _event: self._paint_table())
        self._table.bind("<Button-1>", self._click_table)
        self._table.bind("<Enter>", lambda _event: self._table.focus_set())
        self._table.bind("<MouseWheel>", self._wheel_table)

        mv = self._card(body)
        mv.grid(row=0, column=1, sticky="nsew", padx=4, pady=4)
        self._mv_card = mv
        self._mv_chart = BarChart(mv, colors)
        self._mv_chart.pack(fill="both", expand=True)

        pnl = self._card(body)
        pnl.grid(row=1, column=0, sticky="nsew", padx=4, pady=4)
        self._pnl_card = pnl
        pnl_tools = tk.Frame(pnl, bg=colors["PANEL"])
        pnl_tools.pack(fill="x", padx=8, pady=(6, 0))
        self._pnl_tools = pnl_tools
        pnl_title = "品种当日盈亏" if self._kind == "product" else "板块当日盈亏"
        self._pnl_title = tk.Label(
            pnl_tools, text=pnl_title, bg=colors["PANEL"], fg=colors["INK"],
            font=self._head_font, anchor="w",
        )
        self._pnl_title.pack(side="left")
        self._pnl_chips = self._chips(pnl_tools, (("total", "合计"), ("ls", "多空")), self._pnl_mode, self._set_pnl, side="right")
        self._pnl_chart = BarChart(pnl, colors)
        self._pnl_chart.pack(fill="both", expand=True)

        accounts = self._card(body)
        accounts.grid(row=1, column=1, sticky="nsew", padx=4, pady=4)
        self._account_card = accounts
        cap = tk.Frame(accounts, bg=colors["PANEL"])
        cap.pack(fill="x", padx=10, pady=(8, 0))
        self._account_cap = cap
        self._account_title = tk.Label(
            cap, text="盈亏贡献账户", bg=colors["PANEL"], fg=colors["INK"],
            font=self._head_font, anchor="w",
        )
        self._account_title.pack(anchor="w")
        note = "盈利前三和亏损前三。点账户展开它在该品种的持仓，随融航内存变" if self._kind == "product" else "盈利前三和亏损前三。点账户展开它在该板块的持仓，随融航内存变"
        self._account_note = tk.Label(
            cap, text=note,
            bg=colors["PANEL"], fg=colors["MUTED"], font=self._small, anchor="w", justify="left",
        )
        self._account_note.pack(anchor="w", fill="x")
        wrap = tk.Frame(accounts, bg=colors["PANEL"])
        wrap.pack(fill="both", expand=True, padx=4, pady=(2, 6))
        self._account_wrap = wrap
        self._accounts = tk.Canvas(wrap, bg=colors["PANEL"], highlightthickness=0, bd=0, height=80)
        scroll = tk.Scrollbar(wrap, orient="vertical", command=self._accounts.yview)
        self._accounts.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self._accounts.pack(side="left", fill="both", expand=True)
        self._account_scroll = scroll
        self._accounts.bind("<Configure>", lambda _event: self._paint_accounts())
        self._accounts.bind("<Enter>", lambda _event: self._accounts.focus_set())
        self._accounts.bind("<MouseWheel>", self._wheel)
        self._accounts.bind("<Button-1>", self._click_account)
        self._accounts.bind("<Motion>", self._hover_account)
        self._accounts.bind("<Leave>", lambda _event: self._accounts.configure(cursor=""))
        self._cards = [table, mv, pnl, accounts]
        body.grid_rowconfigure(0, weight=1, uniform="sector-row")
        body.grid_rowconfigure(1, weight=1, uniform="sector-row")
        body.grid_columnconfigure(0, weight=1, uniform="sector-col")
        body.grid_columnconfigure(1, weight=1, uniform="sector-col")
        self.bind("<Configure>", self._wrap)

    def _card(self, master) -> tk.Frame:
        colors = self.palette
        return tk.Frame(master, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"], bd=0)

    def _chips(self, master, choices: tuple[tuple[str, str], ...], current: str, command, side: str = "left") -> list[tuple[str, tk.Label]]:
        colors = self.palette
        chips = []
        ordered = list(reversed(choices)) if side == "right" else list(choices)
        for key, text in ordered:
            selected = key == current
            label = tk.Label(
                master, text=text, bg=colors["PICK"] if selected else colors["FIELD"],
                fg=colors["INK"] if selected else colors["MUTED"],
                font=self._small, padx=8, pady=2, cursor="hand2",
            )
            label.pack(side=side, padx=(0, 4))
            label.bind("<Button-1>", lambda _event, name=key: command(name))
            chips.append((key, label))
        return chips

    def _paint_chips(self, chips: list[tuple[str, tk.Label]], current: str) -> None:
        colors = self.palette
        for key, label in chips:
            selected = key == current
            label.configure(
                bg=colors["PICK"] if selected else colors["FIELD"],
                fg=colors["INK"] if selected else colors["MUTED"],
            )

    def _set_net(self, mode: str) -> None:
        if mode == self._net_mode:
            return
        self._net_mode = mode
        self._paint_chips(self._net_chips, mode)
        self._signature = None
        self._paint()

    def _set_vol(self, mode: str) -> None:
        if mode == self._vol_mode:
            return
        self._vol_mode = mode
        self._paint_chips(self._vol_chips, mode)
        self._signature = None
        self._paint()

    def _set_pnl(self, mode: str) -> None:
        if mode == self._pnl_mode:
            return
        self._pnl_mode = mode
        self._paint_chips(self._pnl_chips, mode)
        self._signature = None
        self._paint()

    def _wrap(self, _event=None) -> None:
        width = max(self.winfo_width() - 48, 240)
        self._subtitle.configure(wraplength=width)
        self._status.configure(wraplength=width)
        self._account_note.configure(wraplength=max(width // 2 - 36, 160))

    def _wheel(self, event) -> None:
        self._accounts.yview_scroll(int(-event.delta / 120), "units")

    def _wheel_table(self, event) -> None:
        if event.state & 0x1:
            self._table.xview_scroll(int(-event.delta / 120), "units")
        else:
            self._table.yview_scroll(int(-event.delta / 120), "units")

    def notify_shown(self) -> None:
        self._signature = None
        self.after(50, self._wrap)
        self.after(80, self._paint)

    def shutdown(self) -> None:
        self._stop.set()

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        colors = self.palette
        self.configure(bg=colors["BG"])
        self._head.configure(bg=colors["BAR"])
        self._strip.configure(bg=colors["TEAL"])
        self._titles.configure(bg=colors["BAR"])
        self._title.configure(bg=colors["BAR"], fg=colors["INK"])
        self._subtitle.configure(bg=colors["BAR"], fg=colors["MUTED"])
        self._status.configure(bg=colors["BAR"], fg=colors["MUTED"])
        self._body.configure(bg=colors["BG"])
        for card in self._cards:
            card.configure(bg=colors["PANEL"], highlightbackground=colors["LINE"])
        for frame in (self._table_tools, self._tool_gap, self._table_wrap, self._pnl_tools, self._account_cap, self._account_wrap):
            frame.configure(bg=colors["PANEL"])
        self._capital.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        self._pnl_title.configure(bg=colors["PANEL"], fg=colors["INK"])
        self._account_title.configure(bg=colors["PANEL"], fg=colors["INK"])
        self._account_note.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        self._table.configure(bg=colors["PANEL"])
        self._accounts.configure(bg=colors["PANEL"])
        self._paint_chips(self._net_chips, self._net_mode)
        self._paint_chips(self._vol_chips, self._vol_mode)
        self._paint_chips(self._pnl_chips, self._pnl_mode)
        self._mv_chart.apply_theme(colors)
        self._pnl_chart.apply_theme(colors)
        self._signature = None
        self._paint()

    def feed(self, positions: list[dict], ready: bool = False, group: str = "all") -> None:
        self._positions = positions
        self._ready = ready
        group = group if group in ("rc", "rx") else "all"
        self._group = group
        self._view = self._make_view()
        if self.winfo_ismapped():
            self._paint()

    def _make_view(self) -> BookView:
        if self._kind == "product":
            return build_product_view(self._positions, self.model)
        return build_view(self._positions, self.model, self._market)

    def _worker(self) -> None:
        while not self._stop.is_set():
            wait = 30 * 60
            try:
                model = fetch_model()
                save_model(model)
                self._inbox.put(("model", model))
            except Exception as exc:
                LOG.warning("sector model: %s", exc)
                self._inbox.put(("model_error", str(exc)))
                wait = 60
            if self._kind == "sector":
                try:
                    payload = _get_json(MKT_URL, 40)
                    if not payload.get("ok"):
                        raise RuntimeError(payload.get("error") or "sector market vol failed")
                    self._inbox.put(("market", market_vol_from_payload(payload)))
                except Exception as exc:
                    LOG.warning("sector market vol: %s", exc)
                    self._inbox.put(("market_error", str(exc)))
                    wait = min(wait, 120)
            if self._stop.wait(wait):
                return

    def _drain(self) -> None:
        if self._stop.is_set() or not self.winfo_exists():
            return
        changed = False
        try:
            while True:
                kind, payload = self._inbox.get_nowait()
                if kind == "model":
                    self.model = payload
                    self._model_error = ""
                    changed = True
                elif kind == "model_error" and not self.model.ready:
                    self._model_error = payload
                    changed = True
                elif kind == "market":
                    as_of, found = payload
                    self._market_as_of = as_of
                    self._market = found
                    self._market_error = ""
                    changed = True
                elif kind == "market_error" and not self._market:
                    self._market_error = payload
                    changed = True
        except queue.Empty:
            pass
        if changed:
            self._view = self._make_view()
            self._signature = None
            if self.winfo_ismapped():
                self._paint()
        self.after(400, self._drain)

    def _ordered(self) -> list[SectorLine]:
        view = self._view
        if view is None:
            return []
        key, desc = self._sort
        net_mode = self._net_mode
        vol_mode = self._vol_mode

        def value(line: SectorLine):
            if key == "sector":
                return line.sector
            if key == "long_mv":
                return line.long_mv
            if key == "long_pct":
                return _ratio(line.long_mv, view.capital)
            if key == "short_mv":
                return line.short_mv
            if key == "short_pct":
                return _ratio(line.short_mv, view.capital)
            if key == "net":
                return line.corr if net_mode == "corr" else line.direct
            if key == "net_pct":
                raw = line.corr if net_mode == "corr" else line.direct
                if raw is None or view.capital <= 0:
                    return None
                return abs(raw) / view.capital * 100.0
            if key == "mkt":
                return line.avg if vol_mode == "corr" else line.market
            if key == "hold":
                return line.hold
            if key == "risk":
                return line.risk
            return line.long_mv

        if key == "sector":
            return sorted(view.sectors, key=lambda line: line.sector, reverse=desc)

        def sort_key(line: SectorLine):
            item = value(line)
            missing = item is None
            number = float(item or 0.0)
            return (1 if missing else 0, -number if desc else number)

        return sorted(view.sectors, key=sort_key)

    def _paint(self) -> None:
        view = self._view
        if view is None:
            view = BookView([], 0.0, self.model.ready)
            self._view = view
        ordered = self._ordered()
        signature = (
            self._group,
            self._net_mode,
            self._vol_mode,
            self._pnl_mode,
            self._sort,
            id(self.palette),
            js_round(view.capital),
            tuple(sorted(self._open_accounts)),
            tuple(self._line_key(line) for line in ordered),
        )
        self._paint_status(view)
        if signature == self._signature:
            return
        self._signature = signature
        self._paint_table(ordered, view)
        self._paint_mv(view)
        self._paint_pnl(view)
        self._paint_accounts(view)

    def _line_key(self, line: SectorLine) -> tuple:
        return (
            line.sector,
            js_round(line.long_mv),
            js_round(line.short_mv),
            js_round(line.direct),
            None if line.corr is None else js_round(line.corr),
            None if line.market is None else round(line.market, 1),
            None if line.hold is None else round(line.hold, 1),
            None if line.avg is None else round(line.avg, 2),
            None if line.risk is None else round(line.risk, 1),
            js_round(line.pnl),
            js_round(line.long_pnl),
            js_round(line.short_pnl),
            tuple(
                (
                    row.account,
                    js_round(row.pnl),
                    js_round(row.long_mv),
                    js_round(row.short_mv),
                    tuple(
                        (item.instrument, item.side, js_round(item.lots), js_round(item.mv), js_round(item.pnl))
                        for item in row.holdings
                    ),
                )
                for row in _account_rows(line, line.pnl < 0)
            ),
        )

    def _paint_status(self, view: BookView) -> None:
        parts = []
        if self._group in ("rc", "rx"):
            parts.append(f"{self._group.upper()} 账户，总规模仍是整本产品")
        if view.capital > 0:
            parts.append(f"总规模 {_money(view.capital)}")
        elif self.model.ready:
            parts.append("总规模还没有读到")
        if self.model.ready:
            parts.append(f"波动{self.model.vol_days}日 · 相关{self.model.corr_days}日 · 模型 {self.model.as_of or '—'}")
        elif self._model_error:
            parts.append("波动模型暂不可用")
        else:
            parts.append("正在读取波动和相关")
        if self._kind == "sector" and self._market_as_of:
            parts.append(f"市场波动 {self._market_as_of}")
        elif self._kind == "sector" and self._market_error:
            parts.append("市场波动暂不可用")
        if not self._ready and not view.sectors:
            parts.append("正在读取融航内存")
        self._status.configure(text=" · ".join(parts))
        if view.capital > 0:
            self._capital.configure(text=f"总规模 {_money(view.capital)}")
        else:
            self._capital.configure(text="")

    def _headers(self) -> list[tuple[str, str, str]]:
        name = "品种" if self._kind == "product" else "板块"
        net = "多空相关" if self._net_mode == "corr" else "多空直接"
        if self._vol_mode == "corr":
            mkt = ("mkt", f"{name}内" if self._kind == "product" else "板块内品种", "平均相关")
        else:
            mkt = ("mkt", f"{name}市场", "波动")
        return [
            ("sector", name, ""),
            ("long_mv", "多头市值", ""),
            ("long_pct", "多头占比", ""),
            ("short_mv", "空头市值", ""),
            ("short_pct", "空头占比", ""),
            ("net", net, "轧差市值"),
            ("net_pct", net, "轧差占比"),
            mkt,
            ("hold", f"{name}持仓", "波动"),
            ("risk", "风险贡献", "占比"),
        ]

    def _widths(self, width: int) -> list[int]:
        base = [item[1] for item in COLUMNS]
        if self._kind == "product":
            base[0] = 118
        total = sum(base)
        grow = [1, 2, 1, 2, 1, 2, 1, 1, 1, 1]
        if width >= total:
            extra = width - total
            share = extra / sum(grow)
            return [item + int(share * weight) for item, weight in zip(base, grow)]
        # A corner is often a little narrower than the full-page columns.
        # Squeeze before adding a horizontal scrollbar.
        target = max(width, int(total * 0.78))
        scale = target / total
        widths = [max(44, int(item * scale)) for item in base]
        widths[-1] += target - sum(widths)
        return widths

    def _click_table(self, event) -> None:
        x = self._table.canvasx(event.x)
        y = self._table.canvasy(event.y)
        for x0, y0, x1, y1, key in self._hits:
            if x0 <= x <= x1 and y0 <= y <= y1:
                current, desc = self._sort
                if current == key:
                    self._sort = (key, not desc)
                else:
                    self._sort = (key, key != "sector")
                self._signature = None
                self._paint()
                return

    def _paint_table(self, ordered: list[SectorLine] | None = None, view: BookView | None = None) -> None:
        if ordered is None or view is None:
            view = self._view or BookView([], 0.0, self.model.ready)
            ordered = self._ordered()
        canvas = self._table
        canvas.delete("all")
        self._hits = []
        colors = self.palette
        visible = max(canvas.winfo_width(), 1)
        headers = self._headers()
        widths = self._widths(visible)
        width = sum(widths)
        row_h = 26
        head_h = 40
        rows_h = head_h + row_h * (len(ordered) + (1 if ordered else 0))
        canvas.configure(scrollregion=(0, 0, width, max(rows_h + 4, 72)))
        if width > visible + 2:
            self._table_scroll_x.grid()
        else:
            self._table_scroll_x.grid_remove()
        if not ordered:
            note = "正在读取融航内存…" if not self._ready else "这组账户没有期货持仓"
            canvas.create_text(16, 28, text=note, anchor="w", fill=colors["MUTED"], font=self._font)
            return
        x = 0
        sort_key, desc = self._sort
        for (key, top, bottom), col_w in zip(headers, widths):
            label = top if not bottom else top + "\n" + bottom
            anchor = "w" if key == "sector" else "e"
            text_x = x + 8 if key == "sector" else x + col_w - 8
            canvas.create_text(text_x, head_h / 2, text=label, anchor=anchor, fill=colors["MUTED"], font=self._small, justify="right")
            if key == sort_key:
                mark = "↓" if desc else "↑"
                canvas.create_text(x + col_w - 2, 8, text=mark, anchor="ne", fill=colors["TEAL"], font=self._small)
            self._hits.append((x, 0, x + col_w, head_h, key))
            x += col_w
        canvas.create_line(0, head_h, width, head_h, fill=colors["LINE"])
        capital = view.capital
        for index, line in enumerate(ordered):
            y = head_h + index * row_h
            if index % 2 == 1:
                canvas.create_rectangle(0, y, width, y + row_h, fill=colors["ROW_ALT"], outline="")
            self._paint_line(canvas, line, widths, y, row_h, capital, bold=False)
        total_y = head_h + len(ordered) * row_h
        canvas.create_line(0, total_y, width, total_y, fill=colors["LINE"])
        canvas.create_rectangle(0, total_y, width, total_y + row_h, fill=colors["HEAD"], outline="")
        self._paint_total(canvas, ordered, widths, total_y, row_h, capital)

    def _cells(self, line: SectorLine, capital: float) -> list[tuple[str, str]]:
        net = line.corr if self._net_mode == "corr" else line.direct
        net_pct = None if net is None else _ratio(abs(net), capital)
        if self._vol_mode == "corr":
            mkt = _coeff(line.avg)
        else:
            mkt = _pct(line.market)
        return [
            ("ink", line.sector),
            ("ink", _money(line.long_mv)),
            ("muted", _pct(_ratio(line.long_mv, capital))),
            ("ink", _money(line.short_mv)),
            ("muted", _pct(_ratio(line.short_mv, capital))),
            ("net", "—" if net is None else _money(net)),
            ("net", _pct(net_pct)),
            ("muted", mkt),
            ("muted", _pct(line.hold)),
            ("ink", _pct(line.risk)),
        ]

    def _paint_line(self, canvas, line: SectorLine, widths: list[int], y: int, row_h: int, capital: float, bold: bool) -> None:
        colors = self.palette
        font = self._head_font if bold else self._font
        net = line.corr if self._net_mode == "corr" else line.direct
        net_color = colors["MUTED"] if net is None else NET_LONG if net >= 0 else NET_SHORT
        x = 0
        for (kind, text), col_w in zip(self._cells(line, capital), widths):
            if kind == "net":
                fill = net_color
            elif kind == "muted":
                fill = colors["MUTED"]
            else:
                fill = colors["INK"]
            anchor = "w" if text == line.sector else "e"
            text_x = x + 8 if anchor == "w" else x + col_w - 8
            canvas.create_text(text_x, y + row_h / 2, text=text, anchor=anchor, fill=fill, font=font)
            x += col_w

    def _paint_total(self, canvas, lines: list[SectorLine], widths: list[int], y: int, row_h: int, capital: float) -> None:
        colors = self.palette
        long_mv = math.fsum(line.long_mv for line in lines)
        short_mv = math.fsum(line.short_mv for line in lines)
        if self._net_mode == "corr":
            nets = [line.corr for line in lines if line.corr is not None]
            net = math.fsum(abs(value) for value in nets) if nets else None
        else:
            net = math.fsum(abs(line.direct) for line in lines)
        risks = [line.risk for line in lines if line.risk is not None]
        risk = math.fsum(risks) if risks else None
        values = [
            ("ink", "合计"),
            ("ink", _money(long_mv)),
            ("muted", _pct(_ratio(long_mv, capital))),
            ("ink", _money(short_mv)),
            ("muted", _pct(_ratio(short_mv, capital))),
            ("ink", "—" if net is None else _money(net)),
            ("ink", "—" if net is None else _pct(_ratio(net, capital))),
            ("muted", ""),
            ("muted", ""),
            ("ink", _pct(risk)),
        ]
        x = 0
        for (kind, text), col_w in zip(values, widths):
            fill = colors["MUTED"] if kind == "muted" else colors["INK"]
            anchor = "w" if text == "合计" else "e"
            text_x = x + 8 if anchor == "w" else x + col_w - 8
            canvas.create_text(text_x, y + row_h / 2, text=text, anchor=anchor, fill=fill, font=self._head_font)
            x += col_w

    def _chart_lines(self, view: BookView) -> list[SectorLine]:
        lines = [line for line in view.sectors if abs(line.pnl) >= 0.5 or abs(line.long_pnl) >= 0.5 or abs(line.short_pnl) >= 0.5]
        lines.sort(key=lambda line: (-line.pnl, line.sector))
        return lines

    def _paint_mv(self, view: BookView) -> None:
        capital = view.capital
        ordered = self._chart_lines(view)
        categories = [line.sector for line in ordered]
        long_vals = [(_ratio(line.long_mv, capital) or 0.0) for line in ordered]
        short_vals = [(_ratio(line.short_mv, capital) or 0.0) for line in ordered]

        def axis(value: float) -> str:
            return f"{value:.0f}%"

        self._mv_chart.show({
            "title": "期货市值占比（市值/总规模）",
            "categories": categories,
            "series": [
                {"name": "多头", "color": LONG_COLOR, "values": long_vals},
                {"name": "空头", "color": SHORT_COLOR, "values": short_vals},
            ],
            "legend": [("多头", LONG_COLOR), ("空头", SHORT_COLOR)],
            "signed": False,
            "axis": axis,
            "empty": "正在读取融航内存…" if not self._ready else "这组账户没有期货持仓",
        })

    def _paint_pnl(self, view: BookView) -> None:
        lines = self._chart_lines(view)
        colors = self.palette
        categories = [line.sector for line in lines]

        def axis(value: float) -> str:
            return _wan(value)

        if self._pnl_mode == "ls":
            series = [
                {"name": "多头", "color": LONG_COLOR, "values": [line.long_pnl for line in lines], "labels": [_wan(line.long_pnl) for line in lines]},
                {"name": "空头", "color": SHORT_COLOR, "values": [line.short_pnl for line in lines], "labels": [_wan(line.short_pnl) for line in lines]},
            ]
            legend = [("多头", LONG_COLOR), ("空头", SHORT_COLOR)]
        else:
            bar_colors = [colors["UP"] if line.pnl >= 0 else colors["DN"] for line in lines]
            series = [{
                "name": "合计",
                "color": bar_colors,
                "values": [line.pnl for line in lines],
                "labels": [_wan(line.pnl) for line in lines],
            }]
            legend = [("盈利", colors["UP"]), ("亏损", colors["DN"])]
        self._pnl_chart.show({
            "title": "",
            "categories": categories,
            "series": series,
            "legend": legend,
            "signed": True,
            "axis": axis,
            "empty": "正在读取融航内存…" if not self._ready else "当日盈亏还是 0",
        })

    def _paint_accounts(self, view: BookView | None = None) -> None:
        canvas = self._accounts
        canvas.delete("all")
        colors = self.palette
        view = view or self._view or BookView([], 0.0, self.model.ready)
        profit, loss = contributing(view.sectors)
        width = max(canvas.winfo_width(), 1)
        base = (88, 160, 120, 80, 130, 130)
        total = sum(base)
        grow = (1, 3, 2, 1, 2, 2)
        if width >= total:
            share = (width - total) / sum(grow)
            columns = tuple(item + int(share * weight) for item, weight in zip(base, grow))
        else:
            scale = width / total
            columns = tuple(max(44, int(item * scale)) for item in base)
            columns = columns[:-1] + (width - sum(columns[:-1]),)
        headers = ("板块", "账户", "当日盈亏", "占板块", "多头市值", "空头市值")
        row_h = 24
        y = 4
        self._account_hits = []
        if not profit and not loss:
            note = "正在读取融航内存…" if not self._ready else "当日还没有盈亏"
            canvas.create_text(12, 20, text=note, anchor="w", fill=colors["MUTED"], font=self._font)
            canvas.configure(scrollregion=(0, 0, width, 48))
            return
        groups = [("盈利前三", profit, False), ("亏损前三", loss, True)]
        for title, lines, is_loss in groups:
            canvas.create_rectangle(0, y, width, y + row_h, fill=colors["HEAD"], outline="")
            canvas.create_text(10, y + row_h / 2, text=title, anchor="w", fill=colors["INK"], font=self._head_font)
            y += row_h
            if not lines:
                canvas.create_text(10, y + row_h / 2, text="没有", anchor="w", fill=colors["MUTED"], font=self._font)
                y += row_h
                continue
            x = 0
            for text, col_w in zip(headers, columns):
                anchor = "w" if text in ("板块", "账户") else "e"
                text_x = x + 8 if anchor == "w" else x + col_w - 8
                canvas.create_text(text_x, y + row_h / 2, text=text, anchor=anchor, fill=colors["MUTED"], font=self._small)
                x += col_w
            y += row_h
            for line in lines:
                accounts = _account_rows(line, is_loss)
                first = True
                if not accounts:
                    self._account_row(canvas, y, width, columns, line.sector, "—", 0.0, None, 0.0, 0.0, colors)
                    y += row_h
                    continue
                for row in accounts:
                    share = row.pnl / line.pnl * 100.0 if line.pnl else None
                    opened = (line.sector, row.account) in self._open_accounts and bool(row.holdings)
                    self._account_row(
                        canvas, y, width, columns,
                        line.sector if first else "",
                        row.account, row.pnl, share, row.long_mv, row.short_mv, colors,
                        marker=("▾" if opened else "▸") if row.holdings else "",
                    )
                    if row.holdings:
                        self._account_hits.append((y, y + row_h, line.sector, row.account))
                    first = False
                    y += row_h
                    if not opened:
                        continue
                    for holding in row.holdings:
                        part = holding.pnl / line.pnl * 100.0 if line.pnl else None
                        self._holding_row(canvas, y, width, columns, holding, part, colors)
                        y += row_h
        canvas.configure(scrollregion=(0, 0, width, y + 8))

    def _account_row(self, canvas, y, width, columns, sector, account, pnl, share, long_mv, short_mv, colors, marker: str = "") -> None:
        if y // 24 % 2 == 0:
            canvas.create_rectangle(0, y, width, y + 24, fill=colors["ROW_ALT"], outline="")
        pnl_color = colors["MUTED"] if abs(pnl) < 0.5 else colors["UP"] if pnl > 0 else colors["DN"]
        name = f"{marker} {account}".strip() if marker else account
        values = [
            (sector, colors["INK"], "w"),
            (name, colors["INK"], "w"),
            ("—" if not account or account == "—" and abs(pnl) < 0.5 else _money(pnl), pnl_color, "e"),
            (_pct(share), colors["MUTED"], "e"),
            (_money(long_mv), colors["INK"], "e"),
            (_money(short_mv), colors["INK"], "e"),
        ]
        x = 0
        for (text, fill, anchor), col_w in zip(values, columns):
            text_x = x + 8 if anchor == "w" else x + col_w - 8
            canvas.create_text(text_x, y + 12, text=text, anchor=anchor, fill=fill, font=self._font)
            x += col_w

    def _holding_row(self, canvas, y, width, columns, holding: Holding, share: float | None, colors) -> None:
        canvas.create_rectangle(0, y, width, y + 24, fill=colors["BAR"], outline="")
        canvas.create_rectangle(0, y, 3, y + 24, fill=colors["TEAL"], outline="")
        name = PROD_NAMES.get(holding.product, "")
        label = holding.instrument.upper()
        if name:
            label = f"{label} {name}"
        lots = js_round(holding.lots)
        label = f"{label} · {lots:g}手"
        pnl_color = colors["MUTED"] if abs(holding.pnl) < 0.5 else colors["UP"] if holding.pnl > 0 else colors["DN"]
        long_mv = holding.mv if holding.side == "多" else 0.0
        short_mv = holding.mv if holding.side == "空" else 0.0
        values = [
            ("", colors["MUTED"], "w"),
            (label, colors["MUTED"], "w"),
            ("—" if abs(holding.pnl) < 0.5 else _money(holding.pnl), pnl_color, "e"),
            (_pct(share), colors["MUTED"], "e"),
            (_money(long_mv) if long_mv else "", colors["INK"], "e"),
            (_money(short_mv) if short_mv else "", colors["INK"], "e"),
        ]
        x = 0
        for index, ((text, fill, anchor), col_w) in enumerate(zip(values, columns)):
            pad = 22 if index == 1 else 8
            text_x = x + pad if anchor == "w" else x + col_w - 8
            canvas.create_text(text_x, y + 12, text=text, anchor=anchor, fill=fill, font=self._small)
            x += col_w

    def _click_account(self, event) -> None:
        y = self._accounts.canvasy(event.y)
        for y0, y1, sector, account in self._account_hits:
            if y0 <= y <= y1:
                key = (sector, account)
                if key in self._open_accounts:
                    self._open_accounts.discard(key)
                else:
                    self._open_accounts.add(key)
                self._signature = None
                self._paint()
                return

    def _hover_account(self, event) -> None:
        y = self._accounts.canvasy(event.y)
        over = any(y0 <= y <= y1 for y0, y1, _sector, _account in self._account_hits)
        self._accounts.configure(cursor="hand2" if over else "")


class ProductPage(SectorPage):
    """Top 10 products by risk contribution, same four panels as 板块持仓."""

    def __init__(self, master, palette: dict, start_network: bool = True):
        super().__init__(master, palette, start_network=start_network, kind="product")


def check() -> None:
    model = RiskModel()
    model.sigma = {"M": 0.01, "CU": 0.02, "EC": 0.03}
    model.pairs[("CU", "M")] = 0.0
    model.pairs[("CU", "EC")] = 0.0
    model.pairs[("EC", "M")] = 0.0
    model.net_capital = 100_000_000
    model.vol_days = 20
    model.corr_days = 252
    model.ready = True
    positions = [
        {"account": "rx1", "instrument": "m2505", "side": "买", "volume": 10, "market_value": 6_000_000, "day_pnl": 200_000},
        {"account": "rx1", "instrument": "m2505", "side": "卖", "volume": 4, "market_value": 1_000_000, "day_pnl": -50_000},
        {"account": "rx2", "instrument": "cu2505", "side": "卖", "volume": 2, "market_value": 4_000_000, "day_pnl": -300_000},
        {"account": "rc1", "instrument": "ec2505", "side": "买", "volume": 1, "market_value": 742_400, "day_pnl": 2_000},
        {"account": "国信1", "instrument": "m2505", "side": "买", "volume": 1, "market_value": 9_000_000, "day_pnl": 1_000},
        {"account": "rx1", "instrument": "m2505-c-3000", "side": "买", "volume": 1, "market_value": 50_000, "day_pnl": 10},
    ]
    view = build_view(positions, model, {"农产": 11.8, "有色": 25.2, "航运": 42.6})
    by_name = {line.sector: line for line in view.sectors}
    farm = by_name["农产"]
    assert js_round(farm.long_mv) == 6_000_000
    assert js_round(farm.short_mv) == 1_000_000
    assert js_round(farm.direct) == 5_000_000
    assert farm.market == 11.8
    assert abs((_ratio(farm.long_mv, view.capital) or 0) - 6.0) < 1e-9
    assert "国信" not in "".join(line.sector for line in view.sectors)
    assert all("国信" not in row.account for line in view.sectors for row in line.accounts.values())
    metal = by_name["有色"]
    assert metal.direct < 0
    assert metal.avg is None
    ship = by_name["航运"]
    assert ship.corr is not None and abs(abs(ship.corr) - 742_400) < 1.0
    assert ship.avg is None
    assert ship.hold is not None and abs(ship.hold - 0.03 * YEAR * 100) < 1e-6
    same = correlation_net([("M", 100), ("CU", -40)], {}, _rho_one())
    assert same is not None and abs(abs(same) - 60) < 1e-6
    hedge = correlation_net([("M", 100), ("CU", -100)], {"M": 4.0, "CU": 4.0}, model)
    assert hedge is not None and abs(hedge - math.sqrt(20000)) < 1e-6
    risks = [line.risk or 0.0 for line in view.sectors]
    assert abs(sum(risks) - 100.0) < 0.05
    profit, loss = contributing(view.sectors)
    assert [line.sector for line in profit] == ["农产", "航运"]
    assert [line.sector for line in loss] == ["有色"]
    assert _account_rows(farm, False)[0].account == "rx1"
    held = _account_rows(farm, False)[0].holdings
    assert [(item.instrument, item.side, js_round(item.mv), js_round(item.lots), js_round(item.pnl)) for item in held] == [
        ("m2505", "多", 6_000_000, 10, 200_000),
        ("m2505", "空", 1_000_000, 4, -50_000),
    ]
    flat = build_view([], model, {})
    assert flat.sectors == []
    as_of, market = market_vol_from_payload({"asOf": "2026-12-17", "sector": {"农产": [1.0, None, 11.8], "空": []}})
    assert as_of == "2026-12-17" and market == {"农产": 11.8}
    _check_products()


def _check_products() -> None:
    codes = ["M", "Y", "P", "C", "CF", "CU", "AL", "AU", "RB", "I", "IF", "T"]
    model = RiskModel()
    model.ready = True
    model.net_capital = 100_000_000
    model.vol_days = 20
    model.sigma = {code: 0.01 * (index + 1) for index, code in enumerate(codes)}
    positions = [
        {"account": "rx1", "instrument": f"{code.lower()}2505", "side": "买", "volume": 1, "market_value": 10_000_000, "day_pnl": 1_000}
        for code in codes
    ]
    positions.append({"account": "国信1", "instrument": "m2505", "side": "买", "volume": 1, "market_value": 50_000_000, "day_pnl": 1})
    positions.append({"account": "rx1", "instrument": "m2505-c-3000", "side": "买", "volume": 1, "market_value": 50_000, "day_pnl": 1})
    view = build_product_view(positions, model)
    assert [line.code for line in view.sectors] == ["T", "IF", "I", "RB", "AU", "AL", "CU", "CF", "C", "P"]
    top = view.sectors[0]
    assert top.sector.startswith("T ")
    assert abs((top.market or 0) - 0.12 * YEAR * 100) < 1e-6
    assert abs((top.hold or 0) - (top.market or 0)) < 1e-6
    assert top.risk is not None and top.risk < 100
    squares = [(0.01 * (index + 1)) ** 2 for index in range(len(codes))]
    shown = sum(line.risk or 0 for line in view.sectors)
    assert abs(shown - (sum(squares) - squares[0] - squares[1]) / sum(squares) * 100) < 0.05
    assert shown < 100
    assert "M" not in [line.code for line in view.sectors]
    assert top.accounts["rx1"].holdings[0].instrument == "t2505"
    assert abs((top.risk or 0) - squares[-1] / sum(squares) * 100) < 0.05
    cold = RiskModel()
    cold.net_capital = 100_000_000
    sized = [
        {"account": "rx1", "instrument": f"{code.lower()}2505", "side": "买", "volume": 1, "market_value": (index + 1) * 1_000_000, "day_pnl": 0}
        for index, code in enumerate(codes)
    ]
    fallback = build_product_view(sized, cold)
    assert [line.code for line in fallback.sectors] == list(reversed(codes))[:10]
    assert all(line.risk is None for line in fallback.sectors)


def _rho_one() -> RiskModel:
    model = RiskModel()
    model.ready = True
    model.sigma = {"M": 0.01, "CU": 0.01}
    model.pairs[("CU", "M")] = 1.0
    return model


def _check_expand() -> None:
    """Click an account and confirm its sector holdings stay on the live book."""
    root = tk.Tk()
    root.withdraw()
    palette = {
        "BG": "#e8edf3", "PANEL": "#ffffff", "BAR": "#f7f9fb", "ROW_ALT": "#f4f7fb",
        "PICK": "#e3edf8", "HEAD": "#f3f6fa", "LINE": "#e3e8ef", "FIELD": "#ffffff",
        "INK": "#1c2430", "MUTED": "#667085", "UP": "#d92d20", "DN": "#079455", "TEAL": "#ea580c",
    }
    page = SectorPage(root, palette, start_network=False)
    page.pack(fill="both", expand=True)
    model = RiskModel()
    model.ready = True
    model.net_capital = 100_000_000
    model.sigma = {"M": 0.01, "Y": 0.01}
    model.pairs[("M", "Y")] = 0.2
    page.model = model
    positions = [
        {"account": "rx1", "instrument": "m2505", "side": "买", "volume": 10, "market_value": 6_000_000, "day_pnl": 200_000},
        {"account": "rx1", "instrument": "y2505", "side": "卖", "volume": 3, "market_value": 2_000_000, "day_pnl": -40_000},
    ]
    page.feed(positions, ready=True)
    page.update_idletasks()
    page._signature = None
    page._paint()
    hit = next(item for item in page._account_hits if item[3] == "rx1")
    texts = _canvas_text(page)
    assert "▸ rx1" in texts
    assert not any("豆粕" in text for text in texts)

    class Event:
        y = hit[0] + 2

    page._click_account(Event())
    texts = _canvas_text(page)
    assert "▾ rx1" in texts
    assert any("M2505" in text and "豆粕" in text and "10手" in text for text in texts)
    assert any("Y2505" in text and "豆油" in text for text in texts)

    positions[0] = dict(positions[0], day_pnl=250_000, market_value=6_500_000)
    page.feed(positions, ready=True)
    page._signature = None
    page._paint()
    texts = _canvas_text(page)
    assert "▾ rx1" in texts
    assert any("250,000" in text for text in texts)
    assert ("农产", "rx1") in page._open_accounts
    root.destroy()


def _canvas_text(page: SectorPage) -> list[str]:
    canvas = page._accounts
    return [
        canvas.itemcget(item, "text")
        for item in canvas.find_all()
        if canvas.type(item) == "text"
    ]


def _check_product_page() -> None:
    root = tk.Tk()
    root.withdraw()
    palette = {
        "BG": "#e8edf3", "PANEL": "#ffffff", "BAR": "#f7f9fb", "ROW_ALT": "#f4f7fb",
        "PICK": "#e3edf8", "HEAD": "#f3f6fa", "LINE": "#e3e8ef", "FIELD": "#ffffff",
        "INK": "#1c2430", "MUTED": "#667085", "UP": "#d92d20", "DN": "#079455", "TEAL": "#ea580c",
    }
    page = ProductPage(root, palette, start_network=False)
    model = RiskModel()
    model.ready = True
    model.net_capital = 80_000_000
    model.sigma = {"CU": 0.02, "M": 0.04}
    page.model = model
    page.feed([
        {"account": "rx1", "instrument": "cu2505", "side": "买", "volume": 2, "market_value": 4_000_000, "day_pnl": -20_000},
        {"account": "rx2", "instrument": "m2505", "side": "买", "volume": 4, "market_value": 8_000_000, "day_pnl": 30_000},
    ], ready=True)
    assert page._title.cget("text") == "品种持仓"
    assert page._pnl_title.cget("text") == "品种当日盈亏"
    assert [line.code for line in page._view.sectors] == ["M", "CU"]
    page._signature = None
    page._paint()
    names = [
        page._table.itemcget(item, "text")
        for item in page._table.find_all()
        if page._table.type(item) == "text"
    ]
    assert any(text.startswith("M ") for text in names)
    assert any(text == "品种" for text in names)
    root.destroy()


if __name__ == "__main__":
    check()
    _check_expand()
    _check_product_page()
    print("ok")
