"""期权敞口.

子层观测 is one account. Each underlying is one book. The curve is the option
package held to expiry, from the open price, so the shape says which strategy
it is. Futures in that same contract are a dot on the curve and a separate
delta: folding their slope into the line hides the option shape.

母层观测 is the filtered book as one portfolio. It does not draw a payoff.
It sums the option greeks and shows where that risk sits, by underlying and
by account. A 1% delta in yuan is comparable across products; lots are not.

The four bars are the options only, in yuan, at this moment:
Delta is a 1% rise in the future, Theta is one calendar day, Vega is one
volatility point, and Gamma is only the curvature of that 1% move.
Black-76 with rate 0. A future price is this account's own quote when it
holds the future, otherwise the median quote of anyone else in the book.
"""

from __future__ import annotations

import logging
import math
import tkinter as tk
import tkinter.font as tkfont
import tkinter.ttk as ttk
from dataclasses import dataclass, field
from datetime import date

import live_positions as lp

LOG = logging.getLogger("exposure_page")

_INDEX = {"IO": "IF", "HO": "IH", "MO": "IM"}
_CALL = "#5b8def"
_SHORT = {
    "卖出宽跨式": "卖宽跨",
    "买入宽跨式": "买宽跨",
    "卖出跨式": "卖跨",
    "买入跨式": "买跨",
    "牛市认购价差": "牛认购",
    "熊市认购价差": "熊认购",
    "牛市认沽价差": "牛认沽",
    "熊市认沽价差": "熊认沽",
    "铁鹰": "铁鹰",
    "反向铁鹰": "反向铁鹰",
    "认购蝶式": "认购蝶",
    "认沽蝶式": "认沽蝶",
    "反向认购蝶式": "反向蝶",
    "反向认沽蝶式": "反向蝶",
    "备兑认购": "备兑",
    "保护性认沽": "保护认沽",
    "买入认购": "买认购",
    "卖出认购": "卖认购",
    "买入认沽": "买认沽",
    "卖出认沽": "卖认沽",
    "风险逆转": "风险逆转",
    "反向风险逆转": "反向逆转",
    "合成多头": "合成多",
    "合成空头": "合成空",
}
_GREEK_ROWS = (
    ("Delta", "涨 1%", "delta_yuan"),
    ("Theta", "过 1 日", "theta_yuan"),
    ("Vega", "升 1 点", "vega_yuan"),
    ("Gamma", "曲率", "gamma_yuan"),
)
_TABLE = (
    ("contract", "合约", 136, "w"),
    ("side", "买卖", 44, "w"),
    ("lots", "手数", 52, "e"),
    ("strike", "行权价", 72, "e"),
    ("entry", "开仓价", 72, "e"),
    ("last", "现价", 68, "e"),
    ("iv", "隐波", 58, "e"),
    ("delta", "Δ手", 58, "e"),
    ("vega", "Vega", 84, "e"),
    ("theta", "Θ/日", 80, "e"),
    ("pnl", "浮盈", 88, "e"),
)
_TABLE_W = sum(item[2] for item in _TABLE)


def _luma(color: str) -> float:
    text = (color or "").lstrip("#")
    if len(text) < 6:
        return 255.0
    red, green, blue = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _dark(palette: dict) -> bool:
    return _luma(palette.get("BG", "#ffffff")) < 80


def _wash(palette: dict, gain: bool) -> str:
    if _dark(palette):
        return "#3d2428" if gain else "#163028"
    return "#f6d2d2" if gain else "#d5f0e2"


def _line_color(palette: dict) -> str:
    return "#d5e2f2" if _dark(palette) else "#1e3a5f"


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _intrinsic(future: float, strike: float, call: bool) -> float:
    if call:
        return max(future - strike, 0.0)
    return max(strike - future, 0.0)


def black_price(future: float, strike: float, sigma: float, year: float, call: bool) -> float:
    """Black-76 with rate 0. Premium is in futures points."""
    if future <= 0 or strike <= 0:
        return 0.0
    if year <= 0 or sigma <= 0:
        return _intrinsic(future, strike, call)
    vol = sigma * math.sqrt(year)
    if vol < 1e-8:
        return _intrinsic(future, strike, call)
    d1 = (math.log(future / strike) + 0.5 * sigma * sigma * year) / vol
    d2 = d1 - vol
    if call:
        return future * _ncdf(d1) - strike * _ncdf(d2)
    return strike * _ncdf(-d2) - future * _ncdf(-d1)


def implied_vol(future: float, strike: float, year: float, price: float, call: bool) -> float | None:
    if future <= 0 or strike <= 0 or year <= 0 or price <= 0:
        return None
    intrinsic = _intrinsic(future, strike, call)
    slack = max(0.5, future * 1e-4)
    if price < intrinsic - slack:
        return None
    if price <= intrinsic + slack:
        return 0.0
    lo, hi = 1e-4, 3.0
    if black_price(future, strike, hi, year, call) < price:
        return None
    for _step in range(60):
        mid = 0.5 * (lo + hi)
        if black_price(future, strike, mid, year, call) > price:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


def _model_greeks(future: float, strike: float, sigma: float, year: float, call: bool):
    """Delta, gamma, vega per 1.0 vol, theta per year. Rate is 0."""
    if future <= 0 or strike <= 0 or year <= 0 or sigma <= 0:
        return _wing_greeks(future, strike, call)
    vol = sigma * math.sqrt(year)
    if vol < 1e-8:
        return _wing_greeks(future, strike, call)
    d1 = (math.log(future / strike) + 0.5 * sigma * sigma * year) / vol
    pdf = _npdf(d1)
    delta = _ncdf(d1) if call else _ncdf(d1) - 1.0
    gamma = pdf / (future * sigma * math.sqrt(year))
    vega = future * pdf * math.sqrt(year)
    theta = -future * pdf * sigma / (2.0 * math.sqrt(year))
    return delta, gamma, vega, theta


def _wing_greeks(future: float, strike: float, call: bool):
    if call:
        delta = 1.0 if future > strike else (0.5 if future == strike else 0.0)
    else:
        delta = -1.0 if future < strike else (-0.5 if future == strike else 0.0)
    return delta, 0.0, 0.0, 0.0


@dataclass(frozen=True)
class Parsed:
    product: str
    underlying: str
    cp: str
    strike: float


def parse_option(instrument: str) -> Parsed | None:
    """rb2701C3500, rb2701-C-3500, and IO2603-C-4000. IO/HO/MO map onto IF/IH/IM."""
    text = str(instrument or "").strip()
    root = []
    i = 0
    while i < len(text) and text[i].isalpha():
        root.append(text[i])
        i += 1
    if not 1 <= len(root) <= 3:
        return None
    month = []
    while i < len(text) and text[i].isdigit():
        month.append(text[i])
        i += 1
    if len(month) not in (3, 4):
        return None
    rest = text[i:]
    if len(rest) >= 2 and rest[0] in "CPcp" and rest[1:].isdigit():
        cp, strike_text = rest[0], rest[1:]
    elif len(rest) >= 4 and rest[0] == "-" and rest[1] in "CPcp" and rest[2] == "-" and rest[3:].isdigit():
        cp, strike_text = rest[1], rest[3:]
    else:
        return None
    product = "".join(root)
    mapped = _INDEX.get(product.upper())
    underlying = (mapped or product) + "".join(month)
    return Parsed(mapped or product.upper(), underlying, cp.upper(), float(strike_text))


def _pretty(instrument: str) -> str:
    i = 0
    while i < len(instrument) and instrument[i].isalpha():
        i += 1
    return instrument[:i].upper() + instrument[i:]


def _px(value: float) -> str:
    if abs(value - round(value)) < 1e-6:
        return f"{value:.0f}"
    if abs(value - round(value, 1)) < 1e-6:
        return f"{value:.1f}"
    return f"{value:.2f}"


def _lot_count(value: float) -> str:
    if abs(value - round(value)) < 0.05:
        return f"{abs(value):.0f}"
    return f"{abs(value):.1f}"


def _signed_lots(value: float) -> str:
    if abs(value) < 1:
        return f"{value:+.2f}"
    if abs(value - round(value)) < 0.05:
        return f"{value:+.0f}"
    if abs(value) < 10:
        return f"{value:+.2f}"
    return f"{value:+.1f}"


def _signed_money(value: float) -> str:
    if abs(value) < 0.5:
        return "0"
    if abs(value) >= 10000:
        scaled = value / 10000.0
        if abs(scaled) >= 100 or abs(scaled - round(scaled)) < 0.05:
            number = f"{scaled:.0f}"
        else:
            number = f"{scaled:.1f}"
        if value > 0:
            return f"+{number}万"
        return f"{number}万"
    if abs(value) >= 100:
        return f"{value:+,.0f}"
    return f"{value:+,.1f}"


def _axis_money(value: float) -> str:
    if abs(value) >= 10000:
        scaled = value / 10000.0
        if abs(scaled) >= 10 or abs(scaled - round(scaled)) < 0.05:
            return f"{scaled:.0f}万"
        return f"{scaled:.1f}万"
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    return f"{value:.0f}"


def _fut_words(lots: float) -> str:
    if abs(lots) < 1e-9:
        return ""
    side = "多" if lots > 0 else "空"
    return f"{side} {_lot_count(lots)} 手"


def _near(left: float, right: float, tol: float = 0.15) -> bool:
    scale = max(abs(left), abs(right), 1e-9)
    return abs(left - right) / scale <= tol


def _sized(name: str, *nets: float) -> str:
    sizes = [abs(value) for value in nets if abs(value) > 1e-9]
    if len(sizes) >= 2 and max(sizes) / min(sizes) > 1.15:
        return name + " · 手数不等"
    return name


def _two_spread(low: tuple[float, float], high: tuple[float, float], bull: str, bear: str) -> str:
    if low[1] > 0 and high[1] < 0:
        return _sized(bull, low[1], high[1])
    if low[1] < 0 and high[1] > 0:
        return _sized(bear, low[1], high[1])
    return ""


def _butterfly(rows: list[tuple[float, float]], word: str) -> str:
    _k1, n1 = rows[0]
    _k2, n2 = rows[1]
    _k3, n3 = rows[2]
    wings = abs(n1 + n3)
    if n1 > 0 and n3 > 0 and n2 < 0 and _near(abs(n2), wings):
        return f"{word}蝶式"
    if n1 < 0 and n3 < 0 and n2 > 0 and _near(abs(n2), wings):
        return f"反向{word}蝶式"
    return ""


def _option_structure(nets: dict[tuple[str, float], float]) -> str:
    calls = sorted(((k, n) for (cp, k), n in nets.items() if cp == "C"), key=lambda item: item[0])
    puts = sorted(((k, n) for (cp, k), n in nets.items() if cp == "P"), key=lambda item: item[0])
    if len(calls) == 1 and not puts:
        return "买入认购" if calls[0][1] > 0 else "卖出认购"
    if len(puts) == 1 and not calls:
        return "买入认沽" if puts[0][1] > 0 else "卖出认沽"
    if len(calls) == 1 and len(puts) == 1:
        ck, cn = calls[0]
        pk, pn = puts[0]
        if abs(ck - pk) < 1e-6:
            if cn < 0 and pn < 0:
                return _sized("卖出跨式", cn, pn)
            if cn > 0 and pn > 0:
                return _sized("买入跨式", cn, pn)
            if cn > 0 and pn < 0:
                return _sized("合成多头", cn, pn)
            if cn < 0 and pn > 0:
                return _sized("合成空头", cn, pn)
        if cn < 0 and pn < 0:
            return _sized("卖出宽跨式", cn, pn)
        if cn > 0 and pn > 0:
            return _sized("买入宽跨式", cn, pn)
        if cn > 0 and pn < 0:
            return _sized("风险逆转", cn, pn)
        if cn < 0 and pn > 0:
            return _sized("反向风险逆转", cn, pn)
    if len(calls) == 2 and not puts:
        found = _two_spread(calls[0], calls[1], "牛市认购价差", "熊市认购价差")
        if found:
            return found
    if len(puts) == 2 and not calls:
        found = _two_spread(puts[0], puts[1], "牛市认沽价差", "熊市认沽价差")
        if found:
            return found
    if len(calls) == 2 and len(puts) == 2:
        (p1, n1), (p2, n2) = puts
        (c1, m1), (c2, m2) = calls
        name = ""
        if p2 <= c1 + 1e-6 and n1 > 0 and n2 < 0 and m1 < 0 and m2 > 0:
            name = "铁鹰"
        elif p2 <= c1 + 1e-6 and n1 < 0 and n2 > 0 and m1 > 0 and m2 < 0:
            name = "反向铁鹰"
        if name:
            return _sized(name, n1, n2, m1, m2)
    if len(calls) == 3 and not puts:
        found = _butterfly(calls, "认购")
        if found:
            return found
    if len(puts) == 3 and not calls:
        found = _butterfly(puts, "认沽")
        if found:
            return found
    bits = []
    ordered = sorted(nets.items(), key=lambda item: (item[0][1], item[0][0]))
    for (cp, strike), net in ordered:
        if abs(net) < 1e-9:
            continue
        verb = "买" if net > 0 else "卖"
        word = "认购" if cp == "C" else "认沽"
        bits.append(f"{verb}{word}{_px(strike)}")
    if not bits:
        return ""
    text = "组合 " + " ".join(bits[:4])
    if len(bits) > 4:
        text += "…"
    return text


def structure_name(nets: dict[tuple[str, float], float], fut_lots: float) -> str:
    name = _option_structure(nets) or "自定义"
    calls = [(k, n) for (cp, k), n in nets.items() if cp == "C"]
    puts = [(k, n) for (cp, k), n in nets.items() if cp == "P"]
    if name == "卖出认购" and fut_lots > 0 and len(calls) == 1 and _near(abs(calls[0][1]), fut_lots):
        return "备兑认购"
    if name == "买入认沽" and fut_lots > 0 and len(puts) == 1 and _near(abs(puts[0][1]), fut_lots):
        return "保护性认沽"
    if abs(fut_lots) > 1e-9:
        side = "多" if fut_lots > 0 else "空"
        return f"{name} · 期货{side} {_lot_count(fut_lots)} 手"
    return name


def _chip_text(strategy: str, underlying: str) -> str:
    if strategy.startswith("组合") or strategy == "自定义":
        return underlying
    extra = ""
    if "手数不等" in strategy:
        extra += " 比例"
    if "期货" in strategy and not strategy.startswith("备兑") and not strategy.startswith("保护"):
        extra += " ·期货"
    base = strategy.split(" · ")[0]
    short = _SHORT.get(base, base) + extra
    return f"{underlying} {short}".strip()


def _mark(pos: dict) -> float:
    last = pos.get("last_price") or 0
    if isinstance(last, (int, float)) and not isinstance(last, bool) and 0.01 <= float(last) < 1e7:
        return float(last)
    volume = pos.get("volume") or 0
    mult = pos.get("mult") or 0
    market = pos.get("market_value") or 0
    if volume and mult and market:
        price = float(market) / float(volume) / float(mult)
        if 0.01 <= price < 1e7:
            return price
    return 0.0


def _entry(pos: dict) -> float:
    for key in ("trade_avg", "avg_price", "day_avg"):
        value = pos.get(key) or 0
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0.01 <= float(value) < 1e7:
            return float(value)
    return 0.0


def _mult(pos: dict, instrument: str) -> float:
    raw = pos.get("mult") or 0
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw) > 0:
        return float(raw)
    found = lp.multiplier(instrument)
    return float(found or 0)


def _expiry_of(pos: dict) -> int:
    raw = pos.get("expiry")
    if isinstance(raw, int) and raw > 19000101:
        return raw
    text = str(raw or "")
    if len(text) >= 8 and text[:8].isdigit():
        return int(text[:8])
    return 0


def _year_frac(expiry: int, today: date) -> tuple[float | None, bool]:
    text = str(expiry)
    if len(text) != 8 or not text.isdigit():
        return None, False
    try:
        exp = date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    except ValueError:
        return None, False
    days = (exp - today).days
    if days < 0:
        return 0.0, True
    return max(days, 0.5) / 365.0, False


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    count = len(ordered)
    mid = count // 2
    if count % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def _ticks(low: float, high: float, count: int = 5) -> list[float]:
    span = high - low
    if span <= 0:
        return [low]
    raw = span / max(count - 1, 1)
    mag = 10 ** math.floor(math.log10(max(raw, 1e-9)))
    step = mag
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * mag * 1.01:
            step = factor * mag
            break
    if step <= 0:
        return [low, high]
    start = math.ceil((low - step * 0.001) / step) * step
    ticks = []
    for i in range(8):
        value = start + i * step
        if value > high + step * 0.05:
            break
        if low - step * 0.05 <= value <= high + step * 0.05:
            ticks.append(value)
    return ticks or [low, high]


@dataclass
class Shock:
    delta_lots: float = 0.0
    delta_yuan: float = 0.0
    theta_yuan: float = 0.0
    vega_yuan: float = 0.0
    gamma_yuan: float = 0.0
    premium: float | None = None
    mtm: float | None = None
    priced: int = 0
    skipped: int = 0


@dataclass
class Leg:
    kind: str
    contract: str
    cp: str
    strike: float
    side: str
    sign: int
    lots: float
    mult: float
    entry: float
    entry_known: bool
    last: float
    expiry: int
    expired: bool = False
    iv: float | None = None
    delta: float = 0.0
    gamma: float = 0.0
    vega: float = 0.0
    theta: float = 0.0
    ok: bool = False

    @property
    def curve_entry(self) -> float:
        if self.entry_known and self.entry > 0:
            return self.entry
        return self.last

    def delta_lots(self) -> float | None:
        if self.kind == "future":
            return self.sign * self.lots
        if not self.ok:
            return None
        return self.sign * self.lots * self.delta

    def vega_yuan(self) -> float | None:
        if self.kind != "option" or not self.ok:
            return None
        return self.sign * self.lots * self.mult * self.vega * 0.01

    def theta_yuan(self) -> float | None:
        if self.kind != "option" or not self.ok:
            return None
        return self.sign * self.lots * self.mult * self.theta / 365.0

    def pnl(self) -> float | None:
        if not self.entry_known or self.last <= 0 or self.entry <= 0 or self.mult <= 0:
            return None
        return (self.last - self.entry) * self.sign * self.lots * self.mult


@dataclass
class Book:
    key: str
    product: str
    underlying: str
    strategy: str
    chip: str
    title: str
    caption: str
    spot: float
    options: list[Leg] = field(default_factory=list)
    futures: list[Leg] = field(default_factory=list)
    shock: Shock = field(default_factory=Shock)
    fut_lots: float = 0.0
    fut_yuan: float = 0.0
    entry_gap: int = 0
    expiries: list[int] = field(default_factory=list)


@dataclass
class Snapshot:
    accounts: list[str]
    books: dict[str, list[Book]]


@dataclass
class _Pile:
    instrument: str
    side: str
    parsed: Parsed | None = None
    lots: float = 0.0
    entry_cash: float = 0.0
    entry_lots: float = 0.0
    last_cash: float = 0.0
    last_lots: float = 0.0
    mult: float = 0.0
    expiry: int = 0

    def absorb(self, lots: float, entry: float, mark: float, mult: float, expiry: int) -> None:
        self.lots += lots
        if entry > 0:
            self.entry_cash += entry * lots
            self.entry_lots += lots
        if mark > 0:
            self.last_cash += mark * lots
            self.last_lots += lots
        if mult > 0 and self.mult <= 0:
            self.mult = mult
        if expiry and not self.expiry:
            self.expiry = expiry

    def entry(self) -> tuple[float, bool]:
        if self.entry_lots <= 0:
            return 0.0, False
        return self.entry_cash / self.entry_lots, True

    def last(self) -> float:
        if self.last_lots <= 0:
            return 0.0
        return self.last_cash / self.last_lots


def _product_name(names: dict, code: str) -> str:
    return (names or {}).get((code or "").upper(), "")


def _expiry_caption(expiries: list[int], today: date) -> str:
    labels = []
    days = []
    for raw in sorted(set(expiries)):
        text = str(raw)
        if len(text) != 8 or not text.isdigit():
            continue
        try:
            exp = date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError:
            continue
        labels.append(exp.isoformat())
        days.append((exp - today).days)
    if not labels:
        return "到期日不详"
    if len(labels) == 1:
        return f"到期 {labels[0]} · 剩 {max(days[0], 0)} 天"
    return "到期 " + " / ".join(labels[:3])


def _leg_from_option(pile: _Pile, spot: float, today: date) -> Leg:
    entry, known = pile.entry()
    last = pile.last()
    year, expired = _year_frac(pile.expiry, today)
    parsed = pile.parsed
    call = parsed.cp == "C"
    leg = Leg(
        kind="option",
        contract=pile.instrument,
        cp=parsed.cp,
        strike=parsed.strike,
        side=pile.side,
        sign=1 if pile.side == "买" else -1,
        lots=pile.lots,
        mult=pile.mult,
        entry=entry if known else last,
        entry_known=known,
        last=last,
        expiry=pile.expiry,
        expired=expired,
    )
    if spot <= 0 or pile.mult <= 0 or year is None:
        return leg
    if expired or year <= 0:
        delta, gamma, vega, theta = _wing_greeks(spot, parsed.strike, call)
        leg.delta, leg.gamma, leg.vega, leg.theta = delta, gamma, vega, theta
        leg.ok = True
        return leg
    iv = implied_vol(spot, parsed.strike, year, last, call) if last > 0 else None
    if iv is None:
        return leg
    leg.iv = iv
    if iv <= 0:
        delta, gamma, vega, theta = _wing_greeks(spot, parsed.strike, call)
    else:
        delta, gamma, vega, theta = _model_greeks(spot, parsed.strike, iv, year, call)
    leg.delta, leg.gamma, leg.vega, leg.theta = delta, gamma, vega, theta
    leg.ok = iv <= 2.5
    return leg


def _leg_from_future(pile: _Pile) -> Leg:
    entry, known = pile.entry()
    return Leg(
        kind="future",
        contract=pile.instrument,
        cp="",
        strike=0.0,
        side=pile.side,
        sign=1 if pile.side == "买" else -1,
        lots=pile.lots,
        mult=pile.mult,
        entry=entry,
        entry_known=known,
        last=pile.last(),
        expiry=0,
        delta=1.0,
        ok=True,
    )


def _shock_of(options: list[Leg], spot: float) -> Shock:
    shock = Shock()
    premium = 0.0
    premium_known = False
    mtm = 0.0
    mtm_known = False
    move = 0.01 * spot if spot > 0 else 0.0
    for leg in options:
        if leg.entry_known and leg.entry > 0 and leg.mult > 0:
            premium += -leg.sign * leg.entry * leg.lots * leg.mult
            premium_known = True
        pnl = leg.pnl()
        if pnl is not None:
            mtm += pnl
            mtm_known = True
        if leg.ok and leg.mult > 0 and spot > 0:
            shock.delta_lots += leg.sign * leg.lots * leg.delta
            shock.delta_yuan += leg.sign * leg.lots * leg.mult * leg.delta * move
            shock.vega_yuan += leg.sign * leg.lots * leg.mult * leg.vega * 0.01
            shock.theta_yuan += leg.sign * leg.lots * leg.mult * leg.theta / 365.0
            shock.gamma_yuan += leg.sign * leg.lots * leg.mult * 0.5 * leg.gamma * move * move
            shock.priced += 1
        else:
            shock.skipped += 1
    shock.premium = premium if premium_known else None
    shock.mtm = mtm if mtm_known else None
    return shock


def sum_shocks(books: list[Book]) -> Shock:
    total = Shock()
    premium = 0.0
    premium_known = False
    mtm = 0.0
    mtm_known = False
    for book in books:
        shock = book.shock
        total.delta_lots += shock.delta_lots
        total.delta_yuan += shock.delta_yuan
        total.theta_yuan += shock.theta_yuan
        total.vega_yuan += shock.vega_yuan
        total.gamma_yuan += shock.gamma_yuan
        total.priced += shock.priced
        total.skipped += shock.skipped
        if shock.premium is not None:
            premium += shock.premium
            premium_known = True
        if shock.mtm is not None:
            mtm += shock.mtm
            mtm_known = True
    total.premium = premium if premium_known else None
    total.mtm = mtm if mtm_known else None
    return total


def option_expiry(book: Book, future: float) -> float:
    """Expiry pnl of the options only, in yuan. Futures are not in this line."""
    pnl = 0.0
    for leg in book.options:
        entry = leg.curve_entry
        if entry <= 0 or leg.mult <= 0 or leg.lots <= 0 or leg.strike <= 0:
            continue
        intrinsic = _intrinsic(future, leg.strike, leg.cp == "C")
        pnl += (intrinsic - entry) * leg.sign * leg.lots * leg.mult
    return pnl


def _make_book(und_key: str, option_piles: list[_Pile], future_piles: list[_Pile], spot_of: dict[str, float], spellings: dict[str, str], today: date, names: dict) -> Book:
    own = [pile for pile in future_piles if pile.instrument.lower() == und_key and pile.last() > 0]
    if own:
        spot = sum(pile.last() * pile.lots for pile in own) / sum(pile.lots for pile in own)
    else:
        spot = spot_of.get(und_key, 0.0)
    options = [_leg_from_option(pile, spot, today) for pile in option_piles]
    futures = [_leg_from_future(pile) for pile in future_piles if pile.instrument.lower() == und_key]
    parsed = option_piles[0].parsed
    spelling = spellings.get(und_key) or parsed.underlying
    underlying = _pretty(spelling)
    nets: dict[tuple[str, float], float] = {}
    for leg in options:
        key = (leg.cp, leg.strike)
        nets[key] = nets.get(key, 0.0) + leg.sign * leg.lots
    nets = {key: value for key, value in nets.items() if abs(value) > 1e-6}
    fut_lots = sum(leg.sign * leg.lots for leg in futures)
    fut_yuan = 0.0
    if spot > 0:
        fut_yuan = sum(leg.sign * leg.lots * leg.mult * spot * 0.01 for leg in futures if leg.mult > 0)
    strategy = structure_name(nets, fut_lots)
    product_name = _product_name(names, parsed.product)
    head = f"{parsed.product} {product_name}".strip()
    title = f"{head}  {underlying}  {strategy}"
    spot_text = f"标的 {_px(spot)}" if spot > 0 else "标的价缺失"
    expiries = [leg.expiry for leg in options if leg.expiry]
    caption = f"{spot_text} · {_expiry_caption(expiries, today)}"
    gap = sum(1 for leg in options if not leg.entry_known and leg.last > 0)
    if gap:
        caption += " · 有腿缺开仓价，从现价起算"
    return Book(
        key=und_key,
        product=parsed.product,
        underlying=underlying,
        strategy=strategy,
        chip=_chip_text(strategy, underlying),
        title=title,
        caption=caption,
        spot=spot,
        options=options,
        futures=futures,
        shock=_shock_of(options, spot),
        fut_lots=fut_lots,
        fut_yuan=fut_yuan,
        entry_gap=gap,
        expiries=expiries,
    )


def _ingest(positions: list[dict]):
    buckets: dict[str, list[float]] = {}
    spellings: dict[str, str] = {}
    by_account: dict[str, dict[str, dict[tuple, _Pile]]] = {}
    for pos in positions or []:
        account = str(pos.get("account") or "").strip()
        instrument = str(pos.get("instrument") or "").strip()
        side = pos.get("side") or ""
        lots = float(pos.get("volume") or 0)
        if not account or not instrument or side not in ("买", "卖") or lots <= 0:
            continue
        parsed = parse_option(instrument)
        mark = _mark(pos)
        entry = _entry(pos)
        mult = _mult(pos, instrument)
        expiry = _expiry_of(pos)
        groups = by_account.setdefault(account, {"opt": {}, "fut": {}})
        if parsed is None:
            if mark > 0:
                key = instrument.lower()
                buckets.setdefault(key, []).append(mark)
                spellings.setdefault(key, instrument)
            pile = groups["fut"].get((instrument.lower(), side))
            if pile is None:
                pile = _Pile(instrument, side)
                groups["fut"][(instrument.lower(), side)] = pile
            pile.absorb(lots, entry, mark, mult, 0)
            continue
        pile = groups["opt"].get((instrument.lower(), side))
        if pile is None:
            pile = _Pile(instrument, side, parsed)
            groups["opt"][(instrument.lower(), side)] = pile
        pile.absorb(lots, entry, mark, mult, expiry)
    spot_of = {key: _median(values) for key, values in buckets.items()}
    return spot_of, spellings, by_account


def _books_from(groups: dict, spot_of: dict[str, float], spellings: dict[str, str], today: date, names: dict) -> list[Book]:
    option_piles = list(groups["opt"].values())
    if not option_piles:
        return []
    future_piles = list(groups["fut"].values())
    grouped: dict[str, list[_Pile]] = {}
    for pile in option_piles:
        grouped.setdefault(pile.parsed.underlying.lower(), []).append(pile)
    made = [
        _make_book(key, group, future_piles, spot_of, spellings, today, names)
        for key, group in grouped.items()
    ]
    made.sort(key=lambda book: (-abs(book.shock.vega_yuan), -abs(book.shock.premium or 0.0), book.underlying))
    return made


def _pour(dest: dict[tuple, _Pile], pile: _Pile) -> None:
    key = (pile.instrument.lower(), pile.side)
    into = dest.get(key)
    if into is None:
        into = _Pile(pile.instrument, pile.side, pile.parsed)
        dest[key] = into
    entry, known = pile.entry()
    into.absorb(pile.lots, entry if known else 0.0, pile.last(), pile.mult, pile.expiry)


def assemble(positions: list[dict], today: date, names: dict | None = None) -> Snapshot:
    names = names or {}
    spot_of, spellings, by_account = _ingest(positions)
    books: dict[str, list[Book]] = {}
    for account, groups in by_account.items():
        made = _books_from(groups, spot_of, spellings, today, names)
        if made:
            books[account] = made
    accounts = sorted(books, key=str.casefold)
    return Snapshot(accounts, books)


@dataclass
class Portfolio:
    """母层: one net book per underlying, plus each account's own books."""

    accounts: list[str]
    by_account: dict[str, list[Book]]
    books: list[Book]
    holders: dict[str, list[str]]


def portfolio(positions: list[dict], today: date, names: dict | None = None) -> Portfolio:
    """Fold every account into one book per underlying.

    Option lots of the same contract and side add. Futures add the same way,
    including a future held by an account that itself has no option, because
    that future still hedges the parent book. Holders are the accounts that
    actually hold the option.
    """
    names = names or {}
    spot_of, spellings, by_account = _ingest(positions)
    by_books: dict[str, list[Book]] = {}
    for account, groups in by_account.items():
        made = _books_from(groups, spot_of, spellings, today, names)
        if made:
            by_books[account] = made
    merged: dict[str, dict[tuple, _Pile]] = {"opt": {}, "fut": {}}
    holders: dict[str, list[str]] = {}
    for account, groups in by_account.items():
        seen: set[str] = set()
        for pile in groups["opt"].values():
            seen.add(pile.parsed.underlying.lower())
            _pour(merged["opt"], pile)
        for pile in groups["fut"].values():
            _pour(merged["fut"], pile)
        for key in seen:
            holders.setdefault(key, []).append(account)
    for names_held in holders.values():
        names_held.sort(key=str.casefold)
    parent = _books_from(merged, spot_of, spellings, today, names)
    accounts = sorted(by_books, key=str.casefold)
    return Portfolio(accounts, by_books, parent, holders)


def _auto_key(books: list[Book]) -> str:
    def score(book: Book) -> float:
        shock = book.shock
        return abs(shock.vega_yuan) or abs(shock.premium or 0.0) or abs(shock.delta_yuan)

    return max(books, key=score).key


def _fit(font: tkfont.Font, text: str, width: int) -> str:
    if width <= 8 or font.measure(text) <= width:
        return text
    kept = text
    while kept and font.measure(kept + "…") > width:
        kept = kept[:-1]
    return (kept + "…") if kept else "…"


class PayoffChart(tk.Canvas):
    def __init__(self, master, on_pick):
        super().__init__(master, height=300, highlightthickness=0, bd=0, bg="#161b22")
        self._on_pick = on_pick
        self._palette: dict = {}
        self._mode = "message"
        self._message = "正在读取融航…"
        self._book: Book | None = None
        self._books: list[Book] = []
        self._hits: list[tuple[float, float, str]] = []
        self._painting = False
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self._small = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self._bold = tkfont.Font(family="Microsoft YaHei UI", size=11, weight="bold")
        self.bind("<Configure>", lambda _event: self.redraw())
        self.bind("<Button-1>", self._click)
        self.bind("<MouseWheel>", self._wheel)

    def show_book(self, book: Book, palette: dict) -> None:
        self._mode = "book"
        self._book = book
        self._books = []
        self._palette = palette
        self._hits = []
        self.configure(cursor="")
        self.yview_moveto(0)
        self.configure(scrollregion=(0, 0, 0, 0))
        self.redraw()

    def show_list(self, books: list[Book], palette: dict) -> None:
        self._mode = "list"
        self._books = books
        self._book = None
        self._palette = palette
        self.configure(cursor="hand2")
        self.redraw()

    def show_message(self, text: str, palette: dict) -> None:
        self._mode = "message"
        self._message = text
        self._book = None
        self._books = []
        self._hits = []
        self._palette = palette
        self.configure(cursor="")
        self.redraw()

    def redraw(self) -> None:
        if self._painting:
            return
        self._painting = True
        try:
            self._draw()
        finally:
            self._painting = False

    def _click(self, event) -> None:
        if self._mode != "list":
            return
        y = self.canvasy(event.y)
        for top, bottom, key in self._hits:
            if top <= y <= bottom:
                self._on_pick(key)
                return

    def _wheel(self, event) -> None:
        if self._mode != "list":
            return
        self.yview_scroll(int(-event.delta / 120), "units")

    def _label(self, x: float, y: float, text: str, fill: str, anchor: str = "s") -> None:
        width = max(self.winfo_width(), 1)
        text_w = self._small.measure(text)
        if anchor in ("s", "n", "center"):
            x = min(max(x, text_w / 2 + 2), width - text_w / 2 - 2)
        elif anchor == "w":
            x = min(max(x, 2), max(width - text_w - 2, 2))
        item = self.create_text(x, y, text=text, fill=fill, anchor=anchor, font=self._small)
        box = self.bbox(item)
        if not box:
            return
        rect = self.create_rectangle(box[0] - 2, box[1] - 1, box[2] + 2, box[3] + 1, fill=self._palette["PANEL"], outline="")
        self.tag_lower(rect, item)

    def _draw(self) -> None:
        colors = self._palette or {"PANEL": "#161b22", "INK": "#e7ebf0", "MUTED": "#8b95a7"}
        self.configure(bg=colors.get("PANEL", "#161b22"))
        self.delete("all")
        self._hits = []
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        if width < 40 or height < 40:
            return
        if self._mode == "message":
            self.create_text(width / 2, height / 2, text=self._message, fill=colors.get("MUTED", "#888"), font=self._font)
            return
        if self._mode == "list":
            self._draw_list(width, colors)
            return
        if self._book is not None:
            self._draw_book(width, height, colors)

    def _draw_list(self, width: int, colors: dict) -> None:
        self.create_text(16, 16, text="点一行看这份合约的到期形状", anchor="w", fill=colors["MUTED"], font=self._small)
        headers = ("合约", "策略", "期权Δ", "Vega", "Theta", "权利金")
        stops = (16, 110, 280, 390, 500, 610)
        y = 40
        for text, x in zip(headers, stops):
            self.create_text(x, y, text=text, anchor="w", fill=colors["MUTED"], font=self._small)
        y = 58
        for book in self._books:
            shock = book.shock
            premium = "—" if shock.premium is None else _signed_money(shock.premium)
            delta = "暂缺" if shock.priced == 0 else f"{_signed_lots(shock.delta_lots)} 手"
            vega = "—" if shock.priced == 0 else _signed_money(shock.vega_yuan)
            theta = "—" if shock.priced == 0 else _signed_money(shock.theta_yuan)
            row_h = 28
            self.create_rectangle(8, y, width - 8, y + row_h - 2, fill=colors["ROW"], outline="")
            values = (book.underlying, book.strategy, delta, vega, theta, premium)
            for text, x in zip(values, stops):
                shown = _fit(self._font, text, 160 if x == 110 else 100)
                self.create_text(x, y + 13, text=shown, anchor="w", fill=colors["INK"], font=self._font)
            self._hits.append((y, y + row_h, book.key))
            y += row_h
        self.configure(scrollregion=(0, 0, width, max(y + 8, self.winfo_height())))

    def _draw_book(self, width: int, height: int, colors: dict) -> None:
        book = self._book
        title = _fit(self._bold, book.title, width - 24)
        self.create_text(width / 2, 13, text=title, fill=colors["INK"], font=self._bold)
        self.create_text(width / 2, 32, text=_fit(self._small, book.caption, width - 24), fill=colors["MUTED"], font=self._small)
        legend_bottom = self._legend(book, colors, 48, width)
        left, right, bottom = 72, 16, 28
        top = legend_bottom + 10
        plot_w = max(width - left - right, 1)
        plot_h = max(height - top - bottom, 1)
        if plot_h < 36:
            return
        points = self._points(book)
        if not points:
            self.create_text(width / 2, top + plot_h / 2, text="没有开仓价，画不出到期盈亏", fill=colors["MUTED"], font=self._font)
            return
        xs = [item[0] for item in points]
        ys = [item[1] for item in points]
        low = min(0.0, min(ys))
        high = max(0.0, max(ys))
        if book.shock.mtm is not None and book.spot > 0:
            low = min(low, book.shock.mtm)
            high = max(high, book.shock.mtm)
        span = high - low or 1.0
        low -= span * 0.12
        high += span * 0.16
        x_lo, x_hi = xs[0], xs[-1]

        def x_of(value: float) -> float:
            return left + (value - x_lo) / (x_hi - x_lo) * plot_w

        def y_of(value: float) -> float:
            return top + (high - value) / (high - low) * plot_h

        plot_bottom = top + plot_h
        for x0, x1, gain in _bands(xs, ys):
            if x1 <= x0:
                continue
            self.create_rectangle(x_of(x0), top, x_of(x1), plot_bottom, fill=_wash(colors, gain), outline="")
        zero = y_of(0.0)
        self.create_line(left, zero, width - right, zero, fill=colors["LINE"])
        if book.spot > 0 and x_lo <= book.spot <= x_hi:
            spot_x = x_of(book.spot)
            self.create_line(spot_x, top, spot_x, plot_bottom, fill=colors["MUTED"], dash=(2, 3))
        marks = _strike_marks(book)
        if len(marks) > 8 and book.spot > 0:
            ranked = sorted(marks, key=lambda item: abs(item[0] - book.spot))
            keep = {marks[0][0], marks[-1][0], ranked[0][0]}
            marks = [item for item in marks if item[0] in keep]
        label_y = top + 4
        last_right = -1e9
        for strike, text, kind in marks:
            if strike < x_lo or strike > x_hi:
                continue
            color = _CALL if kind == "call" else colors["GOLD"] if kind == "put" else colors["INK"]
            sx = x_of(strike)
            self.create_line(sx, top, sx, plot_bottom, fill=color, dash=(3, 3))
            text_w = self._small.measure(text)
            y = label_y
            if sx - text_w / 2 < last_right:
                y += 12
            self._label(sx, y, text, color, "n")
            last_right = sx + text_w / 2
        coords = []
        for price, pnl in points:
            coords.extend((x_of(price), y_of(pnl)))
        self.create_line(*coords, fill=_line_color(colors), width=2.0)
        if book.spot > 0 and x_lo <= book.spot <= x_hi:
            here = option_expiry(book, book.spot)
            sx, sy = x_of(book.spot), y_of(here)
            r = 4
            self.create_oval(sx - r, sy - r, sx + r, sy + r, fill=colors["UP"], outline=colors["UP"])
            self._label(sx, sy - 8, f"现在若到期 {_signed_money(here)}", colors["UP"], "s")
            if book.shock.mtm is not None:
                my = y_of(book.shock.mtm)
                self.create_polygon(sx, my - 5, sx + 5, my, sx, my + 5, sx - 5, my, fill=colors["PANEL"], outline=colors["UP"], width=1.5)
                self._label(sx + 8, my, f"现在重估 {_signed_money(book.shock.mtm)}", colors["UP"], "w")
        for fut in book.futures:
            if fut.entry <= 0 or fut.entry < x_lo or fut.entry > x_hi:
                continue
            if book.spot > 0 and abs(fut.entry - book.spot) / max(book.spot, 1) < 0.004:
                continue
            fx, fy = x_of(fut.entry), y_of(option_expiry(book, fut.entry))
            self.create_oval(fx - 4, fy - 4, fx + 4, fy + 4, fill=colors["TEAL"], outline=colors["TEAL"])
            word = "买入期货" if fut.sign > 0 else "卖出期货"
            self._label(fx, fy - 8, f"{word} {_px(fut.entry)}", colors["TEAL"], "s")
        for tick in _ticks(low, high):
            y = y_of(tick)
            if y < top - 1 or y > plot_bottom + 1:
                continue
            self.create_text(left - 6, y, text=_axis_money(tick), anchor="e", fill=colors["MUTED"], font=self._small)
        for tick in _ticks(x_lo, x_hi):
            x = x_of(tick)
            label = _px(tick)
            half = self._small.measure(label) / 2 + 4
            if x - half < left or x + half > width - right:
                continue
            self.create_text(x, plot_bottom + 4, text=label, anchor="n", fill=colors["MUTED"], font=self._small)
        self.create_text(width / 2, height - 8, text="期货价格", fill=colors["MUTED"], font=self._small)
        self.create_text(11, top + plot_h / 2, text="盈亏（元）", angle=90, anchor="center", fill=colors["MUTED"], font=self._small)

    def _legend(self, book: Book, colors: dict, y: float, width: int) -> None:
        items = [("line", _line_color(colors), "到期盈亏")]
        cps = {leg.cp for leg in book.options}
        if "P" in cps:
            items.append(("dash", colors["GOLD"], "认沽"))
        if "C" in cps:
            items.append(("dash", _CALL, "认购"))
        if book.futures:
            priced = [leg for leg in book.futures if leg.entry > 0]
            if len(priced) == 1:
                word = "买入期货" if priced[0].sign > 0 else "卖出期货"
                items.append(("dot", colors["TEAL"], f"{word} {_px(priced[0].entry)}"))
            elif any(leg.sign < 0 for leg in book.futures):
                items.append(("dot", colors["TEAL"], "卖出期货"))
            else:
                items.append(("dot", colors["TEAL"], "买入期货"))
        if book.spot > 0:
            items.append(("dot", colors["UP"], "现在若到期"))
            if book.shock.mtm is not None:
                items.append(("diamond", colors["UP"], "现在重估"))
        x = 12
        row = y
        for kind, color, text in items:
            need = 18 + self._small.measure(text) + 14
            if x > 12 and x + need > width - 8:
                x = 12
                row += 16
            if kind == "line":
                self.create_line(x, row, x + 14, row, fill=color, width=2)
            elif kind == "dash":
                self.create_line(x, row, x + 14, row, fill=color, dash=(3, 2))
            elif kind == "diamond":
                self.create_polygon(x + 7, row - 4, x + 11, row, x + 7, row + 4, x + 3, row, fill=colors["PANEL"], outline=color)
            else:
                self.create_oval(x + 3, row - 3, x + 9, row + 3, fill=color, outline=color)
            self.create_text(x + 18, row, text=text, anchor="w", fill=colors["MUTED"], font=self._small)
            x += need
        return row + 10

    def _points(self, book: Book) -> list[tuple[float, float]]:
        strikes = [leg.strike for leg in book.options if leg.strike > 0 and leg.curve_entry > 0]
        if not strikes:
            return []
        lo, hi = min(strikes), max(strikes)
        anchor = book.spot if book.spot > 0 else 0.5 * (lo + hi)
        body = option_expiry(book, anchor)
        step = max((hi - lo) * 0.08, anchor * 0.012, 1.0)
        limit = max(anchor * 0.2, (hi - lo) * 1.4, step * 4)
        for _step in range(28):
            left_pnl = option_expiry(book, lo)
            right_pnl = option_expiry(book, hi)
            left_done = body == 0 or left_pnl * body < 0 or lo < anchor - limit
            right_done = body == 0 or right_pnl * body < 0 or hi > anchor + limit
            if left_done and right_done:
                break
            if not left_done:
                lo -= step
            if not right_done:
                hi += step
        pad = max((hi - lo) * 0.06, step)
        lo -= pad
        hi += pad
        anchors = list(strikes)
        if book.spot > 0:
            anchors.append(book.spot)
        for fut in book.futures:
            if fut.entry > 0:
                anchors.append(fut.entry)
        xs = [lo + (hi - lo) * i / 100 for i in range(101)]
        for strike in anchors:
            xs.append(strike)
        ordered = []
        for value in sorted(xs):
            if lo <= value <= hi and (not ordered or value - ordered[-1] > 1e-6):
                ordered.append(value)
        return [(value, option_expiry(book, value)) for value in ordered]


def _bands(xs: list[float], ys: list[float]) -> list[tuple[float, float, bool]]:
    if not xs:
        return []
    spans = []
    start = xs[0]
    gain = ys[0] >= 0
    for i in range(1, len(xs)):
        y0, y1 = ys[i - 1], ys[i]
        now = y1 >= 0
        if now == gain:
            continue
        if y0 == y1:
            cross = xs[i]
        else:
            cross = xs[i - 1] + (xs[i] - xs[i - 1]) * ((0 - y0) / (y1 - y0))
        spans.append((start, cross, gain))
        start = cross
        gain = now
    spans.append((start, xs[-1], gain))
    return spans


def _strike_marks(book: Book) -> list[tuple[float, str, str]]:
    grouped: dict[float, set[str]] = {}
    for leg in book.options:
        grouped.setdefault(leg.strike, set()).add(leg.cp)
    marks = []
    for strike, cps in sorted(grouped.items()):
        if cps == {"C"}:
            marks.append((strike, f"认购 {_px(strike)}", "call"))
        elif cps == {"P"}:
            marks.append((strike, f"认沽 {_px(strike)}", "put"))
        else:
            marks.append((strike, f"跨式 {_px(strike)}", "both"))
    return marks


class GreekChart(tk.Canvas):
    def __init__(self, master):
        super().__init__(master, height=228, highlightthickness=0, bd=0, bg="#161b22")
        self._palette: dict = {}
        self._shock: Shock | None = None
        self._scope = ""
        self._premium: float | None = None
        self._message = "正在读取融航…"
        self._painting = False
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=10, weight="bold")
        self._small = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self._value = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self.bind("<Configure>", lambda _event: self.redraw())

    def show(self, shock: Shock, scope: str, palette: dict) -> None:
        self._shock = shock
        self._scope = scope
        self._premium = shock.premium
        self._palette = palette
        self.redraw()

    def show_message(self, text: str, palette: dict) -> None:
        self._shock = None
        self._message = text
        self._palette = palette
        self.redraw()

    def redraw(self) -> None:
        if self._painting:
            return
        self._painting = True
        try:
            self._draw()
        finally:
            self._painting = False

    def _draw(self) -> None:
        colors = self._palette or {"PANEL": "#161b22", "MUTED": "#8b95a7", "INK": "#e7ebf0"}
        self.configure(bg=colors.get("PANEL", "#161b22"))
        self.delete("all")
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        if width < 40 or height < 40:
            return
        if self._shock is None or self._shock.priced == 0:
            self.create_text(width / 2, 18, text="期权四项，不含期货", fill=colors.get("INK", "#eee"), font=self._font)
            self.create_text(width / 2, height / 2, text=self._message, fill=colors.get("MUTED", "#888"), font=self._value, width=width - 48)
            return
        shock = self._shock
        self.create_text(width / 2, 14, text="期权四项，不含期货", fill=colors["INK"], font=self._font)
        if self._scope:
            self.create_text(width / 2, 32, text=self._scope, fill=colors["MUTED"], font=self._small)
        label_w = 108
        left = label_w + 8
        right = width - 72
        top = 48
        bottom = height - 36
        plot_w = max(right - left, 1)
        plot_h = max(bottom - top, 1)
        values = [getattr(shock, key) for _name, _hint, key in _GREEK_ROWS]
        low = min(0.0, min(values))
        high = max(0.0, max(values))
        premium = self._premium
        largest = max(abs(value) for value in values) or 1.0
        show_premium = premium is not None and abs(premium) <= largest * 2.5 and abs(premium) >= 1
        if show_premium:
            low = min(low, premium)
            high = max(high, premium)
        if high - low < 1e-6:
            low, high = -1.0, 1.0
        span = high - low
        low -= span * 0.08
        high += span * 0.08

        def x_of(value: float) -> float:
            return left + (value - low) / (high - low) * plot_w

        zero = x_of(0.0)
        for tick in _ticks(low, high):
            x = x_of(tick)
            if abs(tick) < 1e-6:
                continue
            self.create_line(x, top, x, bottom, fill=colors["LINE"], dash=(2, 4))
        if show_premium:
            px = x_of(premium)
            self.create_line(px, top, px, bottom, fill=colors["GOLD"], dash=(4, 3), width=1.5)
        self.create_line(zero, top, zero, bottom, fill=colors["INK"])
        row_h = plot_h / 4
        for index, (name, hint, key) in enumerate(_GREEK_ROWS):
            value = getattr(shock, key)
            mid = top + row_h * (index + 0.5)
            self.create_text(16, mid - 7, text=name, anchor="w", fill=colors["INK"], font=self._font)
            self.create_text(16, mid + 9, text=hint, anchor="w", fill=colors["MUTED"], font=self._small)
            if abs(value) >= 0.5:
                color = colors["UP"] if value > 0 else colors["DN"]
                tip = x_of(value)
                bar_top = mid - 7
                bar_bot = mid + 7
                self.create_rectangle(min(zero, tip), bar_top, max(zero, tip), bar_bot, fill=color, outline=color)
                label = _signed_money(value)
                text_w = self._value.measure(label)
                if value >= 0:
                    x = tip + 4
                    anchor = "w"
                    if x + text_w > width - 4:
                        x = tip - 4
                        anchor = "e"
                else:
                    x = tip - 4
                    anchor = "e"
                    if x - text_w < left:
                        x = max(tip, zero) + 4
                        anchor = "w"
                self.create_text(x, mid, text=label, anchor=anchor, fill=color, font=self._value)
        tick_y = bottom + 4
        premium_x = x_of(premium) if show_premium else None
        for tick in _ticks(low, high):
            x = x_of(tick)
            if premium_x is not None and abs(x - premium_x) < 28:
                continue
            self.create_text(x, tick_y, text=_axis_money(tick), anchor="n", fill=colors["MUTED"], font=self._small)
        if show_premium and premium_x is not None:
            self.create_text(premium_x, tick_y, text="权利金", anchor="n", fill=colors["GOLD"], font=self._small)
        self.create_text(width / 2, height - 8, text="元     左是亏，右是赚", fill=colors["MUTED"], font=self._small)


class LegTable(tk.Frame):
    def __init__(self, master):
        super().__init__(master, bg="#161b22")
        self._palette: dict = {}
        self._rows: list[dict] = []
        self._rh = 26
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self._small = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self._bold = tkfont.Font(family="Microsoft YaHei UI", size=9, weight="bold")
        self._title = tk.Label(self, text="持仓", anchor="w", font=("Microsoft YaHei UI", 9), padx=8, pady=4)
        self._title.pack(fill="x")
        body = tk.Frame(self)
        body.pack(fill="both", expand=True)
        self._body_frame = body
        self._head = tk.Canvas(body, height=28, highlightthickness=0, bd=0)
        self._head.grid(row=0, column=0, sticky="ew")
        self._canvas = tk.Canvas(body, height=self._rh, highlightthickness=0, bd=0)
        self._canvas.grid(row=1, column=0, sticky="nsew")
        self._scroll = ttk.Scrollbar(body, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._on_scroll)
        self._foot = tk.Canvas(body, height=28, highlightthickness=0, bd=0)
        self._foot.grid(row=2, column=0, sticky="ew")
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(1, weight=0)
        self._canvas.bind("<Configure>", lambda _event: self.redraw())
        self._canvas.bind("<MouseWheel>", self._wheel)
        self._canvas.bind("<Enter>", lambda _event: self._canvas.focus_set())

    def set_rows(self, title: str, rows: list[dict], total: dict | None, palette: dict) -> None:
        self._title.configure(text=title)
        self._rows = rows
        self._total = total
        self._palette = palette
        count = max(len(rows), 1)
        self._canvas.configure(height=min(count * self._rh, 8 * self._rh))
        self._paint_chrome()
        self.redraw()

    def apply_theme(self, palette: dict) -> None:
        self._palette = palette
        self._paint_chrome()
        self.redraw()

    def _paint_chrome(self) -> None:
        colors = self._palette or {}
        panel = colors.get("PANEL", "#161b22")
        self.configure(bg=panel)
        self._body_frame.configure(bg=panel)
        self._title.configure(bg=panel, fg=colors.get("INK", "#eee"))
        self._head.configure(bg=colors.get("HEAD", panel))
        self._canvas.configure(bg=panel)
        self._foot.configure(bg=colors.get("HEAD", panel))

    def _on_scroll(self, first, last) -> None:
        self._scroll.set(first, last)
        if float(first) <= 0.001 and float(last) >= 0.999:
            self._scroll.grid_remove()
        else:
            self._scroll.grid(row=1, column=1, sticky="ns")

    def _wheel(self, event) -> None:
        self._canvas.yview_scroll(int(-event.delta / 120), "units")

    def _columns(self, width: int) -> list[tuple[str, str, int, int, str]]:
        extra = max(width - _TABLE_W - 8, 0)
        grown = {"contract": int(extra * 0.55), "pnl": extra - int(extra * 0.55)}
        columns = []
        x = 8
        for key, title, size, anchor in _TABLE:
            span = size + grown.get(key, 0)
            columns.append((key, title, x, x + span, anchor))
            x += span
        return columns

    def redraw(self) -> None:
        colors = self._palette
        if not colors:
            return
        width = max(self._canvas.winfo_width(), 1)
        columns = self._columns(width)
        self._paint_head(columns, colors, width)
        self._paint_body(columns, colors, width)
        self._paint_foot(columns, colors, width)

    def _paint_head(self, columns, colors, width: int) -> None:
        canvas = self._head
        canvas.configure(bg=colors["HEAD"])
        canvas.delete("all")
        canvas.configure(width=width)
        for _key, title, x0, x1, anchor in columns:
            x = x0 + 4 if anchor == "w" else x1 - 6
            canvas.create_text(x, 14, text=title, anchor=anchor, fill=colors["MUTED"], font=self._small)
        canvas.create_line(0, 27, width, 27, fill=colors["LINE"])

    def _paint_body(self, columns, colors, width: int) -> None:
        canvas = self._canvas
        canvas.configure(bg=colors["PANEL"])
        canvas.delete("all")
        y = 0
        if not self._rows:
            canvas.create_text(width / 2, 28, text="没有持仓", fill=colors["MUTED"], font=self._font)
            canvas.configure(scrollregion=(0, 0, width, 56))
            return
        for index, row in enumerate(self._rows):
            if row.get("section"):
                canvas.create_rectangle(0, y, width, y + self._rh, fill=colors["HEAD"], outline="")
                canvas.create_text(10, y + self._rh / 2, text=row["section"], anchor="w", fill=colors["INK"], font=self._bold)
            else:
                bg = colors["ROW_ALT"] if index % 2 else colors["ROW"]
                canvas.create_rectangle(0, y, width, y + self._rh, fill=bg, outline="")
                cells = row["cells"]
                for key, _title, x0, x1, anchor in columns:
                    text, color = cells.get(key, ("", colors["INK"]))
                    x = x0 + 4 if anchor == "w" else x1 - 6
                    canvas.create_text(x, y + self._rh / 2, text=text, anchor=anchor, fill=color or colors["INK"], font=self._font)
            y += self._rh
        canvas.configure(scrollregion=(0, 0, width, max(y, 1)))

    def _paint_foot(self, columns, colors, width: int) -> None:
        canvas = self._foot
        canvas.configure(bg=colors["HEAD"])
        canvas.delete("all")
        total = getattr(self, "_total", None)
        if not total:
            canvas.configure(height=0)
            return
        canvas.configure(height=28, width=width)
        canvas.create_line(0, 0, width, 0, fill=colors["LINE"])
        for key, _title, x0, x1, anchor in columns:
            text, color = total.get(key, ("", colors["INK"]))
            if not text:
                continue
            x = x0 + 4 if anchor == "w" else x1 - 6
            canvas.create_text(x, 14, text=text, anchor=anchor, fill=color or colors["INK"], font=self._bold)


def _greek_note(shock: Shock, fut_lots: float, fut_yuan: float) -> str:
    if shock.priced == 0 and shock.skipped:
        note = "这组期权算不出希腊值。常见原因是没有对应期货的最新价，或报价到不了隐含波动。"
    elif shock.skipped:
        note = f"{shock.skipped} 笔没有算进四项（缺标的价、到期日，或隐波不可用）。"
    else:
        note = "Delta 是标的涨 1% 的方向盈亏。Gamma 只是这次变动里的曲率，不要和 Delta 加在一起当成总盈亏。Theta 过 1 个日历日，Vega 是隐含波动升 1 个百分点。"
    if abs(fut_lots) > 1e-9:
        note += f" 同合约期货{_fut_words(fut_lots)}没有算进这四项，涨 1% 约 {_signed_money(fut_yuan)}。"
    return note


def _summary(books: list[Book], current: Book | None, showing_all: bool) -> str:
    if not books:
        return ""
    shock = sum_shocks(books)
    fut_lots = sum(book.fut_lots for book in books)
    if len(books) == 1:
        head = f"{books[0].underlying} {books[0].strategy}"
    else:
        head = f"全账户 {len(books)} 个合约"
    bits = [head]
    if shock.priced == 0 and shock.skipped:
        bits.append("希腊值暂缺")
    else:
        bits.append(f"期权 Δ {_signed_lots(shock.delta_lots)} 手")
        bits.append(f"Vega {_signed_money(shock.vega_yuan)}")
        bits.append(f"Theta {_signed_money(shock.theta_yuan)}/日")
    if abs(fut_lots) > 1e-9:
        bits.append(f"期货 {_fut_words(fut_lots)}")
    if shock.premium is not None:
        bits.append(f"权利金 {_signed_money(shock.premium)}")
    line = " · ".join(bits)
    if len(books) == 1 or showing_all or current is None:
        return line
    book = current
    detail = [f"当前 {book.underlying} {book.strategy}"]
    if book.shock.priced:
        detail.append(f"期权 Δ {_signed_lots(book.shock.delta_lots)} 手")
    if abs(book.fut_lots) > 1e-9:
        detail.append(f"期货 {_fut_words(book.fut_lots)}")
    if book.shock.premium is not None:
        detail.append(f"权利金 {_signed_money(book.shock.premium)}")
    if book.shock.mtm is not None:
        detail.append(f"浮盈 {_signed_money(book.shock.mtm)}")
    return line + "\n" + " · ".join(detail)


def _tone(palette: dict, value: float | None) -> str:
    if value is None or abs(value) < 0.5:
        return palette["INK"]
    return palette["UP"] if value > 0 else palette["DN"]


def _leg_rows(books: list[Book], palette: dict, sections: bool) -> tuple[list[dict], dict | None]:
    rows = []
    delta = 0.0
    delta_known = False
    vega = 0.0
    vega_known = False
    theta = 0.0
    theta_known = False
    pnl = 0.0
    pnl_known = False
    for book in books:
        if sections:
            rows.append({"section": f"{book.underlying}    {book.strategy}"})
        legs = list(book.options) + list(book.futures)
        legs.sort(key=lambda leg: (0 if leg.kind == "option" else 1, leg.strike, 0 if leg.cp == "P" else 1, leg.side, leg.contract))
        for leg in legs:
            side_color = palette["UP"] if leg.side == "买" else palette["DN"]
            lots_delta = leg.delta_lots()
            leg_vega = leg.vega_yuan()
            leg_theta = leg.theta_yuan()
            leg_pnl = leg.pnl()
            if lots_delta is not None:
                delta += lots_delta
                delta_known = True
            if leg_vega is not None:
                vega += leg_vega
                vega_known = True
            if leg_theta is not None:
                theta += leg_theta
                theta_known = True
            if leg_pnl is not None:
                pnl += leg_pnl
                pnl_known = True
            if leg.kind == "future":
                iv_text, iv_color = "—", palette["MUTED"]
                strike_text = "—"
            elif leg.expired:
                iv_text, iv_color = "到期", palette["MUTED"]
                strike_text = _px(leg.strike)
            elif leg.iv is None:
                iv_text, iv_color = "—", palette["MUTED"]
                strike_text = _px(leg.strike)
            else:
                iv_text = f"{leg.iv * 100:.1f}%"
                iv_color = palette["INK"] if leg.ok else palette["MUTED"]
                strike_text = _px(leg.strike)
            rows.append({
                "cells": {
                    "contract": (leg.contract, palette["INK"]),
                    "side": (leg.side, side_color),
                    "lots": (_lot_count(leg.lots), palette["INK"]),
                    "strike": (strike_text, palette["INK"]),
                    "entry": (_px(leg.entry) if leg.entry > 0 else "—", palette["INK"]),
                    "last": (_px(leg.last) if leg.last > 0 else "—", palette["INK"]),
                    "iv": (iv_text, iv_color),
                    "delta": ("—" if lots_delta is None else _signed_lots(lots_delta), _tone(palette, lots_delta)),
                    "vega": ("—" if leg_vega is None else _signed_money(leg_vega), _tone(palette, leg_vega)),
                    "theta": ("—" if leg_theta is None else _signed_money(leg_theta), _tone(palette, leg_theta)),
                    "pnl": ("—" if leg_pnl is None else _signed_money(leg_pnl), _tone(palette, leg_pnl)),
                }
            })
    if not rows:
        return [], None
    total = {
        "contract": ("合计", palette["INK"]),
        "delta": ("—" if not delta_known else _signed_lots(delta), _tone(palette, delta)),
        "vega": ("—" if not vega_known else _signed_money(vega), _tone(palette, vega)),
        "theta": ("—" if not theta_known else _signed_money(theta), _tone(palette, theta)),
        "pnl": ("—" if not pnl_known else _signed_money(pnl), _tone(palette, pnl)),
    }
    return rows, total


class ExposurePage(tk.Frame):
    def __init__(self, master, palette: dict, names: dict | None = None):
        super().__init__(master, bg=palette["BG"])
        self.palette = dict(palette)
        self._names = dict(names or {})
        self._positions: list[dict] = []
        self._ready = False
        self._account = ""
        self._picked = ""
        self._sig = None
        self._chip_sig = None
        self._chip_widgets: list[tk.Label] = []
        self._menu_open = False
        self._suppress_open = False
        self._armed_account: str | None = None
        self._queued = False
        self._dirty = False
        self._build()

    def _build(self) -> None:
        colors = self.palette
        head = tk.Frame(self, bg=colors["BAR"])
        head.pack(fill="x")
        self._head = head
        strip = tk.Frame(head, bg=colors["TEAL"], width=3)
        strip.pack(side="left", fill="y")
        self._strip = strip
        right = tk.Frame(head, bg=colors["BAR"])
        right.pack(side="right", padx=12, pady=8)
        self._right = right
        self._acct_meta = tk.Label(right, text="", bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 8))
        self._acct_meta.pack(anchor="e")
        row = tk.Frame(right, bg=colors["BAR"])
        row.pack(anchor="e", pady=(4, 0))
        self._acct_row = row
        self._acct_word = tk.Label(row, text="账户", bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 9))
        self._acct_word.pack(side="left", padx=(0, 6))
        self._acct_btn = tk.Button(
            row,
            text="暂无  ▾",
            command=self._open_account_menu,
            bg=colors["FIELD"],
            fg=colors["INK"],
            activebackground=colors["PICK"],
            activeforeground=colors["INK"],
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=colors["LINE"],
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
            padx=8,
            pady=1,
        )
        self._acct_btn.pack(side="left")
        self._menu = tk.Menu(self, tearoff=0)
        titles = tk.Frame(head, bg=colors["BAR"])
        titles.pack(side="left", fill="x", expand=True, padx=10, pady=8)
        self._titles = titles
        self._title = tk.Label(
            titles, text="期权敞口", bg=colors["BAR"], fg=colors["INK"],
            font=("Microsoft YaHei UI", 12, "bold"), anchor="w",
        )
        self._title.pack(anchor="w")
        self._sub = tk.Label(
            titles,
            text="选一个有期权的账户。上图是这份期权持有到期的盈亏，用来看是哪一种结构。下图是此刻的 Delta、Theta、Vega、Gamma，不含期货。红为盈，绿为亏。",
            bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 9),
            anchor="w", justify="left", wraplength=880,
        )
        self._sub.pack(anchor="w", fill="x")
        self._summary = tk.Label(
            self, text="", bg=colors["BAR"], fg=colors["INK"],
            font=("Microsoft YaHei UI", 9), anchor="w", justify="left", wraplength=880, padx=14, pady=4,
        )
        self._summary.pack(fill="x")
        self._chip_row = tk.Frame(self, bg=colors["BAR"], height=28)
        self._chip_row.pack(fill="x", padx=12, pady=(0, 4))
        self._chip_row.pack_propagate(False)
        body = tk.Frame(self, bg=colors["BG"])
        body.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._body = body
        payoff_card = tk.Frame(body, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        payoff_card.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
        greek_card = tk.Frame(body, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        greek_card.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        table_card = tk.Frame(body, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        table_card.grid(row=2, column=0, sticky="ew")
        self._cards = (payoff_card, greek_card, table_card)
        self._payoff = PayoffChart(payoff_card, self._select)
        self._payoff.configure(height=210)
        self._payoff.pack(fill="both", expand=True)
        self._greeks = GreekChart(greek_card)
        self._greeks.configure(height=176)
        self._greeks.pack(fill="x")
        self._note = tk.Label(
            greek_card, text="", bg=colors["PANEL"], fg=colors["MUTED"],
            font=("Microsoft YaHei UI", 8), anchor="w", justify="left", wraplength=880, padx=10, pady=4,
        )
        self._note.pack(fill="x")
        self._table = LegTable(table_card)
        self._table.pack(fill="both", expand=True)
        body.grid_rowconfigure(0, weight=1)
        body.grid_rowconfigure(2, weight=0)
        body.grid_columnconfigure(0, weight=1)
        self.bind("<Configure>", self._reflow)

    def _reflow(self, event=None) -> None:
        if event is not None and event.widget is not self:
            return
        width = max(self.winfo_width() - 48, 240)
        self._sub.configure(wraplength=width)
        self._summary.configure(wraplength=width)
        self._note.configure(wraplength=max(width - 8, 200))
        self._flow_chips()

    def _flow_chips(self) -> None:
        width = self._chip_row.winfo_width()
        if width < 20:
            width = max(self.winfo_width() - 24, 200)
        x = y = 0
        line_h = 0
        for chip in self._chip_widgets:
            chip.update_idletasks()
            chip_w = chip.winfo_reqwidth()
            chip_h = chip.winfo_reqheight()
            if x and x + chip_w > width:
                x = 0
                y += line_h + 4
                line_h = 0
            chip.place(x=x, y=y)
            x += chip_w + 6
            line_h = max(line_h, chip_h)
        height = max(y + line_h, 1) if self._chip_widgets else 0
        if int(float(self._chip_row.cget("height"))) != height:
            self._chip_row.configure(height=height)

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        colors = self.palette
        self.configure(bg=colors["BG"])
        for widget in (self._head, self._titles, self._right, self._acct_row, self._chip_row, self._summary):
            widget.configure(bg=colors["BAR"])
        self._strip.configure(bg=colors["TEAL"])
        self._title.configure(bg=colors["BAR"], fg=colors["INK"])
        for widget in (self._sub, self._acct_word, self._acct_meta):
            widget.configure(bg=colors["BAR"], fg=colors["MUTED"])
        self._summary.configure(bg=colors["BAR"], fg=colors["INK"])
        self._acct_btn.configure(
            bg=colors["FIELD"], fg=colors["INK"], activebackground=colors["PICK"],
            activeforeground=colors["INK"], highlightbackground=colors["LINE"],
        )
        self._body.configure(bg=colors["BG"])
        for card in self._cards:
            card.configure(bg=colors["PANEL"], highlightbackground=colors["LINE"])
        self._note.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        self._menu.configure(bg=colors["BAR"], fg=colors["INK"], activebackground=colors["PICK"], activeforeground=colors["INK"], bd=0)
        self._table.apply_theme(colors)
        self._chip_sig = None
        self._sig = None
        if self.winfo_ismapped():
            self._refresh()

    def notify_shown(self) -> None:
        self._sig = None
        self._refresh()
        self.after(40, self._reflow)

    def feed(self, positions: list[dict], ready: bool = False) -> None:
        self._positions = positions or []
        self._ready = ready
        self._dirty = True
        try:
            if self.winfo_ismapped() and not self._queued:
                self._queued = True
                self.after(200, self._flush)
        except tk.TclError:
            return

    def _flush(self) -> None:
        self._queued = False
        if not self.winfo_exists() or not self._dirty or not self.winfo_ismapped():
            return
        self._dirty = False
        self._refresh()

    def _refresh(self) -> None:
        try:
            snap = assemble(self._positions, date.today(), self._names)
        except Exception:
            LOG.exception("exposure assemble")
            return
        if not self._ready and not snap.accounts:
            self._render_empty("正在读取融航…")
            return
        if not snap.accounts:
            self._account = ""
            self._render_empty("现在没有账户持有期权")
            return
        if self._account not in snap.books:
            self._account = snap.accounts[0]
            self._picked = ""
        books = snap.books[self._account]
        keys = {book.key for book in books}
        if self._picked == "*" and len(books) < 2:
            self._picked = ""
        if self._picked != "*" and self._picked not in keys:
            self._picked = ""
        if not self._picked:
            self._picked = _auto_key(books)
        sig = _view_sig(books, self._account, self._picked)
        self._sync_accounts(snap.accounts)
        if sig == self._sig and self._payoff.winfo_width() > 40:
            return
        self._sig = sig
        self._render(books)

    def _render_empty(self, message: str) -> None:
        self._sig = None
        self._summary.configure(text="")
        self._note.configure(text="")
        self._sync_accounts([])
        self._set_chips([])
        self._payoff.show_message(message, self.palette)
        self._greeks.show_message(message, self.palette)
        self._table.set_rows("持仓", [], None, self.palette)

    def _render(self, books: list[Book]) -> None:
        showing_all = self._picked == "*" and len(books) > 1
        current = None if showing_all else next((book for book in books if book.key == self._picked), books[0])
        self._summary.configure(text=_summary(books, current, showing_all))
        self._set_chips(books)
        if showing_all:
            shock = sum_shocks(books)
            fut_lots = sum(book.fut_lots for book in books)
            fut_yuan = sum(book.fut_yuan for book in books)
            self._payoff.show_list(books, self.palette)
            scope = f"全账户 · {len(books)} 个合约"
            rows, total = _leg_rows(books, self.palette, sections=True)
            title = f"全部持仓 · {sum(len(book.options) + len(book.futures) for book in books)} 笔"
        else:
            shock = current.shock
            fut_lots = current.fut_lots
            fut_yuan = current.fut_yuan
            self._payoff.show_book(current, self.palette)
            scope = f"{current.underlying} · {current.strategy}"
            rows, total = _leg_rows([current], self.palette, sections=False)
            title = f"{current.underlying} 持仓 · {len(current.options) + len(current.futures)} 笔"
        if shock.priced == 0:
            self._greeks.show_message("希腊值先空着。需要对应期货的最新价，以及还能算出隐含波动的报价。", self.palette)
        else:
            self._greeks.show(shock, scope, self.palette)
        self._note.configure(text=_greek_note(shock, fut_lots, fut_yuan))
        self._table.set_rows(title, rows, total, self.palette)

    def _select(self, key: str) -> None:
        if key == self._picked:
            return
        self._picked = key
        self._sig = None
        self._refresh()

    def _set_chips(self, books: list[Book]) -> None:
        items = []
        if len(books) > 1:
            items.append(("*", "全部"))
        for book in books:
            items.append((book.key, book.chip))
        colors = self.palette
        sig = (tuple(items), self._picked, colors.get("PICK"), colors.get("FIELD"), colors.get("INK"))
        if sig == self._chip_sig:
            return
        self._chip_sig = sig
        for widget in self._chip_widgets:
            widget.destroy()
        self._chip_widgets = []
        for key, text in items:
            selected = key == self._picked
            chip = tk.Label(
                self._chip_row,
                text=text,
                bg=colors["PICK"] if selected else colors["FIELD"],
                fg=colors["INK"] if selected else colors["MUTED"],
                font=("Microsoft YaHei UI", 9),
                padx=8,
                pady=2,
                cursor="hand2",
            )
            chip.bind("<Button-1>", lambda _event, name=key: self._select(name))
            self._chip_widgets.append(chip)
        self._flow_chips()

    def _sync_accounts(self, accounts: list[str]) -> None:
        colors = self.palette
        label = f"{self._account}  ▾" if self._account else "暂无  ▾"
        if self._acct_btn.cget("text") != label:
            self._acct_btn.configure(text=label)
        meta = f"{len(accounts)} 户有期权" if accounts else ("正在读取" if not self._ready else "没有期权户")
        if self._acct_meta.cget("text") != meta:
            self._acct_meta.configure(text=meta)
        if self._menu_open:
            return
        frozen = (tuple(accounts), self._account)
        if getattr(self._menu, "_choices", None) == frozen:
            return
        self._menu.delete(0, "end")
        for name in accounts:
            mark = "  ●" if name == self._account else ""
            self._menu.add_command(label=f"{name}{mark}", command=lambda n=name: self._arm_account(n))
        self._menu._choices = frozen
        self._menu.configure(
            bg=colors["BAR"], fg=colors["INK"], activebackground=colors["PICK"],
            activeforeground=colors["INK"], bd=0,
        )

    def _arm_account(self, name: str) -> None:
        # Windows delivers this after tk_popup has returned, and a radio entry
        # often ignores the first click. Remember the row and switch once.
        self._armed_account = name
        if not self._menu_open:
            self.after_idle(self._finish_account_menu)

    def _open_account_menu(self) -> None:
        if self._menu_open or self._suppress_open or not self._account:
            return
        self._menu_open = True
        self._armed_account = None
        self.after_idle(self._popup_account_menu)

    def _popup_account_menu(self) -> None:
        try:
            if not self.winfo_exists():
                self._menu_open = False
                return
            self._menu.tk_popup(
                self._acct_btn.winfo_rootx(),
                self._acct_btn.winfo_rooty() + self._acct_btn.winfo_height(),
            )
        except tk.TclError:
            pass
        self.after_idle(self._finish_account_menu)

    def _finish_account_menu(self) -> None:
        if not self.winfo_exists():
            return
        chosen = self._armed_account
        self._armed_account = None
        # The click that closes the menu is also handed to the button under it.
        # Swallow that extra click so the list does not open again.
        self._suppress_open = True
        self._menu_open = False
        if chosen and chosen != self._account:
            self._account = chosen
            self._picked = ""
            self._sig = None
            self._refresh()
        self.after_idle(self._release_account_click)

    def _release_account_click(self) -> None:
        self._suppress_open = False


def _view_sig(books: list[Book], account: str, picked: str) -> tuple:
    parts: list = [account, picked, len(books)]
    for book in books:
        shock = book.shock
        parts.append((
            book.key,
            book.strategy,
            round(book.spot, 4),
            round(shock.delta_yuan, 1),
            round(shock.vega_yuan, 1),
            round(shock.theta_yuan, 1),
            round(shock.gamma_yuan, 1),
            None if shock.premium is None else round(shock.premium, 1),
            None if shock.mtm is None else round(shock.mtm, 1),
            tuple((leg.contract, leg.side, leg.lots, round(leg.last, 4), round(leg.entry, 4)) for leg in book.options + book.futures),
        ))
    return tuple(parts)


def _portfolio_note(books: list[Book], shock: Shock) -> str:
    bits = []
    if len(books) > 1 and shock.priced:
        top = max(books, key=lambda book: abs(book.shock.vega_yuan))
        total = sum(abs(book.shock.vega_yuan) for book in books)
        if total > 0.5:
            share = abs(top.shock.vega_yuan) / total * 100
            bits.append(f"Vega 最集中在 {top.underlying}，占 {share:.0f}%")
    fut_lots = sum(book.fut_lots for book in books)
    fut_yuan = sum(book.fut_yuan for book in books)
    if abs(fut_lots) > 1e-9:
        bits.append(f"期货合计{_fut_words(fut_lots)}，没有算进四项，涨 1% 约 {_signed_money(fut_yuan)}")
    if shock.priced == 0 and shock.skipped:
        bits.append("希腊值暂缺。需要对应期货的最新价，以及还能算出隐含波动的报价。")
    elif shock.skipped:
        bits.append(f"{shock.skipped} 笔没有算进四项。")
    return " · ".join(bits)


def _holder_label(holders: list[str]) -> str:
    if len(holders) <= 1:
        return holders[0] if holders else ""
    return f"{len(holders)}户"


def _risk_rows_from_books(books: list[Book], who_of) -> list[dict]:
    rows = []
    for book in books:
        shock = book.shock
        known = shock.priced > 0
        detail = book.strategy or "自定义"
        if known:
            detail = f"Δ {_signed_lots(shock.delta_lots)} 手 · {detail}"
        rows.append({
            "name": book.underlying,
            "who": who_of(book),
            "detail": detail,
            "delta": shock.delta_yuan if known else None,
            "vega": shock.vega_yuan if known else None,
            "theta": shock.theta_yuan if known else None,
            "gamma": shock.gamma_yuan if known else None,
        })
    return rows


def _account_rows(view: Portfolio) -> list[dict]:
    ranked = []
    for account in view.accounts:
        books = view.by_account[account]
        shock = sum_shocks(books)
        ranked.append((abs(shock.vega_yuan), abs(shock.delta_yuan), account, books, shock))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2].casefold()))
    rows = []
    for _vega, _delta, account, books, shock in ranked:
        known = shock.priced > 0
        names = [book.underlying for book in books]
        detail = "、".join(names[:4])
        if len(names) > 4:
            detail += "…"
        if known:
            detail = f"Δ {_signed_lots(shock.delta_lots)} 手 · {detail}"
        rows.append({
            "name": account,
            "who": f"{len(books)}个",
            "detail": detail,
            "delta": shock.delta_yuan if known else None,
            "vega": shock.vega_yuan if known else None,
            "theta": shock.theta_yuan if known else None,
            "gamma": shock.gamma_yuan if known else None,
        })
    return rows


def _portfolio_sig(view: Portfolio) -> tuple:
    parts: list = [tuple(view.accounts)]
    for book in view.books:
        shock = book.shock
        parts.append((
            book.key,
            book.strategy,
            tuple(view.holders.get(book.key, ())),
            round(shock.delta_lots, 3),
            round(shock.delta_yuan, 1),
            round(shock.vega_yuan, 1),
            round(shock.theta_yuan, 1),
            round(shock.gamma_yuan, 1),
            None if shock.mtm is None else round(shock.mtm, 1),
            round(book.fut_lots, 3),
            shock.priced,
        ))
    return tuple(parts)


class _Tiles(tk.Frame):
    """Five headlines for the whole option book."""

    def __init__(self, master, palette: dict):
        super().__init__(master, bg=palette["BG"])
        self._palette = dict(palette)
        self._cards: list[tk.Frame] = []
        self._names: list[tk.Label] = []
        self._values: list[tk.Label] = []
        self._hints: list[tk.Label] = []
        titles = ("期权 Δ", "Vega", "Theta", "Gamma", "浮盈")
        for index, title in enumerate(titles):
            card = tk.Frame(self, bg=palette["PANEL"], highlightthickness=1, highlightbackground=palette["LINE"])
            card.pack(side="left", fill="both", expand=True, padx=(0 if index == 0 else 6, 0))
            name = tk.Label(card, text=title, bg=palette["PANEL"], fg=palette["MUTED"], font=("Microsoft YaHei UI", 8), anchor="w")
            name.pack(fill="x", padx=10, pady=(6, 0))
            value = tk.Label(card, text="—", bg=palette["PANEL"], fg=palette["INK"], font=("Microsoft YaHei UI", 13, "bold"), anchor="w")
            value.pack(fill="x", padx=10)
            hint = tk.Label(card, text="", bg=palette["PANEL"], fg=palette["MUTED"], font=("Microsoft YaHei UI", 8), anchor="w")
            hint.pack(fill="x", padx=10, pady=(0, 6))
            self._cards.append(card)
            self._names.append(name)
            self._values.append(value)
            self._hints.append(hint)

    def clear(self, palette: dict) -> None:
        self.show(Shock(), palette, blank=True)

    def show(self, shock: Shock, palette: dict, blank: bool = False) -> None:
        self.apply_theme(palette)
        specs = (
            self._delta_tile(shock, blank),
            self._money_tile(shock, "vega_yuan", "升 1 点", blank),
            self._money_tile(shock, "theta_yuan", "过 1 日", blank),
            self._money_tile(shock, "gamma_yuan", "曲率", blank),
            self._mtm_tile(shock, blank),
        )
        for widget, (text, hint, color) in zip(self._values, specs):
            widget.configure(text=text, fg=color)
        for widget, (_text, hint, _color) in zip(self._hints, specs):
            widget.configure(text=hint)

    def _delta_tile(self, shock: Shock, blank: bool):
        if blank or shock.priced == 0:
            return "—", "涨 1%", self._palette["MUTED"]
        text = f"{_signed_lots(shock.delta_lots)} 手"
        hint = f"涨 1% {_signed_money(shock.delta_yuan)}"
        return text, hint, _tone(self._palette, shock.delta_yuan)

    def _money_tile(self, shock: Shock, key: str, hint: str, blank: bool):
        if blank or shock.priced == 0:
            return "—", hint, self._palette["MUTED"]
        value = getattr(shock, key)
        return _signed_money(value), hint, _tone(self._palette, value)

    def _mtm_tile(self, shock: Shock, blank: bool):
        if blank or shock.mtm is None:
            return "—", "权利金 —", self._palette["MUTED"]
        premium = "权利金 —" if shock.premium is None else f"权利金 {_signed_money(shock.premium)}"
        return _signed_money(shock.mtm), premium, _tone(self._palette, shock.mtm)

    def apply_theme(self, palette: dict) -> None:
        self._palette = dict(palette)
        self.configure(bg=palette["BG"])
        for card, name, hint in zip(self._cards, self._names, self._hints):
            card.configure(bg=palette["PANEL"], highlightbackground=palette["LINE"])
            name.configure(bg=palette["PANEL"], fg=palette["MUTED"])
            hint.configure(bg=palette["PANEL"], fg=palette["MUTED"])
        for value in self._values:
            value.configure(bg=palette["PANEL"])


class RiskPane(tk.Frame):
    """One row per contract or account. Bars share a zero so long and short compare."""

    def __init__(self, master, name_header: str):
        super().__init__(master, bg="#161b22")
        self._name_header = name_header
        self._palette: dict = {}
        self._rows: list[dict] = []
        self._message = ""
        self._painting = False
        self._seen = (0, 0)
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self._small = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self._head = tk.Canvas(self, height=22, highlightthickness=0, bd=0)
        self._body = tk.Canvas(self, highlightthickness=0, bd=0)
        self._head.pack(fill="x")
        self._body.pack(fill="both", expand=True)
        self._body.bind("<Configure>", self._resized)
        self._body.bind("<MouseWheel>", self._wheel)

    def body_width(self) -> int:
        return self._body.winfo_width()

    def show(self, rows: list[dict], palette: dict) -> None:
        self._rows = rows
        self._message = ""
        self._palette = palette
        self.redraw()

    def show_message(self, text: str, palette: dict) -> None:
        self._rows = []
        self._message = text
        self._palette = palette
        self.redraw()

    def apply_theme(self, palette: dict) -> None:
        self._palette = palette
        self.redraw()

    def _resized(self, event) -> None:
        if event.widget is not self._body:
            return
        size = (event.width, event.height)
        if size == self._seen or event.width < 2:
            return
        self._seen = size
        self.redraw()

    def _wheel(self, event) -> None:
        self._body.yview_scroll(int(-event.delta / 120), "units")

    def redraw(self) -> None:
        if self._painting:
            return
        self._painting = True
        try:
            self._draw()
        finally:
            self._painting = False

    def _tracks(self, width: int):
        left = 12
        right = 12
        gap = 8
        gamma_w = 72 if width >= 760 else 0
        name_w = 228

        def track(name: float) -> float:
            return (width - left - name - gamma_w - right - gap * 2) / 3

        while name_w > 112 and track(name_w) < 96:
            name_w -= 16
        track_w = max(track(name_w), 36)
        xs = [left + name_w + index * (track_w + gap) for index in range(3)]
        return left, name_w, gamma_w, track_w, xs

    def _paint_metric(self, x: float, mid: float, width: float, value: float | None, peak: float, colors: dict) -> None:
        num_w = 64
        bar_w = max(width - num_w, 8)
        zero = x + bar_w / 2
        self._body.create_line(zero, mid - 8, zero, mid + 8, fill=colors["LINE"])
        if value is None:
            self._body.create_text(x + width - 2, mid, text="暂缺", anchor="e", fill=colors["MUTED"], font=self._small)
            return
        if abs(value) >= 0.5 and peak > 0:
            half = max(bar_w / 2 - 1, 1)
            tip = zero + max(-1.0, min(1.0, value / peak)) * half
            color = colors["UP"] if value > 0 else colors["DN"]
            self._body.create_rectangle(min(zero, tip), mid - 5, max(zero, tip), mid + 5, fill=color, outline="")
        self._body.create_text(x + width - 2, mid, text=_signed_money(value), anchor="e", fill=_tone(colors, value), font=self._small)

    def _draw(self) -> None:
        colors = self._palette or {
            "PANEL": "#161b22", "INK": "#e7ebf0", "MUTED": "#8b95a7", "LINE": "#2c3440",
            "ROW_ALT": "#1c232e", "UP": "#f05252", "DN": "#3dbe80",
        }
        panel = colors.get("PANEL", "#161b22")
        self.configure(bg=panel)
        self._head.configure(bg=panel)
        self._body.configure(bg=panel)
        self._head.delete("all")
        self._body.delete("all")
        width = max(self._body.winfo_width(), 1)
        height = max(self._body.winfo_height(), 1)
        if width < 40:
            return
        left, name_w, gamma_w, track_w, xs = self._tracks(width)
        self._head.create_text(left, 12, text=self._name_header, anchor="w", fill=colors["MUTED"], font=self._small)
        for title, x in zip(("Δ 涨1%", "Vega", "Theta"), xs):
            self._head.create_text(x, 12, text=title, anchor="w", fill=colors["MUTED"], font=self._small)
        if gamma_w:
            self._head.create_text(width - 12, 12, text="Γ", anchor="e", fill=colors["MUTED"], font=self._small)
        if self._message or not self._rows:
            self._body.create_text(width / 2, max(height / 2, 24), text=self._message or "没有期权", fill=colors["MUTED"], font=self._font)
            self._body.configure(scrollregion=(0, 0, width, height))
            return
        peaks = []
        for key in ("delta", "vega", "theta"):
            values = [abs(row[key]) for row in self._rows if row.get(key) is not None]
            peaks.append(max(values) if values else 1.0)
        row_h = 44
        y = 2
        for index, row in enumerate(self._rows):
            if index % 2 == 1:
                self._body.create_rectangle(4, y, width - 4, y + row_h - 2, fill=colors.get("ROW_ALT", panel), outline="")
            who = row.get("who") or ""
            who_w = self._small.measure(who) + 8 if who else 0
            name = _fit(self._font, row.get("name") or "", max(name_w - who_w - 4, 24))
            self._body.create_text(left, y + 13, text=name, anchor="w", fill=colors["INK"], font=self._font)
            if who:
                self._body.create_text(left + self._font.measure(name) + 6, y + 13, text=who, anchor="w", fill=colors["MUTED"], font=self._small)
            detail = _fit(self._small, row.get("detail") or "", max(name_w - 4, 24))
            self._body.create_text(left, y + 31, text=detail, anchor="w", fill=colors["MUTED"], font=self._small)
            for key, x, peak in zip(("delta", "vega", "theta"), xs, peaks):
                self._paint_metric(x, y + 16, track_w, row.get(key), peak, colors)
            if gamma_w:
                gamma = row.get("gamma")
                if gamma is None:
                    text, color = "—", colors["MUTED"]
                else:
                    text, color = _signed_money(gamma), _tone(colors, gamma)
                self._body.create_text(width - 12, y + 16, text=text, anchor="e", fill=color, font=self._small)
            y += row_h
        self._body.configure(scrollregion=(0, 0, width, max(y + 4, height)))


class PortfolioPage(tk.Frame):
    """母层观测 · 期权敞口. The whole filtered book, not one account's payoff."""

    def __init__(self, master, palette: dict, names: dict | None = None):
        super().__init__(master, bg=palette["BG"])
        self.palette = dict(palette)
        self._names = dict(names or {})
        self._positions: list[dict] = []
        self._ready = False
        self._sig = None
        self._queued = False
        self._dirty = False
        self._build()

    def _build(self) -> None:
        colors = self.palette
        head = tk.Frame(self, bg=colors["BAR"])
        head.pack(fill="x")
        self._head = head
        strip = tk.Frame(head, bg=colors["TEAL"], width=3)
        strip.pack(side="left", fill="y")
        self._strip = strip
        self._meta = tk.Label(head, text="", bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 9))
        self._meta.pack(side="right", padx=14)
        titles = tk.Frame(head, bg=colors["BAR"])
        titles.pack(side="left", fill="x", expand=True, padx=10, pady=8)
        self._titles = titles
        self._title = tk.Label(
            titles, text="期权敞口", bg=colors["BAR"], fg=colors["INK"],
            font=("Microsoft YaHei UI", 12, "bold"), anchor="w",
        )
        self._title.pack(anchor="w")
        self._sub = tk.Label(
            titles,
            text="当前筛选里的账户合成一本。金额是整本期权的风险，条的长短是这项在各合约或各账户之间的相对大小。四项不含期货。红为盈，绿为亏。",
            bg=colors["BAR"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 9),
            anchor="w", justify="left", wraplength=880,
        )
        self._sub.pack(anchor="w", fill="x")
        self._tiles = _Tiles(self, colors)
        self._tiles.pack(fill="x", padx=8, pady=(8, 2))
        self._note = tk.Label(
            self, text="", bg=colors["BG"], fg=colors["MUTED"],
            font=("Microsoft YaHei UI", 8), anchor="w", justify="left", wraplength=880, padx=4,
        )
        self._note.pack(fill="x", padx=12, pady=(0, 4))
        body = tk.Frame(self, bg=colors["BG"])
        body.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._body = body
        self._contract_card, self._contract_cap, self._contract_title, self._contract_hint, self._contracts = self._section(
            body, "按合约", "同一标的已合并，按 |Vega| 排序", "合约",
        )
        self._account_card, self._account_cap, self._account_title, self._account_hint, self._accounts = self._section(
            body, "按账户", "各账户单独计算，按 |Vega| 排序", "账户",
        )
        self._contract_card.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
        self._account_card.grid(row=1, column=0, sticky="nsew")
        body.grid_rowconfigure(0, weight=3)
        body.grid_rowconfigure(1, weight=2)
        body.grid_columnconfigure(0, weight=1)
        self.bind("<Configure>", self._reflow)

    def _section(self, parent, title: str, hint: str, header: str):
        colors = self.palette
        card = tk.Frame(parent, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        cap = tk.Frame(card, bg=colors["PANEL"])
        cap.pack(fill="x", padx=10, pady=(6, 0))
        label = tk.Label(cap, text=title, bg=colors["PANEL"], fg=colors["INK"], font=("Microsoft YaHei UI", 10, "bold"), anchor="w")
        label.pack(side="left")
        note = tk.Label(cap, text=hint, bg=colors["PANEL"], fg=colors["MUTED"], font=("Microsoft YaHei UI", 8), anchor="w")
        note.pack(side="left", padx=(8, 0))
        pane = RiskPane(card, header)
        pane.pack(fill="both", expand=True, padx=2, pady=(0, 4))
        return card, cap, label, note, pane

    def _reflow(self, event=None) -> None:
        if event is not None and event.widget is not self:
            return
        width = max(self.winfo_width() - 36, 240)
        self._sub.configure(wraplength=width)
        self._note.configure(wraplength=width)

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        colors = self.palette
        self.configure(bg=colors["BG"])
        for widget in (self._head, self._titles):
            widget.configure(bg=colors["BAR"])
        self._strip.configure(bg=colors["TEAL"])
        self._title.configure(bg=colors["BAR"], fg=colors["INK"])
        self._sub.configure(bg=colors["BAR"], fg=colors["MUTED"])
        self._meta.configure(bg=colors["BAR"], fg=colors["MUTED"])
        self._note.configure(bg=colors["BG"], fg=colors["MUTED"])
        self._body.configure(bg=colors["BG"])
        for card, cap, title, hint in (
            (self._contract_card, self._contract_cap, self._contract_title, self._contract_hint),
            (self._account_card, self._account_cap, self._account_title, self._account_hint),
        ):
            card.configure(bg=colors["PANEL"], highlightbackground=colors["LINE"])
            cap.configure(bg=colors["PANEL"])
            title.configure(bg=colors["PANEL"], fg=colors["INK"])
            hint.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        self._tiles.apply_theme(colors)
        self._sig = None
        if self.winfo_ismapped():
            self._refresh()
        else:
            self._contracts.apply_theme(colors)
            self._accounts.apply_theme(colors)

    def notify_shown(self) -> None:
        self._sig = None
        self._refresh()
        self.after(40, self._reflow)

    def feed(self, positions: list[dict], ready: bool = False) -> None:
        self._positions = positions or []
        self._ready = ready
        self._dirty = True
        try:
            if self.winfo_ismapped() and not self._queued:
                self._queued = True
                self.after(200, self._flush)
        except tk.TclError:
            return

    def _flush(self) -> None:
        self._queued = False
        if not self.winfo_exists() or not self._dirty or not self.winfo_ismapped():
            return
        self._dirty = False
        self._refresh()

    def _refresh(self) -> None:
        try:
            view = portfolio(self._positions, date.today(), self._names)
        except Exception:
            LOG.exception("portfolio assemble")
            return
        if not self._ready and not view.books:
            self._render_empty("正在读取融航…")
            return
        if not view.books:
            self._render_empty("当前筛选里没有期权持仓")
            return
        sig = _portfolio_sig(view)
        if sig == self._sig and self._contracts.body_width() > 40:
            return
        self._sig = sig
        self._render(view)

    def _render_empty(self, message: str) -> None:
        self._sig = None
        self._meta.configure(text="")
        self._tiles.clear(self.palette)
        self._note.configure(text="")
        self._contracts.show_message(message, self.palette)
        self._accounts.show_message(message, self.palette)

    def _render(self, view: Portfolio) -> None:
        shock = sum_shocks(view.books)
        self._meta.configure(text=f"{len(view.accounts)} 户 · {len(view.books)} 个合约")
        self._tiles.show(shock, self.palette)
        self._note.configure(text=_portfolio_note(view.books, shock))
        self._contracts.show(
            _risk_rows_from_books(view.books, lambda book: _holder_label(view.holders.get(book.key, []))),
            self.palette,
        )
        self._accounts.show(_account_rows(view), self.palette)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def _pos(account, instrument, side, lots, entry, last, mult=10, expiry=20270123):
    return {
        "account": account,
        "instrument": instrument,
        "side": side,
        "volume": lots,
        "trade_avg": entry,
        "last_price": last,
        "mult": mult,
        "expiry": expiry,
    }


def self_check() -> None:
    _check(parse_option("rb2701C3500").strike == 3500, "plain call")
    _check(parse_option("rb2701-P-2750").cp == "P", "dashed put")
    _check(parse_option("FG701P2300").underlying == "FG701", "czce month")
    parsed = parse_option("IO2603-C-4000")
    _check(parsed is not None and parsed.underlying == "IF2603" and parsed.product == "IF", "index option")
    _check(parse_option("rb2701") is None, "future is not an option")

    call = black_price(100, 100, 0.2, 1.0, True)
    _check(7.9 < call < 8.1, f"atm call {call}")
    priced_call = black_price(100, 90, 0.25, 0.4, True)
    priced_put = black_price(100, 90, 0.25, 0.4, False)
    _check(abs((priced_call - priced_put) - 10) < 1e-6, "put call parity")
    iv = implied_vol(100, 100, 0.3, black_price(100, 100, 0.22, 0.3, True), True)
    _check(iv is not None and abs(iv - 0.22) < 1e-3, f"iv roundtrip {iv}")
    _check(implied_vol(100, 90, 0.3, 1.0, True) is None, "below intrinsic")
    delta, _gamma, _vega, _theta = _model_greeks(100, 100, 0.2, 1.0, True)
    _check(0.53 < delta < 0.56, f"atm delta {delta}")

    today = date(2026, 12, 14)
    year = 40 / 365
    future = 3068.0
    sigma = 0.22
    put_px = black_price(future, 3000, sigma, year, False)
    call_px = black_price(future, 3140, sigma, year, True)
    model = [
        _pos("rx001", "rb2701P3000", "卖", 2, put_px, put_px),
        _pos("rx001", "rb2701C3140", "卖", 2, call_px, call_px),
        _pos("rx001", "rb2701", "卖", 1, future, future),
        _pos("rx009", "IF2603", "买", 1, 4000, 4010, mult=300, expiry=0),
        _pos("rx001", "IO2603-C-4000", "买", 1, 80, 80, mult=100),
        _pos("rx002", "m2605C3000", "买", 1, 40, 50),
        _pos("rx002", "m2605C3100", "卖", 1, 20, 18),
        _pos("rx004", "rb2701C3200", "卖", 1, 30, 28),
        _pos("rx004", "rb2701", "买", 1, 3060, 3068),
    ]
    wide = [
        _pos("rx003", "rb2701-P-2750", "卖", 1, 40, 36),
        _pos("rx003", "rb2701C3500", "卖", 1, 45, 41),
        _pos("rx003", "rb2701", "卖", 1, 3068, 3068),
    ]
    names = {"RB": "螺纹钢", "IF": "沪深300", "M": "豆粕"}
    snap = assemble(model + wide, today, names)
    _check(snap.accounts == ["rx001", "rx002", "rx003", "rx004"], f"accounts {snap.accounts}")
    rx001 = {book.key: book for book in snap.books["rx001"]}
    near = rx001["rb2701"]
    _check(near.strategy.startswith("卖出宽跨式"), near.strategy)
    _check("期货空 1 手" in near.strategy, near.strategy)
    _check("螺纹钢" in near.title, near.title)
    _check(abs(near.spot - future) < 1e-6, f"own future spot {near.spot}")
    _check(near.shock.vega_yuan < 0, f"short vega {near.shock.vega_yuan}")
    _check(near.shock.theta_yuan > 0, f"short theta {near.shock.theta_yuan}")
    _check(near.shock.gamma_yuan < 0, f"short gamma {near.shock.gamma_yuan}")
    _check(all(leg.ok and abs((leg.iv or 0) - sigma) < 0.01 for leg in near.options), "iv on the strangle")
    _check(abs(option_expiry(near, future) - (put_px + call_px) * 2 * 10) < 1e-4, "expiry keeps the premium")

    index = rx001["if2603"]
    _check(abs(index.spot - 4010) < 1e-6, f"index spot from another account {index.spot}")
    _check(index.strategy == "买入认购", index.strategy)
    _check(index.options[0].delta_lots() is not None and index.options[0].delta_lots() > 0, "long call delta")

    spread = snap.books["rx002"][0]
    _check(spread.strategy == "牛市认购价差", spread.strategy)
    covered = snap.books["rx004"][0]
    _check(covered.strategy == "备兑认购", covered.strategy)

    wide_book = snap.books["rx003"][0]
    _check(wide_book.strategy.startswith("卖出宽跨式"), wide_book.strategy)
    _check(abs(option_expiry(wide_book, 3068) - 850) < 1e-6, f"middle {option_expiry(wide_book, 3068)}")
    _check(abs(option_expiry(wide_book, 2600) - (-650)) < 1e-6, f"left wing {option_expiry(wide_book, 2600)}")
    _check(abs(option_expiry(wide_book, 3600) - (-150)) < 1e-6, f"right wing {option_expiry(wide_book, 3600)}")
    _check(wide_book.shock.premium is not None and abs(wide_book.shock.premium - 850) < 1e-6, "premium received")

    condor = assemble([
        _pos("rx008", "rb2701P2800", "买", 1, 10, 10),
        _pos("rx008", "rb2701P2900", "卖", 1, 20, 20),
        _pos("rx008", "rb2701C3200", "卖", 1, 20, 20),
        _pos("rx008", "rb2701C3300", "买", 1, 10, 10),
    ], today, names).books["rx008"][0]
    _check(condor.strategy == "铁鹰", condor.strategy)

    view = portfolio(model + wide, today, names)
    _check(view.accounts == ["rx001", "rx002", "rx003", "rx004"], f"parent accounts {view.accounts}")
    parent_rb = next(book for book in view.books if book.key == "rb2701")
    parent_lots = sum(leg.lots for leg in parent_rb.options)
    _check(parent_lots == 7, f"merged lots {parent_lots}")
    _check(abs(parent_rb.fut_lots + 1) < 1e-9, f"merged futures {parent_rb.fut_lots}")
    _check(view.holders["rb2701"] == ["rx001", "rx003", "rx004"], f"holders {view.holders['rb2701']}")
    _check(view.holders["m2605"] == ["rx002"], f"m holders {view.holders['m2605']}")
    parent_if = next(book for book in view.books if book.key == "if2603")
    _check(abs(parent_if.fut_lots - 1) < 1e-9, f"index future folded in {parent_if.fut_lots}")
    _check(view.holders["if2603"] == ["rx001"], f"index holders {view.holders['if2603']}")
    child_vega = 0.0
    child_delta = 0.0
    for books in view.by_account.values():
        for book in books:
            if book.key != "rb2701":
                continue
            child_vega += book.shock.vega_yuan
            child_delta += book.shock.delta_lots
    _check(abs(parent_rb.shock.vega_yuan - child_vega) < 1.0, f"vega add {parent_rb.shock.vega_yuan} vs {child_vega}")
    _check(abs(parent_rb.shock.delta_lots - child_delta) < 1e-6, f"delta add {parent_rb.shock.delta_lots} vs {child_delta}")

    import tkinter as tk

    palette = {
        "BG": "#ffffff", "PANEL": "#ffffff", "BAR": "#f7f9fb", "ROW": "#ffffff",
        "ROW_ALT": "#f4f7fb", "PICK": "#e3edf8", "HEAD": "#f3f6fa", "LINE": "#e3e8ef",
        "FIELD": "#ffffff", "INK": "#1c2430", "MUTED": "#667085", "UP": "#d92d20",
        "DN": "#079455", "GOLD": "#b54708", "TEAL": "#0f8f86",
    }
    root = tk.Tk()
    root.withdraw()
    page = ExposurePage(root, palette, names)
    page.feed(model + wide, ready=True)
    page._refresh()
    _check(page._account == "rx001", page._account)
    _check(page._picked in {"rb2701", "if2603"}, f"opened {page._picked}")

    def force(widget, width: int, height: int) -> None:
        widget.winfo_width = lambda: width
        widget.winfo_height = lambda: height
        widget._draw()

    force(page._payoff, 980, 320)
    force(page._greeks, 980, 228)
    page._table._canvas.winfo_width = lambda: 980
    page._table.redraw()
    _check(len(page._payoff.find_all()) > 8, "payoff did not draw")
    _check(len(page._greeks.find_all()) > 8, "greeks did not draw")
    _check(len(page._table._canvas.find_all()) > 4, "table did not draw")
    page._select("*")
    force(page._payoff, 980, 320)
    _check(page._payoff._mode == "list", "all-books list")
    _check(any(key == "rb2701" for _y0, _y1, key in page._payoff._hits), "list rows")
    page._menu_open = True
    page._arm_account("rx003")
    page._finish_account_menu()
    _check(page._account == "rx003", f"one pick switches, got {page._account}")
    _check(page._acct_btn.cget("text").startswith("rx003"), page._acct_btn.cget("text"))
    page._release_account_click()

    board = PortfolioPage(root, palette, names)
    board.feed(model + wide, ready=True)
    board._refresh()
    _check(board._contracts._rows[0]["name"] == view.books[0].underlying, board._contracts._rows[0]["name"])
    rb_row = next(row for row in board._contracts._rows if row["name"] == parent_rb.underlying)
    _check(rb_row["who"] == "3户", rb_row["who"])
    m_row = next(row for row in board._contracts._rows if row["name"] == "M2605")
    _check(m_row["who"] == "rx002", m_row["who"])
    _check(len(board._accounts._rows) == 4, f"accounts drawn {len(board._accounts._rows)}")
    _check("手" in board._tiles._values[0].cget("text"), board._tiles._values[0].cget("text"))
    board._contracts._body.winfo_width = lambda: 980
    board._contracts._body.winfo_height = lambda: 260
    board._contracts.redraw()
    board._accounts._body.winfo_width = lambda: 980
    board._accounts._body.winfo_height = lambda: 180
    board._accounts.redraw()
    _check(len(board._contracts._body.find_all()) > 8, "portfolio contracts did not draw")
    _check(len(board._contracts._head.find_all()) > 2, "portfolio headers did not draw")
    _check(len(board._accounts._body.find_all()) > 8, "portfolio accounts did not draw")
    board.feed([], ready=True)
    board._refresh()
    _check(board._contracts._message == "当前筛选里没有期权持仓", board._contracts._message)
    root.destroy()
    print(
        "exposure ok "
        f"delta {near.shock.delta_yuan:.0f} "
        f"theta {near.shock.theta_yuan:.0f} "
        f"vega {near.shock.vega_yuan:.0f} "
        f"gamma {near.shock.gamma_yuan:.0f} "
        f"parent {parent_rb.shock.vega_yuan:.0f}"
    )


if __name__ == "__main__":
    self_check()
