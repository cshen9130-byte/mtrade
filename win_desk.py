"""Windows desk laid out like the Ronghang risk client.

操作账户 and 当前持仓 come from the running client's memory.
An installed build relaunches itself as administrator for that read.
"""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
import tkinter as tk
import tkinter.font as tkfont
import tkinter.ttk as ttk
from tkinter import filedialog, messagebox

import app_paths
import desk_auth
import desk_source
import desk_update
import live_positions as lp
import live_scan
import option_open_dates

try:
    import start_video
except Exception:
    logging.exception("start video unavailable")
    start_video = None

LOG = app_paths.data_dir() / "win_desk.log"
logging.basicConfig(
    filename=LOG,
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)

if app_paths.frozen():
    def _log_uncaught(etype, value, tb):
        if etype is not SystemExit:
            logging.error("unhandled", exc_info=(etype, value, tb))
        sys.__excepthook__(etype, value, tb)

    sys.excepthook = _log_uncaught

RH = 28
HH = 32
THEME_FILE = app_paths.data_dir() / "desk_theme.json"
THEMES = {
    "dark": {
        "BG": "#0e1218",
        "PANEL": "#161b22",
        "BAR": "#10151c",
        "ROW": "#161b22",
        "ROW_ALT": "#1b222c",
        "PICK": "#243044",
        "HEAD": "#141a22",
        "LINE": "#2a3340",
        "TOTAL_BG": "#10161e",
        "FIELD": "#1c2430",
        "INK": "#e7ebf0",
        "MUTED": "#8b95a7",
        "UP": "#ff5d5d",
        "DN": "#3dcc8a",
        "GOLD": "#e6b15a",
        "TEAL": "#fb923c",
        "SCROLL": "#10161e",
        "SCROLL_THUMB": "#3a4554",
    },
    "light": {
        "BG": "#e8edf3",
        "PANEL": "#ffffff",
        "BAR": "#f7f9fb",
        "ROW": "#ffffff",
        "ROW_ALT": "#f4f7fb",
        "PICK": "#e3edf8",
        "HEAD": "#f3f6fa",
        "LINE": "#e3e8ef",
        "TOTAL_BG": "#f7f9fb",
        "FIELD": "#ffffff",
        "INK": "#1c2430",
        "MUTED": "#667085",
        "UP": "#d92d20",
        "DN": "#079455",
        "GOLD": "#b54708",
        "TEAL": "#ea580c",
        "SCROLL": "#f7f9fb",
        "SCROLL_THUMB": "#d5dbe3",
    },
}


def prefer_app_theme(dark: bool) -> None:
    """Ask Windows to draw native menus in the same mode as the desk."""
    if sys.platform != "win32":
        return
    try:
        uxtheme = ctypes.windll.uxtheme
        set_mode = uxtheme[135]
        set_mode.argtypes = [ctypes.c_int]
        set_mode.restype = ctypes.c_int
        set_mode(2 if dark else 3)
        flush = uxtheme[136]
        flush.argtypes = []
        flush.restype = None
        flush()
    except Exception:
        logging.exception("menu theme")


def use_theme(name: str) -> None:
    palette = THEMES[name]
    globals().update(palette)
    prefer_app_theme(name == "dark")


def load_theme() -> str:
    try:
        name = json.loads(THEME_FILE.read_text(encoding="utf-8")).get("theme", "light")
    except (OSError, json.JSONDecodeError):
        name = "light"
    return name if name in THEMES else "light"


def save_theme(name: str) -> None:
    try:
        THEME_FILE.write_text(json.dumps({"theme": name}), encoding="utf-8")
    except OSError:
        logging.exception("could not save theme")


WATCH_FILE = app_paths.data_dir() / "watch_accounts.json"


def load_watch() -> list[str]:
    try:
        raw = json.loads(WATCH_FILE.read_text(encoding="utf-8")).get("accounts", [])
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    names: list[str] = []
    for item in raw:
        name = str(item).strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def save_watch(accounts: list[str]) -> None:
    try:
        WATCH_FILE.write_text(
            json.dumps({"accounts": accounts}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        logging.exception("could not save watch list")


WATCH_LISTS_FILE = app_paths.data_dir() / "watch_lists.json"


def load_watch_lists() -> dict[str, list[str]]:
    try:
        raw = json.loads(WATCH_LISTS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    lists = raw.get("lists", {})
    if not isinstance(lists, dict):
        return {}
    cleaned: dict[str, list[str]] = {}
    for key, accounts in lists.items():
        title = str(key).strip()
        if not title or not isinstance(accounts, list):
            continue
        seen: set[str] = set()
        names: list[str] = []
        for item in accounts:
            name = str(item).strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
        cleaned[title] = names
    return cleaned


def save_watch_lists(lists: dict[str, list[str]]) -> bool:
    payload = json.dumps({"lists": lists}, ensure_ascii=False, indent=2) + "\n"
    path = WATCH_LISTS_FILE
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        logging.exception("could not save watch lists")
        return False
    return True


use_theme("light")


def _mix(a: str, b: str, t: float) -> str:
    def channel(color: str, index: int) -> int:
        return int(color[index:index + 2], 16)

    left, right = a.lstrip("#"), b.lstrip("#")
    parts = [int(channel(left, i) * (1 - t) + channel(right, i) * t) for i in (0, 2, 4)]
    return "#{:02x}{:02x}{:02x}".format(*parts)


def _colorref(hex_color: str) -> int:
    color = hex_color.lstrip("#")
    red, green, blue = int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)
    return red | (green << 8) | (blue << 16)


def paint_caption(widget: tk.Misc, dark: bool) -> None:
    """Match the window frame to the desk. Windows otherwise keeps a light title bar."""
    if sys.platform != "win32":
        return
    try:
        widget.update_idletasks()
        hwnd = ctypes.windll.user32.GetAncestor(int(widget.winfo_id()), 2)
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        flag = ctypes.c_int(1 if dark else 0)
        # 20 is the current immersive-dark attribute; 19 is the older one.
        for attr in (20, 19):
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(flag), ctypes.sizeof(flag))
        caption = ctypes.c_int(_colorref(BAR))
        text = ctypes.c_int(_colorref(INK))
        border = ctypes.c_int(_colorref(BAR if dark else LINE))
        for attr, color in ((35, caption), (36, text), (34, border)):
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(color), ctypes.sizeof(color))
    except Exception:
        logging.exception("caption color")


def enable_dpi() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def money(value: float) -> str:
    return f"{value:,.2f}"


def qty(value: float) -> str:
    return f"{value:,.0f}"


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def tone(value: float) -> str:
    if value > 0.005:
        return UP
    if value < -0.005:
        return DN
    return INK


def risk_tone(value: float) -> str:
    if value >= 0.5:
        return UP
    if value >= 0.2:
        return GOLD
    return INK


def var_tone(value: float) -> str:
    if value > 0.5:
        return GOLD
    if value < -0.5:
        return DN
    return INK


# Same names the settlement risk report uses for 品种.
PROD_NAMES = {
    "C": "玉米", "CS": "淀粉", "WH": "强麦", "PM": "普麦", "RR": "粳米", "RI": "早籼稻", "JR": "粳稻", "LR": "晚籼稻",
    "A": "黄大豆1号", "B": "黄大豆2号", "M": "豆粕", "Y": "豆油", "RM": "菜籽粕", "OI": "菜籽油", "RS": "油菜籽", "PK": "花生", "P": "棕榈油",
    "SR": "白糖", "CF": "棉花", "CY": "棉纱", "LG": "原木", "SP": "纸浆", "OP": "双胶纸",
    "AP": "苹果", "CJ": "红枣", "LH": "生猪", "JD": "鸡蛋",
    "AU": "黄金", "AG": "白银", "PT": "铂", "PD": "钯",
    "CU": "沪铜", "BC": "国际铜", "AL": "沪铝", "AO": "氧化铝", "AD": "铝合金", "ZN": "沪锌", "PB": "沪铅", "NI": "沪镍", "SN": "沪锡",
    "LC": "碳酸锂", "PS": "多晶硅", "SI": "工业硅",
    "I": "铁矿石", "SF": "硅铁", "SM": "锰硅", "RB": "螺纹钢", "HC": "热卷", "SS": "不锈钢", "WR": "线材",
    "JM": "焦煤", "J": "煤炭", "ZC": "动力煤", "FG": "玻璃", "BB": "胶合板", "FB": "纤维板",
    "SC": "原油", "FU": "燃料油", "LU": "低硫燃料油", "PG": "液化石油气", "BU": "沥青",
    "TA": "PTA", "EG": "乙二醇", "PF": "短纤", "PR": "瓶片", "PL": "丙烯", "PP": "聚丙烯", "L": "塑料",
    "BZ": "纯苯", "PX": "对二甲苯", "EB": "苯乙烯",
    "RU": "天然橡胶", "BR": "丁二烯橡胶", "NR": "20号胶",
    "SA": "纯碱", "SH": "烧碱", "V": "PVC", "UR": "尿素", "MA": "甲醇",
    "EC": "航运指数",
    "IH": "上证50", "IF": "沪深300", "IC": "中证500", "IM": "中证1000", "MO": "中证1000期权",
    "IO": "沪深300期权", "HO": "上证50期权",
    "TS": "2年期国债", "TF": "5年期国债", "T": "10年期国债", "TL": "30年期国债",
}


def _js_round(value: float) -> int:
    """JavaScript Math.round, which is what the settlement page uses."""
    return math.floor(value + 0.5)


def _trade_day(raw: str) -> str:
    text = str(raw or "")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def _clock_session_day(now: datetime | None = None) -> str:
    """Trading day. The night session from 21:00 belongs to the next weekday."""
    moment = now or datetime.now()
    day = moment.date()
    if moment.hour >= 21:
        day = day + timedelta(days=1)
    while day.weekday() >= 5:
        day = day + timedelta(days=1)
    return day.isoformat()


def _previous_business_day(iso: str) -> str:
    day = datetime.strptime(iso, "%Y-%m-%d").date() - timedelta(days=1)
    while day.weekday() >= 5:
        day = day - timedelta(days=1)
    return day.isoformat()


def _session_day(_fills: list[dict] | None = None) -> str:
    """Current trading day for lots the settlement book does not name.

    Position-detail rows keep yesterday's settlement day until the client
    rolls that field. Accepting it moved every open from this session onto
    yesterday, so 成交日期 never listed today.
    """
    return _clock_session_day()


def _usable_price(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0.01 <= value < 1e7:
        return float(value)
    return 0.0


def _option_code(instrument: str) -> str:
    return lp.product_of(instrument).upper()


def _option_kind(contract: str) -> str:
    text = contract.upper()
    if re.search(r"-P-|\dP\d", text):
        return "P"
    if re.search(r"-C-|\dC\d", text):
        return "C"
    return "?"


def option_money(side: str, lots: float, open_price: float, last: float, mult: float) -> tuple[int, int | None, int | None]:
    """成本, 市值, 浮动盈亏 for one open option lot.

    The settlement report does this with 今结算价. A live row passes 最新价
    in that place. Long premium is paid, so cost and market value stay
    positive. Short premium is received, so both are negative.
    浮动盈亏 is market value minus that cost.
    """
    long_lots = lots if side == "买" else 0.0
    short_lots = lots if side == "卖" else 0.0
    buy = open_price if long_lots else 0.0
    sell = open_price if short_lots else 0.0
    cost = _js_round(buy * long_lots * mult) + _js_round(-sell * short_lots * mult)
    if side not in ("买", "卖") or not (last and mult and lots):
        return cost, None, None
    signed = _js_round(last * lots * mult)
    market = signed if side == "买" else -signed
    return cost, market, market - cost


def _product_label(code: str) -> str:
    name = PROD_NAMES.get(code, "")
    return f"{code} {name}".strip() if code else ""


def _statement_hit(opens: dict, account: str, instrument: str, side: str, hedge: str) -> dict | None:
    want = instrument.lower()
    exact: list[dict] = []
    same: list[dict] = []
    for (acct, inst, row_side, row_hedge), item in opens.items():
        if acct != account or row_side != side or inst.lower() != want:
            continue
        same.append(item)
        if hedge and row_hedge == hedge:
            exact.append(item)
    if len(exact) == 1:
        return exact[0]
    if len(same) == 1:
        return same[0]
    return None


def _merge_parts(parts: list[tuple[str, int]]) -> list[tuple[str, int]]:
    order: list[str] = []
    lots: dict[str, int] = {}
    for day, volume in parts:
        if day not in lots:
            order.append(day)
        lots[day] = lots.get(day, 0) + volume
    return [(day, lots[day]) for day in order]


def _date_slices(pos: dict, parts: list[tuple[str, int]]) -> list[dict]:
    """One slice per open date. The live average keeps the row total unchanged."""
    live = float(pos.get("volume") or 0)
    price = (
        _usable_price(pos.get("trade_avg"))
        or _usable_price(pos.get("avg_price"))
        or _usable_price(pos.get("day_avg"))
    )
    margin = float(pos.get("margin") or 0)
    rows = []
    for day, lots in parts:
        share = margin * lots / live if live else 0.0
        rows.append(
            {
                "open_price": price,
                "volume": lots,
                "side": pos.get("side") or "",
                "hedge": pos.get("hedge") or "",
                "margin": share,
                "pre_settle": pos.get("pre_settle") or 0,
                "open_date": day.replace("-", ""),
                "trade_id": "",
                "exchange": pos.get("exchange") or "",
            }
        )
    return rows


def _statement_sources(pos: dict, opens: dict | None, trading_day: str) -> tuple[list, str]:
    """Fills from memory missed this row. Use the settlement open date.

    A contract on a statement account that the statement does not list was
    opened after that statement. 今仓 is this session: those lots take
    `trading_day`. A carried position (今仓 0) keeps the previous session,
    so a missing statement row is not relabeled as today.
    """
    if opens is None:
        return [None], ""
    account = pos.get("account") or ""
    instrument = pos.get("instrument") or ""
    side = pos.get("side") or ""
    hedge = pos.get("hedge") or ""
    live = int(pos.get("volume") or 0)
    today = pos.get("today") if pos.get("today_known") else None
    today_n = int(today) if today is not None else None
    on_statement = any(key[0] == account for key in opens)
    hit = _statement_hit(opens, account, instrument, side, hedge) if on_statement else None
    prior = _previous_business_day(trading_day) if trading_day else ""
    if hit and hit["volume"] == live:
        if today_n and trading_day and today_n == live and hit["date"] != trading_day:
            return [None], trading_day
        if hit["date"] and today_n and trading_day and today_n < live and hit["date"] != trading_day:
            return _date_slices(pos, [(hit["date"], live - today_n), (trading_day, today_n)]), ""
        if hit["date"]:
            return [None], hit["date"]
        parts = _merge_parts(hit["parts"])
        if parts:
            return _date_slices(pos, parts), ""
    if (
        hit
        and today_n
        and trading_day
        and hit["volume"] + today_n == live
        and hit["date"] != trading_day
    ):
        base = list(hit["parts"] or [])
        if not base and hit["date"]:
            base = [(hit["date"], hit["volume"])]
        if base:
            return _date_slices(pos, _merge_parts([*base, (trading_day, today_n)])), ""
    # A same-day open that was partly closed is still that open date.
    if hit and hit["date"] and 0 < live < hit["volume"] and (today_n is None or today_n == 0):
        return [None], hit["date"]
    if on_statement and hit is None and trading_day:
        if today_n is not None and today_n <= 0 and prior:
            return [None], prior
        if today_n and today_n < live and prior:
            return _date_slices(pos, [(prior, live - today_n), (trading_day, today_n)]), ""
        return [None], trading_day
    if today_n and today_n == live and trading_day:
        return [None], trading_day
    return [None], ""


def build_option_rows(
    positions: list[dict],
    fills: list[dict],
    mults: dict,
    exchanges: dict,
    opens: dict | None = None,
    trading_day: str = "",
) -> list[dict]:
    """One row per open option lot, the same grain as 期权持仓明细.

    Fills in the risk client's memory are used when their lots add up to the
    live position. That book only holds the account last refreshed. The
    settlement open dates cover the other accounts. Lots marked 今仓, and a
    contract the statement does not list, take the current trading day. A
    carried position the statement missed stays on the previous session.
    """
    grouped: dict[tuple, list[dict]] = {}
    for fill in fills:
        instrument = fill.get("instrument") or ""
        if not lp._is_option(instrument):
            continue
        key = (fill.get("account"), instrument, fill.get("side"), fill.get("hedge") or "")
        grouped.setdefault(key, []).append(fill)
    rows: list[dict] = []
    for pos in positions:
        instrument = pos.get("instrument") or ""
        if not lp._is_option(instrument):
            continue
        hedge = pos.get("hedge") or ""
        key = (pos.get("account"), instrument, pos.get("side"), hedge)
        matched = list(grouped.get(key) or [])
        if not matched and not hedge:
            matched = [
                fill
                for (account, inst, side, _hedge), items in grouped.items()
                if account == pos.get("account") and inst == instrument and side == pos.get("side")
                for fill in items
            ]
        volume = pos.get("volume") or 0
        fallback_date = ""
        if matched and sum(item.get("volume") or 0 for item in matched) == volume:
            sources: list[dict | None] = sorted(
                matched,
                key=lambda item: (item.get("open_date") or "", item.get("trade_id") or ""),
            )
        else:
            sources, fallback_date = _statement_sources(pos, opens, trading_day)
        mult = float(pos.get("mult") or mults.get(instrument) or lp.multiplier(instrument) or 0)
        last = _usable_price(pos.get("last_price"))
        if not last and mult and volume and pos.get("market_value"):
            last = _usable_price(pos["market_value"] / volume / mult)
        for fill in sources:
            if fill is None:
                open_price = (
                    _usable_price(pos.get("trade_avg"))
                    or _usable_price(pos.get("avg_price"))
                    or _usable_price(pos.get("day_avg"))
                )
                lots = float(volume)
                side = pos.get("side") or ""
                hedge_text = hedge
                margin = float(pos.get("margin") or 0)
                prev = _usable_price(pos.get("pre_settle"))
                opened = fallback_date
                trade_id = ""
                exchange = pos.get("exchange") or exchanges.get(instrument) or ""
            else:
                open_price = _usable_price(fill.get("open_price"))
                lots = float(fill.get("volume") or 0)
                side = fill.get("side") or ""
                hedge_text = fill.get("hedge") or hedge
                margin = float(fill.get("margin") or 0)
                prev_raw = fill.get("pre_settle") or 0
                prev = float(prev_raw) if isinstance(prev_raw, (int, float)) and not isinstance(prev_raw, bool) else 0.0
                opened = _trade_day(fill.get("open_date") or "")
                trade_id = fill.get("trade_id") or ""
                exchange = fill.get("exchange") or exchanges.get(instrument) or ""
            cost, market, pnl = option_money(side, lots, open_price, last, mult)
            long_lots = lots if side == "买" else 0.0
            short_lots = lots if side == "卖" else 0.0
            code = _option_code(instrument)
            rows.append(
                {
                    "seq": len(rows),
                    "account": pos.get("account") or "",
                    "contract": instrument,
                    "product": code,
                    "product_name": PROD_NAMES.get(code, ""),
                    "long_lots": long_lots,
                    "buy_price": open_price if long_lots else 0.0,
                    "short_lots": short_lots,
                    "sell_price": open_price if short_lots else 0.0,
                    "prev_settle": prev,
                    "hedge": hedge_text,
                    "trade_date": opened,
                    "margin": _js_round(margin),
                    "exchange": exchange,
                    "multiplier": mult,
                    "cost": cost,
                    "market_value": market,
                    "floating_pnl": pnl,
                    "option_type": _option_kind(instrument),
                    "trade_id": trade_id,
                    "last": last,
                }
            )
    return rows


class SlimBar(tk.Canvas):
    """Thin pill scrollbar. The native Windows bar stays light and keeps its arrows."""

    _GAP = 3
    _MIN = 28

    def __init__(self, master, command, orient: str = "horizontal"):
        self._orient = orient
        self._command = command
        self._first = 0.0
        self._span = 1.0
        self._grab: int | None = None
        self._hover = False
        thick = 12
        opts = {"height": thick} if orient == "horizontal" else {"width": thick}
        super().__init__(master, bg=SCROLL, highlightthickness=0, bd=0, **opts)
        self.bind("<Configure>", lambda _event: self.redraw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)

    def set(self, first, last) -> None:
        self._first = min(max(float(first), 0.0), 1.0)
        self._span = min(max(float(last) - float(first), 0.0), 1.0)
        if self._grab is None:
            self.redraw()

    def _along(self) -> int:
        if self._orient == "horizontal":
            return max(self.winfo_width(), 1)
        return max(self.winfo_height(), 1)

    def _thumb_px(self, span_px: int) -> int:
        if self._span >= 0.999 or self._span <= 0 or span_px <= 1:
            return 0
        return min(max(int(span_px * self._span), self._MIN), span_px)

    def _layout(self, span_px: int) -> tuple[int, int]:
        thumb = self._thumb_px(span_px)
        if thumb <= 0:
            return 0, 0
        travel = max(span_px - thumb, 1)
        origin = int(self._first / max(1.0 - self._span, 1e-6) * travel)
        return min(max(origin, 0), travel), thumb

    def _thumb_color(self) -> str:
        if self._hover or self._grab is not None:
            return _mix(SCROLL_THUMB, INK, 0.45)
        return SCROLL_THUMB

    def _paint_at(self, origin: int, thumb: int) -> None:
        self.delete("thumb")
        if thumb <= 0:
            return
        gap = self._GAP
        color = self._thumb_color()
        if self._orient == "horizontal":
            x0, x1 = origin, origin + thumb
            y0, y1 = gap, max(self.winfo_height(), 1) - gap
        else:
            y0, y1 = origin, origin + thumb
            x0, x1 = gap, max(self.winfo_width(), 1) - gap
        if x1 - x0 < 2 or y1 - y0 < 2:
            return
        self._pill(x0, y0, x1, y1, color)

    def _pill(self, x0: float, y0: float, x1: float, y1: float, color: str) -> None:
        short = min(x1 - x0, y1 - y0)
        long = max(x1 - x0, y1 - y0)
        if long <= short + 1:
            self.create_oval(x0, y0, x1, y1, fill=color, outline=color, tags="thumb")
            return
        if (x1 - x0) <= (y1 - y0):
            self.create_oval(x0, y0, x1, y0 + short, fill=color, outline=color, tags="thumb")
            self.create_oval(x0, y1 - short, x1, y1, fill=color, outline=color, tags="thumb")
            self.create_rectangle(x0, y0 + short / 2, x1, y1 - short / 2, fill=color, outline=color, tags="thumb")
        else:
            self.create_oval(x0, y0, x0 + short, y1, fill=color, outline=color, tags="thumb")
            self.create_oval(x1 - short, y0, x1, y1, fill=color, outline=color, tags="thumb")
            self.create_rectangle(x0 + short / 2, y0, x1 - short / 2, y1, fill=color, outline=color, tags="thumb")

    def redraw(self) -> None:
        if self._grab is not None:
            return
        self.configure(bg=SCROLL)
        origin, thumb = self._layout(self._along())
        self._paint_at(origin, thumb)

    def _pointer(self, event) -> int:
        return event.x if self._orient == "horizontal" else event.y

    def _press(self, event) -> None:
        span_px = self._along()
        origin, thumb = self._layout(span_px)
        if thumb <= 0:
            return
        point = self._pointer(event)
        if origin <= point <= origin + thumb:
            self._grab = point - origin
            self._paint_at(origin, thumb)
            return
        self._command("scroll", -1 if point < origin else 1, "pages")

    def _drag(self, event) -> None:
        if self._grab is None:
            return
        span_px = self._along()
        thumb = self._thumb_px(span_px)
        travel = max(span_px - thumb, 1)
        origin = min(max(self._pointer(event) - self._grab, 0), travel)
        self._paint_at(origin, thumb)
        self._command("moveto", (origin / travel) * max(1.0 - self._span, 0.0))
        self._paint_at(origin, thumb)

    def _release(self, _event) -> None:
        self._grab = None
        self.redraw()

    def _enter(self, _event) -> None:
        self._hover = True
        if self._grab is None:
            self.redraw()

    def _leave(self, _event) -> None:
        self._hover = False
        if self._grab is None:
            self.redraw()


def _menu_font() -> tkfont.Font:
    font = getattr(_menu_font, "cached", None)
    if font is None:
        font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        _menu_font.cached = font
    return font


class DeskMenu:
    """Dropdown painted by us. Windows keeps the native menu on the light system color."""

    _ROW = 28
    _MAX_ROWS = 14

    def __init__(self, master, tearoff: int = 0):
        self.master = master
        self._items: list[dict] = []
        self._pop: tk.Toplevel | None = None
        self._child: DeskMenu | None = None
        self._opener: DeskMenu | None = None
        self._click_id = None
        self._esc_id = None
        self._top: tk.Misc | None = None
        self._close_after: str | None = None

    def add_command(self, label: str, command=None, **_kwargs) -> None:
        self._items.append({"kind": "command", "label": label, "command": command})

    def add_radiobutton(self, label: str, value=None, variable=None, command=None, **_kwargs) -> None:
        self._items.append({
            "kind": "radio",
            "label": label,
            "value": label if value is None else value,
            "variable": variable,
            "command": command,
        })

    def add_separator(self, **_kwargs) -> None:
        self._items.append({"kind": "sep"})

    def add_cascade(self, label: str, menu: "DeskMenu", **_kwargs) -> None:
        self._items.append({"kind": "cascade", "label": label, "menu": menu})

    def delete(self, start, end=None) -> None:
        if int(start) == 0 and str(end) == "end":
            self._items.clear()

    def configure(self, **_kwargs):
        return self

    config = configure

    def grab_release(self) -> None:
        return None

    def _tk(self) -> tk.Misc:
        master = self.master
        while isinstance(master, DeskMenu):
            master = master.master
        return master

    def _root_menu(self) -> "DeskMenu":
        menu = self
        while menu._opener is not None:
            menu = menu._opener
        return menu

    def tk_popup(self, x: int, y: int, entry: str = "") -> None:
        self.post(x, y)
        if self._pop is None:
            return
        self._arm()
        try:
            self._pop.wait_window()
        finally:
            self._disarm()

    def post(self, x: int, y: int, opener: "DeskMenu | None" = None) -> None:
        self.unpost()
        if not self._items:
            return
        self._opener = opener
        parent = self._tk()
        pop = tk.Toplevel(parent)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.configure(bg=LINE)
        try:
            pop.transient(parent.winfo_toplevel())
        except tk.TclError:
            pass
        self._pop = pop
        shell = tk.Frame(pop, bg=BAR, highlightthickness=0, bd=0)
        shell.pack(fill="both", expand=True, padx=1, pady=1)
        labels = [item["label"] for item in self._items if item.get("label")]
        text_w = max((_menu_font().measure(label) for label in labels), default=72)
        width = max(148, min(text_w + 72, 440))
        canvas = tk.Canvas(shell, bg=BAR, highlightthickness=0, bd=0, width=width, height=self._ROW)
        inner = tk.Frame(canvas, bg=BAR)
        tk.Frame(inner, bg=BAR, height=4).pack(fill="x")
        for item in self._items:
            if item["kind"] == "sep":
                gap = tk.Frame(inner, bg=BAR, height=9)
                gap.pack(fill="x")
                tk.Frame(gap, bg=LINE, height=1).pack(fill="x", padx=8, pady=4)
                continue
            self._add_row(inner, item)
        tk.Frame(inner, bg=BAR, height=4).pack(fill="x")
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.pack(side="left", fill="both", expand=True)
        view_h = self._ROW

        def _fit(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all") or (0, 0, width, view_h))
            # Right after the popup is shown, winfo_width is still 1. Using that
            # clips every row to a blank strip.
            shown = canvas.winfo_width()
            canvas.itemconfigure(window, width=shown if shown > 1 else width)

        inner.bind("<Configure>", _fit)
        canvas.bind("<MouseWheel>", lambda event: canvas.yview_scroll(int(-event.delta / 120), "units"))
        pop.bind("<MouseWheel>", lambda event: canvas.yview_scroll(int(-event.delta / 120), "units"))
        pop.bind("<Escape>", lambda _event: self._root_menu().unpost())
        pop.update_idletasks()
        content_h = max(inner.winfo_reqheight(), self._ROW)
        view_h = min(content_h, self._ROW * self._MAX_ROWS + 8)
        canvas.configure(height=view_h, width=width)
        if content_h > view_h + 1:
            bar = SlimBar(shell, lambda *args: canvas.yview(*args), orient="vertical")
            canvas.configure(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y", padx=(0, 1), pady=1)
            pop.update_idletasks()
        pop_w = max(pop.winfo_reqwidth(), width + 2)
        pop_h = max(pop.winfo_reqheight(), view_h + 2)
        screen_w = pop.winfo_screenwidth()
        screen_h = pop.winfo_screenheight()
        if opener is not None and opener._pop is not None and x + pop_w > screen_w - 4:
            x = opener._pop.winfo_rootx() - pop_w + 2
        x = min(max(0, x), max(0, screen_w - pop_w))
        if y + pop_h > screen_h - 4:
            y = max(0, y - pop_h)
        y = min(max(0, y), max(0, screen_h - pop_h))
        pop.geometry(f"{pop_w}x{pop_h}+{x}+{y}")
        pop.deiconify()
        pop.lift()
        try:
            pop.attributes("-topmost", True)
        except tk.TclError:
            pass
        _fit()

    def _add_row(self, parent: tk.Frame, item: dict) -> None:
        holder = tk.Frame(parent, bg=BAR)
        holder.pack(fill="x", padx=4, pady=1)
        row = tk.Frame(holder, bg=BAR, height=self._ROW)
        row.pack(fill="x")
        row.pack_propagate(False)
        mark = tk.Label(row, text=self._mark(item), bg=BAR, fg=TEAL, width=2, font=("Microsoft YaHei UI", 9))
        mark.pack(side="left")
        text = tk.Label(
            row, text=item["label"], bg=BAR, fg=INK, anchor="w",
            font=("Microsoft YaHei UI", 9),
        )
        text.pack(side="left", fill="x", expand=True)
        arrow = tk.Label(
            row, text="›" if item["kind"] == "cascade" else "",
            bg=BAR, fg=MUTED, width=2, font=("Microsoft YaHei UI", 9),
        )
        arrow.pack(side="right")
        parts = (row, mark, text, arrow)

        def paint(color: str) -> None:
            for part in parts:
                part.configure(bg=color)

        def enter(_event) -> None:
            paint(PICK)
            self._cancel_child_close()
            self._hover_item(item, row)

        def leave(event) -> None:
            if _inside_widget(row, event.x_root, event.y_root):
                return
            paint(BAR)
            if item["kind"] == "cascade":
                self._arm_child_close()

        def activate(_event, chosen=item) -> str:
            self._activate(chosen)
            return "break"

        for part in parts:
            part.bind("<Enter>", enter)
            part.bind("<Leave>", leave)
            part.bind("<Button-1>", activate)

    def _mark(self, item: dict) -> str:
        variable = item.get("variable")
        if variable is None:
            return ""
        try:
            current = variable.get()
        except tk.TclError:
            return ""
        return "✓" if str(current) == str(item.get("value")) else ""

    def _hover_item(self, item: dict, row: tk.Frame) -> None:
        if item["kind"] != "cascade":
            self._close_child()
            return
        menu = item["menu"]
        if self._child is menu and menu._pop is not None:
            return
        self._close_child()
        if self._pop is None:
            return
        x = self._pop.winfo_rootx() + self._pop.winfo_width() - 4
        y = row.winfo_rooty()
        menu.post(x, y, opener=self)
        self._child = menu

    def _arm_child_close(self) -> None:
        self._cancel_child_close()
        if self._pop is not None:
            self._close_after = self._pop.after(220, self._close_child_if_away)

    def _cancel_child_close(self) -> None:
        if self._close_after and self._pop is not None:
            try:
                self._pop.after_cancel(self._close_after)
            except tk.TclError:
                pass
        self._close_after = None

    def _close_child_if_away(self) -> None:
        self._close_after = None
        child = self._child
        if child is None or self._pop is None:
            return
        try:
            x, y = self._pop.winfo_pointerxy()
        except tk.TclError:
            return
        if self._inside(x, y) or child._inside(x, y):
            return
        self._close_child()

    def _activate(self, item: dict) -> None:
        if item["kind"] == "cascade":
            return
        variable = item.get("variable")
        if variable is not None:
            variable.set(item.get("value"))
        command = item.get("command")
        self._root_menu().unpost()
        if command is not None:
            command()

    def _inside(self, x: int, y: int) -> bool:
        pop = self._pop
        if pop is None or not pop.winfo_exists():
            return False
        left, top = pop.winfo_rootx(), pop.winfo_rooty()
        return left <= x < left + pop.winfo_width() and top <= y < top + pop.winfo_height()

    def _arm(self) -> None:
        top = self._tk().winfo_toplevel()
        self._top = top
        self._click_id = top.bind("<Button-1>", self._maybe_close, add="+")
        self._esc_id = top.bind("<Escape>", self._on_escape, add="+")

    def _disarm(self) -> None:
        top = self._top
        if top is not None and top.winfo_exists():
            if self._click_id:
                top.unbind("<Button-1>", self._click_id)
            if self._esc_id:
                top.unbind("<Escape>", self._esc_id)
        self._click_id = None
        self._esc_id = None
        self._top = None

    def _on_escape(self, _event=None) -> str:
        self.unpost()
        return "break"

    def _maybe_close(self, event) -> None:
        menu = self
        while menu is not None:
            if menu._inside(event.x_root, event.y_root):
                return
            menu = menu._child
        self.unpost()

    def _close_child(self) -> None:
        self._cancel_child_close()
        child = self._child
        self._child = None
        if child is not None:
            child.unpost()

    def unpost(self) -> None:
        self._close_child()
        rooted = self._opener is None
        if rooted:
            self._disarm()
        pop = self._pop
        self._pop = None
        self._opener = None
        if pop is not None and pop.winfo_exists():
            pop.destroy()


def _inside_widget(widget: tk.Widget, x: int, y: int) -> bool:
    try:
        left, top = widget.winfo_rootx(), widget.winfo_rooty()
    except tk.TclError:
        return False
    return left <= x < left + widget.winfo_width() and top <= y < top + widget.winfo_height()


_BAR_UP = "#f97316"


def option_pnl_bars(rows: list[dict], direction: str, kind: str) -> list[tuple[str, int]]:
    """浮动盈亏 by account or by product.

    合计 is every row in the table, so the chart total matches 合计.
    买方 and 卖方 keep a single side.
    """
    totals: dict[str, int] = {}
    labels: dict[str, str] = {}
    for row in rows:
        if direction == "买方" and not row.get("long_lots"):
            continue
        if direction == "卖方" and not row.get("short_lots"):
            continue
        pnl = row.get("floating_pnl")
        if pnl is None:
            continue
        if kind == "account":
            key = row.get("account") or ""
            label = key
        else:
            key = (row.get("product") or "").upper()
            name = row.get("product_name") or PROD_NAMES.get(key, "")
            label = f"{key} {name}".strip() if name else key
        if not key:
            continue
        totals[key] = totals.get(key, 0) + int(pnl)
        labels[key] = label
    return [(labels[key], totals[key]) for key in sorted(totals, key=lambda item: totals[item], reverse=True)]


def _axis_mark(value: float) -> str:
    if abs(value) >= 10000:
        scaled = value / 10000
        text = f"{scaled:.0f}" if abs(scaled) >= 10 or abs(scaled - round(scaled)) < 0.05 else f"{scaled:.1f}"
        return text + "万"
    return f"{value:,.0f}"


def _axis_ticks(low: float, high: float) -> list[float]:
    span = high - low
    if span <= 0:
        return [0.0]
    raw = span / 4
    mag = 10 ** math.floor(math.log10(raw))
    step = mag
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * mag:
            step = factor * mag
            break
    start = math.floor(low / step) * step
    ticks = []
    value = start
    while value <= high + step * 0.01 and len(ticks) < 8:
        if low - step * 0.2 <= value <= high + step * 0.2:
            ticks.append(value)
        value += step
    return ticks or [0.0]


def _rotated_box(longest: float, line: float, degrees: float) -> tuple[float, float]:
    """Axis-aligned width and height of a label rotated clockwise by `degrees`."""
    length = longest + 2
    rad = math.radians(degrees)
    cosine, sine = abs(math.cos(rad)), abs(math.sin(rad))
    return length * cosine + line * sine, length * sine + line * cosine


def _category_layout(longest: float, line: float, slot: float) -> tuple[int, int, float]:
    """Clockwise angle, stride, and height that keep category labels from colliding.

    Labels stay horizontal while they fit in the slot. Past that they hang
    under the axis and the angle steepens until the rotated box fits. Stride
    drops a label only when a vertical word is still wider than the slot.
    """
    gap = 1
    chosen = 0
    wide, tall = _rotated_box(longest, line, 0)
    if not (slot > 0 and wide + gap <= slot):
        for degrees in (40, 55, 68, 80, 90):
            wide, tall = _rotated_box(longest, line, degrees)
            chosen = degrees
            if slot > 0 and wide + gap <= slot:
                break
    stride = 1
    if slot > 0 and wide + gap > slot:
        stride = math.ceil((wide + gap) / slot)
    return chosen, int(stride), tall


class _PnlCanvas(tk.Canvas):
    """One bar chart. Orange is a gain, green is a loss."""

    def __init__(self, master):
        super().__init__(master, height=236, highlightthickness=0, bd=0, bg=PANEL)
        self._bars: list[tuple[str, int]] = []
        self._sig: tuple | None = None
        self._fonts: dict[int, tkfont.Font] = {}
        self._painting = False
        self.bind("<Configure>", lambda _event: self._paint())

    def set_bars(self, bars: list[tuple[str, int]]) -> None:
        sig = tuple(bars)
        if sig == self._sig and self.winfo_width() > 2:
            return
        self._bars = bars
        self._sig = sig
        self._paint()

    def apply_theme(self) -> None:
        self.configure(bg=PANEL)
        self._sig = None
        self._paint()

    def _label_font(self, size: int) -> tkfont.Font:
        font = self._fonts.get(size)
        if font is None:
            font = tkfont.Font(family="Microsoft YaHei UI", size=size)
            self._fonts[size] = font
        return font

    def _fit_labels(self, labels: list[str], slot: float):
        picked = None
        for size in (8, 7, 6):
            font = self._label_font(size)
            line = font.metrics("linespace")
            longest = max((font.measure(text) for text in labels), default=0)
            degrees, stride, tall = _category_layout(longest, line, slot)
            wide, _tall = _rotated_box(longest, line, degrees)
            picked = (font, degrees, stride, tall, wide)
            if stride == 1:
                return picked
        return picked

    def _hang_label(self, center: float, top_y: float, text: str, angle: float, font) -> None:
        item = self.create_text(center, top_y, text=text, angle=angle, anchor="n", fill=MUTED, font=font)
        box = self.bbox(item)
        if not box:
            return
        x0, y0, x1, _y1 = box
        self.move(item, center - (x0 + x1) / 2, top_y - y0)

    def _paint(self) -> None:
        if self._painting:
            return
        self._painting = True
        try:
            self._draw()
        finally:
            self._painting = False

    def _draw(self) -> None:
        self.delete("all")
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        if width < 4 or height < 4:
            return
        if not self._bars:
            if int(float(self.cget("height"))) != 236:
                self.configure(height=236)
                self.update_idletasks()
                width = max(self.winfo_width(), 1)
                height = max(self.winfo_height(), 1)
            self.create_text(
                width / 2, height / 2, text="暂无期权浮动盈亏数据",
                fill=MUTED, font=("Microsoft YaHei UI", 9),
            )
            return
        values = [pnl for _label, pnl in self._bars]
        low = min(0, min(values))
        high = max(0, max(values))
        span = high - low or 1
        high += span * 0.22
        if low < 0:
            low -= span * 0.16
        left, right, top = 46, 8, 6
        count = len(self._bars)
        plot_w = max(width - left - right, 1)
        slot = plot_w / count
        font, degrees, stride, label_h, label_w = self._fit_labels([label for label, _pnl in self._bars], slot)
        bottom = int(math.ceil(label_h)) + 12
        wanted = max(236, min(300, top + 156 + bottom))
        if int(float(self.cget("height"))) != wanted:
            self.configure(height=wanted)
            self.update_idletasks()
            height = max(self.winfo_height(), 1)
        bottom = min(bottom, max(height - top - 64, 24))
        plot_h = max(height - top - bottom, 1)

        def y_of(value: float) -> float:
            return top + (high - value) / (high - low) * plot_h

        for tick in _axis_ticks(low, high):
            y = y_of(tick)
            if y < top - 1 or y > top + plot_h + 1:
                continue
            dash = () if abs(tick) < 1e-6 else (3, 3)
            self.create_line(left, y, width - right, y, fill=LINE, dash=dash)
            self.create_text(left - 4, y, text=_axis_mark(tick), anchor="e", fill=MUTED, font=("Microsoft YaHei UI", 8))
        bar_w = min(32, max(slot * 0.55, 2))
        zero = y_of(0)
        show_value = count <= 12
        axis = top + plot_h + 5
        last_center = None
        for index, (label, pnl) in enumerate(self._bars):
            center = left + slot * (index + 0.5)
            tip = y_of(pnl)
            color = _BAR_UP if pnl > 0 else DN if pnl < 0 else MUTED
            self.create_rectangle(center - bar_w / 2, min(zero, tip), center + bar_w / 2, max(zero, tip), fill=color, outline=color)
            if show_value and pnl:
                anchor = "s" if pnl > 0 else "n"
                pad = -2 if pnl > 0 else 2
                self.create_text(center, tip + pad, text=f"{pnl:,}", anchor=anchor, fill=INK, font=("Microsoft YaHei UI", 8))
            due = index % stride == 0 or index == count - 1
            if not due or (last_center is not None and center - last_center < label_w):
                continue
            self._hang_label(center, axis, label, -degrees, font)
            last_center = center


class OptionPnlCharts(tk.Frame):
    """账户 and 品种 floating-profit charts for the option table."""

    def __init__(self, master):
        super().__init__(master, bg=PANEL, highlightthickness=1, highlightbackground=LINE)
        self._rows: list[dict] = []
        self._dir = "合计"
        bar = tk.Frame(self, bg=PANEL)
        bar.pack(fill="x", padx=8, pady=(6, 0))
        tk.Frame(bar, bg=PANEL).pack(side="left", expand=True)
        word = tk.Label(bar, text="方向", bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9))
        word.pack(side="left", padx=(0, 6))
        self._dir_word = word
        self._dir_buttons: dict[str, tk.Button] = {}
        for name in ("合计", "买方", "卖方"):
            button = tk.Button(
                bar,
                text=name,
                command=lambda picked=name: self._pick(picked),
                relief="flat",
                bd=0,
                padx=10,
                pady=1,
                font=("Microsoft YaHei UI", 9),
                cursor="hand2",
            )
            button.pack(side="left")
            self._dir_buttons[name] = button
        body = tk.Frame(self, bg=PANEL)
        body.pack(fill="both", expand=True, padx=8, pady=(4, 8))
        self._cards = []
        self._titles = []
        self._sides = []
        self._totals = []
        self._canvases = []
        for title in ("账户期权浮动盈亏", "品种期权浮动盈亏"):
            card = tk.Frame(body, bg=PANEL, highlightthickness=1, highlightbackground=LINE)
            card.pack(side="left", fill="both", expand=True, padx=(0, 8) if title.startswith("账户") else 0)
            head = tk.Frame(card, bg=PANEL)
            head.pack(fill="x", padx=8, pady=(6, 0))
            caption = tk.Label(head, text=title, bg=PANEL, fg=INK, font=("Microsoft YaHei UI", 10))
            caption.pack(side="left")
            side = tk.Label(head, text=self._dir, bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9))
            side.pack(side="left", padx=(6, 0))
            total = tk.Label(head, text="", bg=PANEL, fg=_BAR_UP, font=("Microsoft YaHei UI", 9))
            total.pack(side="right")
            canvas = _PnlCanvas(card)
            canvas.pack(fill="both", expand=True, padx=4, pady=(0, 4))
            self._cards.append(card)
            self._titles.append(caption)
            self._sides.append(side)
            self._totals.append(total)
            self._canvases.append(canvas)
        self._style_dir()

    def show(self, rows: list[dict]) -> None:
        self._rows = rows
        self._render()

    def _pick(self, direction: str) -> None:
        if self._dir == direction:
            return
        self._dir = direction
        self._style_dir()
        for label in self._sides:
            label.configure(text=direction)
        self._render()

    def _render(self) -> None:
        groups = (
            option_pnl_bars(self._rows, self._dir, "account"),
            option_pnl_bars(self._rows, self._dir, "product"),
        )
        for total, canvas, bars in zip(self._totals, self._canvases, groups):
            amount = sum(pnl for _label, pnl in bars)
            total.configure(
                text="" if not bars else f"合计 {amount:,}",
                fg=_BAR_UP if amount > 0 else DN if amount < 0 else MUTED,
            )
            canvas.set_bars(bars)

    def _style_dir(self) -> None:
        selected_bg = "#1a3a5c" if INK != "#e7ebf0" else TEAL
        selected_fg = "#ffffff"
        for name, button in self._dir_buttons.items():
            picked = name == self._dir
            button.configure(
                bg=selected_bg if picked else FIELD,
                fg=selected_fg if picked else MUTED,
                activebackground=selected_bg if picked else PICK,
                activeforeground=selected_fg if picked else INK,
            )

    def apply_theme(self) -> None:
        self.configure(bg=PANEL, highlightbackground=LINE)
        self._dir_word.configure(bg=PANEL, fg=MUTED)
        for card in self._cards:
            card.configure(bg=PANEL, highlightbackground=LINE)
        for label in self._titles:
            label.configure(bg=PANEL, fg=INK)
        for label in self._sides:
            label.configure(bg=PANEL, fg=MUTED)
        for label in self._totals:
            label.configure(bg=PANEL)
        for child in self.winfo_children():
            self._paint_group(child)
        self._style_dir()
        for canvas in self._canvases:
            canvas.apply_theme()
        self._render()

    def _paint_group(self, widget) -> None:
        if isinstance(widget, tk.Frame):
            widget.configure(bg=PANEL)
        for child in widget.winfo_children():
            if isinstance(child, (tk.Frame, tk.Label)):
                try:
                    child.configure(bg=PANEL)
                except tk.TclError:
                    pass
            if isinstance(child, tk.Frame):
                self._paint_group(child)


def cell_pad(font: int) -> int:
    if font <= 7:
        return 4
    if font <= 8:
        return 6
    return 10


def column_need(natural: int, count: int, type_scale: float, font: int) -> float:
    """Pixel width the design columns need at this type size.

    The design pad is 10px. A smaller size gives that pad back, so a laptop
    can show every column without the numbers colliding.
    """
    pad_back = (10 - cell_pad(font)) * 2 * count * type_scale
    return natural * type_scale - pad_back


def spread_widths(weights: list[int], view: int) -> list[int]:
    """Share `view` pixels across columns, keeping their relative weights."""
    if not weights:
        return []
    if view <= 0:
        return [max(1, weight) for weight in weights]
    total = sum(weights) or 1
    widths = [(weight * view) // total for weight in weights]
    if view >= len(widths):
        for index, width in enumerate(widths):
            if width < 1:
                widths[index] = 1
        extra = sum(widths) - view
        order = sorted(range(len(widths)), key=lambda i: widths[i], reverse=True)
        for index in order:
            if extra <= 0:
                break
            take = min(widths[index] - 1, extra)
            widths[index] -= take
            extra -= take
    leftover = view - sum(widths)
    if leftover > 0 and widths:
        order = sorted(range(len(widths)), key=lambda i: weights[i], reverse=True)
        for step in range(leftover):
            widths[order[step % len(order)]] += 1
    return widths


def scaled_widths(bases: list[int], type_scale: float, font: int) -> list[int]:
    """Design widths at this type size, without stretching them to the pane."""
    pad_back = (10 - cell_pad(font)) * 2 * type_scale
    return [max(1, int(round(base * type_scale - pad_back))) for base in bases]


def fit_column_widths(
    bases: list[int], view: int, scales: dict[int, float] | None = None,
    fit_count: int | None = None,
) -> tuple[list[int], int]:
    """Widths and point size that fill the visible sheet.

    `scales` maps a point size to its width relative to 10pt on this display,
    so a high-DPI screen asks for less type before the columns overflow.
    Columns stretch when the window is wider than the design. They shrink,
    and the type with them, when it is narrower. A book that cannot fit even
    at 6pt keeps the design size and scrolls sideways.

    `fit_count` is how many leading columns stay on screen at the same 10pt
    size as a sheet that does not shrink. The columns after that keep their
    width and scroll sideways instead of forcing the type smaller.
    """
    if not bases:
        return [], 10
    natural = sum(bases)
    if natural <= 0 or view <= 1:
        return list(bases), 10
    scales = scales or {}
    if fit_count and 0 < fit_count < len(bases):
        font = 10
        type_scale = scales.get(font, font / 10)
        anchor = bases[:fit_count]
        anchor_need = column_need(sum(anchor), len(anchor), type_scale, font)
        full_need = column_need(natural, len(bases), type_scale, font)
        if full_need <= view:
            return spread_widths(bases, view), font
        if anchor_need <= view:
            return spread_widths(anchor, view) + scaled_widths(bases[fit_count:], type_scale, font), font
        return list(bases), font
    count = len(bases)
    for font in (10, 9, 8, 7, 6):
        type_scale = scales.get(font, font / 10)
        if column_need(natural, count, type_scale, font) <= view:
            return spread_widths(bases, view), font
    return list(bases), 10


class Sheet(tk.Frame):
    """Dark grid with a frozen header, a frozen total row, and per-cell colors."""

    def __init__(self, master, columns: list[tuple], on_pick=None, on_sort=None, fit_through: str | None = None):
        super().__init__(master, bg=PANEL, highlightthickness=0, bd=0)
        self.columns = columns  # (key, title, width, anchor)
        self.on_pick = on_pick
        self.on_sort = on_sort
        self._fit_count = 0
        if fit_through:
            for index, col in enumerate(columns):
                if col[0] == fit_through:
                    self._fit_count = index + 1
                    break
        self.sort_key = None
        self.sort_dir = -1
        self.rows: list[dict] = []
        self.total: dict | None = None
        self.selected = None
        self.rh = RH
        self.empty = ""
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=10)
        self._num = tkfont.Font(family="Consolas", size=10)
        self._head_font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self._fitted = list(columns)
        self._font_size = 10
        self._hh = HH
        self._pad = 10
        self._content_width = sum(col[2] for col in columns)
        self._scales: dict[int, float] | None = None
        self._lines: dict[int, int] = {}
        self._head_lines: dict[int, int] = {}

        self.head = tk.Canvas(self, height=HH, bg=HEAD, highlightthickness=0, bd=0)
        self.body = tk.Canvas(self, bg=PANEL, highlightthickness=0, bd=0)
        self.foot = tk.Canvas(self, height=RH, bg=TOTAL_BG, highlightthickness=0, bd=0)
        self._cell: dict[tuple, int] = {}
        self.vsb = SlimBar(self, self._yscroll, orient="vertical")
        self.hsb = SlimBar(self, self._xview, orient="horizontal")
        self.head.grid(row=0, column=0, sticky="ew")
        self.body.grid(row=1, column=0, sticky="nsew")
        self.foot.grid(row=2, column=0, sticky="ew")
        self.vsb.grid(row=1, column=1, sticky="ns")
        self.vsb.grid_remove()
        self.hsb.grid(row=3, column=0, sticky="ew")
        self.hsb.grid_remove()
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.body.configure(xscrollcommand=self._hsb_set, yscrollcommand=self._vsb_set)
        self.body.bind("<Button-1>", self._click)
        self.body.bind("<MouseWheel>", self._wheel)
        self.head.bind("<Button-1>", self._head_click)
        if on_sort:
            self.head.configure(cursor="hand2")
        self.body.bind("<Up>", lambda _e: self._move(-1))
        self.body.bind("<Down>", lambda _e: self._move(1))
        self.body.bind("<Configure>", self._on_resize)
        self._drawing = False
        self._view = (0, 0)

    def _on_resize(self, event) -> None:
        size = (event.width, event.height)
        if size == self._view or event.width <= 1:
            return
        self._view = size
        # A draw that shows or hides a bar resizes the body. Finish that
        # layout from the sheet size instead of starting another draw here.
        if self._drawing:
            return
        self._draw()

    def _type_scales(self) -> dict[int, float]:
        """Width of the same number at each point size, relative to 10pt.

        Measured on this display, so 150% Windows scaling counts as wider type.
        """
        if self._scales is not None:
            return self._scales
        probe = "000,000,000.00"
        saved_num = int(self._num.cget("size"))
        saved_head = int(self._head_font.cget("size"))
        widths: dict[int, int] = {}
        lines: dict[int, int] = {}
        heads: dict[int, int] = {}
        for size in (6, 7, 8, 9, 10):
            self._num.configure(size=size)
            widths[size] = max(self._num.measure(probe), 1)
            lines[size] = max(int(self._num.metrics("linespace")), 1)
            self._head_font.configure(size=max(size - 1, 6))
            heads[size] = max(int(self._head_font.metrics("linespace")), 1)
        self._num.configure(size=saved_num)
        self._head_font.configure(size=saved_head)
        base = widths[10]
        # Point size is relative to 10pt. Column pixels were chosen at 96 DPI,
        # so a display Windows has scaled up needs a matching bump or the
        # type is wider than the cell.
        try:
            scaling = float(self.tk.call("tk", "scaling"))
        except (tk.TclError, ValueError):
            scaling = 96 / 72
        dpi = scaling / (96 / 72)
        if dpi < 0.85:
            dpi = 1.0
        self._scales = {size: (width / base) * dpi for size, width in widths.items()}
        self._lines = lines
        self._head_lines = heads
        return self._scales

    def _clip(self, text: str, width: int, font) -> str:
        room = width - self._pad * 2
        if room <= 4 or not text or font.measure(text) <= room:
            return text
        mark = "…"
        trimmed = text
        while trimmed and font.measure(trimmed + mark) > room:
            trimmed = trimmed[:-1]
        return trimmed + mark if trimmed else ""

    def _apply_font(self, font: int) -> None:
        self._font_size = font
        self._font.configure(size=font)
        self._num.configure(size=font)
        self._head_font.configure(size=max(font - 1, 6))
        self._pad = cell_pad(font)
        self.rh, self._hh = self._metrics(font)
        self.head.configure(height=self._hh)

    def _bar_thickness(self) -> int:
        return max(self.vsb.winfo_reqwidth(), self.hsb.winfo_reqheight(), 12)

    def _metrics(self, font: int) -> tuple[int, int]:
        line = self._lines.get(font, 16)
        head = self._head_lines.get(font, 14)
        return max(18, line + 12), max(22, head + 16)

    def _fit_view(self, view: int) -> tuple[list[int], int]:
        bases = [col[2] for col in self.columns]
        return fit_column_widths(bases, max(view, 1), self._type_scales(), self._fit_count or None)

    def _layout_plan(self) -> tuple[list[int], int, bool, bool]:
        """Column widths, point size, and which bars stay visible.

        The body width shrinks when the vertical bar appears. Fitting type to
        that narrower body made a borderline book flash: the bar came up, the
        type shrank, the shorter rows fit, the bar left, and the type grew
        again. Choose the bar from the wider layout and keep it.
        """
        frame_w = max(self.winfo_width(), 1)
        frame_h = max(self.winfo_height(), 1)
        bar = self._bar_thickness()
        self._type_scales()

        def plan(view_w: int) -> tuple[list[int], int, int, int, bool, bool]:
            widths, font = self._fit_view(view_w)
            rh, hh = self._metrics(font)
            content_w = sum(widths) if widths else view_w
            need_h = content_w > view_w + 1
            foot = rh if self.total else 0
            view_h = max(frame_h - hh - foot - (bar if need_h else 0), 1)
            need_v = max(len(self.rows) * rh, 1) > view_h + 1
            return widths, font, rh, hh, need_h, need_v

        widths, font, rh, hh, need_h, need_v = plan(frame_w)
        if need_h and not need_v:
            foot = rh if self.total else 0
            view_h = max(frame_h - hh - foot - bar, 1)
            need_v = max(len(self.rows) * rh, 1) > view_h + 1
        if need_v:
            widths, font, _rh, _hh, need_h, _need_v = plan(max(frame_w - bar, 1))
        return widths, font, need_v, need_h

    def _place_bar(self, bar: SlimBar, need: bool, **grid) -> None:
        mapped = bool(bar.winfo_ismapped())
        if need and not mapped:
            bar.grid(**grid)
        elif mapped and not need:
            bar.grid_remove()

    def _place_hbar(self, content_w: int, view: int) -> None:
        self._place_bar(self.hsb, content_w > view + 1, row=3, column=0, sticky="ew")

    def _place_vbar(self, content_h: int, view: int) -> None:
        self._place_bar(self.vsb, content_h > view + 1, row=1, column=1, sticky="ns")

    def _sync_x(self, *args) -> None:
        self.body.xview(*args)
        self.head.xview(*args)
        self.foot.xview(*args)

    def _vsb_set(self, first, last) -> None:
        self.vsb.set(first, last)

    def _hsb_set(self, first, last) -> None:
        self.hsb.set(first, last)

    def _xview(self, *args) -> None:
        self._sync_x(*args)

    def _yscroll(self, *args) -> None:
        self.body.yview(*args)
        if not self._drawing:
            self._paint_body()

    def _wheel(self, event) -> None:
        self.body.yview_scroll(int(-event.delta / 120), "units")
        self._paint_body()

    def set_rows(self, rows: list[dict], total: dict | None = None, empty: str = "") -> None:
        x0 = self.body.xview()[0]
        y0 = self.body.yview()[0] if self.rows else 0
        self.rows = rows
        self.total = total
        self.empty = empty
        if self.selected is not None and not any(row["key"] == self.selected for row in rows):
            self.selected = rows[0]["key"] if rows else None
        self._draw()
        self._sync_x("moveto", x0)
        if rows:
            self.body.yview_moveto(y0)
            self._paint_body()

    def refresh(self, rows: list[dict], total: dict | None = None, empty: str = "") -> None:
        """Repaint the rows already on screen. A full draw is only for a new book."""
        keys = [row["key"] for row in rows]
        if [row["key"] for row in self.rows] != keys:
            self.set_rows(rows, total, empty=empty)
            return
        self.rows = rows
        self.total = total
        self.empty = empty
        if self.selected is not None and not any(row["key"] == self.selected for row in rows):
            self.selected = rows[0]["key"] if rows else None
        self._paint_body()
        self._paint_foot()

    def select(self, key) -> None:
        self.selected = key
        self._draw()
        for index, row in enumerate(self.rows):
            if row["key"] == key:
                top = index * self.rh
                height = max(self.body.winfo_height(), 1)
                span = max(len(self.rows) * self.rh - height, 1)
                self.body.yview_moveto(max(0, (top - height / 3) / span))
                self._paint_body()
                break

    def _move(self, step: int) -> None:
        if not self.rows:
            return
        keys = [row["key"] for row in self.rows]
        index = keys.index(self.selected) if self.selected in keys else 0
        index = min(max(index + step, 0), len(keys) - 1)
        self.selected = keys[index]
        self.select(self.selected)
        if self.on_pick:
            self.on_pick(self.selected)

    def _click(self, event) -> None:
        self.body.focus_set()
        if not self.rows:
            return
        index = int(self.body.canvasy(event.y) // self.rh)
        if index < 0 or index >= len(self.rows):
            return
        self.selected = self.rows[index]["key"]
        self._draw()
        if self.on_pick:
            self.on_pick(self.selected)

    def _head_click(self, event) -> None:
        if not self.on_sort:
            return
        x = self.head.canvasx(event.x)
        cursor = 0
        for key, _title, width, _anchor in self._fitted:
            if cursor <= x < cursor + width:
                self.on_sort(key)
                return
            cursor += width

    def _paint(self, canvas, row: dict, y: int, bg: str, height: int, accent: str | None = None, font=None, span: int = 0, index: int | None = None) -> None:
        total = span or self._content_width
        canvas.create_rectangle(0, y, total, y + height, fill=bg, outline=bg)
        canvas.create_line(0, y + height - 1, total, y + height - 1, fill=LINE)
        x = 0
        pad = self._pad
        for key, _title, width, anchor in self._fitted:
            text, color = row["cells"].get(key, ("", INK))
            if anchor == "e":
                used = font or self._num
                text = self._clip(text, width, used)
                item = canvas.create_text(x + width - pad, y + height / 2, text=text, anchor="e", fill=color or INK, font=used)
            else:
                used = font or self._font
                text = self._clip(text, width, used)
                item = canvas.create_text(x + pad, y + height / 2, text=text, anchor="w", fill=color or INK, font=used)
            if index is not None and canvas is self.body:
                self._cell[(index, key)] = item
            x += width
        if accent:
            canvas.create_rectangle(0, y, 3, y + height, fill=accent, outline=accent)

    def _draw(self) -> None:
        if self._drawing:
            return
        self._drawing = True
        try:
            self._draw_contents()
        finally:
            self._drawing = False
        width = self.body.winfo_width()
        height = self.body.winfo_height()
        if width > 1:
            self._view = (width, height)

    def _draw_contents(self) -> None:
        x0 = self.body.xview()[0]
        widths, font, need_v, need_h = self._layout_plan()
        view = max(self.winfo_width() - (self._bar_thickness() if need_v else 0), 1)
        self._apply_font(font)
        self._fitted = [
            (key, title, widths[index], anchor)
            for index, (key, title, _width, anchor) in enumerate(self.columns)
        ]
        content_w = sum(widths) if widths else view
        self._content_width = content_w
        width = max(content_w, view)
        self._place_bar(self.hsb, need_h, row=3, column=0, sticky="ew")
        self._place_bar(self.vsb, need_v, row=1, column=1, sticky="ns")
        self.head.delete("all")
        self.body.delete("all")
        self.foot.delete("all")
        self.head.create_line(0, self._hh - 1, width, self._hh - 1, fill=LINE)
        x = 0
        pad = self._pad
        for key, title, col_w, anchor in self._fitted:
            label = title
            color = MUTED
            if key == self.sort_key:
                label = f"{title} {'▼' if self.sort_dir < 0 else '▲'}"
                color = TEAL
            label = self._clip(label, col_w, self._head_font)
            if anchor == "e":
                self.head.create_text(x + col_w - pad, self._hh / 2, text=label, anchor="e", fill=color, font=self._head_font)
            else:
                self.head.create_text(x + pad, self._hh / 2, text=label, anchor="w", fill=color, font=self._head_font)
            x += col_w
        self.body.configure(scrollregion=(0, 0, width, max(len(self.rows) * self.rh, 1)))
        self.head.configure(scrollregion=(0, 0, width, self._hh))
        self.foot.configure(scrollregion=(0, 0, width, self.rh))
        self._sync_x("moveto", x0)
        self._paint_body()
        self._paint_foot()

    def _span_width(self) -> int:
        return max(self._content_width, self.body.winfo_width(), 1)

    def _paint_body(self) -> None:
        self.body.delete("all")
        self._cell = {}
        if not self.rows:
            if self.empty:
                self.body.create_text(12, 18, text=self.empty, anchor="w", fill=MUTED, font=self._font)
            return
        width = self._span_width()
        top = self.body.canvasy(0)
        view = max(self.body.winfo_height(), 1)
        start = max(0, int(top // self.rh) - 1)
        end = min(len(self.rows), int((top + view) // self.rh) + 3)
        for index in range(start, end):
            row = self.rows[index]
            selected = row["key"] == self.selected
            mark = row.get("mark")
            if selected:
                bg = PICK
            elif index % 2:
                bg = ROW_ALT
            else:
                bg = ROW
            accent = TEAL if selected else None
            if mark == "danger":
                accent = UP
            elif mark == "warn":
                accent = GOLD
            self._paint(self.body, row, index * self.rh, bg, self.rh, accent, span=width, index=index)

    def _paint_foot(self) -> None:
        self.foot.delete("all")
        if self.total:
            self._paint(self.foot, self.total, 0, TOTAL_BG, self.rh, TEAL, self._head_font, span=self._span_width())
            self.foot.configure(height=self.rh)
            self.foot.grid(row=2, column=0, sticky="ew")
        else:
            self.foot.configure(height=0)
            self.foot.grid_remove()

    def patch(self) -> None:
        """Update the numbers already on screen. Used by the fast refresh."""
        if not self._cell:
            self._paint_body()
        else:
            for (index, key), item in self._cell.items():
                if index >= len(self.rows):
                    continue
                text, color = self.rows[index]["cells"].get(key, ("", INK))
                self.body.itemconfig(item, text=text, fill=color or INK)
        self._paint_foot()

    def apply_theme(self) -> None:
        self.configure(bg=PANEL)
        self.head.configure(bg=HEAD)
        self.body.configure(bg=PANEL)
        self.foot.configure(bg=TOTAL_BG)
        self.hsb.redraw()
        self.vsb.redraw()
        self._draw()


def cell(text: str, color: str | None = None) -> tuple[str, str]:
    # Resolve INK at call time. A default of INK would freeze the dark-theme gray.
    return text, INK if color is None else color


ACCT_COLS = [
    ("account", "账号", 78, "w"),
    ("equity", "动态权益", 118, "e"),
    ("margin", "保证金", 108, "e"),
    ("pos", "持盈", 96, "e"),
    ("close", "平盈", 88, "e"),
    ("fee", "手续费", 78, "e"),
    ("frozen_m", "冻结保证金", 96, "e"),
    ("frozen_f", "冻结手续费", 90, "e"),
    ("available", "可用", 118, "e"),
    ("warn", "追保风险度", 100, "e"),
    ("force", "强平风险度", 100, "e"),
    ("pre", "上日结存", 118, "e"),
    ("risk", "风险度", 72, "e"),
    ("ratio", "持盈比例", 78, "e"),
    ("net", "净盈利", 96, "e"),
    ("var", "母层VaR", 118, "e"),
    ("var_share", "母层风贡", 96, "e"),
    ("own_var", "子层VaR", 118, "e"),
    ("own_var_share", "子层风贡", 96, "e"),
    ("withdraw", "可取", 110, "e"),
    ("cash", "总出入金", 120, "e"),
    ("cost", "净持仓成本", 120, "e"),
]

POS_COLS = [
    ("account", "账号", 78, "w"),
    ("instrument", "合约", 78, "w"),
    ("side", "买卖", 52, "w"),
    ("hedge", "投保", 48, "w"),
    ("day_pnl", "逐日浮盈", 100, "e"),
    ("trade_pnl", "逐笔浮盈", 100, "e"),
    ("today", "今仓", 64, "e"),
    ("market_value", "持仓市值", 120, "e"),
    ("yesterday", "昨仓", 64, "e"),
    ("volume", "持仓量", 72, "e"),
    ("margin", "占用保证金", 120, "e"),
    ("var", "母层VaR", 118, "e"),
    ("var_share", "母层风贡", 96, "e"),
    ("own_var", "子层VaR", 118, "e"),
    ("own_var_share", "子层风贡", 96, "e"),
    ("frozen_vol", "冻结持仓", 80, "e"),
    ("day_avg", "逐日开仓均价", 120, "e"),
    ("trade_avg", "逐笔开仓均价", 120, "e"),
    ("market_oi", "市场持仓量", 96, "e"),
    ("oi_ratio", "持仓占比", 80, "e"),
    ("spec", "投机", 64, "e"),
    ("hedge_vol", "套保", 64, "e"),
    ("last_price", "最新价", 96, "e"),
    ("delta", "Delta", 64, "e"),
    ("gamma", "Gamma", 64, "e"),
    ("theta", "Theta", 64, "e"),
    ("vega", "Vega", 64, "e"),
    ("name", "合约名", 78, "w"),
    ("cost", "持仓成本", 120, "e"),
    ("pnl_ratio", "逐笔浮盈:动态权益", 140, "e"),
    ("expiry", "到期时间", 96, "e"),
    ("tas", "TAS持仓量", 90, "e"),
    ("margin_ratio", "保证金:动态权益", 130, "e"),
    ("margin_mkt", "保证金:市值权益", 130, "e"),
    ("exposure", "敞口持仓市值", 130, "e"),
    ("delta_value", "持仓Delta市值", 120, "e"),
    ("arb", "套利", 64, "e"),
]

DETAIL_COLS = [
    ("instrument", "合约", 78, "w"),
    ("last_price", "最新价", 88, "e"),
    ("side", "方向", 52, "w"),
    ("volume", "手数", 64, "e"),
    ("open_price", "开仓价", 96, "e"),
    ("hedge", "投保", 52, "w"),
    ("trade_id", "成交编号", 120, "e"),
    ("margin", "占用保证金", 120, "e"),
    ("kind", "持仓类型", 72, "w"),
    ("exchange", "交易所", 150, "w"),
    ("pre_settle", "昨结算", 88, "e"),
    ("name", "合约名", 120, "w"),
    ("tas", "TAS", 56, "w"),
]

TRADE_COLS = [
    ("instrument", "合约", 78, "w"),
    ("side", "买卖", 52, "w"),
    ("offset", "开平", 56, "w"),
    ("price", "成交价格", 96, "e"),
    ("volume", "成交数量", 80, "e"),
    ("hedge", "投保", 52, "w"),
    ("trade_id", "成交编号", 120, "e"),
    ("order_id", "委托编号", 110, "e"),
    ("when", "成交时间", 88, "w"),
    ("name", "合约名", 120, "w"),
]

BLOT_COLS = [
    ("instrument", "合约", 78, "w"),
    ("side", "买卖", 52, "w"),
    ("offset", "开平", 56, "w"),
    ("price", "价格", 88, "e"),
    ("hedge", "投保", 52, "w"),
    ("traded", "成交量", 72, "e"),
    ("order_id", "报单编号", 110, "e"),
    ("status", "报单状态", 120, "w"),
    ("remain", "未成交量", 80, "e"),
    ("original", "总报单量", 80, "e"),
    ("when", "报单时间", 88, "w"),
    ("updated", "最后更新时间", 110, "w"),
    ("exchange", "交易所", 150, "w"),
    ("name", "合约名", 120, "w"),
    ("avg_price", "成交均价", 88, "e"),
]

LOCAL_COLS = [
    ("account", "账户ID", 78, "w"),
    ("instrument", "合约", 78, "w"),
    ("side", "买卖", 52, "w"),
    ("kind", "报单类型", 88, "w"),
    ("offset", "开平", 56, "w"),
    ("hedge", "投保", 52, "w"),
    ("price", "价格", 96, "e"),
    ("original", "数量", 64, "e"),
    ("status", "报单状态", 150, "w"),
    ("name", "合约名", 120, "w"),
    ("order_id", "报单编号", 110, "e"),
]

# rx222 and rc20 copy other accounts. rx000 trades the day signal itself.
FOLLOW_ACCOUNT = "rx222"
FOLLOW_ACCOUNTS = frozenset({"rx222", "rc20"})
_NOT_FOLLOWED = frozenset({"rx000", "rx222", "rc20"})
QUANT_VIEWS = ("rx000", "rx222", "rc20")
# A copy goes out after the source fill is seen, plus a delay of at most 30s.
FOLLOW_LAG = 45
_MAX_COPY_MULTIPLE = 10
FOLLOW_COL = ("followed", "跟随报单", 96, "w")


def follow_columns(columns: list[tuple], after: str, show: bool) -> list[tuple]:
    """Insert 跟随报单 after `after` when this book is showing a copier account."""
    base = [col for col in columns if col[0] != "followed"]
    if not show:
        return base
    out = []
    placed = False
    for col in base:
        out.append(col)
        if col[0] == after and not placed:
            out.append(FOLLOW_COL)
            placed = True
    if not placed:
        out.append(FOLLOW_COL)
    return out


def _account_name(order: dict) -> str:
    return str(order.get("account") or "").strip().lower()


def _clock_seconds(text: str) -> int | None:
    try:
        hour, minute, second = (int(part) for part in str(text).split(":"))
    except ValueError:
        return None
    if not (0 <= hour < 24 and 0 <= minute < 60 and 0 <= second < 60):
        return None
    return hour * 3600 + minute * 60 + second


def _seconds_after(later: int, earlier: int) -> int | None:
    """Seconds from `earlier` to `later`, across midnight. None if later is first."""
    gap = later - earlier
    if gap < -12 * 3600:
        gap += 86400
    elif gap > 12 * 3600:
        gap -= 86400
    if gap < 0:
        return None
    return gap


def _positive_lots(order: dict, *keys: str) -> int:
    for key in keys:
        value = order.get(key)
        if value is None or value == "":
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    return 0


def _copy_fit(qty: int, remain: int, traded: int, multiple: int) -> tuple[int, int, int] | None:
    """How many source lots this copy uses, the multiple, and a preference rank.

    Rank 0 is an exact remainder. Rank 1 is a 1:1 piece of a larger fill.
    Rank 2 is one copy of the whole fill at a whole multiple from 2 to 10.
    """
    if remain <= 0 or traded <= 0 or qty <= 0:
        return None
    if multiple > 1:
        if qty % multiple != 0:
            return None
        take = qty // multiple
        if take > remain:
            return None
        return take, multiple, 0 if take == remain else 1
    if qty <= remain:
        exact = qty == remain or qty == traded
        return qty, 1, 0 if exact else 1
    if remain == traded and qty % traded == 0:
        scale = qty // traded
        if 2 <= scale <= _MAX_COPY_MULTIPLE:
            return traded, scale, 2
    return None


def _fill_clocks(trades: list[dict] | None) -> dict[tuple[str, str], list[int]]:
    """Fill clocks for each source order. A resting order is copied when it fills, not when it was sent."""
    found: dict[tuple[str, str], list[int]] = {}
    for trade in trades or []:
        account = _account_name(trade)
        if account in _NOT_FOLLOWED:
            continue
        order_id = str(trade.get("order_id") or "")
        clock = _clock_seconds(trade.get("when"))
        if not order_id or order_id in ("-1", "0") or clock is None:
            continue
        found.setdefault((account, order_id), []).append(clock)
    return found


def _source_clocks(order: dict, fills: dict[tuple[str, str], list[int]]) -> list[int]:
    """When this source order traded.

    A resting order is copied when it trades, not when it was sent. The leg
    fills can print a second after the order itself updates, and the copy is
    sent on that update, so the update time counts as well as the fills.
    """
    key = (_account_name(order), str(order.get("order_id") or ""))
    clocks = list(fills.get(key) or [])
    updated = _clock_seconds(order.get("updated"))
    inserted = _clock_seconds(order.get("when"))
    # An update that moved past the insert is the trade the copier saw.
    # Leaving it out lets a smaller order at the same second take the copy.
    if updated is not None and updated != inserted and updated not in clocks:
        clocks.append(updated)
    if clocks:
        return clocks
    return [] if inserted is None else [inserted]


def combo_legs(instrument: str) -> list[str]:
    """Leg contracts of a spread such as ``SP m2705&m2709``. Empty for an outright."""
    text = str(instrument or "").strip()
    if "&" not in text:
        return []
    legs = []
    for index, part in enumerate(text.split("&")):
        part = part.strip()
        if index == 0 and " " in part:
            part = part.split()[-1]
        if part:
            legs.append(part)
    return legs


def _flip_side(side: str) -> str:
    if side == "买":
        return "卖"
    if side == "卖":
        return "买"
    return ""


def _leg_side(order_side: str, index: int) -> str:
    """Buy of near&far is long the near leg and short the far leg."""
    if index <= 0:
        return order_side
    return _flip_side(order_side)


def _same_hedge(order: dict, row: dict) -> bool:
    order_hedge = order.get("hedge") or ""
    row_hedge = row.get("hedge") or ""
    return not (order_hedge and row_hedge and order_hedge != row_hedge)


def _nearest_gap(copy_clock: int, clocks: list[int]) -> int | None:
    best = None
    for clock in clocks:
        gap = _seconds_after(copy_clock, clock)
        if gap is None or gap > FOLLOW_LAG:
            continue
        if best is None or gap < best:
            best = gap
    return best


_RECORDED: dict[str, str] = {}
_OPEN: list[dict] = []
_RECORDED_LOCK = threading.Lock()
_RECORD_STARTED = False
_FOLLOW_HOOK = None
_SIDE_FROM_CODE = {"0": "买", "1": "卖", "买": "买", "卖": "卖"}
_HEDGE_FROM_CODE = {"1": "投机", "2": "套利", "3": "套保", "投机": "投机", "套利": "套利", "套保": "套保"}


def copy_accounts(payload) -> dict[str, str]:
    """Map an rx222 报单编号, and its order ref, to the source account the copier recorded."""
    found: dict[str, str] = {}
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return found
    for row in rows:
        if not isinstance(row, dict):
            continue
        account = str(row.get("account") or "").strip()
        if not account:
            continue
        dest = str(row.get("dest") or FOLLOW_ACCOUNT).strip() or FOLLOW_ACCOUNT
        # Order refs are reused each login. The exchange 报单编号 is the key.
        text = str(row.get("sys") or "").strip()
        if text and text not in ("-1", "0"):
            found[dest + "|" + text] = account
            if dest == FOLLOW_ACCOUNT:
                found[text] = account
    return found


def _book_ids(stem: str) -> tuple[str, str]:
    """``follow_rx388_state`` is rx222 copying rx388. ``follow_rc20_rx388_state`` is rc20."""
    name = str(stem or "").strip()
    if name.startswith("follow_"):
        name = name[len("follow_") :]
    if name.endswith("_state"):
        name = name[: -len("_state")]
    name = name.strip().lower()
    if name.startswith("rc20_"):
        return "rc20", name[5:]
    return FOLLOW_ACCOUNT, name


def _book_account(stem: str) -> str:
    """``follow_rx388_state`` is the rx388 book."""
    return _book_ids(stem)[1]


def open_rows(account: str, state: dict, dest: str = FOLLOW_ACCOUNT) -> list[dict]:
    """Copies this book still holds. The key is ``合约|买卖|投保`` from the follower net."""
    net = state.get("net") if isinstance(state, dict) else None
    if not isinstance(net, dict) or not account:
        return []
    rows = []
    for key, qty in net.items():
        try:
            number = int(qty)
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        instrument, side_code, hedge_code = (str(key).split("|") + ["", ""])[:3]
        side = _SIDE_FROM_CODE.get(side_code, "")
        if not instrument or not side:
            continue
        rows.append({
            "account": account,
            "dest": dest,
            "instrument": instrument,
            "side": side,
            "hedge": _HEDGE_FROM_CODE.get(hedge_code, ""),
            "qty": number,
        })
    return rows


def parse_follow_snapshot(text: str) -> tuple[dict[str, str] | None, list[dict] | None]:
    """Order-id map, and the open copies when the snapshot included the books.

    ``None`` means that piece was missing, so the previous value should stay.
    """
    head, marker, rest = text.partition("---FOLLOW---")
    links: dict[str, str] | None = None
    start = head.find("{")
    if start >= 0:
        try:
            payload = json.loads(head[start:])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            links = copy_accounts(payload)
    if not marker:
        return links, None
    opens: list[dict] = []
    for part in rest.split("---BOOK "):
        part = part.strip()
        if not part:
            continue
        stem, _sep, body = part.partition("---")
        dest, account = _book_ids(stem)
        start = body.find("{")
        end = body.rfind("}")
        if not account or start < 0 or end < start:
            continue
        try:
            state = json.loads(body[start : end + 1])
        except json.JSONDecodeError:
            continue
        opens.extend(open_rows(account, state, dest))
    return links, opens


def parse_follow_payload(payload: dict) -> tuple[dict[str, str] | None, list[dict] | None]:
    """Same maps as parse_follow_snapshot, from the HTTPS follow record."""
    if not isinstance(payload, dict) or not payload.get("ok"):
        return None, None
    links = None
    raw_links = payload.get("links")
    if isinstance(raw_links, dict):
        links = copy_accounts(raw_links)
    opens: list[dict] | None = None
    books = payload.get("books")
    if isinstance(books, dict):
        opens = []
        for stem, state in books.items():
            dest, account = _book_ids(str(stem))
            if not account or not isinstance(state, dict):
                continue
            opens.extend(open_rows(account, state, dest))
    return links, opens


def opens_for_position(row: dict, opens: list[dict], held) -> list[str]:
    """Source accounts whose open copy still explains this rx222 position.

    A spread is held as two outright legs. Those legs can sit on the other
    side of the spread order, and then only when that direct side is not
    also on the book.
    """
    found: list[str] = []
    dest = _account_name(row)
    for item in opens:
        account = str(item.get("account") or "")
        if str(item.get("dest") or FOLLOW_ACCOUNT) != dest:
            continue
        if not account or account in found or not _same_hedge(item, row):
            continue
        legs = combo_legs(str(item.get("instrument") or ""))
        if not legs:
            if item.get("instrument") == row.get("instrument") and item.get("side") == row.get("side"):
                found.append(account)
            continue
        instrument = row.get("instrument")
        if instrument not in legs:
            continue
        direct = _leg_side(str(item.get("side") or ""), legs.index(instrument))
        if row.get("side") == direct:
            found.append(account)
            continue
        if row.get("side") == _flip_side(direct) and not held(
            instrument or "", direct, row.get("hedge") or ""
        ):
            found.append(account)
    return found


def recorded_copy_accounts() -> dict[str, str]:
    _ensure_follow_record()
    with _RECORDED_LOCK:
        return dict(_RECORDED)


def recorded_open_copies() -> list[dict]:
    _ensure_follow_record()
    with _RECORDED_LOCK:
        return list(_OPEN)


def _ensure_follow_record() -> None:
    global _RECORD_STARTED
    if _RECORD_STARTED:
        return
    _RECORD_STARTED = True
    threading.Thread(target=_follow_record_loop, name="follow-record", daemon=True).start()


def _follow_record_loop() -> None:
    while True:
        try:
            _refresh_follow_record()
        except Exception:
            logging.exception("follow record")
        time.sleep(5)


def set_follow_hook(hook) -> None:
    """Desk registers here so 跟随报单 redraws when the server record arrives."""
    global _FOLLOW_HOOK
    _FOLLOW_HOOK = hook
    _ensure_follow_record()


def _store_follow_record(found: dict[str, str] | None, opens: list[dict] | None) -> None:
    global _RECORDED, _OPEN
    changed = False
    with _RECORDED_LOCK:
        if found is not None and found != _RECORDED:
            _RECORDED = found
            changed = True
        if opens is not None and opens != _OPEN:
            _OPEN = opens
            changed = True
    hook = _FOLLOW_HOOK
    if changed and hook is not None:
        hook()


def _refresh_follow_https() -> bool:
    import desk_source

    payload = desk_source.fetch_follow()
    found, opens = parse_follow_payload(payload)
    if found is None and opens is None:
        return False
    _store_follow_record(found, opens)
    return True


def _refresh_follow_ssh() -> None:
    import desk_link

    if desk_link.trading_key_missing():
        return
    # The order file alone goes blank once 昨仓 leaves the blotter. Each
    # follower state still lists the copies that book is holding.
    command = desk_link.trading_ssh_command(
        r'cmd /c "type C:\mom_trading\runtime\follow_links.json'
        r' & echo. & echo ---FOLLOW---'
        r' & for %F in (C:\mom_trading\runtime\follow_*_state.json) do @('
        r'echo ---BOOK %~nF--- & type "%F" & echo.)"'
    )
    try:
        # The desk is a windowed process. ssh.exe would otherwise open a
        # console on every refresh and close it as soon as the command ends.
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if not result.stdout:
        return
    text = result.stdout.decode("utf-8", "replace").strip()
    if "{" not in text:
        return
    found, opens = parse_follow_snapshot(text)
    _store_follow_record(found, opens)


def _refresh_follow_record() -> None:
    # Any logged-in desk can read this. SSH stays only as a fallback on the
    # computer that already has the trading key.
    if _refresh_follow_https():
        return
    _refresh_follow_ssh()


def link_copies(orders: list[dict], trades: list[dict] | None = None) -> dict[str, str]:
    """Map an rx222 报单编号 to the source account and 报单编号 it copied.

    The copier sends after the source has traded, on the same contract and
    side, for the new lots or a whole multiple of them. One source order can
    be copied in pieces. The text is the source account, such as ``rx388``.
    """
    fills = _fill_clocks(trades)
    sources = []
    copies = []
    for order in orders:
        account = _account_name(order)
        order_id = str(order.get("order_id") or "")
        if not order_id or order_id in ("-1", "0"):
            continue
        if account in FOLLOW_ACCOUNTS:
            if _clock_seconds(order.get("when")) is None:
                continue
            if _positive_lots(order, "original", "traded") > 0:
                copies.append(order)
            continue
        if account in _NOT_FOLLOWED:
            continue
        if _positive_lots(order, "traded") > 0 and _source_clocks(order, fills):
            sources.append(order)
    def _sort_clock(row: dict) -> int:
        clock = _clock_seconds(row.get("when")) or 0
        # 00:00 continues the night session, so it sorts after 23:59.
        if clock < 6 * 3600:
            return clock + 86400
        return clock

    copies.sort(key=lambda row: (_sort_clock(row), str(row.get("order_id"))))
    left: dict[tuple[str, str], int] = {}
    traded_of: dict[tuple[str, str], int] = {}
    multiple: dict[tuple[str, str], int] = {}
    for src in sources:
        key = (_account_name(src), str(src.get("order_id")))
        traded = _positive_lots(src, "traded")
        # The same order can show up twice. Keep the larger traded amount.
        if traded > traded_of.get(key, 0):
            grew = traded - traded_of.get(key, 0)
            traded_of[key] = traded
            left[key] = left.get(key, 0) + grew
    links: dict[str, str] = {}
    for copy in copies:
        qty = _positive_lots(copy, "original", "traded")
        copy_clock = _clock_seconds(copy.get("when"))
        best = None
        best_rank = None
        for src in sources:
            combo = bool(combo_legs(str(src.get("instrument") or "")))
            if src.get("instrument") != copy.get("instrument"):
                continue
            # A spread copy is the same side. One that the exchange stored on
            # the other side still belongs to that source order.
            if src.get("side") != copy.get("side") and not combo:
                continue
            source_hedge = src.get("hedge") or ""
            copy_hedge = copy.get("hedge") or ""
            if source_hedge and copy_hedge and source_hedge != copy_hedge:
                continue
            if copy_clock is None:
                continue
            gap = _nearest_gap(copy_clock, _source_clocks(src, fills))
            if gap is None:
                continue
            key = (_account_name(src), str(src.get("order_id")))
            fit = _copy_fit(qty, left.get(key, 0), traded_of.get(key, 0), multiple.get(key, 1))
            if fit is None:
                continue
            take, scale, penalty = fit
            side_penalty = 0 if src.get("side") == copy.get("side") else 1
            rank = (side_penalty, penalty, gap, str(src.get("order_id")))
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best = (key, take, scale, str(src.get("account") or "").strip() or key[0])
        if best is None:
            continue
        key, take, scale, label_account = best
        if scale > 1:
            multiple[key] = scale
        left[key] = left.get(key, 0) - take
        links[str(copy.get("order_id"))] = label_account
    return links

LIVE_ORDER_COLS = [
    ("dealt", "成交时间", 96, "w"),
    ("when", "报单时间", 96, "w"),
    ("account", "账号", 78, "w"),
    ("instrument", "合约", 72, "w"),
    ("side", "买卖", 44, "w"),
    ("offset", "开平", 48, "w"),
    ("price", "价格", 76, "e"),
    ("original", "数量", 56, "e"),
    ("traded", "成交", 56, "e"),
    ("status", "状态", 128, "w"),
]

OPT_COLS = [
    ("contract", "合约", 128, "w"),
    ("product", "品种", 88, "w"),
    ("account", "账户", 72, "w"),
    ("long_lots", "买持仓", 64, "e"),
    ("buy_price", "买入价", 72, "e"),
    ("short_lots", "卖持仓", 64, "e"),
    ("sell_price", "卖出价", 72, "e"),
    ("last", "现价", 72, "e"),
    ("prev_settle", "昨结算价", 80, "e"),
    ("hedge", "投机/套保", 76, "w"),
    ("trade_date", "成交日期", 96, "w"),
    ("margin", "保证金", 96, "e"),
    ("exchange", "交易所", 156, "w"),
    ("multiplier", "合约乘数", 72, "e"),
    ("cost", "成本", 96, "e"),
    ("market_value", "市值", 96, "e"),
    ("floating_pnl", "浮动盈亏", 96, "e"),
]


def var_cells(row: dict, value_key: str, share_key: str):
    """Money cell, percent cell, and the two numbers. Blank when either is missing."""
    var_value = row.get(value_key)
    share = row.get(share_key)
    if var_value is None or share is None:
        return cell(""), cell(""), None, None
    var_num = float(var_value)
    share_num = float(share)
    return cell(money(var_num), var_tone(var_num)), cell(pct(share_num)), var_num, share_num


def account_row(row: dict) -> dict:
    equity = row["equity"]
    margin = row["margin"]
    risk = (margin + row["frozen_m"]) / equity if equity else 0.0
    ratio = row["pos"] / margin if margin else 0.0
    net = row["close"] - row["fee"]
    mark = ""
    if row["force"] > 0 and equity <= row["force"]:
        mark = "danger"
    elif row["warn"] > 0 and equity <= row["warn"]:
        mark = "warn"
    cells = {
        "account": cell(row["account"]),
        "equity": cell(money(equity)),
        "margin": cell(money(margin)),
        "pos": cell(money(row["pos"]), tone(row["pos"])),
        "close": cell(money(row["close"]), tone(row["close"])),
        "fee": cell(money(row["fee"])),
        "frozen_m": cell(money(row["frozen_m"])),
        "frozen_f": cell(money(row["frozen_f"])),
        "available": cell(money(row["available"])),
        "warn": cell(money(row["warn"])),
        "force": cell(money(row["force"])),
        "pre": cell(money(row["pre"])),
        "risk": cell(pct(risk), risk_tone(risk)),
        "ratio": cell(pct(ratio), tone(ratio)),
        "net": cell(money(net), tone(net)),
        "withdraw": cell(money(row["withdraw"])),
        "cash": cell(money(row["cash"])),
        "cost": cell(money(row["cost"])),
    }
    var_cell, share_cell, var_num, share_num = var_cells(row, "var", "var_share")
    own_cell, own_share_cell, own_var, own_share = var_cells(row, "own_var", "own_var_share")
    cells["var"] = var_cell
    cells["var_share"] = share_cell
    cells["own_var"] = own_cell
    cells["own_var_share"] = own_share_cell
    return {
        "key": row["account"],
        "cells": cells,
        "mark": mark,
        "raw": row,
        "risk": risk,
        "ratio": ratio,
        "net": net,
        "var": var_num,
        "var_share": share_num,
        "own_var": own_var,
        "own_var_share": own_share,
    }


def blank_money(value) -> str:
    return "" if value is None else money(value)


def blank_qty(value) -> str:
    return "" if value is None else qty(value)


def pct4(value) -> str:
    return f"{value * 100:.4f}%"


def price_text(value: float) -> str:
    if value == 0:
        return "0"
    return f"{value:.4f}".rstrip("0").rstrip(".")


def deal_text(value) -> str:
    """成交均价, snapped to cents so 115383.3333 reads 115383.33."""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return ""
    snapped = round(float(value) + 0.0, 2)
    return price_text(snapped)


# Ronghang's 当前持仓 groups a delivery month by exchange in this order.
_EXCHANGE_ORDER = {
    "上海期货交易所": 0,
    "郑州商品交易所": 1,
    "大连商品交易所": 2,
    "广州期货交易所": 3,
    "上海国际能源交易中心": 4,
    "中国金融交易所": 5,
}


def contract_month(instrument: str) -> int:
    """YYMM from the contract code. 郑商所 FG701 and 上期所 fu2701 are both 2701."""
    i = 0
    while i < len(instrument) and instrument[i].isalpha():
        i += 1
    digits = instrument[i:]
    if len(digits) == 4 and digits.isdigit():
        return int(digits)
    if len(digits) == 3 and digits.isdigit():
        return (20 + int(digits[0])) * 100 + int(digits[1:])
    return 999999


def contract_book() -> tuple[dict[str, str], dict[str, float], dict[str, str], dict[str, int]]:
    """合约名, multiplier, exchange, and 到期时间 from the client's instrument master."""
    names: dict[str, str] = {}
    mults: dict[str, float] = {}
    exchanges: dict[str, str] = {}
    expiries: dict[str, int] = {}
    path = lp.config_path()
    if path is None:
        return names, mults, exchanges, expiries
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
        return names, mults, exchanges, expiries
    return names, mults, exchanges, expiries


def _move_pnl(last, avg, side: str, volume: float, mult: float):
    """(最新价 − 开仓均价) × 方向 × 合约乘数 × 手数."""
    if not last or not avg or not volume or not mult:
        return None
    sign = 1 if side == "买" else -1 if side == "卖" else 0
    if not sign:
        return None
    return (last - avg) * sign * mult * volume


def position_row(row: dict, equity: float = 0.0, followed: str = "") -> dict:
    side_color = UP if row["side"] == "买" else DN if row["side"] == "卖" else INK
    volume = row["volume"]
    today = row["today"] if row.get("today_known") else None
    yesterday = volume - today if today is not None else None
    hedge = row.get("hedge") or ""
    spec = volume if hedge == "投机" else 0
    hedge_vol = volume if hedge == "套保" else 0
    arb = volume if hedge == "套利" else 0
    last = row.get("last_price") or 0.0
    mult = row.get("mult") or 0.0
    day_pnl = row.get("day_pnl")
    trade_pnl = row.get("trade_pnl")
    if day_pnl is None:
        day_pnl = _move_pnl(last, row.get("day_avg"), row["side"], volume, mult)
    if trade_pnl is None:
        trade_pnl = _move_pnl(last, row.get("trade_avg"), row["side"], volume, mult)
    market_value = row.get("market_value") or None
    exposure = None
    if market_value:
        exposure = market_value if row["side"] == "买" else -market_value
    cost = row.get("cost") or None
    day_avg = row.get("day_avg") or None
    trade_avg = row.get("trade_avg") or None
    last = row.get("last_price") or None
    oi = row.get("market_oi") or None
    share = volume / oi if oi else None
    pnl_ratio = trade_pnl / equity if trade_pnl is not None and equity else None
    margin_ratio = row["margin"] / equity if equity else None

    def pnl_cell(value):
        if value is None:
            return cell("")
        return cell(money(value), tone(value))

    cells = {
        "account": cell(row["account"]),
        "followed": cell(followed),
        "instrument": cell(row["instrument"]),
        "side": cell(row["side"], side_color),
        "hedge": cell(hedge),
        "day_pnl": pnl_cell(day_pnl),
        "trade_pnl": pnl_cell(trade_pnl),
        "today": cell(blank_qty(today)),
        "market_value": cell(blank_money(market_value)),
        "yesterday": cell(blank_qty(yesterday)),
        "volume": cell(qty(volume)),
        "margin": cell(money(row["margin"])),
        "frozen_vol": cell(qty(row.get("frozen_vol") or 0)),
        "day_avg": cell("" if day_avg is None else price_text(day_avg)),
        "trade_avg": cell("" if trade_avg is None else price_text(trade_avg)),
        "market_oi": cell("" if not oi else qty(oi)),
        "oi_ratio": cell("" if share is None else ("<1%" if share < 0.01 else f"{share * 100:.2f}%")),
        "spec": cell(qty(spec)),
        "hedge_vol": cell(qty(hedge_vol)),
        "last_price": cell(blank_money(last)),
        "delta": cell("-"),
        "gamma": cell("-"),
        "theta": cell("-"),
        "vega": cell("-"),
        "name": cell(row["instrument"]),
        "cost": cell(blank_money(cost)),
        "pnl_ratio": cell("" if pnl_ratio is None else pct4(pnl_ratio), INK if pnl_ratio is None else tone(pnl_ratio)),
        "expiry": cell("" if not row.get("expiry") else str(row["expiry"])),
        "tas": cell(""),
        "margin_ratio": cell("" if margin_ratio is None else pct4(margin_ratio)),
        "margin_mkt": cell(""),
        "exposure": cell(blank_money(exposure)),
        "delta_value": cell(""),
        "arb": cell(qty(arb)),
    }
    var_cell, share_cell, var_num, share_num = var_cells(row, "var", "var_share")
    own_cell, own_share_cell, own_var, own_share = var_cells(row, "own_var", "own_var_share")
    cells["var"] = var_cell
    cells["var_share"] = share_cell
    cells["own_var"] = own_cell
    cells["own_var_share"] = own_share_cell
    return {
        "key": (row["account"], row["instrument"], row["side"]),
        "cells": cells,
        "raw": row,
        "equity": equity,
        "day_pnl": day_pnl,
        "trade_pnl": trade_pnl,
        "today": today,
        "yesterday": yesterday,
        "market_value": market_value,
        "cost": cost,
        "exposure": exposure,
        "spec": spec,
        "hedge_vol": hedge_vol,
        "arb": arb,
        "var": var_num,
        "var_share": share_num,
        "own_var": own_var,
        "own_var_share": own_share,
        "followed": followed,
    }


def fill_row(row: dict, last: float, name: str) -> dict:
    side_color = UP if row["side"] == "买" else DN if row["side"] == "卖" else INK
    settle = 0.0 if row["kind"] == "今仓" else row["pre_settle"]
    settle_text = price_text(settle) if row["kind"] == "今仓" or settle else ""
    cells = {
        "instrument": cell(row["instrument"]),
        "last_price": cell("" if not last else price_text(last)),
        "side": cell(row["side"], side_color),
        "volume": cell(qty(row["volume"])),
        "open_price": cell("" if not row["open_price"] else price_text(row["open_price"])),
        "hedge": cell(row["hedge"]),
        "trade_id": cell(row["trade_id"]),
        "margin": cell(money(row["margin"])),
        "kind": cell(row["kind"]),
        "exchange": cell(row["exchange"]),
        "pre_settle": cell(settle_text),
        "name": cell(name or row["instrument"]),
        "tas": cell("-"),
    }
    return {
        "key": (row["account"], row["instrument"], row["side"], row["trade_id"] or row.get("hedge") or "", row["open_date"]),
        "cells": cells,
        "raw": row,
        "last_price": last or None,
        "settle": settle,
    }


def trade_row(row: dict, name: str, followed: str = "") -> dict:
    side_color = UP if row["side"] == "买" else DN if row["side"] == "卖" else INK
    cells = {
        "instrument": cell(row["instrument"]),
        "side": cell(row["side"], side_color),
        "offset": cell(row["offset"]),
        "price": cell(price_text(row["price"])),
        "volume": cell(qty(row["volume"])),
        "hedge": cell(row["hedge"]),
        "trade_id": cell(row["trade_id"]),
        "order_id": cell(row["order_id"]),
        "when": cell(row["when"]),
        "name": cell(name or row["instrument"]),
        "followed": cell(followed),
    }
    return {
        "key": (row["account"], row["instrument"], row["trade_id"], row["when"]),
        "cells": cells,
        "raw": row,
        "followed": followed,
    }


def recent_rank(text: str, now_s: int | None = None) -> int:
    """Higher means closer to now, walking backward across midnight.

    Order clocks are HH:MM:SS with no date. A night-session order is the
    newest row once that session is open, and an older row once morning starts.
    """
    if now_s is None:
        now = time.localtime()
        now_s = now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec
    try:
        hour, minute, second = (int(part) for part in text.split(":"))
    except ValueError:
        return -10**9
    age = now_s - (hour * 3600 + minute * 60 + second)
    if age < -120:
        age += 86400
    elif age > 86400 - 120:
        age -= 86400
    return -age


def order_dealt(row: dict) -> bool:
    return row["traded"] > 0


def live_order_times(row: dict) -> tuple[str, str]:
    """成交时间 and 报单时间 for one 账户报单 row.

    A row rebuilt from fills has no insert clock. `when` there is a fill
    clock, so it stays out of 报单时间. 成交时间 is the last fill.
    """
    dealt = str(row.get("dealt") or "")
    if row.get("from_fills"):
        if not dealt:
            dealt = str(row.get("updated") or row.get("when") or "")
        return dealt, ""
    return dealt, str(row.get("when") or "")


def live_order_row(row: dict) -> dict:
    dealt, posted = live_order_times(row)
    side_color = UP if row["side"] == "买" else DN if row["side"] == "卖" else INK
    cells = {
        "dealt": cell(dealt),
        "when": cell(posted),
        "account": cell(row["account"]),
        "instrument": cell(row["instrument"]),
        "side": cell(row["side"], side_color),
        "offset": cell(row["offset"]),
        "price": cell(price_text(row["price"])),
        "deal_price": cell(deal_text(row.get("deal_price"))),
        "original": cell(qty(row["original"])),
        "traded": cell(qty(row["traded"])),
        "status": cell(row["status"]),
    }
    return {
        "key": (row["account"], row["instrument"], row["order_id"], row["order_ref"], row["when"], row["price"]),
        "cells": cells,
        "raw": row,
        "dealt": dealt,
        "posted": posted,
    }


def order_row(row: dict, name: str, followed: str = "") -> dict:
    side_color = UP if row["side"] == "买" else DN if row["side"] == "卖" else INK
    avg = row.get("avg_price")
    cells = {
        "instrument": cell(row["instrument"]),
        "side": cell(row["side"], side_color),
        "offset": cell(row["offset"]),
        "price": cell(price_text(row["price"])),
        "hedge": cell(row["hedge"]),
        "traded": cell(f"{row['traded']}手"),
        "order_id": cell(row["order_id"]),
        "status": cell(row["status"]),
        "remain": cell(f"{row['remain']}手"),
        "original": cell(f"{row['original']}手"),
        "when": cell(row["when"]),
        "updated": cell(row["updated"]),
        "exchange": cell(row["exchange"]),
        "name": cell(name or row["instrument"]),
        "avg_price": cell("" if avg is None else price_text(avg)),
        "followed": cell(followed),
    }
    return {
        "key": (row["account"], row["instrument"], row["order_id"], row["order_ref"], row["when"], row["price"]),
        "cells": cells,
        "raw": row,
        "followed": followed,
    }


def local_row(row: dict, name: str, followed: str = "") -> dict:
    side_color = UP if row["side"] == "买" else DN if row["side"] == "卖" else INK
    cells = {
        "account": cell(row["account"]),
        "instrument": cell(row["instrument"]),
        "side": cell(row["side"], side_color),
        "kind": cell(row["kind"]),
        "offset": cell(row["offset"]),
        "hedge": cell(row["hedge"]),
        "price": cell(price_text(row["price"])),
        "original": cell(qty(row["original"])),
        "status": cell(row["local_status"] or row["status"]),
        "name": cell(name or row["instrument"]),
        "order_id": cell(row["order_id"]),
        "followed": cell(followed),
    }
    return {
        "key": (row["account"], row["instrument"], row["order_id"], row["when"], row["price"]),
        "cells": cells,
        "raw": row,
        "followed": followed,
    }


def var_scope(rows: list[dict], group: str) -> list[dict]:
    """Accounts or positions in the RC/RX book. 全部 keeps the whole list."""
    if group not in ("rc", "rx"):
        return rows
    return [
        row for row in rows
        if str(row.get("account") or "").strip().lower().startswith(group)
    ]


def sum_accounts(rows: list[dict]) -> dict:
    fields = (
        "equity", "margin", "pos", "close", "fee", "frozen_m", "frozen_f",
        "available", "pre", "withdraw", "cash", "cost",
    )
    raw = {key: sum(row["raw"][key] for row in rows) for key in fields}
    raw["account"] = f"合计 {len(rows)}"
    raw["warn"] = 0.0
    raw["force"] = 0.0
    if any("var" in row["raw"] for row in rows):
        raw["var"] = math.fsum(float(row["raw"].get("var") or 0.0) for row in rows)
        raw["var_share"] = math.fsum(float(row["raw"].get("var_share") or 0.0) for row in rows)
        raw["own_var"] = math.fsum(float(row["raw"].get("own_var") or 0.0) for row in rows)
        raw["own_var_share"] = math.fsum(float(row["raw"].get("own_var_share") or 0.0) for row in rows)
    built = account_row(raw)
    built["key"] = None
    built["mark"] = ""
    built["cells"]["warn"] = cell("")
    built["cells"]["force"] = cell("")
    return built


ABOUT_POEM = """\
下一个状态先亮起来，
价格还走在半路。

人把判断写成事件，
模型把特征写成概率。
路径没有到来，
预报已经站上边界。

边界上留着一条缝，
缝的名字叫 alpha，
里面蓄着即将释放的能量。

学习把这条缝往前推，
低延迟把成交按在释放之前。
同一瞬间，
时钟在这里变慢。

停在视界上，
预测持续发光，
能量向外打成收益。
站得越近，收益越厚。
厚到这一层自己发光。"""


class Desk(tk.Tk):
    def __init__(self, operator: str = ""):
        super().__init__()
        self.withdraw()
        self._operator = operator
        self._theme = load_theme()
        use_theme(self._theme)
        self.configure(bg=BG)
        title = desk_update.app_title()
        if operator:
            title = f"{title}    {operator}"
        self.title(title)
        screen_w = max(self.winfo_screenwidth(), 640)
        screen_h = max(self.winfo_screenheight(), 480)
        # Restored size stays on this display. A short laptop used to reopen
        # at 1440x900 and hang off the bottom of the screen.
        self.minsize(min(800, screen_w), min(520, max(screen_h - 80, 360)))
        width = min(screen_w, max(screen_w - 16, 640))
        height = min(screen_h, max(screen_h - 72, 480))
        self.geometry(f"{width}x{height}+0+0")
        self._split = (0.44, 0.60)
        self._split_ready = False
        self._placing_split = False
        self._root_size = (0, 0)
        # A path dialog owned by a withdrawn window is never mapped. On a
        # machine with more than one 融航 folder the desk then sits invisible
        # after login, which looks like the program closed.
        self._source = desk_source.load()
        self._client = self._ensure_client()
        self._queue: queue.Queue = queue.Queue()
        set_follow_hook(lambda: self._queue.put(("follow", None)))
        self._stop = threading.Event()
        self.accounts: list[dict] = []
        self.positions: list[dict] = []
        self.fills: list[dict] = []
        self._option_opens: dict | None = None
        self._option_opens_at = 0.0
        self._option_opens_busy = False
        self._option_blank: tuple | None = None
        self.trades: list[dict] = []
        self.orders: list[dict] = []
        self.local_orders: list[dict] = []
        self.names, self.mults, self.exchanges, self.expiries = contract_book()
        self.picked = ""
        # Ronghang opens 操作账户 in 账号 order, rc01 then rc02.
        self.sort_key = "account"
        self.sort_dir = 1
        # Default order is Ronghang's own book order, not a column sort.
        # A column click still overrides it.
        self.pos_sort_key = ""
        self.pos_sort_dir = 1
        self.detail_sort_key = "instrument"
        self.detail_sort_dir = 1
        self.trade_sort_key = "when"
        self.trade_sort_dir = -1
        self.order_sort_key = "when"
        self.order_sort_dir = -1
        self.live_sort_key = "dealt"
        self.live_sort_dir = -1
        self.live_filter = "all"
        self.watch_accounts = set(load_watch())
        self.local_sort_key = "order_id"
        self.local_sort_dir = -1
        self._proc = None
        self._logged = 0.0
        self._bars: list[tk.Widget] = []
        self._panels: list[tk.Widget] = []
        self._panes: list[tk.PanedWindow] = []
        self._inks: list[tk.Widget] = []
        self._mutes: list[tk.Widget] = []
        self._strips: list[tuple[tk.Widget, str]] = []
        self._sheets: list[Sheet] = []
        self._active_tab: tk.Label | None = None
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._present()
        try:
            self.state("zoomed")
        except tk.TclError:
            logging.exception("could not zoom")
        self.after(200, self._refit_sheets)
        self._start_video = None
        self._book_ready = False
        self.update_idletasks()
        self._open_start_video()
        self.after(50, self._pump)
        threading.Thread(target=self._scan, daemon=True).start()
        self.after(1500, self._startup_update_check)

    def _open_start_video(self) -> None:
        if self._book_ready or start_video is None:
            return
        self._start_video = start_video.open_start_video(self)

    def _dismiss_start_video(self) -> None:
        # The film only covers the first memory read. Later paints leave it down.
        self._book_ready = True
        film = getattr(self, "_start_video", None)
        self._start_video = None
        if film is not None:
            film.close()

    def _ensure_client(self) -> lp.Path | None:
        folder = lp.saved_client() or lp.find_client()
        # 服务器 reads the trading server's Ronghang. This PC does not need a
        # local client folder until the desk is switched back to 本地.
        if folder is None and self._source != desk_source.SERVER:
            folder = self._prompt_client(lp.client_candidates())
        if folder is not None:
            self._remember_client(folder)
        return folder

    def _remember_client(self, folder: lp.Path) -> None:
        try:
            saved = lp.saved_client()
            if saved is None or not lp._same_folder(saved, folder):
                lp.save_client(folder)
        except (ValueError, OSError):
            logging.exception("could not save ronghang path")
            try:
                messagebox.showwarning(
                    "融航路径",
                    "这次选的融航路径没能保存。\n下次打开程序时需要再选一次。",
                    parent=self,
                )
            except tk.TclError:
                logging.exception("ronghang save warning failed")
        logging.info("ronghang %s", folder)

    def _change_client(self) -> None:
        choices = lp.client_candidates()
        if self._client is not None and all(not lp._same_folder(item, self._client) for item in choices):
            choices.insert(0, self._client)
        picked = self._prompt_client(choices, self._client)
        if picked is None or (self._client is not None and lp._same_folder(picked, self._client)):
            return
        self._remember_client(picked)
        self._client = picked
        if self._source == desk_source.SERVER:
            return
        self.names, self.mults, self.exchanges, self.expiries = contract_book()
        self._clear_live_book()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def _choose_source(self) -> None:
        name = self._source_var.get()
        if name not in desk_source.SOURCES or name == self._source:
            self._source_var.set(self._source)
            return
        if name == desk_source.LOCAL:
            try:
                elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
            except OSError:
                elevated = False
            if sys.platform == "win32" and not elevated:
                messagebox.showinfo(
                    "数据源",
                    "读取本机融航需要管理员身份。\n请关闭程序后用管理员重新打开，再选本地。",
                    parent=self,
                )
                self._source_var.set(self._source)
                return
            if self._client is None:
                folder = lp.saved_client() or lp.find_client()
                if folder is None:
                    folder = self._prompt_client(lp.client_candidates())
                if folder is None:
                    self._source_var.set(self._source)
                    return
                self._remember_client(folder)
                self._client = folder
        try:
            desk_source.save(name)
        except OSError:
            logging.exception("could not save data source")
            messagebox.showwarning("数据源", "这次选择没能保存。下次打开程序时需要再选一次。", parent=self)
        self._source = name
        logging.info("data source %s", name)
        if name == desk_source.LOCAL:
            self.names, self.mults, self.exchanges, self.expiries = contract_book()
        self._clear_live_book()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def _clear_live_book(self) -> None:
        self.accounts = []
        self.positions = []
        self.fills = []
        self.trades = []
        self.orders = []
        self.local_orders = []
        self._feed_quant_accounts([])
        self._draw_accounts()
        try:
            self.scan_label.configure(text="正在读取…", fg=MUTED)
        except tk.TclError:
            pass

    def _present(self) -> None:
        """Map the desk. update() is required; idle tasks alone leave it withdrawn."""
        try:
            self.deiconify()
            self.lift()
            self.update()
            paint_caption(self, self._theme == "dark")
        except tk.TclError:
            logging.exception("could not show desk")

    def _place_dialog(self, dialog: tk.Toplevel) -> None:
        dialog.update_idletasks()
        width = max(dialog.winfo_reqwidth(), dialog.winfo_width())
        height = max(dialog.winfo_reqheight(), dialog.winfo_height())
        if self.winfo_viewable():
            x = self.winfo_rootx() + max(0, (self.winfo_width() - width) // 2)
            y = self.winfo_rooty() + 80
        else:
            x = max(0, (dialog.winfo_screenwidth() - width) // 2)
            y = max(0, (dialog.winfo_screenheight() - height) // 3)
        x = min(max(0, x), max(0, dialog.winfo_screenwidth() - width))
        y = min(max(0, y), max(0, dialog.winfo_screenheight() - height))
        dialog.geometry(f"{width}x{height}+{x}+{y}")
        dialog.deiconify()
        dialog.lift()
        dialog.attributes("-topmost", True)
        paint_caption(dialog, self._theme == "dark")
        dialog.update()

    def _prompt_client(self, choices: list[lp.Path], current: lp.Path | None = None) -> lp.Path | None:
        self._present()
        logging.info("ronghang candidates %s", len(choices))
        if not choices:
            messagebox.showinfo(
                "融航路径",
                "没有找到融航风控端。\n请选择安装目录，目录里应有 config.dat。",
                parent=self,
            )
            return self._browse_client()
        dialog = tk.Toplevel(self)
        dialog.title("融航路径")
        dialog.configure(bg=BAR)
        dialog.resizable(False, False)
        dialog.transient(self)
        picked: dict[str, lp.Path | None] = {"path": None}
        tk.Label(
            dialog,
            text="选择融航风控端的安装目录",
            bg=BAR,
            fg=INK,
            font=("Microsoft YaHei UI", 11),
        ).pack(anchor="w", padx=18, pady=(16, 4))
        tk.Label(
            dialog,
            text="合约名称和乘数从该目录的 config.dat 读取。",
            bg=BAR,
            fg=MUTED,
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", padx=18, pady=(0, 10))
        default = str(current or choices[0])
        var = tk.StringVar(value=default)
        for path in choices:
            tk.Radiobutton(
                dialog,
                text=str(path),
                variable=var,
                value=str(path),
                anchor="w",
                bg=BAR,
                fg=INK,
                selectcolor=PANEL,
                activebackground=BAR,
                activeforeground=INK,
                font=("Microsoft YaHei UI", 9),
            ).pack(fill="x", padx=18, pady=2)

        def accept() -> None:
            folder = lp.client_folder(var.get())
            if folder is None:
                messagebox.showerror("融航路径", "这个目录里没有 config.dat。", parent=dialog)
                return
            picked["path"] = folder
            dialog.destroy()

        def browse() -> None:
            folder = self._browse_client(dialog)
            if folder is None:
                return
            picked["path"] = folder
            dialog.destroy()

        buttons = tk.Frame(dialog, bg=BAR)
        buttons.pack(pady=14)
        for label, command in (("确定", accept), ("浏览…", browse), ("取消", dialog.destroy)):
            tk.Button(
                buttons,
                text=label,
                command=command,
                bg=PANEL,
                fg=INK,
                activebackground=PICK,
                activeforeground=INK,
                relief="flat",
                padx=14,
                pady=4,
            ).pack(side="left", padx=6)
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        self._place_dialog(dialog)
        try:
            dialog.grab_set()
        except tk.TclError:
            logging.exception("ronghang dialog grab failed")
        dialog.focus_force()
        self.wait_window(dialog)
        return picked["path"]

    def _browse_client(self, parent: tk.Misc | None = None) -> lp.Path | None:
        chosen = filedialog.askdirectory(parent=parent or self, title="选择融航风控端目录")
        if not chosen:
            return None
        folder = lp.client_folder(chosen)
        if folder is None:
            messagebox.showerror(
                "融航路径",
                "这个目录里没有 config.dat。请选择风控端的安装目录。",
                parent=parent or self,
            )
            return self._browse_client(parent)
        return folder

    def _build(self) -> None:
        self._style = ttk.Style(self)
        self._style.theme_use("clam")
        self._paint_style()

        logo_path = app_paths.bundle_dir() / "assets"
        try:
            self._logo = tk.PhotoImage(file=str(logo_path / "logo.png"))
            self.iconphoto(True, self._logo)
        except tk.TclError:
            self._logo = None
            logging.exception("logo failed")

        bar = tk.Frame(self, bg=BAR, height=48)
        bar.pack(fill="x")
        bar.pack_propagate(False)
        self._toolbar = bar
        self._bars.append(bar)

        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_: self._draw_accounts())
        self.group_var = tk.StringVar(value="all")
        self._group_box = tk.Frame(bar, bg=BAR)
        self._bars.append(self._group_box)
        self._group_buttons: list[tuple[tk.Label, str]] = []
        for key, label in (("all", "全部"), ("rc", "RC"), ("rx", "RX")):
            button = tk.Label(
                self._group_box,
                text=label,
                bg=BAR,
                fg=MUTED,
                padx=10,
                pady=3,
                font=("Microsoft YaHei UI", 9),
                cursor="hand2",
            )
            button.pack(side="left")
            button.bind("<Button-1>", lambda _event, name=key: self._set_group(name))
            self._group_buttons.append((button, key))
        self._entry = tk.Entry(
            bar,
            textvariable=self.filter_var,
            width=18,
            font=("Microsoft YaHei UI", 10),
            bg=FIELD,
            fg=INK,
            insertbackground=TEAL,
            relief="flat",
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=TEAL,
        )
        self._search_label = tk.Label(bar, text="搜索账号", bg=BAR, fg=MUTED, font=("Microsoft YaHei UI", 9))
        self._bars.append(self._search_label)
        self._mutes.append(self._search_label)
        self.scan_label = tk.Label(bar, text="正在读取…", bg=BAR, fg=MUTED, font=("Microsoft YaHei UI", 9))
        self.scan_label.pack(side="right", padx=16)
        self._bars.append(self.scan_label)
        self._mutes.append(self.scan_label)
        self._mcr_button = tk.Button(
            bar,
            text="风贡时序",
            command=self._open_mcr,
            relief="flat",
            bd=0,
            padx=12,
            pady=4,
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
            bg=FIELD,
            fg=INK,
            activebackground=PICK,
            activeforeground=INK,
        )
        self._show_account_search(True)

        self._content = tk.Frame(self, bg=BG)
        self._content.pack(fill="both", expand=True)
        outer = tk.PanedWindow(self._content, orient="vertical", sashwidth=8, bg=BG, bd=0, sashrelief="flat")
        outer.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        self._panes.append(outer)
        self._desk_outer = outer

        # 母层风贡 stays on screen at the same type size as the books below.
        # 子层VaR and the columns after it scroll sideways.
        self.accounts_sheet = Sheet(
            outer, ACCT_COLS, on_pick=self._pick, on_sort=self._sort_accounts,
            fit_through="var_share",
        )
        self._sheets.append(self.accounts_sheet)
        outer.add(self.accounts_sheet, stretch="always", minsize=100)

        middle = tk.PanedWindow(outer, orient="horizontal", sashwidth=8, bg=BG, bd=0, sashrelief="flat")
        outer.add(middle, stretch="always", minsize=140)
        self._panes.append(middle)
        self._middle = middle

        left = tk.Frame(middle, bg=PANEL)
        middle.add(left, stretch="always", minsize=200)
        self._panels.append(left)
        cap = tk.Frame(left, bg=BAR)
        cap.pack(fill="x")
        self._bars.append(cap)
        teal = tk.Frame(cap, bg=TEAL, width=3)
        teal.pack(side="left", fill="y")
        self._strips.append((teal, "TEAL"))
        self.pos_caption = tk.Label(cap, text="成交明细", bg=BAR, fg=INK, font=("Microsoft YaHei UI", 10))
        self.pos_caption.pack(side="left", padx=10, pady=6)
        self._bars.append(self.pos_caption)
        self._inks.append(self.pos_caption)
        self.all_var = tk.BooleanVar(value=False)
        self._all_check = ttk.Checkbutton(
            cap, text="全部账户", variable=self.all_var, command=self._draw_positions, style="Desk.TCheckbutton",
        )
        self._all_check.pack(side="left", padx=8)
        self._paint_group_filter()
        tabs = tk.Frame(left, bg=BAR)
        tabs.pack(fill="x")
        self._bars.append(tabs)
        stage = tk.Frame(left, bg=PANEL)
        stage.pack(fill="both", expand=True)
        self._panels.append(stage)
        self.pos_sheet = Sheet(stage, POS_COLS, on_sort=self._sort_positions)
        self.detail_sheet = Sheet(stage, DETAIL_COLS, on_sort=self._sort_fills)
        self.trade_sheet = Sheet(stage, TRADE_COLS, on_sort=self._sort_trades)
        self.blot_sheet = Sheet(stage, BLOT_COLS, on_sort=self._sort_orders)
        self.local_sheet = Sheet(stage, LOCAL_COLS, on_sort=self._sort_local)
        pages = [
            ("成交明细", self.trade_sheet),
            ("持仓明细", self.detail_sheet),
            ("所有报单", self.blot_sheet),
            ("当前持仓", self.pos_sheet),
            ("本地报单", self.local_sheet),
        ]
        self._tab_buttons = []
        for title, sheet in pages:
            button = tk.Label(
                tabs, text=title, bg=BAR, fg=MUTED, padx=14, pady=7,
                font=("Microsoft YaHei UI", 9), cursor="hand2",
            )
            button.pack(side="left")
            button.bind("<Button-1>", lambda _e, s=sheet, b=button: self._show_page(s, b))
            self._tab_buttons.append((button, sheet))
            self._sheets.append(sheet)
        self._page_stage = stage
        self._menus = []
        self._build_option_page()
        self._build_trade_pages()
        self._build_var_page()
        self._build_mcr_page()
        self._build_sector_page()
        self._build_product_page()
        self._build_nav_page()
        self._build_exposure_page()

        right = tk.Frame(middle, bg=PANEL)
        middle.add(right, stretch="always", minsize=220)
        self._panels.append(right)
        quote_cap = tk.Frame(right, bg=BAR)
        quote_cap.pack(fill="x")
        self._bars.append(quote_cap)
        gold = tk.Frame(quote_cap, bg=GOLD, width=3)
        gold.pack(side="left", fill="y")
        self._strips.append((gold, "GOLD"))
        quote_title = tk.Label(quote_cap, text="账户报单", bg=BAR, fg=INK, anchor="w", font=("Microsoft YaHei UI", 10))
        quote_title.pack(side="left", padx=10, pady=6)
        self._bars.append(quote_title)
        self._inks.append(quote_title)
        self._live_buttons: list[tuple[tk.Label, str]] = []
        for key, label in (("all", "全部报单"), ("filled", "已成交"), ("watch", "关注")):
            button = tk.Label(
                quote_cap, text=label, bg=BAR, fg=MUTED, padx=12, pady=6,
                font=("Microsoft YaHei UI", 9), cursor="hand2",
            )
            button.pack(side="left")
            button.bind("<Button-1>", lambda _e, name=key: self._set_live_filter(name))
            if key == "watch":
                button.bind("<Button-3>", lambda _e: self._edit_watch())
            self._live_buttons.append((button, key))
            self._bars.append(button)
            self._mutes.append(button)
        self._watch_setup = tk.Label(
            quote_cap, text="设置", bg=BAR, fg=TEAL, padx=10, pady=6,
            font=("Microsoft YaHei UI", 9), cursor="hand2",
        )
        self._watch_setup.bind("<Button-1>", lambda _e: self._edit_watch())
        self._watch_setup.bind("<Enter>", lambda _e: self._watch_setup.configure(fg=INK))
        self._watch_setup.bind("<Leave>", lambda _e: self._watch_setup.configure(fg=TEAL))
        self._bars.append(self._watch_setup)
        self._paint_live_filter()
        self.live_sheet = Sheet(right, LIVE_ORDER_COLS, on_sort=self._sort_live_orders)
        self._sheets.append(self.live_sheet)
        self.live_sheet.sort_key = self.live_sort_key
        self.live_sheet.sort_dir = self.live_sort_dir
        self.live_sheet.pack(fill="both", expand=True)
        self.live_sheet.set_rows([], empty="")
        for button, sheet in self._tab_buttons:
            if sheet is self.pos_sheet:
                self._show_page(sheet, button)
                break

        status = tk.Frame(self, bg=BAR)
        status.pack(fill="x")
        self._bars.append(status)
        self.status_left = tk.Label(status, text="", bg=BAR, fg=MUTED, anchor="w", font=("Consolas", 9))
        self.status_left.pack(side="left", padx=14, pady=6)
        self._bars.append(self.status_left)
        self._mutes.append(self.status_left)
        legend = tk.Label(status, text="红为盈   绿为亏", bg=BAR, fg=MUTED, font=("Microsoft YaHei UI", 9))
        legend.pack(side="right", padx=14)
        self._bars.append(legend)
        self._mutes.append(legend)
        if self._operator:
            who = tk.Label(
                status,
                text=f"账户  {self._operator}",
                bg=BAR,
                fg=MUTED,
                font=("Microsoft YaHei UI", 9),
            )
            who.pack(side="right", padx=(0, 8))
            self._bars.append(who)
            self._mutes.append(who)
        self._build_menu()

        self.after(150, lambda: self._place_sashes(outer, middle))

    def _paint_style(self) -> None:
        self._style.configure("Desk.TCheckbutton", background=BAR, foreground=MUTED, font=("Microsoft YaHei UI", 9))
        self._style.map(
            "Desk.TCheckbutton",
            background=[("active", BAR)],
            foreground=[("active", INK)],
        )
        self._style.configure(
            "Desk.TCombobox",
            fieldbackground=FIELD,
            background=FIELD,
            foreground=INK,
            arrowcolor=MUTED,
            bordercolor=LINE,
            lightcolor=LINE,
            darkcolor=LINE,
            padding=2,
        )
        self._style.map(
            "Desk.TCombobox",
            fieldbackground=[("readonly", FIELD), ("disabled", FIELD)],
            foreground=[("readonly", INK), ("disabled", MUTED)],
            selectbackground=[("readonly", FIELD)],
            selectforeground=[("readonly", INK)],
            arrowcolor=[("readonly", MUTED)],
        )
        try:
            self.option_add("*TCombobox*Listbox.background", FIELD)
            self.option_add("*TCombobox*Listbox.foreground", INK)
            self.option_add("*TCombobox*Listbox.selectBackground", PICK)
            self.option_add("*TCombobox*Listbox.selectForeground", INK)
            self.option_add("*TCombobox*Listbox.font", "{Microsoft YaHei UI} 9")
            self.option_add("*Menu.font", "{Microsoft YaHei UI} 9")
            self.option_add("*Menu.borderWidth", 0)
            self.option_add("*Menu.activeBorderWidth", 0)
            self.option_add("*Menu.relief", "flat")
        except tk.TclError:
            pass
        self._paint_scrollbars()

    def _paint_scrollbars(self) -> None:
        """Flat thumbs, no arrow buttons. Clam otherwise draws a classic scrollbar."""
        thumb = SCROLL_THUMB
        hover = _mix(SCROLL_THUMB, INK, 0.45)
        for name, sticky in (("Vertical", "ns"), ("Horizontal", "ew")):
            self._style.layout(
                f"{name}.TScrollbar",
                [
                    (
                        f"{name}.Scrollbar.trough",
                        {
                            "sticky": sticky,
                            "children": [
                                (f"{name}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
                            ],
                        },
                    )
                ],
            )
            self._style.configure(
                f"{name}.TScrollbar",
                background=thumb,
                troughcolor=SCROLL,
                bordercolor=SCROLL,
                lightcolor=thumb,
                darkcolor=thumb,
                arrowcolor=SCROLL,
                gripcount=0,
                arrowsize=12,
                relief="flat",
                borderwidth=0,
                width=10,
            )
            self._style.map(
                f"{name}.TScrollbar",
                background=[("pressed", hover), ("active", hover)],
            )

    def _style_menu(self, menu: DeskMenu) -> None:
        menu.configure(
            bg=BAR,
            fg=INK,
            activebackground=PICK,
            activeforeground=INK,
            bd=0,
            relief="flat",
            activeborderwidth=0,
            font=("Microsoft YaHei UI", 9),
            selectcolor=TEAL,
            disabledforeground=MUTED,
        )

    def _paint_menus(self) -> None:
        for menu in self._menus:
            self._style_menu(menu)
        self._paint_menu_bar()

    def _paint_menu_bar(self) -> None:
        host = getattr(self, "_menu_host", None)
        if host is None:
            return
        self._menu_host.configure(bg=BAR)
        self._menu_row.configure(bg=BAR)
        self._menu_line.configure(bg=LINE)
        open_label = getattr(self, "_menu_open_label", None)
        for label in self._menu_labels:
            label.configure(bg=PICK if label is open_label else BAR, fg=INK)

    def _build_menu(self) -> None:
        # Windows paints the native menubar with the system color, so a light
        # strip stays put after 深色模式. These are ordinary popups under our bar.
        self._theme_var = tk.StringVar(value=self._theme)
        self._menu_open_label = None
        self._menu_switch = None
        self._menu_closed_at = 0.0
        self._menu_closed_label = None
        system = DeskMenu(self, tearoff=0)
        system.add_command(label="退出", command=self._close)
        settings = DeskMenu(self, tearoff=0)
        settings.add_radiobutton(
            label="深色模式", value="dark", variable=self._theme_var, command=self._choose_theme,
        )
        settings.add_radiobutton(
            label="浅色模式", value="light", variable=self._theme_var, command=self._choose_theme,
        )
        settings.add_separator()
        source = DeskMenu(settings, tearoff=0)
        self._source_var = tk.StringVar(value=self._source)
        source.add_radiobutton(
            label="本地", value=desk_source.LOCAL, variable=self._source_var, command=self._choose_source,
        )
        source.add_radiobutton(
            label="服务器", value=desk_source.SERVER, variable=self._source_var, command=self._choose_source,
        )
        settings.add_cascade(label="数据源", menu=source)
        settings.add_separator()
        settings.add_command(label="更新", command=self._open_update)
        settings.add_command(label="融航路径…", command=self._change_client)
        help_menu = DeskMenu(self, tearoff=0)
        help_menu.add_command(label="关于", command=self._about)
        function = DeskMenu(self, tearoff=0)
        self._view_var = tk.StringVar(value="main")
        function.add_radiobutton(
            label="主界面", value="main", variable=self._view_var, command=self._choose_view,
        )
        function.add_radiobutton(
            label="期权盈亏", value="option", variable=self._view_var, command=self._choose_view,
        )
        function.add_radiobutton(
            label="期权敞口", value="parent_exposure", variable=self._view_var, command=self._choose_view,
        )
        function.add_radiobutton(
            label="组合VaR", value="var", variable=self._view_var, command=self._choose_view,
        )
        function.add_radiobutton(
            label="风贡时序", value="mcr", variable=self._view_var, command=self._choose_view,
        )
        function.add_radiobutton(
            label="板块持仓", value="sector", variable=self._view_var, command=self._choose_view,
        )
        function.add_radiobutton(
            label="品种持仓", value="product", variable=self._view_var, command=self._choose_view,
        )
        child = DeskMenu(self, tearoff=0)
        child.add_radiobutton(
            label="净值曲线", value="nav", variable=self._view_var, command=self._choose_view,
        )
        child.add_radiobutton(
            label="期权敞口", value="exposure", variable=self._view_var, command=self._choose_view,
        )
        trade = DeskMenu(self, tearoff=0)
        quant = DeskMenu(trade, tearoff=0)
        for account in QUANT_VIEWS:
            quant.add_radiobutton(
                label=account, value=account, variable=self._view_var, command=self._choose_view,
            )
        trade.add_cascade(label="量化交易", menu=quant)
        built = (function, child, trade, quant, system, settings, source, help_menu)
        kept = [menu for menu in self._menus if menu not in built]
        self._menus = [*built, *kept]
        self._install_menu_bar(
            (
                ("母层观测", function),
                ("子层观测", child),
                ("交易", trade),
                ("系统", system),
                ("设置", settings),
                ("帮助", help_menu),
            )
        )
        self._paint_menus()

    def _install_menu_bar(self, items: tuple[tuple[str, DeskMenu], ...]) -> None:
        if getattr(self, "_menu_host", None) is None:
            host = tk.Frame(self, bg=BAR, highlightthickness=0, bd=0)
            host.pack(fill="x", before=self._toolbar)
            row = tk.Frame(host, bg=BAR, height=28, highlightthickness=0, bd=0)
            row.pack(fill="x")
            row.pack_propagate(False)
            line = tk.Frame(host, bg=LINE, height=1, highlightthickness=0, bd=0)
            line.pack(fill="x")
            self._menu_host = host
            self._menu_row = row
            self._menu_line = line
            self._bars.append(host)
        else:
            for child in self._menu_row.winfo_children():
                child.destroy()
        self._menu_labels = []
        for text, menu in items:
            label = tk.Label(
                self._menu_row,
                text=text,
                bg=BAR,
                fg=INK,
                font=("Microsoft YaHei UI", 9),
                padx=12,
                cursor="arrow",
            )
            label.pack(side="left", fill="y")
            label._desk_menu = menu
            label.bind("<Enter>", lambda _event, item=label: self._menu_hover(item, True))
            label.bind("<Leave>", lambda _event, item=label: self._menu_hover(item, False))
            label.bind("<Button-1>", lambda _event, item=label: self._open_top_menu(item))
            self._menu_labels.append(label)

    def _menu_hover(self, label: tk.Label, inside: bool) -> None:
        if label is self._menu_open_label:
            label.configure(bg=PICK, fg=INK)
            return
        if inside and self._menu_open_label is not None:
            self._menu_switch = label
            try:
                self._menu_open_label._desk_menu.unpost()
            except tk.TclError:
                self._menu_switch = None
            return
        label.configure(bg=PICK if inside else BAR, fg=INK)

    def _open_top_menu(self, label: tk.Label, force: bool = False) -> None:
        if not force and self._menu_open_label is not None:
            if label is not self._menu_open_label:
                self._menu_switch = label
            try:
                self._menu_open_label._desk_menu.unpost()
            except tk.TclError:
                self._menu_switch = None
            return
        if not force and label is getattr(self, "_menu_closed_label", None):
            if time.monotonic() - self._menu_closed_at < 0.25:
                return
        menu = label._desk_menu
        self._menu_open_label = label
        self._menu_switch = None
        label.configure(bg=PICK, fg=INK)
        try:
            menu.tk_popup(label.winfo_rootx(), label.winfo_rooty() + label.winfo_height())
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass
            nxt = self._menu_switch
            self._menu_open_label = None
            self._menu_switch = None
            self._menu_closed_at = time.monotonic()
            self._menu_closed_label = label
            if label.winfo_exists():
                px, py = label.winfo_pointerxy()
                x, y = label.winfo_rootx(), label.winfo_rooty()
                inside = x <= px < x + label.winfo_width() and y <= py < y + label.winfo_height()
                label.configure(bg=PICK if inside else BAR, fg=INK)
            if nxt is not None and nxt.winfo_exists() and nxt is not label:
                self.after(1, lambda target=nxt: self._open_top_menu(target, force=True))

    def _open_update(self, pending: dict | None = None) -> None:
        desk_update.open_dialog(
            self,
            colors={
                "BG": BG,
                "BAR": BAR,
                "PANEL": PANEL,
                "FIELD": FIELD,
                "INK": INK,
                "MUTED": MUTED,
                "LINE": LINE,
                "UP": UP,
                "TEAL": TEAL,
                "ON_TEAL": "#ffffff" if self._theme == "light" else "#1c1008",
            },
            icon=self._logo,
            pending=pending,
            on_installed=self._close,
        )

    def _startup_update_check(self) -> None:
        if not desk_update.auto_enabled():
            return

        def work() -> None:
            try:
                remote = desk_update.fetch_remote()
            except desk_update.UpdateError as exc:
                logging.info("auto update: %s", exc)
                return
            except Exception:
                logging.exception("auto update check failed")
                return
            if desk_update.is_newer(remote) and not desk_update.can_install(remote):
                self.after(0, lambda found=remote: self._open_update(found))

        threading.Thread(target=work, daemon=True).start()

    def _build_option_page(self) -> None:
        self.opt_sort_key = ""
        self.opt_sort_dir = 1
        self.opt_contract = tk.StringVar()
        self.opt_product = tk.StringVar(value="全部")
        self.opt_account = tk.StringVar(value="全部")
        self.opt_date = tk.StringVar(value="全部")
        self.opt_side = tk.StringVar(value="全部")
        self.opt_type = tk.StringVar(value="全部")
        self.opt_pnl = tk.StringVar(value="全部")
        self._opt_entries: list[tk.Entry] = []
        self._opt_buttons: list[tk.Button] = []
        self._opt_picks: list[tuple[tk.Button, tk.StringVar]] = []
        self._option_menu_open = False

        page = tk.Frame(self._content, bg=BG)
        self._option_page = page
        panel = tk.Frame(page, bg=PANEL)
        panel.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        self._panels.append(panel)

        head = tk.Frame(panel, bg=BAR)
        head.pack(fill="x")
        self._bars.append(head)
        strip = tk.Frame(head, bg=TEAL, width=3)
        strip.pack(side="left", fill="y")
        self._strips.append((strip, "TEAL"))
        title = tk.Label(head, text="期权持仓明细", bg=BAR, fg=INK, font=("Microsoft YaHei UI", 10))
        title.pack(side="left", padx=10, pady=6)
        self._bars.append(title)
        self._inks.append(title)
        self.opt_meta = tk.Label(head, text="市值按最新价", bg=BAR, fg=MUTED, font=("Microsoft YaHei UI", 9))
        self.opt_meta.pack(side="left", padx=(4, 0))
        self._bars.append(self.opt_meta)
        self._mutes.append(self.opt_meta)

        filters = tk.Frame(panel, bg=BAR)
        filters.pack(fill="x")
        self._bars.append(filters)
        self._opt_combo(filters, "合约", self.opt_contract, kind="entry", width=14)
        self._opt_combo(filters, "品种", self.opt_product, values=("全部",), width=12)
        self._opt_combo(filters, "账户", self.opt_account, values=("全部",), width=10)
        self._opt_combo(filters, "成交日期", self.opt_date, values=("全部",), width=12)
        self._opt_combo(filters, "方向", self.opt_side, values=("全部", "买入", "卖出"), width=6)
        self._opt_combo(filters, "期权类型", self.opt_type, values=("全部", "C（认购）", "P（认沽）"), width=10)
        self._opt_combo(filters, "浮动盈亏", self.opt_pnl, values=("全部", "盈利", "亏损"), width=6)
        reset = tk.Button(
            filters,
            text="重置",
            command=self._reset_option_filters,
            bg=FIELD,
            fg=INK,
            activebackground=PICK,
            activeforeground=INK,
            relief="flat",
            bd=0,
            padx=10,
            pady=1,
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
        )
        reset.pack(side="left", padx=(8, 10), pady=6)
        self._opt_buttons.append(reset)
        self.opt_contract.trace_add("write", lambda *_: self._draw_options(jump=True))

        self.option_charts = OptionPnlCharts(panel)
        self.option_charts.pack(side="bottom", fill="x", pady=(6, 8))
        self.option_sheet = Sheet(panel, OPT_COLS, on_sort=self._sort_options)
        self._sheets.append(self.option_sheet)
        self.option_sheet.pack(fill="both", expand=True)
        self.option_sheet.set_rows([], empty="正在读取融航…")

    def _opt_combo(self, parent, label: str, variable: tk.StringVar, values: tuple[str, ...] = (), kind: str = "combo", width: int = 10) -> None:
        text = tk.Label(parent, text=label, bg=BAR, fg=MUTED, font=("Microsoft YaHei UI", 9))
        text.pack(side="left", padx=(10, 4), pady=6)
        self._bars.append(text)
        self._mutes.append(text)
        if kind == "entry":
            entry = tk.Entry(
                parent,
                textvariable=variable,
                width=width,
                font=("Microsoft YaHei UI", 9),
                bg=FIELD,
                fg=INK,
                insertbackground=TEAL,
                relief="flat",
                highlightthickness=1,
                highlightbackground=LINE,
                highlightcolor=TEAL,
            )
            entry.pack(side="left", ipady=2)
            self._opt_entries.append(entry)
            return
        # A live tick used to rewrite this list while it was open. On Windows
        # that closes the dropdown and the choice snaps back to 全部.
        menu = DeskMenu(self, tearoff=0)
        button = tk.Button(
            parent,
            text=f"{variable.get()}  ▾",
            width=width,
            anchor="w",
            bg=FIELD,
            fg=INK,
            activebackground=PICK,
            activeforeground=INK,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=LINE,
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
            padx=6,
            pady=1,
        )
        button.configure(command=lambda b=button, m=menu, v=variable: self._open_option_menu(b, m, v))
        button.pack(side="left")
        self._opt_picks.append((button, variable))
        self._menus.append(menu)
        self._paint_menus()
        self._sync_option_filter(menu, variable, list(values))
        if label == "品种":
            self._opt_product_box = menu
        elif label == "账户":
            self._opt_account_box = menu
        elif label == "成交日期":
            self._opt_date_box = menu

    def _palette(self) -> dict:
        return {
            "BG": BG,
            "PANEL": PANEL,
            "BAR": BAR,
            "ROW": ROW,
            "PICK": PICK,
            "LINE": LINE,
            "FIELD": FIELD,
            "INK": INK,
            "MUTED": MUTED,
            "UP": UP,
            "DN": DN,
            "GOLD": GOLD,
            "TEAL": TEAL,
            "ROW_ALT": ROW_ALT,
            "HEAD": HEAD,
        }

    def _build_trade_pages(self) -> None:
        from quant_page import QuantPage

        self._quant_pages = {}
        self._trade_pages = {}
        for account in QUANT_VIEWS:
            page = QuantPage(self._content, account, self._palette())
            self._trade_pages[account] = page
            self._quant_pages[account] = page

    def _build_var_page(self) -> None:
        from var_page import VarPage

        self._var_page = VarPage(self._content, self._palette(), on_model=self._on_var_model)

    def _stamp_var(self, accounts: list[dict], positions: list[dict]) -> None:
        """Write component VaR for the book the RC/RX filter is showing.

        母层VaR / 母层风贡 use that book. 全部 is every account. RC or RX
        rebuilds the 1-day VaR on that group alone, so the visible 母层风贡
        rows add up to 100%.

        子层VaR / 子层风贡 use the same split, but each account is its own
        portfolio. An account's 子层风贡 is 100% of itself. A position's
        子层风贡 is its share of that account, so one account's rows add
        up to 100%.
        """
        from var_page import account_component_vars, component_shares, own_component_vars, position_component_vars

        def clear(raw: dict) -> None:
            raw.pop("var", None)
            raw.pop("var_share", None)
            raw.pop("own_var", None)
            raw.pop("own_var_share", None)

        model = getattr(getattr(self, "_var_page", None), "model", None)
        if model is None or not model.ready:
            for raw in accounts:
                clear(raw)
            for raw in positions:
                clear(raw)
            return
        group = self._group()
        book_accounts = var_scope(accounts, group)
        book_positions = var_scope(positions, group)
        values = account_component_vars(book_positions, model)
        names = [raw["account"] for raw in book_accounts]
        shares = component_shares(values, names)
        own_accounts, own_rows = own_component_vars(book_positions, model)
        in_book = set(names)
        for raw in accounts:
            name = raw["account"]
            if name not in in_book:
                clear(raw)
                continue
            raw["var"] = values.get(name, 0.0)
            raw["var_share"] = shares.get(name, 0.0)
            own_value = own_accounts.get(name, 0.0)
            raw["own_var"] = own_value
            raw["own_var_share"] = component_shares({name: own_value}, [name]).get(name, 0.0)
        row_values = position_component_vars(book_positions, model)
        row_ids = [id(raw) for raw in book_positions]
        row_shares = component_shares(row_values, row_ids)
        own_ids: dict[str, list[int]] = {}
        for raw in book_positions:
            own_ids.setdefault(str(raw.get("account") or "").strip(), []).append(id(raw))
        own_shares: dict[int, float] = {}
        for ids in own_ids.values():
            own_shares.update(component_shares(own_rows, ids))
        booked = set(row_ids)
        for raw in positions:
            key = id(raw)
            if key not in booked:
                clear(raw)
                continue
            raw["var"] = row_values.get(key, 0.0)
            raw["var_share"] = row_shares.get(key, 0.0)
            raw["own_var"] = own_rows.get(key, 0.0)
            raw["own_var_share"] = own_shares.get(key, 0.0)

    def _on_var_model(self) -> None:
        if not self.accounts:
            return
        self._stamp_var([row["raw"] for row in self.accounts], self.positions)
        for row in self.accounts:
            fresh = account_row(row["raw"])
            row["cells"] = fresh["cells"]
            row["var"] = fresh["var"]
            row["var_share"] = fresh["var_share"]
            row["own_var"] = fresh["own_var"]
            row["own_var_share"] = fresh["own_var_share"]
        visible = self._visible_accounts()
        sheet = self.accounts_sheet
        same_order = [row["key"] for row in visible] == [row["key"] for row in sheet.rows]
        if same_order and sheet.rows:
            sheet.total = sum_accounts(visible) if visible else None
            sheet._paint_body()
            sheet._paint_foot()
            self._fast_positions()
            self._status(visible)
        elif visible or sheet.rows:
            self._draw_accounts()

    def _build_mcr_page(self) -> None:
        from mcr_page import McrPage

        self._mcr_page = McrPage(self._content, self._palette())

    def _build_sector_page(self) -> None:
        from sector_page import SectorPage

        self._sector_page = SectorPage(self._content, self._palette())

    def _build_product_page(self) -> None:
        from sector_page import ProductPage

        self._product_page = ProductPage(self._content, self._palette())

    def _build_nav_page(self) -> None:
        from nav_page import NavPage

        self._nav_page = NavPage(self._content, self._palette())

    def _build_exposure_page(self) -> None:
        from exposure_page import ExposurePage, PortfolioPage

        self._exposure_page = ExposurePage(self._content, self._palette(), PROD_NAMES)
        self._portfolio_page = PortfolioPage(self._content, self._palette(), PROD_NAMES)

    def _open_mcr(self) -> None:
        if self._view_var.get() == "mcr":
            return
        self._view_var.set("mcr")
        self._choose_view()

    def _paint_mcr_button(self) -> None:
        button = getattr(self, "_mcr_button", None)
        if button is None or not hasattr(self, "_view_var"):
            return
        if self._view_var.get() != "var":
            if button.winfo_ismapped():
                button.pack_forget()
            return
        button.configure(bg=FIELD, fg=INK, activebackground=PICK, activeforeground=INK)
        if not button.winfo_ismapped():
            button.pack(side="right", padx=(0, 8))

    def _hide_views(self) -> None:
        self._desk_outer.pack_forget()
        self._option_page.pack_forget()
        self._var_page.pack_forget()
        self._mcr_page.pack_forget()
        self._sector_page.pack_forget()
        self._product_page.pack_forget()
        self._nav_page.pack_forget()
        self._exposure_page.pack_forget()
        self._portfolio_page.pack_forget()
        for page in self._trade_pages.values():
            page.pack_forget()

    def _show_account_search(self, show: bool) -> None:
        # Search belongs to the account grid. RC/RX stays up on every page,
        # because that choice filters the book those pages draw.
        self._entry.pack_forget()
        self._search_label.pack_forget()
        self._group_box.pack_forget()
        if show:
            self._entry.pack(side="left", padx=(4, 0), ipady=3)
            self._search_label.pack(side="left", padx=(8, 0))
        self._group_box.pack(side="left", padx=(12, 0))

    def _set_group(self, key: str) -> None:
        if key not in ("all", "rc", "rx") or key == self.group_var.get():
            return
        self.group_var.set(key)
        self._paint_group_filter()
        if self.accounts:
            self._on_var_model()
        else:
            self._draw_accounts()
        self._publish_views()

    def _paint_group_filter(self) -> None:
        box = getattr(self, "_group_box", None)
        if box is None:
            return
        current = self.group_var.get()
        for button, key in self._group_buttons:
            if key == current:
                button.configure(bg=PICK, fg=INK)
            else:
                button.configure(bg=BAR, fg=MUTED)
        check = getattr(self, "_all_check", None)
        if check is not None:
            check.configure(text={"rc": "全部RC", "rx": "全部RX"}.get(current, "全部账户"))

    def _group(self) -> str:
        return self.group_var.get() if hasattr(self, "group_var") else "all"

    def _account_in_group(self, account: str) -> bool:
        group = self._group()
        if group == "all":
            return True
        return str(account or "").strip().lower().startswith(group)

    def _publish_views(self) -> None:
        """Send the selected book to every page. 全部 is the whole book."""
        group = self._group()
        positions = var_scope(self.positions, group)
        accounts = [row for row in self.accounts if self._account_in_group(row.get("key") or "")]
        ready = bool(self.accounts)
        self._draw_options()
        if hasattr(self, "_var_page"):
            self._var_page.feed(positions, ready=ready, account_count=len(accounts), group=group)
        if hasattr(self, "_mcr_page"):
            self._mcr_page.set_group(group)
            # The page splits 全部 / RC / RX itself and records all three.
            self._mcr_page.feed(self.positions, ready=ready)
        if hasattr(self, "_nav_page"):
            self._nav_page.set_group(group)
            # Record every account. The page still draws this group, and 今日
            # keeps the minute path when RC/RX changes.
            self._nav_page.feed(self.accounts, ready=ready)
        if hasattr(self, "_exposure_page"):
            self._exposure_page.feed(positions, ready=ready)
        if hasattr(self, "_portfolio_page"):
            self._portfolio_page.feed(positions, ready=ready)
        if hasattr(self, "_sector_page"):
            self._sector_page.feed(positions, ready=ready, group=group)
        if hasattr(self, "_product_page"):
            self._product_page.feed(positions, ready=ready, group=group)
        self._feed_quant_accounts([row["raw"] for row in accounts if isinstance(row.get("raw"), dict)])

    def _show_follow(self) -> bool:
        """跟随报单 is a copier column. Other single accounts keep their grid."""
        if not self.all_var.get():
            return _account_name({"account": self.picked}) in FOLLOW_ACCOUNTS
        return self.group_var.get() in ("all", "rx", "rc")

    def _follow_links(self) -> dict[str, str]:
        orders = self.orders
        trades = self.trades
        token = (id(orders), id(trades))
        if getattr(self, "_follow_token", None) != token:
            self._follow_token = token
            self._follow_map = link_copies(orders, trades)
        return self._follow_map

    def _follow_of(self, order: dict) -> str:
        dest = _account_name(order)
        if dest not in FOLLOW_ACCOUNTS:
            return ""
        order_id = str(order.get("order_id") or "")
        recorded = recorded_copy_accounts().get(dest + "|" + order_id) or (
            recorded_copy_accounts().get(order_id) if dest == FOLLOW_ACCOUNT else ""
        )
        if recorded:
            return recorded
        return self._follow_links().get(order_id, "")

    def _leg_held(self, instrument: str, side: str, hedge: str, dest: str = "") -> bool:
        dest = dest or _account_name({"account": self.picked})
        for pos in self.positions:
            if dest and _account_name(pos) != dest:
                continue
            if _account_name(pos) not in FOLLOW_ACCOUNTS:
                continue
            if pos.get("instrument") != instrument or pos.get("side") != side:
                continue
            pos_hedge = pos.get("hedge") or ""
            if hedge and pos_hedge and hedge != pos_hedge:
                continue
            if _positive_lots(pos, "volume") > 0:
                return True
        return False

    def _position_follow(self, row: dict) -> str:
        if _account_name(row) not in FOLLOW_ACCOUNTS:
            return ""
        found: list[str] = []

        def take(order: dict) -> None:
            text = self._follow_of(order)
            if text and text not in found:
                found.append(text)

        for order in self.orders:
            if _account_name(order) != _account_name(row) or not _same_hedge(order, row):
                continue
            legs = combo_legs(str(order.get("instrument") or ""))
            if not legs:
                if order.get("instrument") != row.get("instrument") or order.get("side") != row.get("side"):
                    continue
                take(order)
                continue
            if row.get("instrument") not in legs:
                continue
            index = legs.index(row.get("instrument"))
            direct = _leg_side(str(order.get("side") or ""), index)
            if row.get("side") == direct:
                take(order)
                continue
            # The filled legs can sit on the other side of the spread order.
            # Use that only when this book does not also hold the direct side.
            if row.get("side") == _flip_side(direct) and not self._leg_held(
                row.get("instrument") or "", direct, row.get("hedge") or "", _account_name(row)
            ):
                take(order)
        dest = _account_name(row)

        def held(instrument, side, hedge):
            return self._leg_held(instrument, side, hedge, dest)

        for account in opens_for_position(row, recorded_open_copies(), held):
            if account not in found:
                found.append(account)
        return "、".join(found)

    def _rows_for_detail(self, rows: list[dict]) -> list[dict]:
        if not self.all_var.get():
            return [row for row in rows if row.get("account") == self.picked]
        if self.group_var.get() == "all":
            return list(rows)
        return [row for row in rows if self._account_in_group(row.get("account"))]

    def _account_empty(self, rows: list[dict]) -> str:
        if rows or not self.accounts:
            return "" if rows else "正在读取融航…"
        return "没有符合条件的账户"

    def _choose_view(self) -> None:
        view = self._view_var.get()
        self._hide_views()
        self._show_account_search(view == "main")
        self._paint_mcr_button()
        if view == "option":
            self._option_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._draw_options()
            return
        if view == "var":
            self._var_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._var_page.notify_shown()
            return
        if view == "mcr":
            self._mcr_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._mcr_page.notify_shown()
            return
        if view == "sector":
            self._sector_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._sector_page.notify_shown()
            return
        if view == "product":
            self._product_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._product_page.notify_shown()
            return
        if view == "nav":
            self._nav_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._nav_page.notify_shown()
            return
        if view == "exposure":
            self._exposure_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._exposure_page.notify_shown()
            return
        if view == "parent_exposure":
            self._portfolio_page.pack(fill="both", expand=True)
            self.update_idletasks()
            self._portfolio_page.notify_shown()
            return
        page = self._trade_pages.get(view)
        if page is not None:
            page.pack(fill="both", expand=True)
            self.update_idletasks()
            shown = getattr(page, "notify_shown", None)
            if shown is not None:
                shown()
            self._feed_quant_positions()
            return
        self._desk_outer.pack(fill="both", expand=True, padx=8, pady=(8, 0))
        self.after(150, lambda: self._place_sashes(self._desk_outer, self._middle))

    def _reset_option_filters(self) -> None:
        self.opt_product.set("全部")
        self.opt_account.set("全部")
        self.opt_date.set("全部")
        self.opt_side.set("全部")
        self.opt_type.set("全部")
        self.opt_pnl.set("全部")
        if self.opt_contract.get():
            self.opt_contract.set("")
        else:
            self._draw_options(jump=True)

    def _sort_options(self, key: str) -> None:
        if self.opt_sort_key == key:
            self.opt_sort_dir *= -1
        else:
            self.opt_sort_key = key
            self.opt_sort_dir = 1 if key in ("contract", "product", "account", "hedge", "trade_date", "exchange") else -1
        self.option_sheet.sort_key = self.opt_sort_key
        self.option_sheet.sort_dir = self.opt_sort_dir
        self._draw_options(jump=True)

    def _open_option_menu(self, button: tk.Button, menu: DeskMenu, variable: tk.StringVar) -> None:
        if self._option_menu_open:
            return
        # Wait until this click finishes. Posting in the button callback makes
        # Windows treat the mouse-up as a click outside, and the list vanishes.
        self._option_menu_open = True
        self.after_idle(lambda: self._show_option_menu(button, menu, variable))

    def _show_option_menu(self, button: tk.Button, menu: DeskMenu, variable: tk.StringVar) -> None:
        previous = variable.get()
        try:
            menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
        except tk.TclError:
            pass
        finally:
            self._option_menu_open = False
        self._draw_options(jump=variable.get() != previous)

    def _sync_option_filter(self, menu: DeskMenu, variable: tk.StringVar, choices: list[str]) -> None:
        frozen = tuple(choices)
        if variable.get() not in frozen:
            variable.set("全部")
        if getattr(menu, "_choices", None) == frozen:
            return
        menu._choices = frozen
        menu.delete(0, "end")
        for choice in choices:
            menu.add_radiobutton(label=choice, value=choice, variable=variable)
        self._style_menu(menu)

    def _option_passes(self, row: dict) -> bool:
        query = self.opt_contract.get().strip().lower()
        if query and query not in row["contract"].lower():
            return False
        product = self.opt_product.get()
        if product != "全部" and product.split()[0].upper() != (row["product"] or "").upper():
            return False
        if self.opt_account.get() != "全部" and row["account"] != self.opt_account.get():
            return False
        if self.opt_date.get() != "全部" and row["trade_date"] != self.opt_date.get():
            return False
        side = self.opt_side.get()
        if side == "买入" and row["long_lots"] <= 0:
            return False
        if side == "卖出" and row["short_lots"] <= 0:
            return False
        kind = self.opt_type.get()
        if kind.startswith("C") and row["option_type"] != "C":
            return False
        if kind.startswith("P") and row["option_type"] != "P":
            return False
        pnl = row["floating_pnl"]
        wanted = self.opt_pnl.get()
        if wanted == "盈利" and not (pnl is not None and pnl > 0):
            return False
        if wanted == "亏损" and not (pnl is not None and pnl < 0):
            return False
        return True

    def _order_options(self, rows: list[dict]) -> list[dict]:
        key = self.opt_sort_key

        def natural(row: dict):
            raw = row["raw"]
            return (raw["account"], raw["contract"], raw["trade_date"], raw["trade_id"])

        if not key:
            ordered = list(rows)
            ordered.sort(key=natural)
            return ordered

        def value(row: dict):
            return row["raw"].get(key)

        def missing(row: dict) -> bool:
            item = value(row)
            return item is None or item == ""

        filled = [row for row in rows if not missing(row)]
        blank = [row for row in rows if missing(row)]
        filled.sort(key=value, reverse=self.opt_sort_dir < 0)
        return filled + blank

    def _option_sheet_row(self, raw: dict) -> dict:
        def whole(value) -> str:
            return "" if value is None else f"{int(value):,}"

        def price(value: float) -> str:
            return f"{value:.2f}"

        long_color = UP if raw["long_lots"] else MUTED
        short_color = DN if raw["short_lots"] else MUTED
        pnl = raw["floating_pnl"]
        cells = {
            "contract": cell(raw["contract"]),
            "product": cell(raw["product_name"] or raw["product"]),
            "account": cell(raw["account"]),
            "long_lots": cell(qty(raw["long_lots"]), long_color),
            "buy_price": cell(price(raw["buy_price"])),
            "short_lots": cell(qty(raw["short_lots"]), short_color),
            "sell_price": cell(price(raw["sell_price"])),
            "last": cell("" if not raw["last"] else price(raw["last"])),
            "prev_settle": cell(price(raw["prev_settle"])),
            "hedge": cell(raw["hedge"]),
            "trade_date": cell(raw["trade_date"]),
            "margin": cell(whole(raw["margin"])),
            "exchange": cell(raw["exchange"]),
            "multiplier": cell("" if not raw["multiplier"] else f"{raw['multiplier']:g}"),
            "cost": cell(whole(raw["cost"])),
            "market_value": cell(whole(raw["market_value"])),
            "floating_pnl": cell(whole(pnl), INK if pnl is None else tone(pnl)),
        }
        return {
            "key": (raw["seq"], raw["account"], raw["contract"], raw["trade_id"], raw["trade_date"]),
            "cells": cells,
            "raw": raw,
        }

    def _option_total(self, rows: list[dict]) -> dict:
        def whole(value: float) -> str:
            return f"{int(round(value)):,}"

        raws = [row["raw"] for row in rows]
        long_lots = sum(row["long_lots"] for row in raws)
        short_lots = sum(row["short_lots"] for row in raws)
        margin = sum(row["margin"] for row in raws)
        cost = sum(row["cost"] for row in raws)
        markets = [row["market_value"] for row in raws if row["market_value"] is not None]
        pnls = [row["floating_pnl"] for row in raws if row["floating_pnl"] is not None]
        market = sum(markets) if markets else None
        pnl = sum(pnls) if pnls else None
        cells = {key: cell("") for key, _title, _width, _anchor in OPT_COLS}
        cells["contract"] = cell("合计")
        cells["long_lots"] = cell(qty(long_lots), UP if long_lots else INK)
        cells["short_lots"] = cell(qty(short_lots), DN if short_lots else INK)
        cells["margin"] = cell(whole(margin))
        cells["cost"] = cell(whole(cost))
        cells["market_value"] = cell(whole(market) if market is not None else "")
        cells["floating_pnl"] = cell("" if pnl is None else whole(pnl), INK if pnl is None else tone(pnl))
        return {"cells": cells}

    def _kick_option_opens(self) -> None:
        if self._option_opens_busy:
            return
        gap = 300 if self._option_opens is not None else 60
        if time.time() - self._option_opens_at < gap:
            return
        self._option_opens_busy = True
        threading.Thread(target=self._load_option_opens, name="option-opens", daemon=True).start()

    def _load_option_opens(self) -> None:
        book, as_of = option_open_dates.load()
        if book is not None:
            self._option_opens = book
            logging.info("option opens %s positions %s", as_of, len(book))
        self._option_opens_at = time.time()
        self._option_opens_busy = False

    def _draw_options(self, jump: bool = False) -> None:
        if not hasattr(self, "option_sheet") or self._option_menu_open:
            return
        self._kick_option_opens()
        group = self._group()
        records = build_option_rows(
            var_scope(self.positions, group),
            var_scope(self.fills, group),
            self.mults,
            self.exchanges,
            self._option_opens,
            _session_day(self.fills),
        )
        if self._option_opens is not None:
            blank = tuple(sorted(
                f"{row['account']} {row['contract']}" for row in records if not row["trade_date"]
            ))
            if blank != self._option_blank:
                self._option_blank = blank
                logging.info("option dates blank %s", ", ".join(blank) if blank else "none")
        products = sorted({row["product"] for row in records if row["product"]})
        accounts = sorted({row["account"] for row in records if row["account"]})
        dates = sorted({row["trade_date"] for row in records if row["trade_date"]}, reverse=True)
        self._sync_option_filter(self._opt_product_box, self.opt_product, ["全部", *[_product_label(code) for code in products]])
        self._sync_option_filter(self._opt_account_box, self.opt_account, ["全部", *accounts])
        self._sync_option_filter(self._opt_date_box, self.opt_date, ["全部", *dates])
        for button, variable in self._opt_picks:
            label = f"{variable.get()}  ▾"
            if button.cget("text") != label:
                button.configure(text=label, width=max(len(label), 4))
        shown = [row for row in records if self._option_passes(row)]
        if len(shown) != len(records):
            meta = f"{len(shown)} / {len(records)} 笔    市值按最新价"
        else:
            meta = f"{len(records)} 笔    市值按最新价"
        self.opt_meta.configure(text=meta)
        rows = self._order_options([self._option_sheet_row(row) for row in shown])
        total = self._option_total(rows) if rows else None
        self.option_charts.show(shown)
        if not self.accounts:
            empty = "正在读取融航…"
        elif not records:
            empty = "暂无期权持仓"
        else:
            empty = "没有符合条件的期权持仓"
        grid = self.option_sheet
        grid.sort_key = self.opt_sort_key or None
        grid.sort_dir = self.opt_sort_dir
        keys = [row["key"] for row in rows]
        if not jump and [row["key"] for row in grid.rows] == keys and (rows or grid.empty == empty):
            for old, new in zip(grid.rows, rows):
                old["cells"] = new["cells"]
                old["raw"] = new["raw"]
            grid.total = total
            grid._paint_body()
            grid._paint_foot()
            if not rows and grid.empty != empty:
                grid.set_rows([], None, empty=empty)
        else:
            grid.set_rows(rows, total, empty=empty if not rows else "")
            if jump:
                grid.body.yview_moveto(0)
                grid._paint_body()

    def _choose_theme(self) -> None:
        self.set_theme(self._theme_var.get())

    def set_theme(self, name: str) -> None:
        if name not in THEMES:
            return
        self._theme = name
        use_theme(name)
        save_theme(name)
        self.configure(bg=BG)
        self._paint_style()
        self._paint_menus()
        self._content.configure(bg=BG)
        self._option_page.configure(bg=BG)
        for page in self._trade_pages.values():
            page.configure(bg=BG)
        for page in getattr(self, "_quant_pages", {}).values():
            page.apply_theme(self._palette())
        if hasattr(self, "_var_page"):
            self._var_page.apply_theme(self._palette())
        if hasattr(self, "_mcr_page"):
            self._mcr_page.apply_theme(self._palette())
        if hasattr(self, "_sector_page"):
            self._sector_page.apply_theme(self._palette())
        if hasattr(self, "_product_page"):
            self._product_page.apply_theme(self._palette())
        if hasattr(self, "_nav_page"):
            self._nav_page.apply_theme(self._palette())
        if hasattr(self, "_exposure_page"):
            self._exposure_page.apply_theme(self._palette())
        if hasattr(self, "_portfolio_page"):
            self._portfolio_page.apply_theme(self._palette())
        self._paint_mcr_button()
        for pane in self._panes:
            pane.configure(bg=BG)
        for widget in self._bars:
            widget.configure(bg=BAR)
        for widget in self._panels:
            widget.configure(bg=PANEL)
        for widget in self._inks:
            widget.configure(fg=INK)
        for widget in self._mutes:
            widget.configure(fg=MUTED)
        for widget, key in self._strips:
            color = globals()[key]
            if isinstance(widget, tk.Label):
                widget.configure(fg=color)
            else:
                widget.configure(bg=color)
        self._entry.configure(
            bg=FIELD, fg=INK, insertbackground=TEAL,
            highlightbackground=LINE, highlightcolor=TEAL,
        )
        for entry in self._opt_entries:
            entry.configure(
                bg=FIELD, fg=INK, insertbackground=TEAL,
                highlightbackground=LINE, highlightcolor=TEAL,
            )
        for button in self._opt_buttons:
            button.configure(bg=FIELD, fg=INK, activebackground=PICK, activeforeground=INK)
        for button, _variable in self._opt_picks:
            button.configure(
                bg=FIELD, fg=INK, activebackground=PICK, activeforeground=INK,
                highlightbackground=LINE,
            )
        for sheet in self._sheets:
            sheet.apply_theme()
        if hasattr(self, "option_charts"):
            self.option_charts.apply_theme()
        if self.accounts:
            self.accounts = [account_row(row["raw"]) for row in self.accounts]
            self._draw_accounts()
        if self._active_tab is not None:
            for button, sheet in self._tab_buttons:
                if button is self._active_tab:
                    self._show_page(sheet, button)
                    break
        waiting = "正在" in self.scan_label.cget("text")
        self.scan_label.configure(fg=MUTED if waiting else TEAL)
        self._paint_live_filter()
        self._paint_group_filter()
        self._paint_menu_bar()
        paint_caption(self, self._theme == "dark")
        self._draw_options()

    def _place_sashes(self, outer, middle) -> None:
        outer.update_idletasks()
        height = outer.winfo_height()
        width = middle.winfo_width()
        if height < 120 or width < 200:
            self.after(150, lambda: self._place_sashes(outer, middle))
            return
        self._apply_split()
        if not self._split_ready:
            self._split_ready = True
            outer.bind("<ButtonRelease-1>", self._capture_split, add="+")
            middle.bind("<ButtonRelease-1>", self._capture_split, add="+")
            self.bind("<Configure>", self._on_root_configure, add="+")

    def _apply_split(self) -> None:
        """Keep the account grid and the two lower panes in proportion."""
        outer = getattr(self, "_desk_outer", None)
        middle = getattr(self, "_middle", None)
        if outer is None or middle is None:
            return
        height = outer.winfo_height()
        width = middle.winfo_width()
        if height < 120 or width < 200:
            return
        vertical, horizontal = self._split
        top = min(max(int(height * vertical), 80), height - 100)
        left = min(max(int(width * horizontal), 140), width - 140)
        outer.sash_place(0, 0, top)
        middle.sash_place(0, left, 0)

    def _capture_split(self, _event=None) -> None:
        outer = self._desk_outer
        middle = self._middle
        height = outer.winfo_height()
        width = middle.winfo_width()
        vertical, horizontal = self._split
        if height > 120:
            vertical = min(max(outer.sash_coord(0)[1] / height, 0.2), 0.75)
        if width > 200:
            horizontal = min(max(middle.sash_coord(0)[0] / width, 0.28), 0.78)
        self._split = (vertical, horizontal)

    def _on_root_configure(self, event) -> None:
        if event.widget is not self or not self._split_ready or self._placing_split:
            return
        size = (event.width, event.height)
        if size == self._root_size or event.width < 200 or event.height < 200:
            return
        self._root_size = size
        self._placing_split = True
        try:
            self._apply_split()
        finally:
            self._placing_split = False

    def _refit_sheets(self) -> None:
        for sheet in self._sheets:
            width = sheet.body.winfo_width()
            height = sheet.body.winfo_height()
            if width <= 1:
                continue
            sheet._view = (width, height)
            sheet._draw()

    def _show_page(self, sheet: Sheet, button: tk.Label) -> None:
        self._active_tab = button
        for other, _sheet in self._tab_buttons:
            other.configure(bg=BAR, fg=MUTED)
        button.configure(bg=PICK, fg=INK)
        sheet.place(in_=self._page_stage, relx=0, rely=0, relwidth=1, relheight=1)
        sheet.lift()
        self._caption()
        # Rows may have arrived while this page was covered. Paint them now.
        if sheet is self.trade_sheet:
            self._draw_trades()
        elif sheet is self.blot_sheet:
            self._draw_orders()
        elif sheet is self.local_sheet:
            self._draw_local()
        elif sheet is self.detail_sheet:
            self._draw_fills()
        elif sheet is self.pos_sheet:
            self._draw_positions()

    def _show_all(self) -> None:
        self.all_var.set(True)
        self._draw_positions()

    def _about(self) -> None:
        where = str(self._client) if self._client else "未设置"
        dialog = tk.Toplevel(self)
        dialog.title("关于")
        dialog.configure(bg=BG)
        dialog.resizable(False, False)
        dialog.transient(self)
        if getattr(self, "_logo", None) is not None:
            try:
                dialog.iconphoto(True, self._logo)
            except tk.TclError:
                logging.exception("about icon failed")
        tk.Label(
            dialog,
            text=desk_update.app_title(),
            bg=BG,
            fg=INK,
            font=("Microsoft YaHei UI", 12),
        ).pack(anchor="w", padx=22, pady=(16, 10))
        tk.Label(
            dialog,
            text=ABOUT_POEM,
            bg=BG,
            fg=INK,
            justify="left",
            font=("Microsoft YaHei UI", 10),
        ).pack(anchor="w", padx=22)
        tk.Frame(dialog, bg=LINE, height=1).pack(fill="x", padx=22, pady=12)
        tk.Label(
            dialog,
            text=(
                "布局对照融航风控端。\n"
                "账户和当前持仓读自所选数据源的融航内存。\n\n"
                f"登录账户：{self._operator}\n"
                f"数据源：{desk_source.label(self._source)}\n"
                f"融航目录：{where}"
            ),
            bg=BG,
            fg=MUTED,
            justify="left",
            wraplength=420,
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", padx=22)
        tk.Button(
            dialog,
            text="关闭",
            command=dialog.destroy,
            bg=PANEL,
            fg=INK,
            activebackground=PICK,
            activeforeground=INK,
            relief="flat",
            padx=14,
            pady=4,
        ).pack(pady=(12, 16))
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        self._place_dialog(dialog)
        try:
            dialog.grab_set()
        except tk.TclError:
            logging.exception("about dialog grab failed")
        dialog.focus_force()
        self.wait_window(dialog)

    def _sort_positions(self, key: str) -> None:
        if self.pos_sort_key == key:
            self.pos_sort_dir *= -1
        else:
            self.pos_sort_key = key
            self.pos_sort_dir = 1 if key in ("account", "instrument", "side", "hedge", "name", "expiry", "followed") else -1
        self._draw_positions()
        self.pos_sheet.body.yview_moveto(0)

    def _sort_fills(self, key: str) -> None:
        if self.detail_sort_key == key:
            self.detail_sort_dir *= -1
        else:
            self.detail_sort_key = key
            self.detail_sort_dir = 1 if key in ("instrument", "side", "hedge", "trade_id", "kind", "exchange", "name", "tas") else -1
        self._draw_fills()
        self.detail_sheet.body.yview_moveto(0)

    def _sort_trades(self, key: str) -> None:
        if self.trade_sort_key == key:
            self.trade_sort_dir *= -1
        else:
            self.trade_sort_key = key
            self.trade_sort_dir = 1 if key in ("instrument", "side", "offset", "hedge", "trade_id", "order_id", "when", "name", "followed") else -1
        self._draw_trades()
        self.trade_sheet.body.yview_moveto(0)

    def _sort_orders(self, key: str) -> None:
        if self.order_sort_key == key:
            self.order_sort_dir *= -1
        else:
            self.order_sort_key = key
            self.order_sort_dir = 1 if key in ("instrument", "side", "offset", "hedge", "status", "exchange", "name", "when", "updated", "followed") else -1
        self._draw_orders()
        self.blot_sheet.body.yview_moveto(0)

    def _sort_local(self, key: str) -> None:
        if self.local_sort_key == key:
            self.local_sort_dir *= -1
        else:
            self.local_sort_key = key
            self.local_sort_dir = 1 if key in ("account", "instrument", "side", "kind", "offset", "hedge", "status", "name", "followed") else -1
        self._draw_local()
        self.local_sheet.body.yview_moveto(0)

    def _clock_value(self, text: str) -> int:
        hour, minute, second = (int(part) for part in text.split(":"))
        seconds = hour * 3600 + minute * 60 + second
        if hour >= 18:
            seconds -= 24 * 3600
        return seconds

    def _trade_value(self, row: dict, key: str):
        raw = row["raw"]
        if key == "when":
            return self._clock_value(raw["when"])
        if key in ("trade_id", "order_id"):
            return int(raw[key])
        if key == "name":
            return row["cells"]["name"][0]
        if key == "followed":
            return row.get("followed") or ""
        if key in ("price", "volume"):
            return raw[key]
        return raw.get(key) or ""

    def _fill_value(self, row: dict, key: str):
        raw = row["raw"]
        if key == "last_price":
            return row["last_price"]
        if key == "pre_settle":
            return row["settle"]
        if key == "trade_id":
            text = raw.get("trade_id") or ""
            return int(text) if text.isdigit() else ""
        if key == "open_price":
            price = raw[key]
            return price if price else ""
        if key in ("volume", "margin"):
            return raw[key]
        if key == "name":
            return row["cells"]["name"][0]
        return raw.get(key) or ""

    def _book_key(self, row: dict) -> tuple:
        """Ronghang's unsaved 当前持仓 order.

        Contract month first (郑商所 FG701 and 上期所 fu2701 share January),
        then 上期所, 郑商所, 大商所, 广期所, 能源所. 中金所 follows the
        commodity months. 到期时间 stays the master ExpireDate either way.
        """
        raw = row["raw"]
        inst = raw.get("instrument") or ""
        exch = raw.get("exchange") or self.exchanges.get(inst) or ""
        return (
            1 if exch == "中国金融交易所" else 0,
            contract_month(inst),
            _EXCHANGE_ORDER.get(exch, 9),
            inst.lower(),
            raw.get("side") or "",
        )

    def _position_value(self, row: dict, key: str):
        raw = row["raw"]
        if key == "account":
            return raw["account"]
        if key in ("instrument", "name"):
            return raw["instrument"]
        if key in ("side", "hedge"):
            return raw.get(key) or ""
        if key == "volume":
            return raw["volume"]
        if key == "margin":
            return raw["margin"]
        if key == "expiry":
            return raw.get("expiry") or None
        if key in ("day_avg", "trade_avg", "last_price", "market_oi"):
            return raw.get(key) or None
        return row.get(key)

    def _order_positions(self, rows: list[dict]) -> list[dict]:
        key = self.pos_sort_key
        if not key:
            ordered = list(rows)
            ordered.sort(key=self._book_key)
            return ordered

        def missing(row: dict) -> bool:
            value = self._position_value(row, key)
            return value is None or value == ""

        filled = [row for row in rows if not missing(row)]
        blank = [row for row in rows if missing(row)]
        filled.sort(key=lambda row: self._position_value(row, key), reverse=self.pos_sort_dir < 0)
        return filled + blank

    def _sort_accounts(self, key: str) -> None:
        if self.sort_key == key:
            self.sort_dir *= -1
        else:
            self.sort_key = key
            self.sort_dir = -1 if key != "account" else 1
        self.accounts_sheet.sort_key = self.sort_key
        self.accounts_sheet.sort_dir = self.sort_dir
        self._draw_accounts()

    def _visible_accounts(self) -> list[dict]:
        text = self.filter_var.get().strip().lower()
        rows = [
            row for row in self.accounts
            if self._account_in_group(row["key"]) and (not text or text in row["key"].lower())
        ]

        def value(row: dict):
            if self.sort_key == "account":
                return row["key"]
            if self.sort_key in ("risk", "ratio", "net", "var", "var_share", "own_var", "own_var_share"):
                value = row.get(self.sort_key)
                return 0.0 if value is None else value
            return row["raw"].get(self.sort_key, 0)

        rows.sort(key=value, reverse=self.sort_dir < 0)
        return rows

    def _pick(self, account: str) -> None:
        self.picked = account
        self.all_var.set(False)
        self._draw_positions()

    def _draw_accounts(self) -> None:
        rows = self._visible_accounts()
        if rows and (not self.picked or not any(row["key"] == self.picked for row in rows)):
            self.picked = rows[0]["key"]
        self.accounts_sheet.selected = self.picked
        self.accounts_sheet.sort_key = self.sort_key
        self.accounts_sheet.sort_dir = self.sort_dir
        total = sum_accounts(rows) if rows else None
        self.accounts_sheet.set_rows(rows, total, empty=self._account_empty(rows))
        self._draw_positions()
        self._status(rows)

    def _draw_positions(self) -> None:
        equity_of = {row["key"]: row["raw"]["equity"] for row in self.accounts}
        self.pos_sheet.columns = follow_columns(POS_COLS, "own_var_share", self._show_follow())
        rows = [
            position_row(row, equity_of.get(row["account"], 0.0), self._position_follow(row))
            for row in self._rows_for_detail(self.positions)
        ]
        self._caption()
        rows = self._order_positions(rows)
        self.pos_sheet.sort_key = self.pos_sort_key
        self.pos_sheet.sort_dir = self.pos_sort_dir
        total = self._position_total(rows) if rows else None
        empty = "" if not self.accounts else "无持仓"
        self.pos_sheet.set_rows(rows, total, empty=empty if not rows else "")
        self._draw_fills()
        self._draw_trades()
        self._draw_orders()
        self._draw_local()

    def _caption(self) -> None:
        if self.all_var.get():
            account = {"rc": "全部RC账户", "rx": "全部RX账户"}.get(self.group_var.get(), "全部账户")
        else:
            account = self.picked
        prefix = "成交明细"
        for button, sheet in self._tab_buttons:
            if button is self._active_tab and sheet is self.detail_sheet:
                prefix = "持仓明细"
            elif button is self._active_tab and sheet is self.pos_sheet:
                prefix = "当前持仓"
            elif button is self._active_tab and sheet is self.blot_sheet:
                prefix = "所有报单"
            elif button is self._active_tab and sheet is self.local_sheet:
                prefix = "本地报单"
        self.pos_caption.configure(text=f"{prefix}　{account}" if account else prefix)

    def _last_prices(self) -> dict[str, float]:
        prices: dict[str, float] = {}
        for row in self.positions:
            instrument = row["instrument"]
            price = row.get("last_price") or 0
            if price:
                prices[instrument] = price
                continue
            if instrument in prices:
                continue
            mult = self.mults.get(instrument) or 0
            volume = row.get("volume") or 0
            value = row.get("market_value") or 0
            if mult > 0 and volume and value:
                price = value / volume / mult
                if 0 < price < 1e7:
                    prices[instrument] = price
        return prices

    def _visible_fills(self) -> list[dict]:
        # The risk client only keeps per-fill 持仓明细 for the account it last
        # queried. Other accounts still have a 当前持仓 row; show that rather
        # than an empty detail grid.
        fills = self._rows_for_detail(self.fills)
        positions = self._rows_for_detail(self.positions)
        covered = {row["account"] for row in fills}
        raws = list(fills)
        raws.extend(
            self._fill_from_position(row)
            for row in positions
            if row["account"] not in covered
        )
        prices = self._last_prices()
        rows = [
            fill_row(
                row,
                prices.get(row["instrument"], 0.0) or row.get("last_price") or 0.0,
                self.names.get(row["instrument"], ""),
            )
            for row in raws
        ]
        return self._order_fills(rows)

    def _fill_from_position(self, pos: dict) -> dict:
        volume = pos["volume"]
        today = pos["today"] if pos.get("today_known") else None
        if today == volume:
            kind = "今仓"
        elif today == 0:
            kind = "昨仓"
        else:
            kind = ""

        def real(price) -> float:
            if isinstance(price, (int, float)) and 0.01 <= price < 1e7:
                return float(price)
            return 0.0

        open_price = real(pos.get("day_avg")) or real(pos.get("trade_avg")) or real(pos.get("avg_price"))
        return {
            "account": pos["account"],
            "instrument": pos["instrument"],
            "side": pos["side"],
            "hedge": pos.get("hedge") or "",
            "volume": volume,
            "open_price": open_price,
            "trade_id": "",
            "margin": pos["margin"],
            "open_date": "",
            "kind": kind,
            "exchange": self.exchanges.get(pos["instrument"], ""),
            "pre_settle": 0.0,
            "last_price": real(pos.get("last_price")),
        }

    def _merge_fills(self, fills: list[dict]) -> None:
        """Keep 持仓明细 for accounts this scan did not refresh.

        An empty scan means the client has not queried that book, not that
        the previous rows disappeared. A scan that names an account replaces
        that account's rows.
        """
        if fills:
            fresh = {row["account"] for row in fills}
            self.fills = [row for row in self.fills if row["account"] not in fresh]
            self.fills.extend(fills)
        held = {row["account"] for row in self.positions}
        seen = {row["account"] for row in fills}
        self.fills = [row for row in self.fills if row["account"] in held or row["account"] in seen]

    def _order_fills(self, rows: list[dict]) -> list[dict]:
        key = self.detail_sort_key
        if not key:
            return rows

        def missing(row: dict) -> bool:
            value = self._fill_value(row, key)
            return value is None or value == ""

        filled = [row for row in rows if not missing(row)]
        blank = [row for row in rows if missing(row)]
        filled.sort(key=lambda row: self._fill_value(row, key), reverse=self.detail_sort_dir < 0)
        return filled + blank

    def _draw_fills(self) -> None:
        rows = self._visible_fills()
        self.detail_sheet.sort_key = self.detail_sort_key
        self.detail_sheet.sort_dir = self.detail_sort_dir
        total = self._fill_total(rows) if rows else None
        empty = "" if not self.accounts else "无持仓"
        self.detail_sheet.set_rows(rows, total, empty=empty if not rows else "")

    def _fill_total(self, rows: list[dict]) -> dict:
        volume = sum(row["raw"]["volume"] for row in rows)
        margin = sum(row["raw"]["margin"] for row in rows)
        buy = sum(row["raw"]["volume"] for row in rows if row["raw"]["side"] == "买")
        sell = sum(row["raw"]["volume"] for row in rows if row["raw"]["side"] == "卖")
        return {
            "key": None,
            "mark": "",
            "cells": {
                "instrument": cell(f"合计 {len(rows)}"),
                "last_price": cell(""),
                "side": cell(f"买:{buy} 卖:{sell}"),
                "volume": cell(qty(volume)),
                "open_price": cell(""),
                "hedge": cell(""),
                "trade_id": cell(""),
                "margin": cell(money(margin)),
                "kind": cell(""),
                "exchange": cell(""),
                "pre_settle": cell(""),
                "name": cell(""),
                "tas": cell(""),
            },
        }

    def _position_total(self, rows: list[dict]) -> dict:
        def summed(key: str):
            # One row without 今仓 used to blank the whole total. Add the rows
            # that have a number; 0 is a real 今仓.
            values = [row[key] for row in rows if row[key] is not None]
            if not values:
                return None
            return round(sum(values), 2)

        volume = sum(row["raw"]["volume"] for row in rows)
        margin = sum(row["raw"]["margin"] for row in rows)
        buy = sum(row["raw"]["volume"] for row in rows if row["raw"]["side"] == "买")
        sell = sum(row["raw"]["volume"] for row in rows if row["raw"]["side"] == "卖")
        basis: dict[str, float] = {}
        for row in rows:
            basis[row["raw"]["account"]] = row["equity"]
        equity = sum(basis.values())
        trade = summed("trade_pnl")
        day = summed("day_pnl")
        def var_total(value_key: str, share_key: str):
            values = [row[value_key] for row in rows if row.get(value_key) is not None]
            shares = [row[share_key] for row in rows if row.get(share_key) is not None]
            if not values:
                return cell(""), cell("")
            total_var = math.fsum(values)
            return cell(money(total_var), var_tone(total_var)), cell(pct(math.fsum(shares)))

        var_cell, share_cell = var_total("var", "var_share")
        own_cell, own_share_cell = var_total("own_var", "own_var_share")
        return {
            "key": None,
            "mark": "",
            "cells": {
                "account": cell(f"合计 {len(rows)}"),
                "instrument": cell(""),
                "side": cell(f"买:{buy} 卖:{sell}"),
                "hedge": cell(""),
                "day_pnl": cell("" if day is None else money(day), INK if day is None else tone(day)),
                "trade_pnl": cell("" if trade is None else money(trade), INK if trade is None else tone(trade)),
                "today": cell(blank_qty(summed("today"))),
                "market_value": cell(blank_money(summed("market_value"))),
                "yesterday": cell(blank_qty(summed("yesterday"))),
                "volume": cell(qty(volume)),
                "margin": cell(money(margin)),
                "var": var_cell,
                "var_share": share_cell,
                "own_var": own_cell,
                "own_var_share": own_share_cell,
                "frozen_vol": cell(qty(sum(row["raw"].get("frozen_vol") or 0 for row in rows))),
                "day_avg": cell(""),
                "trade_avg": cell(""),
                "market_oi": cell(""),
                "oi_ratio": cell(""),
                "spec": cell(qty(sum(row["spec"] for row in rows))),
                "hedge_vol": cell(qty(sum(row["hedge_vol"] for row in rows))),
                "last_price": cell(""),
                "delta": cell(""),
                "gamma": cell(""),
                "theta": cell(""),
                "vega": cell(""),
                "name": cell(""),
                "cost": cell(blank_money(summed("cost"))),
                "pnl_ratio": cell("" if trade is None or not equity else pct4(trade / equity)),
                "expiry": cell(""),
                "tas": cell(""),
                "margin_ratio": cell("" if not equity else pct4(margin / equity)),
                "margin_mkt": cell(""),
                "exposure": cell(blank_money(summed("exposure"))),
                "delta_value": cell(""),
                "arb": cell(qty(sum(row["arb"] for row in rows))),
            },
        }

    def _portfolio_var_ratio(self, rows: list[dict]) -> float | None:
        """1-day portfolio VaR / 累计净资本, the same ratio the VaR page footer shows."""
        page = getattr(self, "_var_page", None)
        model = getattr(page, "model", None)
        if model is None or not model.ready or model.net_capital <= 0:
            return None
        keys = {row["key"] for row in rows}
        positions = [row for row in self.positions if row.get("account") in keys]
        from var_page import live_book, portfolio_var

        value = portfolio_var(live_book(positions), model)
        return value / model.net_capital

    def _status(self, rows: list[dict]) -> None:
        if not rows:
            self.status_left.configure(text="")
            return
        equity = sum(row["raw"]["equity"] for row in rows)
        margin = sum(row["raw"]["margin"] for row in rows)
        pos = sum(row["raw"]["pos"] for row in rows)
        close = sum(row["raw"]["close"] for row in rows)
        share = self._portfolio_var_ratio(rows)
        var_text = "—" if share is None else pct(share)
        self.status_left.configure(
            text=f"动态权益 {money(equity)}    保证金 {money(margin)}    持盈 {money(pos)}    平盈 {money(close)}    组合VaR {var_text}"
        )

    def _draw_trades(self) -> None:
        raws = self._rows_for_detail(self.trades)
        columns = follow_columns(TRADE_COLS, "instrument", self._show_follow())
        columns_changed = [col[0] for col in self.trade_sheet.columns] != [col[0] for col in columns]
        self.trade_sheet.columns = columns
        rows = [
            trade_row(row, self.names.get(row["instrument"], ""), self._follow_of(row))
            for row in raws
        ]
        rows = self._order_trades(rows)
        self.trade_sheet.sort_key = self.trade_sort_key
        self.trade_sheet.sort_dir = self.trade_sort_dir
        total = self._trade_total(rows) if rows else None
        empty = "" if not self.accounts else "无成交"
        show = self.trade_sheet.set_rows if columns_changed else self.trade_sheet.refresh
        show(rows, total, empty=empty if not rows else "")

    def _order_trades(self, rows: list[dict]) -> list[dict]:
        key = self.trade_sort_key
        if not key:
            return rows
        filled = [row for row in rows if self._trade_value(row, key) not in (None, "")]
        blank = [row for row in rows if self._trade_value(row, key) in (None, "")]
        filled.sort(key=lambda row: self._trade_value(row, key), reverse=self.trade_sort_dir < 0)
        return filled + blank

    def _trade_total(self, rows: list[dict]) -> dict:
        volume = sum(row["raw"]["volume"] for row in rows)
        buy = sum(row["raw"]["volume"] for row in rows if row["raw"]["side"] == "买")
        sell = sum(row["raw"]["volume"] for row in rows if row["raw"]["side"] == "卖")
        return {
            "key": None,
            "mark": "",
            "cells": {
                "instrument": cell(f"合计 {len(rows)}"),
                "side": cell(f"买:{buy} 卖:{sell}"),
                "offset": cell(""),
                "price": cell(""),
                "volume": cell(qty(volume)),
                "hedge": cell(""),
                "trade_id": cell(""),
                "order_id": cell(""),
                "when": cell(""),
                "name": cell(""),
            },
        }

    def _draw_orders(self) -> None:
        raws = self._rows_for_detail(self.orders)
        columns = follow_columns(BLOT_COLS, "instrument", self._show_follow())
        columns_changed = [col[0] for col in self.blot_sheet.columns] != [col[0] for col in columns]
        self.blot_sheet.columns = columns
        rows = [
            order_row(row, self.names.get(row["instrument"], ""), self._follow_of(row))
            for row in raws
        ]
        rows = self._order_orders(rows)
        self.blot_sheet.sort_key = self.order_sort_key
        self.blot_sheet.sort_dir = self.order_sort_dir
        total = self._order_total(rows) if rows else None
        empty = "" if not self.accounts else "无报单"
        show = self.blot_sheet.set_rows if columns_changed else self.blot_sheet.refresh
        show(rows, total, empty=empty if not rows else "")
        self._draw_live_orders()

    def _paint_live_filter(self) -> None:
        count = len(self.watch_accounts)
        for button, key in self._live_buttons:
            text = f"关注 {count}" if key == "watch" and count else None
            if key == self.live_filter:
                button.configure(bg=PICK, fg=INK)
            else:
                button.configure(bg=BAR, fg=MUTED)
            if text:
                button.configure(text=text)
            elif key == "watch":
                button.configure(text="关注")
        if self.live_filter == "watch":
            if not self._watch_setup.winfo_ismapped():
                self._watch_setup.pack(side="left")
        elif self._watch_setup.winfo_ismapped():
            self._watch_setup.pack_forget()
        self._watch_setup.configure(bg=BAR, fg=TEAL)

    def _set_live_filter(self, key: str) -> None:
        if key not in ("all", "filled", "watch") or key == self.live_filter:
            return
        self.live_filter = key
        if key == "watch" and self.live_sort_key == "price":
            self.live_sort_key = "deal_price"
        elif key != "watch" and self.live_sort_key == "deal_price":
            self.live_sort_key = "price"
        self._paint_live_filter()
        self._draw_live_orders()
        self.live_sheet.body.yview_moveto(0)

    def _edit_watch(self) -> None:
        existing = getattr(self, "_watch_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    return
            except tk.TclError:
                pass
        known = [row["key"] for row in self.accounts if row.get("key")]
        seen = set(known)
        roster = known + sorted(name for name in self.watch_accounts if name not in seen)
        if not roster:
            messagebox.showinfo("关注账户", "还没有读到账户。等风控端账户出现后再设置。", parent=self)
            return
        dialog = tk.Toplevel(self)
        self._watch_dialog = dialog
        dialog.title("关注账户")
        dialog.configure(bg=BG)
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.geometry("320x568")
        tk.Label(
            dialog,
            text="勾选要在「关注」里显示报单的账户",
            bg=BG,
            fg=INK,
            font=("Microsoft YaHei UI", 10),
        ).pack(anchor="w", padx=16, pady=(14, 8))
        query = tk.StringVar()
        search = tk.Frame(dialog, bg=BG)
        search.pack(fill="x", padx=16, pady=(0, 8))
        tk.Label(
            search, text="搜索", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(0, 8))
        entry = tk.Entry(
            search,
            textvariable=query,
            bg=FIELD,
            fg=INK,
            insertbackground=TEAL,
            relief="flat",
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=TEAL,
            font=("Microsoft YaHei UI", 9),
        )
        entry.pack(side="left", fill="x", expand=True, ipady=3)
        shell = tk.Frame(dialog, bg=LINE, padx=1, pady=1)
        shell.pack(fill="both", expand=True, padx=16)
        canvas = tk.Canvas(shell, bg=PANEL, highlightthickness=0, bd=0, width=276, height=340)
        vsb = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=PANEL)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")
        names: list[str] = []
        checks: dict[str, tk.BooleanVar] = {}
        boxes: list[tuple[str, tk.Checkbutton]] = []
        notice: dict[str, tk.Label | None] = {"label": None}

        def refresh_count() -> None:
            picked = sum(var.get() for var in checks.values())
            count.configure(text=f"已选 {picked}")
            label = notice["label"]
            if label is not None:
                label.configure(text="")

        def mark(text: str) -> None:
            label = notice["label"]
            if label is not None:
                label.configure(text=text)

        def add_check(name: str, checked: bool) -> None:
            if name in checks:
                checks[name].set(checked)
                return
            var = tk.BooleanVar(value=checked)
            checks[name] = var
            box = tk.Checkbutton(
                inner,
                text=name,
                variable=var,
                anchor="w",
                bg=PANEL,
                fg=INK,
                selectcolor=FIELD,
                activebackground=PANEL,
                activeforeground=INK,
                font=("Microsoft YaHei UI", 9),
                command=refresh_count,
            )
            box.pack(fill="x", padx=8, pady=1)
            boxes.append((name, box))
            names.append(name)

        for name in roster:
            add_check(name, name in self.watch_accounts)

        def fit(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all") or (0, 0, 0, 0))
            canvas.itemconfigure(window, width=canvas.winfo_width())

        inner.bind("<Configure>", fit)
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))

        def apply_query(*_args) -> None:
            text = query.get().strip().lower()
            for _name, box in boxes:
                box.pack_forget()
            for name, box in boxes:
                if not text or text in name.lower():
                    box.pack(fill="x", padx=8, pady=1)
            fit()

        query.trace_add("write", apply_query)

        def on_wheel(event) -> None:
            try:
                pointer = dialog.winfo_containing(dialog.winfo_pointerx(), dialog.winfo_pointery())
            except tk.TclError:
                return
            widget = pointer
            while widget is not None:
                if widget is dialog:
                    canvas.yview_scroll(int(-event.delta / 120), "units")
                    return
                widget = widget.master

        def release_wheel(_event=None) -> None:
            try:
                dialog.unbind_all("<MouseWheel>")
            except tk.TclError:
                pass

        dialog.bind_all("<MouseWheel>", on_wheel)
        dialog.bind("<Destroy>", lambda event: release_wheel() if event.widget is dialog else None)

        def close() -> None:
            release_wheel()
            if dialog.winfo_exists():
                dialog.destroy()

        foot = tk.Frame(dialog, bg=BG)
        foot.pack(fill="x", padx=16, pady=(10, 4))
        count = tk.Label(
            foot,
            text=f"已选 {sum(1 for name in names if name in self.watch_accounts)}",
            bg=BG,
            fg=MUTED,
            font=("Microsoft YaHei UI", 9),
        )
        count.pack(side="left")
        note = tk.Label(
            foot, text="", bg=BG, fg=TEAL, font=("Microsoft YaHei UI", 9),
        )
        note.pack(side="left", padx=(10, 0))
        notice["label"] = note

        def tell(text: str, parent: tk.Misc | None = None, *, error: bool = False) -> None:
            owner = parent or dialog
            show = messagebox.showerror if error else messagebox.showinfo
            show("关注账户", text, parent=owner)
            if owner.winfo_exists():
                try:
                    owner.grab_set()
                    owner.lift()
                except tk.TclError:
                    pass

        def confirm(text: str, parent: tk.Misc | None = None) -> bool:
            owner = parent or dialog
            answer = messagebox.askyesno("关注账户", text, parent=owner)
            if owner.winfo_exists():
                try:
                    owner.grab_set()
                    owner.lift()
                except tk.TclError:
                    pass
            return bool(answer)

        def hold(window: tk.Toplevel) -> None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            window.lift()
            try:
                window.grab_set()
            except tk.TclError:
                try:
                    window.update_idletasks()
                    window.grab_set()
                except tk.TclError:
                    logging.exception("could not focus watch list dialog")

        def release(window: tk.Toplevel) -> None:
            try:
                window.grab_release()
            except tk.TclError:
                pass
            if window.winfo_exists():
                window.destroy()
            if dialog.winfo_exists():
                try:
                    dialog.grab_set()
                    dialog.lift()
                except tk.TclError:
                    pass

        def flat(parent: tk.Widget, text: str, command) -> None:
            tk.Button(
                parent,
                text=text,
                command=command,
                bg=PANEL,
                fg=INK,
                activebackground=PICK,
                activeforeground=INK,
                relief="flat",
                padx=12,
                pady=3,
            ).pack(side="left", padx=4)

        def ask_name() -> str | None:
            box = tk.Toplevel(dialog)
            box.title("保存关注列表")
            box.configure(bg=BG)
            box.transient(dialog)
            box.resizable(False, False)
            result: dict[str, str | None] = {"name": None}
            tk.Label(
                box, text="列表名称", bg=BG, fg=INK, font=("Microsoft YaHei UI", 10),
            ).pack(anchor="w", padx=16, pady=(14, 8))
            var = tk.StringVar()
            field = tk.Entry(
                box,
                textvariable=var,
                bg=FIELD,
                fg=INK,
                insertbackground=TEAL,
                relief="flat",
                highlightthickness=1,
                highlightbackground=LINE,
                highlightcolor=TEAL,
                font=("Microsoft YaHei UI", 9),
            )
            field.pack(fill="x", padx=16, ipady=3)
            error = tk.Label(
                box, text="", bg=BG, fg=UP, height=1, font=("Microsoft YaHei UI", 9),
            )
            error.pack(anchor="w", padx=16, pady=(6, 0))

            def clear_error(*_args) -> None:
                try:
                    if error.winfo_exists():
                        error.configure(text="")
                except tk.TclError:
                    pass

            var.trace_add("write", clear_error)

            def close_box() -> None:
                release(box)

            def accept_name(_event=None) -> None:
                title = var.get().strip()
                if not title:
                    error.configure(text="先填写列表名称。")
                    return
                if len(title) > 40:
                    error.configure(text="列表名称最多 40 个字。")
                    return
                result["name"] = title
                close_box()

            row = tk.Frame(box, bg=BG)
            row.pack(pady=(8, 14))
            flat(row, "确定", accept_name)
            flat(row, "取消", close_box)
            box.protocol("WM_DELETE_WINDOW", close_box)
            box.bind("<Escape>", lambda _e: close_box())
            field.bind("<Return>", accept_name)
            box.update_idletasks()
            box.geometry(
                f"280x{max(box.winfo_reqheight(), 148)}+{dialog.winfo_rootx() + 20}+{dialog.winfo_rooty() + 72}"
            )
            hold(box)
            field.focus_set()
            dialog.wait_window(box)
            return result["name"]

        def use_accounts(accounts: list[str]) -> None:
            if not dialog.winfo_exists():
                return
            wanted = set(accounts)
            for account in accounts:
                if account not in checks:
                    add_check(account, False)
            for account, var in checks.items():
                var.set(account in wanted)
            refresh_count()
            if query.get():
                query.set("")
            apply_query()
            canvas.yview_moveto(0)
            mark("已载入")

        def save_named() -> None:
            if not dialog.winfo_exists():
                return
            picked = [name for name in names if checks[name].get()]
            if not picked:
                tell("先勾选要保存的账户。")
                return
            title = ask_name()
            if not dialog.winfo_exists() or not title:
                return
            stored = load_watch_lists()
            if title in stored and set(stored[title]) != set(picked):
                if not confirm(f"列表「{title}」已存在，要覆盖吗？"):
                    return
            stored[title] = picked
            if not save_watch_lists(stored):
                tell("列表没有写入磁盘。", error=True)
                return
            mark("已保存")

        def load_named() -> None:
            if not dialog.winfo_exists():
                return
            stored = load_watch_lists()
            if not stored:
                tell("还没有保存过列表。")
                return
            pick = tk.Toplevel(dialog)
            pick.title("载入关注列表")
            pick.configure(bg=BG)
            pick.transient(dialog)
            pick.resizable(False, False)
            tk.Label(
                pick,
                text="选择要载入的列表",
                bg=BG,
                fg=INK,
                font=("Microsoft YaHei UI", 10),
            ).pack(anchor="w", padx=16, pady=(14, 8))
            shell = tk.Frame(pick, bg=LINE, padx=1, pady=1)
            shell.pack(fill="both", expand=True, padx=16)
            box = tk.Listbox(
                shell,
                bg=PANEL,
                fg=INK,
                selectbackground=PICK,
                selectforeground=INK,
                highlightthickness=0,
                bd=0,
                activestyle="none",
                exportselection=False,
                font=("Microsoft YaHei UI", 9),
                height=10,
            )
            box.pack(fill="both", expand=True)
            entries: list[tuple[str, list[str]]] = []

            def fill(select: int = 0) -> None:
                nonlocal entries
                entries = list(stored.items())
                box.delete(0, "end")
                for list_name, accounts in entries:
                    box.insert("end", f"{list_name}（{len(accounts)}）")
                if not entries:
                    return
                index = min(max(select, 0), len(entries) - 1)
                box.selection_clear(0, "end")
                box.selection_set(index)
                box.activate(index)
                box.see(index)

            def chosen() -> tuple[int, str, list[str]] | None:
                sel = box.curselection()
                if not sel:
                    return None
                index = int(sel[0])
                if index < 0 or index >= len(entries):
                    return None
                list_name, accounts = entries[index]
                return index, list_name, accounts

            def close_pick() -> None:
                release(pick)

            def use_selected() -> None:
                item = chosen()
                if item is None:
                    tell("先选择一个列表。", parent=pick)
                    return
                _index, _list_name, accounts = item
                use_accounts(accounts)
                close_pick()

            def delete_selected() -> None:
                item = chosen()
                if item is None:
                    tell("先选择一个列表。", parent=pick)
                    return
                index, list_name, _accounts = item
                if not confirm(f"删除列表「{list_name}」？", parent=pick):
                    return
                backup = stored[list_name]
                stored.pop(list_name, None)
                if not save_watch_lists(stored):
                    stored[list_name] = backup
                    tell("列表没有写入磁盘。", parent=pick, error=True)
                    return
                fill(index)

            row = tk.Frame(pick, bg=BG)
            row.pack(pady=(10, 14))
            flat(row, "载入", use_selected)
            flat(row, "删除", delete_selected)
            flat(row, "取消", close_pick)
            box.bind("<Double-Button-1>", lambda _e: use_selected())
            box.bind("<Return>", lambda _e: use_selected())
            pick.bind("<Escape>", lambda _e: close_pick())
            pick.protocol("WM_DELETE_WINDOW", close_pick)
            current = {name for name, var in checks.items() if var.get()}
            match = 0
            for index, (_list_name, accounts) in enumerate(stored.items()):
                if set(accounts) == current:
                    match = index
                    break
            fill(match)
            pick.update_idletasks()
            height = max(pick.winfo_reqheight(), 360)
            pick.geometry(
                f"300x{height}+{dialog.winfo_rootx() + 16}+{dialog.winfo_rooty() + 36}"
            )
            hold(pick)
            box.focus_set()

        def select_shown(value: bool) -> None:
            text = query.get().strip().lower()
            for name, var in checks.items():
                if not text or text in name.lower():
                    var.set(value)
            refresh_count()

        def accept() -> None:
            chosen = [name for name in names if checks[name].get()]
            self.watch_accounts = set(chosen)
            save_watch(chosen)
            close()
            if self.live_filter != "watch":
                self._set_live_filter("watch")
            else:
                self._paint_live_filter()
                self._draw_live_orders()

        lists = tk.Frame(dialog, bg=BG)
        lists.pack(pady=(2, 0))
        flat(lists, "保存列表", save_named)
        flat(lists, "载入列表", load_named)

        actions = tk.Frame(dialog, bg=BG)
        actions.pack(pady=(4, 14))
        for label, command in (
            ("全选", lambda: select_shown(True)),
            ("清空", lambda: select_shown(False)),
            ("确定", accept),
            ("取消", close),
        ):
            tk.Button(
                actions,
                text=label,
                command=command,
                bg=PANEL,
                fg=INK,
                activebackground=PICK,
                activeforeground=INK,
                relief="flat",
                padx=12,
                pady=3,
            ).pack(side="left", padx=4)
        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.bind("<Escape>", lambda _e: close())
        dialog.grab_set()
        dialog.update_idletasks()
        dialog.geometry(f"320x568+{self.winfo_rootx() + 80}+{self.winfo_rooty() + 80}")
        paint_caption(dialog, self._theme == "dark")
        entry.focus_set()
        fit()

    def _sort_live_orders(self, key: str) -> None:
        if self.live_sort_key == key:
            self.live_sort_dir *= -1
        else:
            self.live_sort_key = key
            self.live_sort_dir = 1 if key in ("account", "instrument", "side", "offset", "status") else -1
        self._draw_live_orders()
        self.live_sheet.body.yview_moveto(0)

    def _draw_live_orders(self) -> None:
        raws = [row for row in self.orders if self._account_in_group(row.get("account"))]
        if self.live_filter == "filled":
            raws = [row for row in raws if order_dealt(row)]
        elif self.live_filter == "watch":
            watched = self.watch_accounts
            raws = [row for row in raws if row.get("account") in watched]
        rows = [live_order_row(row) for row in raws]
        rows = self._order_live(rows)
        watch = self.live_filter == "watch"
        columns = []
        for column in LIVE_ORDER_COLS:
            if watch and column[0] == "price":
                columns.append(("deal_price", "成交均价", 88, "e"))
            else:
                columns.append(column)
        columns_changed = [col[0] for col in self.live_sheet.columns] != [col[0] for col in columns]
        self.live_sheet.columns = columns
        self.live_sheet.sort_key = self.live_sort_key
        self.live_sheet.sort_dir = self.live_sort_dir
        total = self._live_total(rows) if rows else None
        if not self.accounts:
            empty = ""
        elif self.live_filter == "watch" and not self.watch_accounts:
            empty = "点击「设置」选择关注账户"
        elif not self.orders:
            empty = "风控端当前没有报单"
        elif self.live_filter == "filled":
            empty = "无成交"
        elif self.live_filter == "watch":
            empty = "关注账户无报单"
        else:
            empty = "无报单"
        show = self.live_sheet.set_rows if columns_changed else self.live_sheet.refresh
        show(rows, total, empty=empty if not rows else "")

    def _order_live(self, rows: list[dict]) -> list[dict]:
        key = self.live_sort_key
        if not key:
            return rows
        now = time.localtime()
        now_s = now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec
        filled = [row for row in rows if self._live_value(row, key, now_s) not in (None, "")]
        blank = [row for row in rows if self._live_value(row, key, now_s) in (None, "")]
        filled.sort(key=lambda row: self._live_value(row, key, now_s), reverse=self.live_sort_dir < 0)
        return filled + blank

    def _live_value(self, row: dict, key: str, now_s: int | None = None):
        raw = row["raw"]
        if key in ("dealt", "when"):
            # 报单时间 keeps a fill-only row in the same time order, using the
            # fill clock it actually shows. That row has no insert time.
            if key == "dealt":
                text = row.get("dealt") or ""
            else:
                text = row.get("posted") or row.get("dealt") or ""
            if not text:
                return None
            order_id = raw["order_id"]
            number = int(order_id) if str(order_id).lstrip("-").isdigit() else 0
            return (recent_rank(text, now_s), number)
        if key == "deal_price":
            value = raw.get("deal_price")
            return None if value is None else value
        if key in ("price", "original", "traded"):
            return raw[key]
        return raw.get(key) or ""

    def _live_total(self, rows: list[dict]) -> dict:
        original = sum(row["raw"]["original"] for row in rows)
        traded = sum(row["raw"]["traded"] for row in rows)
        return {
            "key": None,
            "mark": "",
            "cells": {
                "dealt": cell(f"合计 {len(rows)}"),
                "when": cell(""),
                "account": cell(""),
                "instrument": cell(""),
                "side": cell(""),
                "offset": cell(""),
                "price": cell(""),
                "deal_price": cell(""),
                "original": cell(qty(original)),
                "traded": cell(qty(traded)),
                "status": cell(""),
            },
        }

    def _order_orders(self, rows: list[dict]) -> list[dict]:
        key = self.order_sort_key
        if not key:
            return rows
        filled = [row for row in rows if self._order_value(row, key) not in (None, "")]
        blank = [row for row in rows if self._order_value(row, key) in (None, "")]
        filled.sort(key=lambda row: self._order_value(row, key), reverse=self.order_sort_dir < 0)
        return filled + blank

    def _order_value(self, row: dict, key: str):
        raw = row["raw"]
        if key in ("when", "updated"):
            return self._clock_value(raw[key])
        if key == "order_id":
            return int(raw["order_id"])
        if key == "name":
            return row["cells"]["name"][0]
        if key == "avg_price":
            return raw.get("avg_price")
        if key == "followed":
            return row.get("followed") or ""
        if key in ("price", "traded", "remain", "original"):
            return raw[key]
        return raw.get(key) or ""

    def _order_total(self, rows: list[dict]) -> dict:
        traded = sum(row["raw"]["traded"] for row in rows)
        remain = sum(row["raw"]["remain"] for row in rows)
        original = sum(row["raw"]["original"] for row in rows)
        return {
            "key": None,
            "mark": "",
            "cells": {
                "instrument": cell(f"合计 {len(rows)}"),
                "side": cell(""),
                "offset": cell(""),
                "price": cell(""),
                "hedge": cell(""),
                "traded": cell(qty(traded)),
                "order_id": cell(""),
                "status": cell(""),
                "remain": cell(qty(remain)),
                "original": cell(qty(original)),
                "when": cell(""),
                "updated": cell(""),
                "exchange": cell(""),
                "name": cell(""),
                "avg_price": cell(""),
            },
        }

    def _draw_local(self) -> None:
        raws = self._rows_for_detail(self.local_orders)
        columns = follow_columns(LOCAL_COLS, "account", self._show_follow())
        columns_changed = [col[0] for col in self.local_sheet.columns] != [col[0] for col in columns]
        self.local_sheet.columns = columns
        rows = [
            local_row(row, self.names.get(row["instrument"], ""), self._follow_of(row))
            for row in raws
        ]
        rows = self._order_local(rows)
        self.local_sheet.sort_key = self.local_sort_key
        self.local_sheet.sort_dir = self.local_sort_dir
        total = self._local_total(rows) if rows else None
        empty = "" if not self.accounts else "无报单"
        show = self.local_sheet.set_rows if columns_changed else self.local_sheet.refresh
        show(rows, total, empty=empty if not rows else "")

    def _order_local(self, rows: list[dict]) -> list[dict]:
        key = self.local_sort_key
        if not key:
            return rows
        filled = [row for row in rows if self._local_value(row, key) not in (None, "")]
        blank = [row for row in rows if self._local_value(row, key) in (None, "")]
        filled.sort(key=lambda row: self._local_value(row, key), reverse=self.local_sort_dir < 0)
        return filled + blank

    def _local_value(self, row: dict, key: str):
        raw = row["raw"]
        if key == "order_id":
            return int(raw["order_id"])
        if key == "name":
            return row["cells"]["name"][0]
        if key == "status":
            return raw.get("local_status") or raw.get("status") or ""
        if key in ("price", "original"):
            return raw[key]
        if key == "followed":
            return row.get("followed") or ""
        return raw.get(key) or ""

    def _local_total(self, rows: list[dict]) -> dict:
        original = sum(row["raw"]["original"] for row in rows)
        return {
            "key": None,
            "mark": "",
            "cells": {
                "account": cell(f"合计 {len(rows)}"),
                "instrument": cell(""),
                "side": cell(""),
                "kind": cell(""),
                "offset": cell(""),
                "hedge": cell(""),
                "price": cell(""),
                "original": cell(qty(original)),
                "status": cell(""),
                "name": cell(""),
                "order_id": cell(""),
            },
        }

    def _keep_orders(self, orders: list[dict]) -> None:
        # Ronghang drops 报单 when that grid is no longer the one on screen.
        # An empty read must not wipe orders this desk has already shown.
        # A non-empty read is the whole book (memory, plus the logs), so it
        # replaces. Merging would keep a row whose price changed under a second key.
        if not orders:
            return
        self.orders = orders

    def _stamp_expiry(self, positions: list[dict]) -> None:
        for row in positions:
            inst = row.get("instrument") or ""
            row["expiry"] = self.expiries.get(inst) or None
            row["exchange"] = self.exchanges.get(inst) or ""

    def _apply(self, accounts: list[dict], positions: list[dict] | None, elapsed: float, fills: list[dict] | None = None, trades: list[dict] | None = None, orders: list[dict] | None = None, local_orders: list[dict] | None = None) -> None:
        if positions is None:
            self._apply_money(accounts, elapsed)
            return
        self._dismiss_start_video()
        now = time.time()
        if elapsed >= 1 or now - self._logged > 5:
            self._logged = now
            logging.info(
                "paint %s accounts %s positions %s fills %s trades %.3fs",
                len(accounts), len(positions), len(self.fills if fills is None else fills),
                len(self.trades), elapsed,
            )
        if trades is not None:
            self.trades = trades
        if orders is not None:
            self._keep_orders(orders)
        if local_orders is not None:
            self.local_orders = local_orders
        self._stamp_expiry(positions)
        self._stamp_var(accounts, positions)
        same = self._same_book(accounts, positions)
        if same:
            self._merge_book(accounts, positions)
        else:
            self.accounts = [account_row(row) for row in accounts]
            self.positions = positions
        if fills is not None:
            self._merge_fills(fills)
        if same:
            self._redraw_fast()
            if trades is not None:
                self._draw_trades()
            if orders is not None:
                self._draw_orders()
            if local_orders is not None:
                self._draw_local()
        else:
            self._draw_accounts()
        self._feed_quant_positions()
        self._mark_scan(elapsed, len(accounts))
        self._publish_views()

    def _feed_quant_accounts(self, accounts: list[dict]) -> None:
        names = [str(row.get("account") or "") for row in var_scope(accounts, self._group())]
        for page in (getattr(self, "_quant_pages", None) or {}).values():
            page.set_accounts(names)

    def _feed_quant_positions(self) -> None:
        pages = getattr(self, "_quant_pages", None) or {}
        for account, page in pages.items():
            rows = [
                row for row in self.positions
                if str(row.get("account") or "").strip().lower() == account
            ]
            setter = getattr(page, "set_positions", None)
            if setter is not None:
                setter(rows)

    def _same_book(self, accounts: list[dict], positions: list[dict]) -> bool:
        if len(self.accounts) != len(accounts) or len(self.positions) != len(positions):
            return False
        if {row["account"] for row in accounts} != {row["key"] for row in self.accounts}:
            return False
        old = {(row["account"], row["instrument"], row["side"]) for row in self.positions}
        new = {(row["account"], row["instrument"], row["side"]) for row in positions}
        return old == new

    def _merge_book(self, accounts: list[dict], positions: list[dict]) -> None:
        by_account = {row["key"]: row for row in self.accounts}
        for raw in accounts:
            row = by_account[raw["account"]]
            row["raw"] = raw
            fresh = account_row(raw)
            row["cells"] = fresh["cells"]
            row["mark"] = fresh["mark"]
            row["risk"] = fresh["risk"]
            row["ratio"] = fresh["ratio"]
            row["net"] = fresh["net"]
            row["var"] = fresh["var"]
            row["var_share"] = fresh["var_share"]
            row["own_var"] = fresh["own_var"]
            row["own_var_share"] = fresh["own_var_share"]
        by_pos = {(row["account"], row["instrument"], row["side"]): row for row in self.positions}
        for raw in positions:
            stored = by_pos[(raw["account"], raw["instrument"], raw["side"])]
            stored.update(raw)
            if "var" not in raw:
                stored.pop("var", None)
                stored.pop("var_share", None)
                stored.pop("own_var", None)
                stored.pop("own_var_share", None)

    def _apply_money(self, accounts: list[dict], elapsed: float) -> None:
        """Paint 操作账户 money, including the 合计 持盈, without a position pass.

        The figures are the account blocks just read. VaR and the position
        grid keep the last full tick, which used the same prices.
        """
        if not self.accounts:
            # The position walk is most of the first read. Show 操作账户 as soon
            # as those blocks are known, instead of leaving the grid on 正在读取.
            if not accounts:
                return
            self.accounts = [account_row(row) for row in accounts]
            self._draw_accounts()
            self._mark_scan(elapsed, len(accounts))
            self._dismiss_start_video()
            return
        if len(accounts) != len(self.accounts):
            return
        by_account = {row["key"]: row for row in self.accounts}
        if any(raw.get("account") not in by_account for raw in accounts):
            return
        for raw in accounts:
            row = by_account[raw["account"]]
            previous = row["raw"]
            for key in ("var", "var_share", "own_var", "own_var_share"):
                if key in previous and key not in raw:
                    raw[key] = previous[key]
            row["raw"] = raw
            fresh = account_row(raw)
            row["cells"] = fresh["cells"]
            row["mark"] = fresh["mark"]
            row["risk"] = fresh["risk"]
            row["ratio"] = fresh["ratio"]
            row["net"] = fresh["net"]
            row["var"] = fresh["var"]
            row["var_share"] = fresh["var_share"]
            row["own_var"] = fresh["own_var"]
            row["own_var_share"] = fresh["own_var_share"]
        visible = self._visible_accounts()
        sheet = self.accounts_sheet
        same_order = [row["key"] for row in visible] == [row["key"] for row in sheet.rows]
        total = sum_accounts(visible) if visible else None
        if same_order:
            sheet.total = total
            sheet._paint_body()
            sheet._paint_foot()
        else:
            sheet.selected = self.picked
            sheet.set_rows(visible, total, empty=self._account_empty(visible))
        self._status(visible)
        self._mark_scan(elapsed, len(accounts))

    def _mark_scan(self, elapsed: float, count: int) -> None:
        stamp = time.strftime("%H:%M:%S")
        took = f"{elapsed:.2f}s" if elapsed < 1 else f"{elapsed:.1f}s"
        self.scan_label.configure(
            text=f"{stamp}    {took}    {count} 户    {desk_source.label(self._source)}",
            fg=TEAL,
        )

    def _redraw_fast(self) -> None:
        visible = self._visible_accounts()
        sheet = self.accounts_sheet
        same_order = [row["key"] for row in visible] == [row["key"] for row in sheet.rows]
        if same_order:
            sheet.total = sum_accounts(visible) if visible else None
            sheet._paint_body()
            sheet._paint_foot()
        else:
            sheet.selected = self.picked
            sheet.set_rows(visible, sum_accounts(visible) if visible else None, empty=self._account_empty(visible))
        self._status(visible)
        self._fast_positions()

    def _fast_positions(self) -> None:
        equity_of = {row["key"]: row["raw"]["equity"] for row in self.accounts}
        raws = self._rows_for_detail(self.positions)
        self._caption()
        grid = self.pos_sheet
        columns = follow_columns(POS_COLS, "own_var_share", self._show_follow())
        columns_changed = [col[0] for col in grid.columns] != [col[0] for col in columns]
        grid.columns = columns
        rows = [
            position_row(row, equity_of.get(row["account"], 0.0), self._position_follow(row))
            for row in raws
        ]
        rows = self._order_positions(rows)
        total = self._position_total(rows) if rows else None
        empty = "" if not self.accounts else "无持仓"
        keys = [row["key"] for row in rows]
        grid.sort_key = self.pos_sort_key
        grid.sort_dir = self.pos_sort_dir
        if not columns_changed and [row["key"] for row in grid.rows] == keys:
            for old, new in zip(grid.rows, rows):
                old["cells"] = new["cells"]
                old["followed"] = new.get("followed") or ""
            grid.total = total
            grid._paint_body()
            grid._paint_foot()
        else:
            grid.set_rows(rows, total, empty=empty if not rows else "")
        self._fast_fills()

    def _fast_fills(self) -> None:
        rows = self._visible_fills()
        total = self._fill_total(rows) if rows else None
        empty = "" if not self.accounts else "无持仓"
        grid = self.detail_sheet
        grid.sort_key = self.detail_sort_key
        grid.sort_dir = self.detail_sort_dir
        keys = [row["key"] for row in rows]
        if [row["key"] for row in grid.rows] == keys:
            for old, new in zip(grid.rows, rows):
                old["cells"] = new["cells"]
                old["last_price"] = new["last_price"]
                old["settle"] = new["settle"]
            grid.total = total
            grid._paint_body()
            grid._paint_foot()
        else:
            grid.set_rows(rows, total, empty=empty if not rows else "")

    def _pump(self) -> None:
        latest = None
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "ok":
                    latest = payload
                elif kind == "contracts":
                    self._take_contracts(payload)
                elif kind == "follow":
                    if self.positions:
                        self._draw_positions()
                        self._feed_quant_positions()
                else:
                    self.scan_label.configure(text=payload)
                    logging.error(payload)
                    self._dismiss_start_video()
        except queue.Empty:
            pass
        if latest is not None:
            self._apply(*latest)
        if not self._stop.is_set():
            self.after(50, self._pump)

    def _offer(self, payload) -> None:
        # A fast tick has no fill list. Keep a fill list that is already queued,
        # or the tick that follows the snapshot throws that list away.
        fills = payload[3] if len(payload) > 3 else None
        trades = payload[4] if len(payload) > 4 else None
        orders = payload[5] if len(payload) > 5 else None
        local_orders = payload[6] if len(payload) > 6 else None
        try:
            while True:
                kind, old = self._queue.get_nowait()
                if kind != "ok":
                    continue
                if fills is None and len(old) > 3 and old[3]:
                    fills = old[3]
                if trades is None and len(old) > 4 and old[4]:
                    trades = old[4]
                if orders is None and len(old) > 5 and old[5]:
                    orders = old[5]
                if local_orders is None and len(old) > 6 and old[6]:
                    local_orders = old[6]
        except queue.Empty:
            pass
        payload = (payload[0], payload[1], payload[2], fills, trades, orders, local_orders)
        self._queue.put(("ok", payload))

    def _take_contracts(self, contracts: dict) -> None:
        names = contracts.get("names") if isinstance(contracts, dict) else None
        if not isinstance(names, dict) or not names:
            return
        self.names = {str(key): str(value) for key, value in names.items()}
        mults = contracts.get("mults") if isinstance(contracts.get("mults"), dict) else {}
        exchanges = contracts.get("exchanges") if isinstance(contracts.get("exchanges"), dict) else {}
        expiries = contracts.get("expiries") if isinstance(contracts.get("expiries"), dict) else {}
        self.mults = {str(key): float(value) for key, value in mults.items()}
        self.exchanges = {str(key): str(value) for key, value in exchanges.items()}
        self.expiries = {str(key): int(value) for key, value in expiries.items()}

    def _scan(self) -> None:
        while not self._stop.is_set():
            if self._source == desk_source.SERVER:
                self._scan_server()
            else:
                self._scan_local()

    def _scan_server(self) -> None:
        last_error = ""
        last_as_of = 0.0
        holding_close = False
        while not self._stop.is_set() and self._source == desk_source.SERVER:
            started = time.perf_counter()
            if holding_close:
                health = desk_source.fetch_health()
                if self._stop.is_set() or self._source != desk_source.SERVER:
                    return
                if health.get("ok"):
                    health_as_of = float(health.get("as_of") or 0)
                    if health.get("closed") and (not health_as_of or abs(health_as_of - last_as_of) < 1e-6):
                        pause = 60.0 - (time.perf_counter() - started)
                        if pause > 0:
                            time.sleep(pause)
                        continue
                    holding_close = False
                else:
                    pause = 60.0 - (time.perf_counter() - started)
                    if pause > 0:
                        time.sleep(pause)
                    continue
            payload = desk_source.fetch_book()
            elapsed = time.perf_counter() - started
            if self._stop.is_set() or self._source != desk_source.SERVER:
                return
            if payload.get("ok") and payload.get("unchanged"):
                last_error = ""
                as_of = float(payload.get("as_of") or 0)
                if as_of:
                    last_as_of = as_of
            elif payload.get("ok") and payload.get("accounts"):
                last_error = ""
                as_of = float(payload.get("as_of") or 0)
                if not as_of or as_of != last_as_of:
                    last_as_of = as_of
                    contracts = payload.get("contracts")
                    if isinstance(contracts, dict):
                        self._queue.put(("contracts", contracts))
                    self._offer((
                        payload["accounts"],
                        payload.get("positions"),
                        payload.get("elapsed") or elapsed,
                        payload.get("fills"),
                        payload.get("trades"),
                        payload.get("orders"),
                        payload.get("local_orders"),
                    ))
            else:
                error = str(payload.get("error") or "服务器融航还没有数据")
                if error != last_error:
                    last_error = error
                    self._queue.put(("err", error[:240]))
            holding_close = bool(payload.get("ok") and payload.get("closed") and last_as_of)
            pause = (60.0 if holding_close else 0.10) - (time.perf_counter() - started)
            if pause > 0:
                time.sleep(pause)

    def _scan_local(self) -> None:
        # The installed program is this exe. It has no separate Python, and the
        # scanner has to be a console process so its readings can be piped back.
        if app_paths.frozen():
            command = [sys.executable, "--scan"]
            workdir = str(lp.Path(sys.executable).resolve().parent)
        else:
            exe = lp.Path(sys.executable)
            if exe.name.lower() == "pythonw.exe":
                exe = exe.with_name("python.exe")
            command = [str(exe), str(lp.Path(__file__).resolve()), "--scan"]
            workdir = str(lp.Path(__file__).resolve().parent)
        while not self._stop.is_set() and self._source == desk_source.LOCAL:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUNBUFFERED"] = "1"
            if self._client is not None:
                env["MOM_RONGHANG_CLIENT"] = str(self._client)
            notes: list[str] = []

            def _take_err(pipe) -> None:
                try:
                    for line in pipe:
                        text = line.strip()
                        if text:
                            notes.append(text)
                            logging.error("scan: %s", text[:300])
                except Exception:
                    logging.exception("scan stderr")

            try:
                proc = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    cwd=workdir,
                    env=env,
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                    bufsize=1,
                )
            except Exception:
                logging.exception("scan process failed")
                self._queue.put(("err", "读取中断，详见 win_desk.log"))
                return
            self._proc = proc
            err_thread = None
            if proc.stderr is not None:
                err_thread = threading.Thread(target=_take_err, args=(proc.stderr,), daemon=True)
                err_thread.start()
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    if self._stop.is_set() or self._source != desk_source.LOCAL:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        logging.error("bad scan output %s", line[:300])
                        continue
                    self._offer((
                        payload["accounts"],
                        payload.get("positions"),
                        payload["elapsed"],
                        payload.get("fills"),
                        payload.get("trades"),
                        payload.get("orders"),
                        payload.get("local_orders"),
                    ))
            finally:
                if proc.poll() is None:
                    proc.kill()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
                if err_thread is not None:
                    err_thread.join(timeout=1)
                self._proc = None
            if self._stop.is_set() or self._source != desk_source.LOCAL:
                return
            if notes:
                self._queue.put(("err", notes[-1][:240]))
                # Access denied does not clear itself. Retrying every two
                # seconds only keeps the corner on 正在读取.
                denied = any("错误 5" in line or "管理员" in line for line in notes)
                time.sleep(8 if denied else 2)
            else:
                time.sleep(2)

    def _close(self) -> None:
        self._stop.set()
        self._dismiss_start_video()
        page = getattr(self, "_var_page", None)
        if page is not None:
            page.shutdown()
        page = getattr(self, "_mcr_page", None)
        if page is not None:
            page.shutdown()
        page = getattr(self, "_sector_page", None)
        if page is not None:
            page.shutdown()
        page = getattr(self, "_product_page", None)
        if page is not None:
            page.shutdown()
        page = getattr(self, "_nav_page", None)
        if page is not None:
            page.shutdown()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()
        self.destroy()


def _leave_for_admin_relaunch() -> bool:
    """Start an elevated copy and leave.

    Reading the risk client needs administrator. The packaged exe does not
    request it in its manifest, and ``python win_desk.py`` does not either.
    Without it OpenProcess returns error 5, the scanner exits, and the window
    stays on 正在读取.
    """
    if sys.platform != "win32" or "--scan" in sys.argv:
        return False
    try:
        if ctypes.windll.shell32.IsUserAnAdmin():
            return False
    except OSError:
        logging.exception("admin check failed")
        return False
    if app_paths.frozen():
        exe = sys.executable
        params = subprocess.list2cmdline(sys.argv[1:])
        folder = os.path.dirname(os.path.abspath(sys.executable))
    else:
        exe = sys.executable
        if os.path.basename(exe).lower() == "pythonw.exe":
            console = os.path.join(os.path.dirname(exe), "python.exe")
            if os.path.isfile(console):
                exe = console
        script = os.path.abspath(__file__)
        params = subprocess.list2cmdline([script, *sys.argv[1:]])
        folder = os.path.dirname(script)
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_int,
    ]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    result = shell32.ShellExecuteW(None, "runas", exe, params or None, folder, 1)
    code = int(result or 0)
    # 1223 is ERROR_CANCELLED. It is greater than 32, but the prompt was declined.
    logging.info("relaunch as admin result=%s", code)
    return code > 32 and code != 1223


def main() -> None:
    if "--scan" in sys.argv:
        live_scan.scan_once()
        return
    # 服务器 reads the trading server through the website. That path does not
    # open this computer's Ronghang memory, so it does not need administrator.
    if desk_source.load() != desk_source.SERVER and _leave_for_admin_relaunch():
        return
    enable_dpi()
    try:
        operator = desk_auth.require_login()
        if not operator:
            return
        app = Desk(operator)
        app.mainloop()
    except Exception:
        logging.exception("desk failed to open")
        try:
            messagebox.showerror(
                "事件视界量化系统",
                "程序启动失败。\n详情已写入 %LOCALAPPDATA%\\mom_live\\win_desk.log",
            )
        except tk.TclError:
            pass
        raise


if __name__ == "__main__":
    main()
