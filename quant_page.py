"""Quant page for one account: strategy list, live runs, signal parameters."""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import tkinter as tk
import tkinter.ttk as ttk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox

import app_paths
import desk_auth
import desk_source

# Orders are placed by quant_service on the ECS, never by a copy on this PC.
# The desk calls the website API. That host checks the login and forwards
# to the service. This computer does not SSH to the trading server.
TRADING_HOST = "izu599vtldpfiiz"
RATIO_CHOICES = ("1/3", "1/2", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10")


def parse_ratio(value) -> str:
    text = str(value or "").strip()
    if text in RATIO_CHOICES:
        return text
    return ""


def ratio_of(run: dict | None) -> str:
    if not run:
        return "1"
    return parse_ratio(run.get("ratio") or run.get("multiple_set") or run.get("multiple") or 1) or "1"

try:
    import signal_rules
except Exception as exc:  # the page still opens so the failure is visible
    signal_rules = None
    _IMPORT_ERROR = str(exc)
else:
    _IMPORT_ERROR = ""

def _catalog_path() -> Path:
    if not app_paths.frozen():
        return Path(__file__).with_name("quant_catalog.json")
    dest = app_paths.data_dir() / "quant_catalog.json"
    if not dest.is_file():
        bundled = app_paths.bundle_dir() / "quant_catalog.json"
        if bundled.is_file():
            dest.write_text(bundled.read_text(encoding="utf-8"), encoding="utf-8")
    return dest


UI = ("Microsoft YaHei UI", 9)
UI_B = ("Microsoft YaHei UI", 10)
UI_S = ("Microsoft YaHei UI", 8)
RUN_CARD_W = 280
RUN_CARD_GAP = 8

STATUS_TEXT = {
    "standby": "待命",
    "running": "运行中",
    "paused": "已暂停",
    "done": "已结束",
    "error": "异常",
}


def _catalog() -> list[dict]:
    try:
        rows = json.loads(_catalog_path().read_text(encoding="utf-8")).get("strategies") or []
    except (OSError, json.JSONDecodeError):
        rows = []
    if not any(row.get("id") == "follow" for row in rows):
        rows.insert(0, {"id": "follow", "name": "跟日间信号"})
    return rows


def _save_catalog(rows: list[dict]) -> None:
    _catalog_path().write_text(
        json.dumps({"strategies": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


_emergency_lock = threading.RLock()
_EMERGENCY_PATH: Path | None = None
EMERGENCY_ACCOUNTS = ("rx000", "rx222", "rc20")
# rx222 and rc20 copy other accounts. They do not copy themselves, rx000, or each other.
_COPY_ACCOUNTS = frozenset({"rx222", "rc20"})
_NOT_FOLLOWED = frozenset({"rx000", "rx222", "rc20"})
_ACCOUNT_NAME = re.compile(r"^[a-z][a-z0-9]{1,15}$")


def account_name(value: str) -> str:
    name = str(value or "").strip().lower()
    if _ACCOUNT_NAME.fullmatch(name):
        return name
    return ""


def filter_accounts(names: list[str], typed: str) -> list[str]:
    """Accounts whose id contains the text in the follow box."""
    typed = str(typed or "").strip().lower()
    if not typed:
        return list(names)
    return [name for name in names if typed in name]


def _emergency_path() -> Path:
    if _EMERGENCY_PATH is not None:
        return _EMERGENCY_PATH
    if not app_paths.frozen():
        return Path(__file__).with_name("quant_emergency.json")
    return app_paths.data_dir() / "quant_emergency.json"


def _read_emergency() -> dict:
    try:
        data = json.loads(_emergency_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _emergency_state(account: str) -> dict:
    row = _read_emergency().get(account) or {}
    if not isinstance(row, dict):
        return {"off": False, "restore": []}
    restore = row.get("restore") or []
    if not isinstance(restore, list):
        restore = []
    return {"off": bool(row.get("off")), "restore": [str(item) for item in restore]}


def _write_emergency(account: str, off: bool, restore: list[str]) -> None:
    with _emergency_lock:
        data = _read_emergency()
        data[account] = {"off": bool(off), "restore": list(restore)}
        _emergency_path().write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _run_is_on(run: dict) -> bool:
    """True when this run would still send. A copy book can stay "running" while its pause flag is set."""
    if not isinstance(run, dict) or not run.get("id"):
        return False
    if run.get("strategy") == "mirror":
        if not run.get("working"):
            return False
        if "paused" in run:
            return not bool(run.get("paused"))
        return run.get("status") == "running"
    return run.get("status") == "running"


_hold_lock = threading.Lock()
_hold_not_before = 0.0


def _hold_due() -> bool:
    global _hold_not_before
    now = time.time()
    with _hold_lock:
        if now < _hold_not_before:
            return False
        _hold_not_before = now + 1.0
        return True


def _is_trading_server(health: dict) -> bool:
    host = str(health.get("host") or "").lower()
    return health.get("service") == "quant" and host == TRADING_HOST


class QuantPage(tk.Frame):
    def __init__(self, master, account: str, palette: dict):
        super().__init__(master, bg=palette["BG"])
        self.account = account
        self.palette = dict(palette)
        self._catalog_rows = _catalog()
        self._runs: list[dict] = []
        self._online = False
        self._want = False
        self._orders_at = 0.0
        self._follow_at = 0.0
        self._positions_at = 0.0
        self._dirty = False
        self._placeholder_on = False
        self._parsed = None
        self._parsed_text = ""
        self._selected = "follow"
        self._user_picked = False
        self._running_ids: tuple[str, ...] = ()
        self._multiple_dirty = False
        self._ticks_dirty = False
        self._delay_dirty = False
        self._sp_delay_dirty = False
        self._signal_scale_dirty = False
        self._suspend = False
        self._draft = {}
        self._desk_accounts: tuple[str, ...] = ()
        self._pending_sources: set[str] = set()
        self._blank_follows: list[dict] = []
        self._blank_seq = 0
        self._choice_sig: tuple[str, ...] | None = None
        self._emergency_busy = False
        self._strategy_sig = None
        self._run_sig = None
        self._run_cards: list[tk.Widget] = []
        self._run_layout = None
        self._drag = None
        self._jobs: queue.Queue = queue.Queue()
        self._inbox: queue.Queue = queue.Queue()
        self._bars: list[tk.Widget] = []
        self._panels: list[tk.Widget] = []
        self._inks: list[tk.Widget] = []
        self._mutes: list[tk.Widget] = []
        self._fields: list[tk.Widget] = []
        self._buttons: list[tk.Button] = []
        self._strips: list[tuple[tk.Widget, str]] = []
        self._outlines: list[tk.Widget] = []
        self._heads: list[tk.Widget] = []
        self._lines: list[tk.Widget] = []
        self._param_hints: list[tk.Label] = []
        self._build()
        self.bind_all("<B1-Motion>", self._drag_motion, add="+")
        self.bind_all("<ButtonRelease-1>", self._drag_release, add="+")
        threading.Thread(target=self._worker, daemon=True).start()
        self.after(200, self._drain)

    def notify_shown(self) -> None:
        self._want = True
        self._pull_desk_positions()
        self.after(50, self._show_layout)

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        colors = self.palette
        self.configure(bg=colors["BG"])
        for widget in self._bars:
            widget.configure(bg=colors["BAR"])
        for widget in self._panels:
            widget.configure(bg=colors["PANEL"])
        for widget in self._inks:
            widget.configure(bg=self._bg_of(widget), fg=colors["INK"])
        for widget in self._mutes:
            widget.configure(bg=self._bg_of(widget), fg=colors["MUTED"])
        for widget in self._fields:
            widget.configure(
                bg=colors["FIELD"],
                fg=colors["INK"],
                insertbackground=colors["TEAL"],
                highlightbackground=colors["LINE"],
                highlightcolor=colors["TEAL"],
            )
        for button in self._buttons:
            if getattr(button, "_switch", False):
                self._paint_switch(button, button.cget("text") == "开")
                continue
            if getattr(button, "_select", False):
                button.configure(
                    bg=colors["HEAD"],
                    fg=colors["INK"],
                    activebackground=colors["PICK"],
                    activeforeground=colors["INK"],
                    highlightbackground=colors["LINE"],
                )
                continue
            primary = getattr(button, "_primary", False)
            button.configure(
                bg=colors["TEAL"] if primary else colors["FIELD"],
                fg=colors["BG"] if primary else colors["INK"],
                activebackground=colors["PICK"],
                activeforeground=colors["INK"],
                highlightbackground=colors["LINE"],
            )
        for widget, key in self._strips:
            widget.configure(bg=colors[key])
        for widget in self._outlines:
            widget.configure(highlightbackground=colors["LINE"])
        for widget in self._heads:
            widget.configure(bg=colors["HEAD"])
        for widget in self._lines:
            widget.configure(bg=colors["LINE"])
        self.box.configure(fg=colors["MUTED"] if self._placeholder_on else colors["INK"])
        if hasattr(self, "param_canvas"):
            self.param_canvas.configure(bg=colors["PANEL"])
        if hasattr(self, "log"):
            self.log.configure(bg=colors["HEAD"], fg=colors["MUTED"], highlightbackground=colors["LINE"])
        if hasattr(self, "order_tree"):
            self._paint_tree_style()
        if self._online:
            self.link.configure(fg=colors["TEAL"])
        else:
            self.link.configure(fg=colors["UP"])
        self._strategy_sig = None
        self._run_sig = None
        self._paint_source_box()
        self._render()
        if self._parsed is not None or _IMPORT_ERROR:
            self._show_preview(self._parsed)

    def _bg_of(self, widget: tk.Widget) -> str:
        parent = widget.master
        try:
            return parent.cget("bg")
        except tk.TclError:
            return self.palette["BAR"]

    def _build(self) -> None:
        colors = self.palette
        shell = tk.Frame(self, bg=colors["BG"])
        shell.pack(fill="both", expand=True, padx=8, pady=8)
        self._panels.append(shell)

        left = tk.Frame(shell, bg=colors["PANEL"], width=268, highlightthickness=1, highlightbackground=colors["LINE"])
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        self._panels.append(left)
        self._outlines.append(left)
        self._head(left, "策略", "拖到右侧，或双击")
        self.strategy_box = tk.Frame(left, bg=colors["PANEL"])
        self.strategy_box.pack(fill="both", expand=True, padx=8, pady=8)
        self._panels.append(self.strategy_box)

        right = tk.Frame(shell, bg=colors["BG"])
        right.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self._panels.append(right)
        right.rowconfigure(0, weight=2)
        right.rowconfigure(1, weight=3)
        right.columnconfigure(0, weight=1)

        run_wrap = tk.Frame(right, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        run_wrap.grid(row=0, column=0, sticky="nsew", pady=(0, 4))
        self._panels.append(run_wrap)
        self._outlines.append(run_wrap)
        run_head = tk.Frame(run_wrap, bg=colors["BAR"])
        run_head.pack(fill="x")
        self._bars.append(run_head)
        strip = tk.Frame(run_head, bg=colors["TEAL"], width=3)
        strip.pack(side="left", fill="y")
        self._strips.append((strip, "TEAL"))
        title = tk.Label(run_head, text="本账户运行中  %s" % self.account, bg=colors["BAR"], fg=colors["INK"], font=UI_B)
        title.pack(side="left", padx=10, pady=6)
        self._bars.append(title)
        self._inks.append(title)
        self.link = tk.Label(run_head, text="交易服务器未连接", bg=colors["BAR"], fg=colors["MUTED"], font=UI_S)
        self.link.pack(side="left", padx=8)
        self._bars.append(self.link)
        self._mutes.append(self.link)
        actions = tk.Frame(run_head, bg=colors["BAR"])
        actions.pack(side="right", padx=8)
        self._bars.append(actions)
        self.b_start = self._button(actions, "启动", self._start)
        self.b_pause = self._button(actions, "暂停", self._pause)
        self.b_resume = self._button(actions, "继续", self._resume)
        self.b_remove = self._button(actions, "移除", self._remove)
        self.b_emergency = {}
        if self.account in EMERGENCY_ACCOUNTS:
            button = tk.Button(
                actions,
                text="全停 %s" % self.account,
                command=lambda acc=self.account: self._emergency(acc),
                bg=colors["UP"],
                fg="#ffffff",
                activebackground=colors["UP"],
                activeforeground="#ffffff",
                relief="flat",
                bd=0,
                padx=8,
                pady=2,
                font=UI,
                cursor="hand2",
                highlightthickness=1,
                highlightbackground=colors["UP"],
            )
            button.pack(side="left", padx=(10, 0))
            self.b_emergency[self.account] = button
        self.run_body = tk.Frame(run_wrap, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        self.run_body.pack(fill="both", expand=True, padx=8, pady=8)
        self.run_body.bind("<Configure>", self._place_run_cards)
        self._panels.append(self.run_body)
        self._outlines.append(self.run_body)

        param = tk.Frame(right, bg=colors["BG"])
        param.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        self._panels.append(param)
        split = self.account in _COPY_ACCOUNTS
        # An unused uniform column still keeps the other column's requested width,
        # which left a blank strip beside 参数 on accounts that do not copy.
        if split:
            param.columnconfigure(0, weight=1, uniform="param")
            param.columnconfigure(1, weight=1, uniform="param")
        else:
            param.columnconfigure(0, weight=1)
        param.rowconfigure(0, weight=1)
        param_left = tk.Frame(param, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        param_left.grid(row=0, column=0, sticky="nsew", padx=(0, 4 if split else 0))
        self._panels.append(param_left)
        self._outlines.append(param_left)
        self.param_title = self._head(param_left, "参数", "")
        hold = tk.Frame(param_left, bg=colors["PANEL"])
        hold.pack(fill="both", expand=True)
        self._panels.append(hold)
        self.param_canvas = tk.Canvas(hold, bg=colors["PANEL"], highlightthickness=0, bd=0)
        param_scroll = ttk.Scrollbar(hold, command=self.param_canvas.yview)
        self.param_canvas.configure(yscrollcommand=param_scroll.set)
        self.param_canvas.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=(2, 4))
        param_scroll.pack(side="right", fill="y")
        body = tk.Frame(self.param_canvas, bg=colors["PANEL"])
        self._param_window = self.param_canvas.create_window((12, 10), window=body, anchor="nw")
        body.pack_propagate(True)
        self._panels.append(body)
        body.bind("<Configure>", self._param_body_configured)
        self.param_canvas.bind("<Configure>", self._param_canvas_configured)
        self.param_canvas.bind("<MouseWheel>", self._param_wheel)
        body.bind("<MouseWheel>", self._param_wheel)
        if split:
            self._build_order_panel(param)
        self.signal_form = tk.Frame(body, bg=colors["PANEL"])
        self._panels.append(self.signal_form)
        self.rules = self._rules_note(
            self.signal_form,
            "每日一组，一多一空，上期所有色：CU 铜、AL 铝、ZN 锌、PB 铅、NI 镍、SN 锡。"
            "交易日期是日盘那天。开仓是前一晚 21:00 到 21:01，对着盘口打，3 秒不成交就撤掉再追，到 21:01 没建满就撤单平仓。"
            "当天 14:55 平今。所以 12-11 的信号在 12-10 晚上这个窗口开仓。周六日盘从周五 21:00 开始。"
            "休市日和节后没有夜盘的交易日不会下单。",
        )
        scale_card = self._param_card(self.signal_form, "仓位")
        scale_controls, self.signal_scale_hint = self._setting_row(scale_card, "倍数", last=True)
        self.signal_scale_var = tk.StringVar(value="4" if self.account == "rx000" else "1")
        self.signal_scale_var.trace_add("write", self._mark_signal_scale)
        self.signal_scale_box = self._spin(scale_controls, self.signal_scale_var, 1, 10)
        self.b_signal_scale = self._button(scale_controls, "应用倍数", self._apply_signal_scale, primary=True)
        self.signal_scale_hint.configure(text="信号 1 手，本账户下 %s 手" % self.signal_scale_var.get(), fg=colors["MUTED"])
        self._mutes.remove(self.signal_scale_hint)

        signal_card = self._param_card(self.signal_form, "信号")
        self.box = tk.Text(
            signal_card,
            height=5,
            font=UI,
            bg=colors["FIELD"],
            fg=colors["INK"],
            insertbackground=colors["TEAL"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
            highlightcolor=colors["TEAL"],
            wrap="word",
            undo=True,
            padx=10,
            pady=8,
        )
        self.box.pack(fill="x", pady=(4, 0))
        self._fields.append(self.box)
        self.box.bind("<Key>", self._mark_dirty)
        self.box.bind("<<Paste>>", self._mark_dirty)
        self.box.bind("<FocusIn>", self._focus_in)
        self.box.bind("<FocusOut>", self._focus_out)
        self._show_placeholder()

        row = tk.Frame(signal_card, bg=colors["PANEL"])
        row.pack(fill="x", pady=(10, 2))
        self._panels.append(row)
        self.b_parse = self._button(row, "解析信号", self._parse)
        self.b_send = self._button(row, "发送执行", self._send, primary=True)
        self.b_withdraw = self._button(row, "撤回下单指令", self._withdraw)
        self.notice = tk.Label(row, text="", bg=colors["PANEL"], fg=colors["MUTED"], font=UI_S, anchor="w")
        self.notice.pack(side="left", padx=8)
        self._panels.append(self.notice)
        self._mutes.append(self.notice)

        self.preview = tk.Frame(self.signal_form, bg=colors["PANEL"])
        self.preview.pack(fill="x")
        self._panels.append(self.preview)

        self.mirror_form = tk.Frame(body, bg=colors["PANEL"])
        self._panels.append(self.mirror_form)
        self.mirror_rules = self._rules_note(
            self.mirror_form,
            "在服务器上跟 rx000，不在这台电脑上下单。启动时已经在簿上的单不跟。"
            "单独一笔开仓比 rx000 被动下面设置的跳数。"
            "15 秒内一多一空，哪怕不同合约，先不挂单，等任一腿比 rx000 有利同样的跳数，再两腿按当时市价一起下。"
            "同一合约、同样手数、3 秒内的反向开仓按市价立即下。"
            "平仓只平这台跟单自己开过的那一侧。"
            "倍数 1 是同样手数。已经跟出的单不因改倍数或改跳数而改量改价。"
            "暂停后，还没开始跟的新单不再跟；已经在等的价差单仍会按上面的规则下出。",
        )
        account_card = self._param_card(self.mirror_form, "跟单")
        account_controls, _account_hint = self._setting_row(account_card, "跟单账户", last=True, hint=False)
        self.source_var = tk.StringVar()
        self._source_pop = None
        self._source_click = None
        self._source_shown: list[str] = []
        self.source_button = self._button(account_controls, "选择账户  ▾", self._open_source_menu)
        self.source_button._select = True
        self.source_button.configure(
            width=16,
            anchor="w",
            padx=12,
            pady=4,
            bg=colors["HEAD"],
            highlightthickness=1,
            highlightbackground=colors["LINE"],
        )

        size_card = self._param_card(self.mirror_form, "仓位")
        multiple_controls, self.mirror_hint = self._setting_row(size_card, "跟单倍数")
        self.b_multiple_on = self._switch(multiple_controls, "开", self._toggle_multiple)
        self.multiple_var = tk.StringVar(value="1")
        self.multiple_var.trace_add("write", self._mark_multiple)
        self.multiple_box = ttk.Combobox(
            multiple_controls,
            textvariable=self.multiple_var,
            values=RATIO_CHOICES,
            width=6,
            font=UI,
            justify="center",
            state="readonly",
            style="Desk.TCombobox",
        )
        self.multiple_box.pack(side="left", padx=(8, 8), ipady=1)
        self.b_multiple = self._button(multiple_controls, "应用倍数", self._apply_multiple, primary=True)
        self.mirror_hint.configure(text="rx000 下 1 手，本账户下 1 手")

        ticks_controls, self.ticks_hint = self._setting_row(size_card, "跳数偏好", last=True)
        self.b_ticks_on = self._switch(ticks_controls, "开", self._toggle_ticks)
        self.ticks_var = tk.StringVar(value="3")
        self.ticks_var.trace_add("write", self._mark_ticks)
        self.ticks_box = self._spin(ticks_controls, self.ticks_var, 0, 10)
        self.b_ticks = self._button(ticks_controls, "应用跳数", self._apply_ticks, primary=True)
        self.ticks_hint.configure(text="单腿被动 3 跳；价差有利 3 跳才一起下")

        exec_card = self._param_card(self.mirror_form, "执行")
        delay_controls, self.delay_hint = self._setting_row(exec_card, "延迟下单", last=True)
        self.b_delay_on = self._switch(delay_controls, "开", self._toggle_delay)
        self.delay_var = tk.StringVar(value="1")
        self.delay_var.trace_add("write", self._mark_delay)
        self.delay_box = self._spin(delay_controls, self.delay_var, 0, 30)
        delay_unit = tk.Label(delay_controls, text="秒", bg=colors["PANEL"], fg=colors["MUTED"], font=UI)
        delay_unit.pack(side="left", padx=(6, 8))
        self._mutes.append(delay_unit)
        self.b_delay = self._button(delay_controls, "应用延迟", self._apply_delay, primary=True)
        self.delay_hint.configure(text="成交看到后等 1 秒再下")

        sp_card = self._param_card(self.mirror_form, "套利")
        sp_controls, self.sp_hint = self._setting_row(sp_card, "跟SP单")
        self.b_sp_on = self._switch(sp_controls, "开", self._toggle_sp)
        self.sp_hint.configure(text="套利单一并跟")
        sp_delay_controls, self.sp_delay_hint = self._setting_row(sp_card, "SP延迟", last=True)
        self.b_sp_delay_on = self._switch(sp_delay_controls, "关", self._toggle_sp_delay)
        self.sp_delay_var = tk.StringVar(value="1")
        self.sp_delay_var.trace_add("write", self._mark_sp_delay)
        self.sp_delay_box = self._spin(sp_delay_controls, self.sp_delay_var, 0, 30)
        sp_delay_unit = tk.Label(sp_delay_controls, text="秒", bg=colors["PANEL"], fg=colors["MUTED"], font=UI)
        sp_delay_unit.pack(side="left", padx=(6, 8))
        self._mutes.append(sp_delay_unit)
        self.b_sp_delay = self._button(sp_delay_controls, "应用延迟", self._apply_sp_delay, primary=True)
        self.sp_delay_hint.configure(text="SP延迟关着：套利单看到成交马上跟")

        backfill_card = self._param_card(self.mirror_form, "补录")
        backfill_controls, self.backfill_hint = self._setting_row(backfill_card, "补录", last=True)
        self.b_backfill = self._button(backfill_controls, "补录", self._apply_backfill, primary=True)
        self.backfill_hint.configure(text="点一次会先弹出确认。确认后才补这一次，会直接开仓。")
        self.mirror_notice = tk.Label(self.mirror_form, text="", bg=colors["PANEL"], fg=colors["MUTED"], font=UI_S, anchor="w")
        self.mirror_notice.pack(fill="x", pady=(2, 4))
        self._panels.append(self.mirror_notice)
        self._mutes.append(self.mirror_notice)

        self.log_hold = tk.Frame(body, bg=colors["PANEL"])
        self.log_hold.pack(fill="x", pady=(4, 10))
        self._panels.append(self.log_hold)
        log_caption = tk.Label(self.log_hold, text="运行记录", bg=colors["PANEL"], fg=colors["MUTED"], font=UI_S, anchor="w")
        log_caption.pack(fill="x", pady=(0, 6))
        self._panels.append(log_caption)
        self._mutes.append(log_caption)
        self.log = tk.Text(
            self.log_hold,
            height=6,
            font=UI_S,
            bg=colors["HEAD"],
            fg=colors["MUTED"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
            highlightcolor=colors["TEAL"],
            wrap="word",
            padx=10,
            pady=8,
        )
        self.log.pack(fill="x")
        self.log.configure(state="disabled")
        self._fields.append(self.log)
        self._heads.append(self.log)
        self._bind_param_wheel(body)
        self._render()
        if _IMPORT_ERROR:
            self._show_preview(None)

    def _rules_note(self, parent, text: str) -> tk.Label:
        colors = self.palette
        note = tk.Frame(parent, bg=colors["HEAD"], highlightthickness=1, highlightbackground=colors["LINE"])
        note.pack(fill="x", pady=(0, 10))
        self._heads.append(note)
        self._outlines.append(note)
        caption = tk.Label(note, text="规则说明", bg=colors["HEAD"], fg=colors["MUTED"], font=UI_S, anchor="w")
        caption.pack(fill="x", padx=12, pady=(8, 0))
        self._heads.append(caption)
        self._mutes.append(caption)
        label = tk.Label(
            note,
            text=text,
            bg=colors["HEAD"],
            fg=colors["MUTED"],
            font=UI_S,
            justify="left",
            anchor="w",
            wraplength=320,
        )
        label.pack(fill="x", padx=12, pady=(4, 10))
        self._heads.append(label)
        self._mutes.append(label)
        return label

    def _param_card(self, parent, title: str) -> tk.Frame:
        colors = self.palette
        card = tk.Frame(parent, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        card.pack(fill="x", pady=(0, 10))
        self._panels.append(card)
        self._outlines.append(card)
        caption = tk.Label(card, text=title, bg=colors["HEAD"], fg=colors["MUTED"], font=UI_S, anchor="w")
        caption.pack(fill="x")
        caption.configure(padx=12, pady=6)
        self._heads.append(caption)
        self._mutes.append(caption)
        body = tk.Frame(card, bg=colors["PANEL"])
        body.pack(fill="x", padx=12, pady=(2, 4))
        self._panels.append(body)
        return body

    def _setting_row(self, parent, title: str, last: bool = False, hint: bool = True):
        colors = self.palette
        block = tk.Frame(parent, bg=colors["PANEL"])
        block.pack(fill="x")
        self._panels.append(block)
        top = tk.Frame(block, bg=colors["PANEL"])
        top.pack(fill="x", pady=(8, 0 if hint else 8))
        self._panels.append(top)
        label = tk.Label(top, text=title, bg=colors["PANEL"], fg=colors["INK"], font=UI_B, anchor="w")
        label.pack(side="left")
        self._inks.append(label)
        controls = tk.Frame(top, bg=colors["PANEL"])
        controls.pack(side="right")
        self._panels.append(controls)
        hint_label = None
        if hint:
            hint_label = tk.Label(
                block,
                text="",
                bg=colors["PANEL"],
                fg=colors["MUTED"],
                font=UI_S,
                anchor="w",
                justify="left",
                wraplength=320,
            )
            hint_label.pack(fill="x", pady=(3, 8))
            self._panels.append(hint_label)
            self._mutes.append(hint_label)
            self._param_hints.append(hint_label)
        if not last:
            line = tk.Frame(block, bg=colors["LINE"], height=1)
            line.pack(fill="x")
            self._lines.append(line)
        return controls, hint_label

    def _spin(self, parent, var, lo: int, hi: int) -> tk.Spinbox:
        colors = self.palette
        box = tk.Spinbox(
            parent,
            from_=lo,
            to=hi,
            textvariable=var,
            width=5,
            font=UI,
            bg=colors["FIELD"],
            fg=colors["INK"],
            buttonbackground=colors["BAR"],
            relief="flat",
            justify="center",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
            highlightcolor=colors["TEAL"],
            bd=0,
        )
        box.pack(side="left", padx=(8, 0), ipady=2)
        self._fields.append(box)
        return box

    def _switch(self, parent, text: str, command) -> tk.Button:
        button = self._button(parent, text, command)
        button._switch = True
        button.configure(width=3, padx=8, pady=2)
        self._paint_switch(button, text == "开")
        return button

    def _head(self, parent, title: str, meta: str) -> tk.Label:
        colors = self.palette
        bar = tk.Frame(parent, bg=colors["BAR"])
        bar.pack(fill="x")
        self._bars.append(bar)
        stripe_key = "GOLD" if title == "策略" else "TEAL"
        stripe = tk.Frame(bar, bg=colors[stripe_key], width=3)
        stripe.pack(side="left", fill="y")
        self._strips.append((stripe, stripe_key))
        label = tk.Label(bar, text=title, bg=colors["BAR"], fg=colors["INK"], font=UI_B)
        label.pack(side="left", padx=10, pady=6)
        self._bars.append(label)
        self._inks.append(label)
        if meta:
            extra = tk.Label(bar, text=meta, bg=colors["BAR"], fg=colors["MUTED"], font=UI_S)
            extra.pack(side="left")
            self._bars.append(extra)
            self._mutes.append(extra)
        if title.startswith("参数"):
            self._param_label = label
        return label

    def _build_order_panel(self, parent) -> None:
        colors = self.palette
        panel = tk.Frame(parent, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        panel.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        self._panels.append(panel)
        self._outlines.append(panel)
        self.book_title = self._head(panel, "跟单报单", "")
        head = panel.winfo_children()[0]
        self.b_book_switch = self._button(head, "当前持仓", self._toggle_book)
        self.b_book_switch.pack(side="right", padx=(0, 8), pady=3)
        self.b_source_switch = self._button(head, "跟随持仓", self._show_source_book)
        self.b_source_switch.pack(side="right", padx=(0, 6), pady=3)
        self.order_meta = tk.Label(panel, text="全部跟随账户", bg=colors["BAR"], fg=colors["MUTED"], font=UI_S)
        self.order_meta.place(in_=head, relx=1.0, x=-168, rely=0.5, anchor="e")
        self._bars.append(self.order_meta)
        self._mutes.append(self.order_meta)
        hold = tk.Frame(panel, bg=colors["PANEL"])
        hold.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._panels.append(hold)
        columns = (
            "when", "source", "instrument", "side", "offset", "source_lots",
            "copied_lots", "copy_status", "origin", "status", "source_order", "order_id",
        )
        self.order_tree = ttk.Treeview(hold, columns=columns, show="headings", style="Desk.Treeview")
        headings = {
            "when": "时间",
            "source": "跟随账户",
            "instrument": "合约",
            "side": "买卖",
            "offset": "开平",
            "source_lots": "源手",
            "copied_lots": "已跟",
            "copy_status": "跟单",
            "origin": "来源",
            "status": "源状态",
            "source_order": "源报单",
            "order_id": "本账户报单",
        }
        widths = {
            "when": 86, "source": 58, "instrument": 62, "side": 32, "offset": 36,
            "source_lots": 36, "copied_lots": 36, "copy_status": 64, "origin": 36,
            "status": 78, "source_order": 72, "order_id": 72,
        }
        for key in columns:
            self.order_tree.heading(key, text=headings[key])
            self.order_tree.column(key, width=widths[key], minwidth=30, stretch=key in ("copy_status", "status"), anchor="center")
        yscroll = ttk.Scrollbar(hold, command=self.order_tree.yview)
        xscroll = ttk.Scrollbar(hold, orient="horizontal", command=self.order_tree.xview)
        self.order_tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.order_tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        hold.rowconfigure(0, weight=1)
        hold.columnconfigure(0, weight=1)
        self.order_empty = tk.Label(hold, text="还没有跟单报单", bg=colors["PANEL"], fg=colors["MUTED"], font=UI_S)
        self._panels.append(self.order_empty)
        self._mutes.append(self.order_empty)
        pos_columns = ("account", "instrument", "side", "hedge", "day_pnl", "today", "yesterday", "volume", "followed")
        self.pos_tree = ttk.Treeview(hold, columns=pos_columns, show="headings", style="Desk.Treeview")
        pos_headings = {
            "account": "账号",
            "instrument": "合约",
            "side": "买卖",
            "hedge": "投保",
            "day_pnl": "逐日浮盈",
            "today": "今仓",
            "yesterday": "昨仓",
            "volume": "持仓量",
            "followed": "跟随报单",
        }
        pos_widths = {
            "account": 58, "instrument": 72, "side": 36, "hedge": 40, "day_pnl": 72,
            "today": 40, "yesterday": 40, "volume": 48, "followed": 72,
        }
        for key in pos_columns:
            self.pos_tree.heading(key, text=pos_headings[key])
            self.pos_tree.column(key, width=pos_widths[key], minwidth=32, stretch=key in ("day_pnl", "followed"), anchor="center")
        self.pos_tree.grid(row=0, column=0, sticky="nsew")
        self.pos_tree.grid_remove()
        self.pos_empty = tk.Label(hold, text="无持仓", bg=colors["PANEL"], fg=colors["MUTED"], font=UI_S)
        self._panels.append(self.pos_empty)
        self._mutes.append(self.pos_empty)
        src_columns = ("account", "instrument", "side", "hedge", "volume", "today", "yesterday", "follow_status")
        self.src_tree = ttk.Treeview(hold, columns=src_columns, show="headings", style="Desk.Treeview")
        src_headings = {
            "account": "账号",
            "instrument": "合约",
            "side": "买卖",
            "hedge": "投保",
            "volume": "持仓量",
            "today": "今仓",
            "yesterday": "昨仓",
            "follow_status": "跟单状态",
        }
        src_widths = {
            "account": 58, "instrument": 78, "side": 36, "hedge": 40,
            "volume": 48, "today": 40, "yesterday": 40, "follow_status": 88,
        }
        for key in src_columns:
            self.src_tree.heading(key, text=src_headings[key])
            self.src_tree.column(key, width=src_widths[key], minwidth=32, stretch=key in ("instrument", "follow_status"), anchor="center")
        self.src_tree.grid(row=0, column=0, sticky="nsew")
        self.src_tree.grid_remove()
        self.src_empty = tk.Label(hold, text="跟随账户没有持仓", bg=colors["PANEL"], fg=colors["MUTED"], font=UI_S)
        self._panels.append(self.src_empty)
        self._mutes.append(self.src_empty)
        self._book_mode = "orders"
        self._source_positions: list[dict] = []
        self._src_sig = None
        self._source_positions_at = 0.0
        self._order_sig = None
        self._orders: list[dict] = []
        self._pos_sig = None
        self._positions: list[dict] = []
        self._opens: list[dict] = []
        self._follow_at = 0.0
        self._paint_tree_style()

    def _paint_tree_style(self) -> None:
        colors = self.palette
        style = ttk.Style(self)
        style.configure(
            "Desk.Treeview",
            background=colors["FIELD"],
            fieldbackground=colors["FIELD"],
            foreground=colors["INK"],
            rowheight=22,
            font=UI_S,
            bordercolor=colors["LINE"],
        )
        style.configure(
            "Desk.Treeview.Heading",
            background=colors["BAR"],
            foreground=colors["INK"],
            font=UI_S,
            relief="flat",
        )
        style.map("Desk.Treeview", background=[("selected", colors["PICK"])], foreground=[("selected", colors["INK"])])

    def _bind_param_wheel(self, widget) -> None:
        widget.bind("<MouseWheel>", self._param_wheel, add="+")
        for child in widget.winfo_children():
            self._bind_param_wheel(child)

    def _param_body_configured(self, _event=None) -> None:
        self.param_canvas.configure(scrollregion=self.param_canvas.bbox("all"))
        if not hasattr(self, "rules"):
            return
        width = max(220, self.param_canvas.winfo_width() - 56)
        self.rules.configure(wraplength=width)
        self.mirror_rules.configure(wraplength=width)
        hint_width = max(200, self.param_canvas.winfo_width() - 64)
        for hint in self._param_hints:
            hint.configure(wraplength=hint_width)

    def _param_canvas_configured(self, event) -> None:
        self.param_canvas.itemconfigure(self._param_window, width=max(1, event.width - 24))
        self._param_body_configured()

    def _param_wheel(self, event) -> None:
        self.param_canvas.yview_scroll(int(-event.delta / 120), "units")

    def _toggle_book(self) -> None:
        self._book_mode = "orders" if self._book_mode == "positions" else "positions"
        self._paint_book_mode()

    def _show_source_book(self) -> None:
        self._book_mode = "orders" if self._book_mode == "sources" else "sources"
        self._paint_book_mode()

    def _tracked_sources(self) -> list[str]:
        names = []
        for run in self._runs:
            if run.get("strategy") != "mirror":
                continue
            source = str(run.get("source") or "").strip().lower()
            if source and source not in names:
                names.append(source)
        return names

    def _paint_book_mode(self) -> None:
        mode = self._book_mode
        titles = {"orders": "跟单报单", "positions": "当前持仓", "sources": "跟随持仓"}
        self.book_title.configure(text=titles.get(mode, "跟单报单"))
        self.b_book_switch.configure(text="当前持仓" if mode != "positions" else "跟单报单")
        self.b_source_switch.configure(text="跟随持仓" if mode != "sources" else "跟单报单")
        self.order_tree.grid_remove()
        self.pos_tree.grid_remove()
        self.src_tree.grid_remove()
        self.order_empty.place_forget()
        self.pos_empty.place_forget()
        self.src_empty.place_forget()
        if mode == "positions":
            self.pos_tree.grid()
            self._pos_sig = None
            self._pull_desk_positions()
            self._show_positions()
        elif mode == "sources":
            self.src_tree.grid()
            self._src_sig = None
            self._pull_source_positions()
            self._show_source_positions()
        else:
            self.order_tree.grid()
            self._order_sig = None
            self._show_orders(self._orders)

    def _desk(self):
        widget = self.master
        while widget is not None:
            if hasattr(widget, "positions") and hasattr(widget, "_quant_pages"):
                return widget
            widget = getattr(widget, "master", None)
        return None

    def _pull_desk_positions(self) -> None:
        desk = self._desk()
        if desk is None:
            return
        rows = [
            row for row in (getattr(desk, "positions", None) or [])
            if isinstance(row, dict) and str(row.get("account") or "").strip().lower() == self.account
        ]
        if rows:
            self.set_positions(rows)

    def set_positions(self, rows: list[dict]) -> None:
        self._positions = [dict(row) for row in rows if isinstance(row, dict)]
        if getattr(self, "_book_mode", "orders") == "positions":
            self._show_positions()

    def _leg_held(self, instrument: str, side: str, hedge: str) -> bool:
        for pos in self._positions:
            if pos.get("instrument") != instrument or pos.get("side") != side:
                continue
            pos_hedge = pos.get("hedge") or ""
            if hedge and pos_hedge and hedge != pos_hedge:
                continue
            try:
                volume = int(pos.get("volume") or 0)
            except (TypeError, ValueError):
                volume = 0
            if volume > 0:
                return True
        return False

    def _position_follow(self, row: dict) -> str:
        import win_desk

        found = win_desk.opens_for_position(row, self._opens, self._leg_held)
        return "、".join(found)

    def _show_positions(self) -> None:
        if not hasattr(self, "pos_tree"):
            return
        rows = []
        for row in self._positions:
            volume = row.get("volume")
            today = row.get("today") if row.get("today_known") else None
            yesterday = None
            try:
                if today is not None and volume is not None:
                    yesterday = int(volume) - int(today)
            except (TypeError, ValueError):
                yesterday = None
            pnl = row.get("day_pnl")
            rows.append({
                "account": row.get("account") or self.account,
                "instrument": row.get("instrument") or "",
                "side": row.get("side") or "",
                "hedge": row.get("hedge") or "",
                "day_pnl": "" if pnl is None else ("%.2f" % float(pnl)),
                "today": "" if today is None else today,
                "yesterday": "" if yesterday is None else yesterday,
                "volume": "" if volume is None else volume,
                "followed": self._position_follow(row),
            })
        sig = tuple(tuple(item.values()) for item in rows)
        if sig == self._pos_sig:
            return
        self._pos_sig = sig
        self.pos_tree.delete(*self.pos_tree.get_children())
        for item in rows:
            self.pos_tree.insert("", "end", values=(
                item["account"], item["instrument"], item["side"], item["hedge"],
                item["day_pnl"], item["today"], item["yesterday"], item["volume"], item["followed"],
            ))
        if rows:
            self.pos_empty.place_forget()
            names = sorted({item["followed"] for item in rows if item["followed"]})
            self.order_meta.configure(text="%s 笔  ·  %s" % (len(rows), "、".join(names) if names else "跟随报单"))
        else:
            self.pos_empty.place(relx=0.5, rely=0.45, anchor="center")
            self.order_meta.configure(text="当前持仓")

    def _accept_follow(self, payload: dict) -> None:
        import win_desk

        _found, opens = win_desk.parse_follow_payload(payload if isinstance(payload, dict) else {})
        if opens is None:
            return
        self._opens = opens
        if self._book_mode == "positions":
            self._show_positions()
        elif self._book_mode == "sources":
            self._show_source_positions()

    def _pull_source_positions(self) -> None:
        desk = self._desk()
        names = set(self._tracked_sources())
        if desk is None or not names:
            return
        rows = [
            row for row in (getattr(desk, "positions", None) or [])
            if isinstance(row, dict) and str(row.get("account") or "").strip().lower() in names
        ]
        if rows:
            self._source_positions = [dict(row) for row in rows]

    def _source_copied(self, row: dict) -> int:
        import win_desk

        account = str(row.get("account") or "").strip().lower()
        instrument = str(row.get("instrument") or "")
        side = str(row.get("side") or "")
        hedge = str(row.get("hedge") or "")
        copied = 0
        for item in self._opens:
            if str(item.get("account") or "").strip().lower() != account:
                continue
            if str(item.get("dest") or self.account) != self.account:
                continue
            item_hedge = str(item.get("hedge") or "")
            if hedge and item_hedge and hedge != item_hedge:
                continue
            held = str(item.get("instrument") or "")
            try:
                qty = int(item.get("qty") or 0)
            except (TypeError, ValueError):
                qty = 0
            if qty <= 0:
                continue
            if held == instrument and str(item.get("side") or "") == side:
                copied = max(copied, qty)
                continue
            legs = win_desk.combo_legs(held)
            if instrument not in legs:
                continue
            direct = win_desk._leg_side(str(item.get("side") or ""), legs.index(instrument))
            if side == direct:
                copied = max(copied, qty)
        return copied

    def _source_status(self, row: dict) -> str:
        if self._source_copied(row) <= 0:
            return "未跟"
        source = str(row.get("account") or "").strip().lower()
        run = self._run_by_source(source) or {}
        if run.get("multiple_on", source == "rx000"):
            ratio = ratio_of(run)
        else:
            ratio = "1"
        return "已跟 · %s倍" % ratio

    def _show_source_positions(self) -> None:
        if not hasattr(self, "src_tree"):
            return
        rows = []
        ordered = sorted(
            self._source_positions,
            key=lambda row: (str(row.get("account") or ""), str(row.get("instrument") or ""), str(row.get("side") or "")),
        )
        for row in ordered:
            volume = row.get("volume")
            today = row.get("today") if row.get("today_known") else None
            yesterday = None
            try:
                if today is not None and volume is not None:
                    yesterday = int(volume) - int(today)
            except (TypeError, ValueError):
                yesterday = None
            rows.append({
                "account": row.get("account") or "",
                "instrument": row.get("instrument") or "",
                "side": row.get("side") or "",
                "hedge": row.get("hedge") or "",
                "volume": "" if volume is None else volume,
                "today": "" if today is None else today,
                "yesterday": "" if yesterday is None else yesterday,
                "follow_status": self._source_status(row),
            })
        sig = tuple(tuple(item.values()) for item in rows)
        if sig == self._src_sig:
            return
        self._src_sig = sig
        self.src_tree.delete(*self.src_tree.get_children())
        for item in rows:
            self.src_tree.insert("", "end", values=(
                item["account"], item["instrument"], item["side"], item["hedge"],
                item["volume"], item["today"], item["yesterday"], item["follow_status"],
            ))
        if rows:
            self.src_empty.place_forget()
            followed = sum(1 for item in rows if str(item["follow_status"]).startswith("已跟"))
            self.order_meta.configure(text="%s 笔  ·  已跟 %s" % (len(rows), followed))
        else:
            self.src_empty.place(relx=0.5, rely=0.45, anchor="center")
            self.order_meta.configure(text="跟随账户持仓")

    def _show_orders(self, rows: list[dict]) -> None:
        if not hasattr(self, "order_tree"):
            return
        self._orders = list(rows)
        if getattr(self, "_book_mode", "orders") != "orders":
            return
        sig = tuple(
            (
                row.get("when"), row.get("source"), row.get("source_order"), row.get("instrument"),
                row.get("side"), row.get("offset"), row.get("source_lots"), row.get("copied_lots"),
                row.get("status"), row.get("copy_status"), row.get("origin"), row.get("order_id"),
            )
            for row in rows
        )
        if sig == self._order_sig:
            return
        self._order_sig = sig
        self._orders = list(rows)
        self.order_tree.delete(*self.order_tree.get_children())
        for row in rows:
            self.order_tree.insert("", "end", values=(
                row.get("when") or "",
                row.get("source") or "",
                row.get("instrument") or "",
                row.get("side") or "",
                row.get("offset") or "",
                row.get("source_lots") if row.get("source_lots") is not None else "",
                row.get("copied_lots") if row.get("copied_lots") is not None else "",
                row.get("copy_status") or "",
                row.get("origin") or "",
                row.get("status") or "",
                row.get("source_order") or "",
                row.get("order_id") or "",
            ))
        sources = sorted({str(row.get("source") or "") for row in rows if row.get("source")})
        if rows:
            self.order_empty.place_forget()
            self.order_meta.configure(text="%s 笔  ·  %s" % (len(rows), "、".join(sources)))
        else:
            self.order_empty.place(relx=0.5, rely=0.45, anchor="center")
            self.order_meta.configure(text="全部跟随账户")

    def _button(self, parent, text: str, command, primary: bool = False) -> tk.Button:
        colors = self.palette
        button = tk.Button(
            parent,
            text=text,
            command=command,
            bg=colors["TEAL"] if primary else colors["FIELD"],
            fg=colors["BG"] if primary else colors["INK"],
            activebackground=colors["PICK"],
            activeforeground=colors["INK"],
            relief="flat",
            bd=0,
            padx=10,
            pady=2,
            font=UI,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
        )
        button._primary = primary
        button.pack(side="left", padx=(0, 6))
        self._buttons.append(button)
        return button

    def _show_layout(self) -> None:
        self.update_idletasks()

    def _strategy(self) -> dict:
        for row in self._catalog_rows:
            if row.get("id") == "follow":
                return row
        return {"id": "follow", "name": "跟日间信号"}

    def _run(self) -> dict | None:
        for run in self._runs:
            if run.get("strategy") == "follow":
                return run
        return None

    def _run_for(self, kind: str) -> dict | None:
        for run in self._runs:
            if run.get("strategy") == kind:
                return run
        return None

    def _run_by_source(self, source: str) -> dict | None:
        for run in self._runs:
            if run.get("strategy") == "mirror" and (run.get("source") or "rx000") == source:
                return run
        return None

    def _current_source(self) -> str:
        if self.account in _COPY_ACCOUNTS and str(self._selected).startswith("src:"):
            return self._selected.split(":", 1)[1]
        return ""

    def _run_id(self, source: str) -> str:
        if self.account == "rx222" and source == "rx000":
            return "rx222-mirror"
        return "%s-follow-%s" % (self.account, source)

    def _source_hint(self, source: str, run: dict | None) -> str:
        run = run or {}
        tick_on = bool(run.get("ticks_on", source == "rx000"))
        ticks = run.get("ticks_set", run.get("ticks"))
        ticks = 3 if ticks is None else int(ticks)
        delay_on = bool(run.get("delay_on", True))
        delay = run.get("delay_set", run.get("delay"))
        delay = 1 if delay is None else int(delay)
        text = ("价差等 %s 跳" % ticks) if tick_on else "跳数关，市价跟"
        if delay_on:
            return "%s · 延迟 %s 秒" % (text, delay)
        return "%s · 延迟关" % text

    def _copy_kind(self, kind: str) -> bool:
        return kind in ("account", "mirror") or str(kind).startswith("src:")

    def _list_key(self, kind: str) -> str:
        if str(kind).startswith("draft:") or self._copy_kind(kind) or kind == "src:rx000":
            return "account"
        return "follow"

    def _open_blank(self) -> dict | None:
        selected = self._selected
        for row in self._blank_follows:
            if row["id"] == selected and not row.get("source"):
                return row
        return None

    def _settle_blanks(self) -> None:
        kept = []
        for row in self._blank_follows:
            source = row.get("source") or ""
            if source and self._run_by_source(source):
                continue
            kept.append(row)
        self._blank_follows = kept

    def _blank_runs(self) -> list[dict]:
        rows = []
        for row in self._blank_follows:
            source = row.get("source") or ""
            rows.append({
                "id": row["id"],
                "strategy": "mirror",
                "source": source,
                "status": "standby",
                "draft": True,
                "message": "正在加上 %s" % source if source else "在参数里选账户",
            })
        return rows

    def _account_status(self) -> str:
        rank = {"running": 0, "paused": 1, "error": 2}
        best = ""
        score = 9
        for source in self._follow_sources():
            status = (self._run_by_source(source) or {}).get("status") or ""
            if not status:
                continue
            order = rank.get(status, 3)
            if order < score:
                best, score = status, order
        return best

    def _ensure_source(self) -> str:
        """Stay on the account already open, otherwise the first one that is running."""
        current = self._current_source()
        if current and current not in _NOT_FOLLOWED and (
            self._run_by_source(current) or current in self._pending_sources
        ):
            return "src:" + current
        for source in self._follow_sources():
            run = self._run_by_source(source)
            if run and run.get("status") == "running":
                return "src:" + source
        fallback = self._fallback_source()
        return fallback if str(fallback).startswith("src:") else "account"

    def _item_status(self, item: dict) -> str:
        if item.get("id") == "account":
            return self._account_status()
        if str(item["id"]).startswith("src:"):
            found = self._run_by_source(item["id"].split(":", 1)[1])
        else:
            found = self._run_for(item["id"])
        return (found or {}).get("status") or ""

    def _list_items(self) -> list[dict]:
        items = []
        if self.account in _COPY_ACCOUNTS:
            items.append({
                "id": "account",
                "name": "跟账户",
                "hint": "拖到右边，要几张拖几张",
            })
        follow = self._strategy()
        items.append({"id": "follow", "name": follow["name"], "hint": "夜盘对冲  ·  右键可改名"})

        def rank(item: dict) -> int:
            status = self._item_status(item)
            if status == "running":
                return 0
            if status == "paused":
                return 1
            if status:
                return 2
            return 3

        items.sort(key=rank)
        return items

    def _render(self) -> None:
        strategy = self._strategy()
        items = self._list_items()
        running_ids = tuple(item["id"] for item in items if self._item_status(item) == "running")
        for name in list(self._pending_sources):
            if self._run_by_source(name):
                self._pending_sources.discard(name)
        self._settle_blanks()
        blank = None if self.account not in _COPY_ACCOUNTS else self._open_blank()
        selected_key = "account" if blank else self._list_key(self._selected)
        if self.account not in _COPY_ACCOUNTS:
            selected_key = "follow"
        elif blank:
            pass
        elif not self._user_picked and items:
            selected_key = running_ids[0] if running_ids else items[0]["id"]
        elif running_ids and running_ids != self._running_ids and selected_key not in running_ids:
            selected_key = running_ids[0]
        self._running_ids = running_ids
        if blank:
            kind = blank["id"]
        elif selected_key == "account":
            if not (str(self._selected).startswith("src:") and account_name(self._selected.split(":", 1)[1]) not in _NOT_FOLLOWED):
                self._selected = self._ensure_source()
            kind = self._selected if str(self._selected).startswith("src:") else "account"
        else:
            kind = "follow"
        self._selected = kind
        if str(kind).startswith("draft:"):
            self._param_label.configure(text="参数  ·  跟账户")
        elif kind == "account" or str(kind).startswith("src:"):
            source = kind.split(":", 1)[1] if str(kind).startswith("src:") else ""
            label = "参数  ·  跟账户  ·  %s" % source if source else "参数  ·  跟账户"
            self._param_label.configure(text=label)
        else:
            self._param_label.configure(text="参数  ·  %s" % strategy["name"])
        self._show_form(kind)
        strat_sig = (
            tuple((item["id"], item["name"], item["hint"]) for item in items),
            kind,
            self.palette["PANEL"],
        )
        if strat_sig != self._strategy_sig:
            self._strategy_sig = strat_sig
            self._fill_strategies(items, kind)
        runs = [run for run in self._runs if (self.account in _COPY_ACCOUNTS or run.get("strategy") != "mirror") and not (run.get("strategy") == "mirror" and (run.get("source") or "rx000") == "rx000")]
        if self.account in _COPY_ACCOUNTS:
            runs.extend(self._blank_runs())
        if str(kind).startswith("draft:"):
            selected = {"draft": True, "id": kind, "strategy": "mirror", "status": "standby"}
            self._sync_blank()
        elif kind.startswith("src:"):
            selected = self._run_by_source(kind.split(":", 1)[1]) or {"source": kind.split(":", 1)[1]}
            self._sync_source(selected)
        elif kind == "account":
            selected = None
        else:
            selected = self._run()
            self._sync_signal_scale(selected)
        payload = {"runs": runs, "kind": kind, "name": strategy["name"]}
        run_sig = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        theme = self.palette["PANEL"]
        if (run_sig, theme) != self._run_sig:
            self._run_sig = (run_sig, theme)
            self._fill_runs(runs, kind, strategy["name"])
        self._paint_actions(selected)
        self._paint_emergency()
        self._paint_log(selected)

    def _show_form(self, kind: str) -> None:
        if str(kind).startswith("draft:") or str(kind).startswith("src:") or kind == "account":
            if self.signal_form.winfo_manager():
                self.signal_form.pack_forget()
            if not self.mirror_form.winfo_manager():
                self.mirror_form.pack(fill="x", before=self.log_hold)
            return
        if self.mirror_form.winfo_manager():
            self.mirror_form.pack_forget()
        if not self.signal_form.winfo_manager():
            self.signal_form.pack(fill="x", before=self.log_hold)

    def _choose(self, kind: str) -> None:
        self._user_picked = True
        if str(kind).startswith("draft:"):
            row = next((item for item in self._blank_follows if item["id"] == kind), None)
            if row is None:
                return
            if row.get("source"):
                kind = "src:" + row["source"]
        elif self.account in _COPY_ACCOUNTS and kind in ("account", "mirror", "src:rx000"):
            kind = self._ensure_source()
        elif self.account in _COPY_ACCOUNTS and str(kind).startswith("src:"):
            name = account_name(str(kind).split(":", 1)[1])
            kind = ("src:" + name) if name and name not in _NOT_FOLLOWED else "follow"
        else:
            kind = "follow"
        if kind == self._selected:
            return
        self._stash_draft()
        self._selected = kind
        self._multiple_dirty = False
        self._ticks_dirty = False
        self._delay_dirty = False
        self._sp_delay_dirty = False
        self._apply_draft()
        self._strategy_sig = None
        self._run_sig = None
        self._render()

    def _set_var(self, var: tk.StringVar, value: str) -> None:
        self._suspend = True
        try:
            if var.get() != value:
                var.set(value)
        finally:
            self._suspend = False

    def _stash_draft(self) -> None:
        source = self._current_source()
        if not source:
            return
        self._draft[source] = {
            "multiple": self.multiple_var.get() if self._multiple_dirty else None,
            "ticks": self.ticks_var.get() if self._ticks_dirty else None,
            "delay": self.delay_var.get() if self._delay_dirty else None,
            "sp_delay": self.sp_delay_var.get() if self._sp_delay_dirty else None,
        }

    def _apply_draft(self) -> None:
        draft = self._draft.get(self._current_source()) or {}
        if draft.get("multiple") is not None:
            self._set_var(self.multiple_var, draft["multiple"])
            self._multiple_dirty = True
        if draft.get("ticks") is not None:
            self._set_var(self.ticks_var, draft["ticks"])
            self._ticks_dirty = True
        if draft.get("delay") is not None:
            self._set_var(self.delay_var, draft["delay"])
            self._delay_dirty = True
        if draft.get("sp_delay") is not None:
            self._set_var(self.sp_delay_var, draft["sp_delay"])
            self._sp_delay_dirty = True

    def _paint_switch(self, button: tk.Button, on: bool) -> None:
        colors = self.palette
        button._switch = True
        button.configure(
            text="开" if on else "关",
            bg=colors["TEAL"] if on else colors["HEAD"],
            fg=colors["BG"] if on else colors["MUTED"],
            activebackground=colors["TEAL"] if on else colors["PICK"],
            activeforeground=colors["BG"] if on else colors["INK"],
            highlightbackground=colors["TEAL"] if on else colors["LINE"],
            highlightthickness=1,
        )

    def set_accounts(self, names: list[str]) -> None:
        cleaned = []
        seen = set()
        for raw in names:
            name = account_name(raw)
            if not name or name in seen:
                continue
            seen.add(name)
            cleaned.append(name)
        cleaned.sort()
        packed = tuple(cleaned)
        if packed == self._desk_accounts:
            return
        self._desk_accounts = packed
        self._choice_sig = None
        if getattr(self, "_source_pop", None) is not None:
            self._refill_source_list()

    def _follow_sources(self) -> list[str]:
        found = []
        if self.account not in _COPY_ACCOUNTS:
            return found
        for run in self._runs:
            if run.get("strategy") != "mirror":
                continue
            name = account_name(run.get("source") or "")
            if name and name not in _NOT_FOLLOWED and name not in found:
                found.append(name)
        for name in sorted(self._pending_sources):
            if name not in found:
                found.append(name)
        return found

    def _fallback_source(self) -> str:
        sources = self._follow_sources()
        return ("src:" + sources[0]) if sources else "follow"

    def _account_choices(self) -> list[str]:
        names = []
        for raw in list(self._desk_accounts) + self._follow_sources():
            name = account_name(raw)
            if name and name not in _NOT_FOLLOWED and name not in names:
                names.append(name)
        names.sort()
        return names

    def _paint_source_box(self) -> None:
        return

    def _open_source_menu(self) -> None:
        # Post after this click finishes. Opening inside the click makes
        # Windows treat the mouse-up as a click outside, and the list vanishes.
        if getattr(self, "_source_pop", None) is not None:
            self._close_source_menu()
            return
        self.after_idle(self._show_source_menu)

    def _show_source_menu(self) -> None:
        if getattr(self, "_source_pop", None) is not None or not self.winfo_exists():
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
        self._source_pop = pop
        shell = tk.Frame(pop, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        shell.pack(fill="both", expand=True)
        self._source_filter = tk.Entry(
            shell,
            font=UI,
            bg=colors["FIELD"],
            fg=colors["INK"],
            insertbackground=colors["TEAL"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
            highlightcolor=colors["TEAL"],
        )
        self._source_filter.pack(fill="x", padx=6, pady=(6, 4))
        row = tk.Frame(shell, bg=colors["PANEL"])
        row.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self._source_list = tk.Listbox(
            row,
            font=UI,
            bg=colors["FIELD"],
            fg=colors["INK"],
            selectbackground=colors["PICK"],
            selectforeground=colors["INK"],
            relief="flat",
            highlightthickness=0,
            activestyle="none",
            height=12,
            width=16,
            exportselection=False,
        )
        scroll = ttk.Scrollbar(row, command=self._source_list.yview)
        self._source_list.configure(yscrollcommand=scroll.set)
        self._source_list.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._source_filter.bind("<KeyRelease>", self._refill_source_list)
        self._source_filter.bind("<Down>", self._source_list_down)
        self._source_filter.bind("<Return>", self._pick_source_row)
        self._source_filter.bind("<Escape>", lambda _event: self._close_source_menu())
        self._source_filter.bind("<MouseWheel>", self._source_wheel)
        self._source_list.bind("<Escape>", lambda _event: self._close_source_menu())
        self._source_list.bind("<Return>", self._pick_source_row)
        self._source_list.bind("<ButtonRelease-1>", self._pick_source_row)
        self._source_list.bind("<MouseWheel>", self._source_wheel)
        self._refill_source_list()
        button = self.source_button
        x = button.winfo_rootx()
        y = button.winfo_rooty() + button.winfo_height()
        pop.update_idletasks()
        width = max(button.winfo_width(), 180)
        height = min(pop.winfo_reqheight(), 280)
        if y + height > pop.winfo_screenheight() - 8:
            y = max(0, button.winfo_rooty() - height)
        pop.geometry("%dx%d+%d+%d" % (width, height, x, y))
        pop.deiconify()
        self._source_filter.focus_set()
        self._source_click = self.winfo_toplevel().bind("<Button-1>", self._source_outside, add="+")

    def _source_wheel(self, event) -> str:
        box = getattr(self, "_source_list", None)
        if box is not None:
            step = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
            box.yview_scroll(step, "units")
        return "break"

    def _source_list_down(self, _event=None):
        if self._source_shown:
            self._source_list.focus_set()
            self._source_list.selection_clear(0, "end")
            self._source_list.selection_set(0)
            self._source_list.activate(0)
        return "break"

    def _refill_source_list(self, _event=None):
        box = getattr(self, "_source_list", None)
        field = getattr(self, "_source_filter", None)
        if box is None or field is None:
            return
        names = filter_accounts(self._account_choices(), field.get())
        box.delete(0, "end")
        for name in names:
            box.insert("end", name)
        self._source_shown = names
        current = account_name(self._current_source())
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

    def _pick_source_row(self, event=None):
        box = getattr(self, "_source_list", None)
        if box is None:
            return "break"
        if event is not None and getattr(event, "widget", None) is box:
            box.selection_clear(0, "end")
            box.selection_set(box.nearest(event.y))
        names = list(self._source_shown)
        picked = box.curselection()
        if picked and picked[0] < len(names):
            name = names[picked[0]]
        elif len(names) == 1:
            name = names[0]
        else:
            return "break"
        self._close_source_menu()
        self.source_var.set(name)
        self._commit_source()
        return "break"

    def _source_outside(self, event) -> None:
        pop = getattr(self, "_source_pop", None)
        if pop is None:
            return
        path = str(event.widget)
        pop_path = str(pop)
        if path == pop_path or path.startswith(pop_path + "."):
            return
        if hasattr(self, "source_button") and self._inside(self.source_button, event.x_root, event.y_root):
            return
        self._close_source_menu()

    def _close_source_menu(self) -> None:
        click = getattr(self, "_source_click", None)
        self._source_click = None
        if click:
            try:
                self.winfo_toplevel().unbind("<Button-1>", click)
            except tk.TclError:
                pass
        pop = getattr(self, "_source_pop", None)
        self._source_pop = None
        self._source_list = None
        self._source_filter = None
        if pop is not None:
            try:
                pop.destroy()
            except tk.TclError:
                pass

    def _cancel_source_edit(self, _event=None):
        self._close_source_menu()
        self._paint_account(self._current_source())
        return "break"

    def _commit_source(self, _event=None):
        if self.account not in _COPY_ACCOUNTS:
            return "break"
        typed = self.source_var.get().strip().lower()
        choices = self._account_choices()
        name = account_name(typed)
        if not name:
            matches = filter_accounts(choices, typed)
            if len(matches) == 1:
                name = matches[0]
        if not name or name in _NOT_FOLLOWED:
            if name in _NOT_FOLLOWED:
                self._set_notice("%s 不跟 %s" % (self.account, name))
            else:
                self._set_notice("从下拉里选一个账户")
            self._cancel_source_edit()
            return "break"
        if choices and name not in choices:
            self._set_notice("没有这个账户")
            self._cancel_source_edit()
            return "break"
        known = self._run_by_source(name) is not None or name in self._pending_sources
        binding = self._selected if str(self._selected).startswith("draft:") else ""
        if known and binding:
            self._set_notice("%s 已经在运行区。这张再选一个别的账户。" % name)
            self._cancel_source_edit()
            return "break"
        if not known:
            agreed = messagebox.askokcancel(
                "跟单账户",
                "%s 会跟 %s。\n只跟这之后的新成交，已经在簿上的单不跟。\n市价，1 手对 1 手。\n\n确认交给交易服务器？" % (self.account, name),
                parent=self.winfo_toplevel(),
            )
            if not agreed:
                self._cancel_source_edit()
                return "break"
            self._pending_sources.add(name)
            self._jobs.put(("add-source", name))
            for row in self._blank_follows:
                if row["id"] == binding:
                    row["source"] = name
        self._choice_sig = None
        self._choose("src:" + name)
        self.source_var.set(name)
        self._paint_account(name)
        return "break"

    def _paint_account(self, source: str) -> None:
        if getattr(self, "_source_pop", None) is not None:
            return
        name = account_name(source)
        if name and self.source_var.get() != name:
            self.source_var.set(name)
        label = ("%s  ▾" % name) if name else "选择账户  ▾"
        if hasattr(self, "source_button") and self.source_button.cget("text") != label:
            self.source_button.configure(text=label)

    def _paint_rules(self, source: str) -> None:
        if not source:
            self.mirror_rules.configure(
                text="这一张还没选账户。上面选出要跟的账户后，%s 才开始跟它的新成交。左边的跟账户可以再拖，每拖一次多一张。" % self.account
            )
            return
        if source == "rx000":
            text = (
                "在服务器上跟 rx000，不在这台电脑上下单。启动时已经在簿上的单不跟。"
                "倍数开着才按倍数。倍数可选 1/3、1/2，或 1 到 10。分数倍开仓向下取整，平仓按少开多平。"
                "跳数开着，单腿开仓才被动让这些跳，价差单才等同样的跳数有利再一起下。"
                "开关关着时按 1 手对 1 手，并且不让跳。上面选择要看哪一个账户。"
                "启动时已经在簿上的单不跟。要补这些单，点补录，只补这一次。"
                "已经跟出的单不因改开关而改量改价。rx000 的开关马上作用在正在跑的跟单上。"
                "跟SP单和SP延迟会记下。rx000 这一路仍按价差规则，不看这两个开关。"
            )
        else:
            text = (
                "在服务器上跟 %s，不在这台电脑上下单。这一路按市价复制新单。"
                "启动前已经在簿上的单不跟。要补这些单，点补录，只补这一次。"
                "跳数开关和暂停写在服务器上，重新启动跟单之后才改。"
                "倍数可选 1/3、1/2，或 1 到 10。分数倍开仓向下取整，平仓按少开多平向上取整，且不超过已开手数。"
                "倍数会记下。延迟下单开着时，成交看到后再等这几秒才下。改秒数要重新启动跟单才换。"
                "跟SP单开着才复制套利单。SP延迟关着时，套利单看到成交马上跟。这两个开关重新启动跟单之后才改。"
                % source
            )
        self.mirror_rules.configure(text=text)

    def _refresh_hints(self, source: str) -> None:
        if not hasattr(self, "b_delay_on") or not hasattr(self, "backfill_hint"):
            return
        if not source:
            self.mirror_hint.configure(text="先选账户，再设倍数")
            self.ticks_hint.configure(text="先选账户，再设跳数")
            self.delay_hint.configure(text="先选账户，再设延迟")
            self.sp_hint.configure(text="先选账户，再设是否跟SP")
            self.sp_delay_hint.configure(text="先选账户，再设SP延迟")
            self.backfill_hint.configure(text="先选账户，再补录")
            return
        mult_on = self.b_multiple_on.cget("text") == "开"
        tick_on = self.b_ticks_on.cget("text") == "开"
        multiple = parse_ratio(self.multiple_var.get()) or "1"
        try:
            ticks = int(float(self.ticks_var.get()))
        except (TypeError, ValueError):
            ticks = 3
        if ticks < 0:
            ticks = 0
        if mult_on:
            self.mirror_hint.configure(text=self._ratio_hint(source, multiple))
        else:
            self.mirror_hint.configure(text="倍数关着：%s 下 1 手，本账户下 1 手" % source)
        if tick_on:
            self.ticks_hint.configure(text="单腿被动 %s 跳；价差有利 %s 跳才一起下" % (ticks, ticks))
        else:
            self.ticks_hint.configure(text="跳数关着：不按跳数让价")
        delay_on = self.b_delay_on.cget("text") == "开"
        try:
            delay = int(float(self.delay_var.get()))
        except (TypeError, ValueError):
            delay = 1
        if delay < 0:
            delay = 0
        if delay_on:
            self.delay_hint.configure(text="成交看到后等 %s 秒再下" % delay)
        else:
            self.delay_hint.configure(text="延迟关着：看到成交马上跟")
        sp_on = self.b_sp_on.cget("text") == "开"
        if sp_on:
            self.sp_hint.configure(text="套利单一并跟")
        else:
            self.sp_hint.configure(text="不跟套利单")
        sp_delay_on = self.b_sp_delay_on.cget("text") == "开"
        try:
            sp_delay = int(float(self.sp_delay_var.get()))
        except (TypeError, ValueError):
            sp_delay = 1
        if sp_delay < 0:
            sp_delay = 0
        if not sp_on:
            self.sp_delay_hint.configure(text="不跟套利单，延迟用不上")
        elif sp_delay_on:
            self.sp_delay_hint.configure(text="套利单成交看到后等 %s 秒再下" % sp_delay)
        else:
            self.sp_delay_hint.configure(text="SP延迟关着：套利单看到成交马上跟")
        seq = 0
        run = self._run_by_source(source) if source and hasattr(self, "_run_by_source") else None
        if isinstance(run, dict):
            try:
                seq = int(run.get("backfill_seq") or 0)
            except (TypeError, ValueError):
                seq = 0
        if seq:
            self.backfill_hint.configure(text="已记下 %s 次补录。再点一次会先确认，确认后只再补一次。" % seq)
        else:
            self.backfill_hint.configure(text="点一次会先弹出确认。确认后才补这一次，会直接开仓。")

    def _ratio_hint(self, source: str, ratio: str) -> str:
        if ratio in ("1/2", "1/3"):
            opened = 1 if ratio == "1/2" else 1
            return (
                "%s 按 %s 跟。开仓向下取整，平仓按少开多平向上取整，且不超过已开手数。"
                "例如跟踪账户开 3 手，本账户开 %s 手；平仓时最多平已开的手数。"
                % (source, ratio, opened)
            )
        return "%s 下 1 手，本账户下 %s 手" % (source, ratio)

    def _sync_blank(self) -> None:
        if not hasattr(self, "b_multiple_on"):
            return
        self._paint_account("")
        self._paint_rules("")
        self._paint_switch(self.b_multiple_on, False)
        self._paint_switch(self.b_ticks_on, False)
        self._paint_switch(self.b_delay_on, True)
        self._paint_switch(self.b_sp_on, True)
        self._paint_switch(self.b_sp_delay_on, False)
        if not self._multiple_dirty:
            self._set_var(self.multiple_var, "1")
        if not self._ticks_dirty:
            self._set_var(self.ticks_var, "3")
        if not self._delay_dirty:
            self._set_var(self.delay_var, "1")
        if not self._sp_delay_dirty:
            self._set_var(self.sp_delay_var, "1")
        self._refresh_hints("")

    def _sync_source(self, run: dict) -> None:
        if not hasattr(self, "b_multiple_on"):
            return
        source = run.get("source") or self._current_source() or "rx000"
        self._paint_account(source)
        self._paint_rules(source)
        self._paint_switch(self.b_multiple_on, bool(run.get("multiple_on", source == "rx000")))
        self._paint_switch(self.b_ticks_on, bool(run.get("ticks_on", source == "rx000")))
        self._paint_switch(self.b_delay_on, bool(run.get("delay_on", True)))
        self._paint_switch(self.b_sp_on, bool(run.get("sp_on", True)))
        self._paint_switch(self.b_sp_delay_on, bool(run.get("sp_delay_on", False)))
        if not self._multiple_dirty:
            self._set_var(self.multiple_var, ratio_of(run))
        if not self._ticks_dirty:
            number = run.get("ticks_set", run.get("ticks"))
            number = 3 if number is None else int(number)
            self._set_var(self.ticks_var, str(number))
        if not self._delay_dirty:
            number = run.get("delay_set", run.get("delay"))
            number = 1 if number is None else int(number)
            self._set_var(self.delay_var, str(number))
        if not self._sp_delay_dirty:
            number = run.get("sp_delay_set", run.get("sp_delay"))
            number = 1 if number is None else int(number)
            self._set_var(self.sp_delay_var, str(number))
        self._refresh_hints(source)

    def _mark_multiple(self, *_args) -> None:
        if getattr(self, "_suspend", False) or not hasattr(self, "mirror_hint"):
            return
        self._multiple_dirty = True
        self._refresh_hints(self._current_source() or "rx000")

    def _apply_multiple(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        number = parse_ratio(self.multiple_var.get())
        if not number:
            self._set_notice("倍数可选 1/3、1/2，或 1 到 10 的整数")
            return
        self._jobs.put(("multiple", source, number))

    def _apply_backfill(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        if not self._confirm_backfill(source):
            return
        self._jobs.put(("backfill", source))

    def _confirm_backfill(self, source: str) -> bool:
        if getattr(self, "_backfill_dialog", None) is not None:
            try:
                self._backfill_dialog.lift()
                self._backfill_dialog.focus_force()
            except tk.TclError:
                self._backfill_dialog = None
            else:
                return False
        colors = self.palette
        parent = self.winfo_toplevel()
        dialog = tk.Toplevel(parent)
        self._backfill_dialog = dialog
        dialog.title("确认补录")
        dialog.configure(bg=colors["PANEL"])
        dialog.resizable(False, False)
        dialog.transient(parent)
        result = {"ok": False}

        head = tk.Frame(dialog, bg=colors["BAR"])
        head.pack(fill="x")
        stripe = tk.Frame(head, bg=colors["UP"], width=3)
        stripe.pack(side="left", fill="y")
        tk.Label(head, text="确认补录", bg=colors["BAR"], fg=colors["INK"], font=UI_B).pack(side="left", padx=12, pady=10)

        body = tk.Frame(dialog, bg=colors["PANEL"])
        body.pack(fill="both", expand=True, padx=18, pady=(14, 8))
        tk.Label(
            body,
            text="%s 将按 %s 当前持仓补一次。" % (self.account, source),
            bg=colors["PANEL"],
            fg=colors["INK"],
            font=UI_B,
            anchor="w",
            justify="left",
            wraplength=360,
        ).pack(fill="x")
        tk.Label(
            body,
            text="确认后会直接开仓，把启动前已经在簿上、还没跟上的仓位补上。\n只补这一次。点取消不会下单。",
            bg=colors["PANEL"],
            fg=colors["UP"],
            font=UI,
            anchor="w",
            justify="left",
            wraplength=360,
        ).pack(fill="x", pady=(8, 0))

        buttons = tk.Frame(dialog, bg=colors["PANEL"])
        buttons.pack(fill="x", padx=18, pady=(8, 16))

        def close(ok: bool) -> None:
            result["ok"] = ok
            self._backfill_dialog = None
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        cancel = tk.Button(
            buttons,
            text="取消",
            command=lambda: close(False),
            bg=colors["FIELD"],
            fg=colors["INK"],
            activebackground=colors["PICK"],
            activeforeground=colors["INK"],
            relief="flat",
            bd=0,
            padx=14,
            pady=4,
            font=UI,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
        )
        cancel.pack(side="right")
        confirm = tk.Button(
            buttons,
            text="确认补录",
            command=lambda: close(True),
            bg=colors["UP"],
            fg="#ffffff",
            activebackground=colors["UP"],
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            padx=14,
            pady=4,
            font=UI,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=colors["UP"],
        )
        confirm.pack(side="right", padx=(0, 8))

        dialog.protocol("WM_DELETE_WINDOW", lambda: close(False))
        for widget in (dialog, cancel, confirm):
            widget.bind("<Escape>", lambda _event: close(False))
            widget.bind("<Return>", lambda _event: close(False))
        dialog.update_idletasks()
        width = max(dialog.winfo_reqwidth(), 400)
        height = dialog.winfo_reqheight()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 3)
        dialog.geometry("%dx%d+%d+%d" % (width, height, x, y))
        dialog.grab_set()
        dialog.lift()
        cancel.focus_set()
        parent.wait_window(dialog)
        self._backfill_dialog = None
        return bool(result["ok"])

    def _saved_signal_scale(self, run=None) -> int:
        if run is None:
            run = self._run()
        account = (run or {}).get("account") or self.account
        raw = None if not run else run.get("signal_scale")
        if raw is None:
            raw = 4 if account == "rx000" else 1
        try:
            number = int(raw)
        except (TypeError, ValueError):
            number = 1
        if number < 1:
            return 1
        if number > 10:
            return 10
        return number

    def _box_signal_scale(self) -> int:
        try:
            number = int(float(self.signal_scale_var.get()))
        except (TypeError, ValueError):
            return self._saved_signal_scale()
        if number < 1:
            return 1
        if number > 10:
            return 10
        return number

    def _paint_signal_scale(self, run=None) -> None:
        if not hasattr(self, "signal_scale_hint"):
            return
        saved = self._saved_signal_scale(run)
        typed = self._box_signal_scale()
        if self._signal_scale_dirty and typed != saved:
            text = "框里是 %s，还没应用。当前按 %s：信号 1 手，本账户下 %s 手。" % (typed, saved, saved)
            color = self.palette["GOLD"]
        else:
            text = "信号 1 手，本账户下 %s 手。已经收下的这组不改手数。" % saved
            color = self.palette["MUTED"]
        self.signal_scale_hint.configure(text=text, fg=color)

    def _sync_signal_scale(self, run) -> None:
        if not hasattr(self, "signal_scale_var"):
            return
        if not self._signal_scale_dirty:
            self._set_var(self.signal_scale_var, str(self._saved_signal_scale(run)))
        self._paint_signal_scale(run)

    def _mark_signal_scale(self, *_args) -> None:
        if getattr(self, "_suspend", False) or not hasattr(self, "signal_scale_hint"):
            return
        self._signal_scale_dirty = True
        self._paint_signal_scale()

    def _apply_signal_scale(self) -> None:
        try:
            number = int(float(self.signal_scale_var.get()))
        except (TypeError, ValueError):
            self._set_notice("倍数要是 1 到 10 的整数")
            return
        if number < 1 or number > 10:
            self._set_notice("倍数要是 1 到 10 的整数")
            return
        if self._run() is None:
            self._set_notice("先把策略拖到右上角的运行区")
            return
        self._jobs.put(("signal-scale", number))

    def _accept_signal_scale(self, payload: dict) -> None:
        value = payload.get("value")
        self._signal_scale_dirty = False
        self._set_var(self.signal_scale_var, str(value))
        self._signal_scale_dirty = False
        self._paint_signal_scale(payload.get("run"))
        self._set_notice("倍数已改为 %s。信号 1 手，本账户下 %s 手。已经收下的这组不改手数。" % (value, value))
        if self._parsed:
            self._show_preview(self._parsed)

    def _mark_ticks(self, *_args) -> None:
        if getattr(self, "_suspend", False) or not hasattr(self, "ticks_hint"):
            return
        self._ticks_dirty = True
        self._refresh_hints(self._current_source() or "rx000")

    def _apply_ticks(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        try:
            number = int(float(self.ticks_var.get()))
        except (TypeError, ValueError):
            self._set_notice("跳数要是 0 到 10 的整数")
            return
        if number < 0 or number > 10:
            self._set_notice("跳数要是 0 到 10 的整数")
            return
        self._jobs.put(("ticks", source, number))

    def _toggle_multiple(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        turning_on = self.b_multiple_on.cget("text") != "开"
        self._paint_switch(self.b_multiple_on, turning_on)
        self._refresh_hints(source)
        self._jobs.put(("switch", source, "multiple", turning_on))

    def _toggle_ticks(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        turning_on = self.b_ticks_on.cget("text") != "开"
        self._paint_switch(self.b_ticks_on, turning_on)
        self._refresh_hints(source)
        self._jobs.put(("switch", source, "ticks", turning_on))

    def _mark_delay(self, *_args) -> None:
        if getattr(self, "_suspend", False) or not hasattr(self, "delay_hint"):
            return
        self._delay_dirty = True
        self._refresh_hints(self._current_source() or "rx000")

    def _apply_delay(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        try:
            number = int(float(self.delay_var.get()))
        except (TypeError, ValueError):
            self._set_notice("延迟要是 0 到 30 的整数秒")
            return
        if number < 0 or number > 30:
            self._set_notice("延迟要是 0 到 30 的整数秒")
            return
        self._jobs.put(("delay", source, number))

    def _toggle_delay(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        turning_on = self.b_delay_on.cget("text") != "开"
        self._paint_switch(self.b_delay_on, turning_on)
        self._refresh_hints(source)
        self._jobs.put(("switch", source, "delay", turning_on))

    def _mark_sp_delay(self, *_args) -> None:
        if getattr(self, "_suspend", False) or not hasattr(self, "sp_delay_hint"):
            return
        self._sp_delay_dirty = True
        self._refresh_hints(self._current_source() or "rx000")

    def _apply_sp_delay(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        try:
            number = int(float(self.sp_delay_var.get()))
        except (TypeError, ValueError):
            self._set_notice("延迟要是 0 到 30 的整数秒")
            return
        if number < 0 or number > 30:
            self._set_notice("延迟要是 0 到 30 的整数秒")
            return
        self._jobs.put(("sp-delay", source, number))

    def _toggle_sp(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        turning_on = self.b_sp_on.cget("text") != "开"
        self._paint_switch(self.b_sp_on, turning_on)
        self._refresh_hints(source)
        self._jobs.put(("switch", source, "sp", turning_on))

    def _toggle_sp_delay(self) -> None:
        source = self._current_source()
        if not source:
            self._set_notice("先选要跟的账户")
            return
        turning_on = self.b_sp_delay_on.cget("text") != "开"
        self._paint_switch(self.b_sp_delay_on, turning_on)
        self._refresh_hints(source)
        self._jobs.put(("switch", source, "sp_delay", turning_on))

    def _fill_strategies(self, items: list[dict], selected: str) -> None:
        colors = self.palette
        for child in self.strategy_box.winfo_children():
            child.destroy()
        for item in items:
            picked = item["id"] == selected or (
                item["id"] == "account" and (str(selected).startswith("src:") or str(selected).startswith("draft:"))
            )
            card = tk.Frame(
                self.strategy_box,
                bg=colors["FIELD"],
                highlightthickness=2 if picked else 1,
                highlightbackground=colors["TEAL"] if picked else colors["LINE"],
                cursor="hand2",
            )
            card.pack(fill="x", pady=(0, 6))
            name = tk.Label(card, text=item["name"], bg=colors["FIELD"], fg=colors["INK"], font=UI_B, anchor="w")
            name.pack(fill="x", padx=10, pady=(8, 0))
            hint = tk.Label(card, text=item["hint"], bg=colors["FIELD"], fg=colors["MUTED"], font=UI_S, anchor="w")
            hint.pack(fill="x", padx=10, pady=(0, 8))
            for widget in (card, name, hint):
                widget.bind("<ButtonPress-1>", lambda event, row=item: self._press(event, row))
                widget.bind("<Double-Button-1>", lambda _event, row=item: self._drop(row))
                if item["id"] == "follow":
                    widget.bind("<Button-3>", lambda event, row=item: self._rename_menu(event, row))

    def _fill_runs(self, runs: list[dict], kind: str, follow_name: str) -> None:
        colors = self.palette
        self._run_cards = []
        self._run_layout = None
        for child in self.run_body.winfo_children():
            child.destroy()
        if not runs:
            empty = tk.Label(
                self.run_body,
                text="把左侧的策略拖到这里\n这一账户才会跑它",
                bg=colors["PANEL"],
                fg=colors["MUTED"],
                font=UI,
                justify="center",
            )
            empty.pack(expand=True)
            return
        wrap = RUN_CARD_W - 20
        for run in runs:
            draft = bool(run.get("draft"))
            mirror = run.get("strategy") == "mirror" and not draft
            source = run.get("source") or ("" if draft else "rx000")
            if draft:
                title = ("跟账户  ·  %s" % source) if source else "跟账户"
            elif mirror:
                title = "跟账户  ·  %s" % source
            else:
                title = follow_name
            picked = (
                (draft and (kind == run.get("id") or (source and kind == "src:" + source)))
                or (mirror and kind == "src:" + source)
                or (not mirror and not draft and kind == "follow")
            )
            card = tk.Frame(
                self.run_body,
                bg=colors["FIELD"],
                highlightthickness=2 if picked else 1,
                highlightbackground=colors["TEAL"] if picked else colors["LINE"],
                cursor="hand2",
            )
            brace = tk.Frame(card, width=RUN_CARD_W, height=1, bg=colors["FIELD"])
            brace.pack_propagate(False)
            brace.pack(fill="x")
            top = tk.Frame(card, bg=colors["FIELD"])
            top.pack(fill="x", padx=10, pady=(8, 0))
            tk.Label(
                top, text=title, bg=colors["FIELD"], fg=colors["INK"], font=UI_B,
                anchor="w", wraplength=wrap - 64, justify="left",
            ).pack(side="left")
            status = STATUS_TEXT.get(run.get("status"), run.get("status") or "")
            if draft and source:
                status = "加上中"
            elif draft:
                status = "未选账户"
            elif mirror and run.get("status") == "standby":
                status = "未运行"
            tone = colors["TEAL"] if run.get("status") == "running" else colors["GOLD"] if run.get("status") in ("standby", "paused") else colors["UP"] if run.get("status") == "error" else colors["MUTED"]
            tk.Label(top, text=status, bg=colors["FIELD"], fg=tone, font=UI).pack(side="right")
            if draft and source:
                summary = "正在加上 %s" % source
                when = "只跟这之后的新成交"
            elif draft:
                summary = "还没选账户"
                when = "在下面参数里选一个。左边的跟账户可以再拖。"
            elif mirror:
                mult_on = bool(run.get("multiple_on", source == "rx000"))
                tick_on = bool(run.get("ticks_on", source == "rx000"))
                multiple = ratio_of(run)
                ticks = run.get("ticks_set", run.get("ticks"))
                ticks = 3 if ticks is None else int(ticks)
                if tick_on:
                    summary = "跟 %s。价差单等 %s 跳有利再一起下" % (source, ticks)
                else:
                    summary = "跟 %s。跳数关，不按跳数让价" % source
                if mult_on:
                    when = "倍数开 %s：%s 下 1 手，本账户下 %s 手" % (multiple, source, multiple)
                else:
                    when = "倍数关：%s 下 1 手，本账户下 1 手" % source
                delay_on = bool(run.get("delay_on", True))
                delay = run.get("delay_set", run.get("delay"))
                delay = 1 if delay is None else int(delay)
                when = when + ("。延迟 %s 秒" % delay if delay_on else "。延迟关")
                if not bool(run.get("sp_on", True)):
                    when = when + "。不跟SP"
                elif bool(run.get("sp_delay_on", False)):
                    sp_delay = run.get("sp_delay_set", run.get("sp_delay"))
                    sp_delay = 1 if sp_delay is None else int(sp_delay)
                    when = when + ("。SP延迟 %s 秒" % sp_delay)
                else:
                    when = when + "。SP不延迟"
            else:
                signal = run.get("signal") or {}
                if signal:
                    long = signal["long"]
                    short = signal["short"]
                    summary = "多 %s %s %s 手     空 %s %s %s 手" % (
                        long["name"], long["display"], long["lots"], short["name"], short["display"], short["lots"],
                    )
                    when = "%s 开      %s 平" % (signal["open_at"], signal["close_at"])
                    used = int(signal.get("scale") or 0)
                    if used > 1:
                        when = "这组按 %s 倍      %s" % (used, when)
                else:
                    raw_scale = run.get("signal_scale")
                    if raw_scale is None:
                        raw_scale = 4 if run.get("account") == "rx000" else 1
                    summary = "还没有信号"
                    when = "倍数 %s：信号 1 手，本账户下 %s 手" % (int(raw_scale), int(raw_scale))
            summary_label = tk.Label(
                card, text=summary, bg=colors["FIELD"], fg=colors["INK"], font=UI,
                anchor="w", wraplength=wrap, justify="left",
            )
            summary_label.pack(fill="x", padx=10, pady=(4, 0))
            when_label = tk.Label(
                card, text=when, bg=colors["FIELD"], fg=colors["MUTED"], font=UI_S,
                anchor="w", wraplength=wrap, justify="left",
            )
            when_label.pack(fill="x", padx=10)
            message = run.get("message") or ""
            message_label = tk.Label(
                card, text=message, bg=colors["FIELD"], fg=colors["MUTED"], font=UI_S,
                anchor="w", wraplength=wrap, justify="left",
            )
            message_label.pack(fill="x", padx=10, pady=(2, 8))
            if draft:
                choice = run["id"]
            elif mirror:
                choice = "src:" + source
            else:
                choice = "follow"
            for widget in (card, top, summary_label, when_label, message_label):
                widget.bind("<Button-1>", lambda _event, item=choice: self._choose(item))
            for child in top.winfo_children():
                child.bind("<Button-1>", lambda _event, item=choice: self._choose(item))
            self._run_cards.append(card)
        self._place_run_cards()
        if self._run_layout is None:
            self.run_body.after_idle(self._place_run_cards)

    def _place_run_cards(self, _event=None) -> None:
        cards = [card for card in self._run_cards if card.winfo_exists()]
        if not cards:
            return
        inner = self.run_body.winfo_width() - 4
        if inner < 40:
            return
        # Border sits outside the 280px body, so budget the wider selected outline.
        outer = RUN_CARD_W + 4
        cols = max(1, (inner + RUN_CARD_GAP) // (outer + RUN_CARD_GAP))
        layout = (cols, len(cards))
        if layout == self._run_layout:
            return
        self._run_layout = layout
        for index, card in enumerate(cards):
            card.grid(
                row=index // cols,
                column=index % cols,
                sticky="nw",
                padx=(0, RUN_CARD_GAP),
                pady=(0, RUN_CARD_GAP),
            )

    def _mirror_run(self) -> dict | None:
        for run in self._runs:
            if run.get("strategy") == "mirror":
                return run
        return None

    def _paint_actions(self, run: dict | None) -> None:
        if run and run.get("draft"):
            self.b_start.configure(state="disabled")
            self.b_pause.configure(state="disabled")
            self.b_resume.configure(state="disabled")
            self.b_remove.configure(state="normal")
            self.b_withdraw.configure(state="disabled")
            return
        if run and run.get("strategy") == "mirror":
            alive = bool(run.get("working"))
            status = run.get("status") or ""
            source = run.get("source") or "rx000"
            held = bool(run.get("paused"))
            if source == "rx000":
                self.b_start.configure(state="normal" if alive and status != "running" else "disabled")
                self.b_pause.configure(state="normal" if alive and status == "running" else "disabled")
                self.b_resume.configure(state="normal" if alive and status == "paused" else "disabled")
            else:
                self.b_start.configure(state="disabled")
                self.b_pause.configure(state="normal" if alive and not held else "disabled")
                self.b_resume.configure(state="normal" if alive and held else "disabled")
            self.b_remove.configure(state="disabled" if source == "rx000" else "normal")
            self.b_withdraw.configure(state="disabled")
            return
        status = run.get("status") if run else ""
        self.b_start.configure(state="normal" if run and status != "running" else "disabled")
        self.b_pause.configure(state="normal" if status == "running" else "disabled")
        self.b_resume.configure(state="normal" if status == "paused" else "disabled")
        self.b_remove.configure(state="normal" if run else "disabled")
        armed = bool(run and run.get("signal") and run.get("open_state") not in ("sent", "already"))
        self.b_withdraw.configure(state="normal" if armed else "disabled")

    def _paint_emergency(self) -> None:
        colors = self.palette
        latched_here = _emergency_state(self.account)["off"]
        if latched_here:
            self.b_start.configure(state="disabled")
            self.b_resume.configure(state="disabled")
            self.b_send.configure(state="disabled")
        for account, button in self.b_emergency.items():
            latched = _emergency_state(account)["off"]
            if latched:
                button.configure(
                    text="恢复 %s" % account,
                    bg=colors["TEAL"],
                    fg=colors["BG"],
                    activebackground=colors["PICK"],
                    activeforeground=colors["INK"],
                    highlightbackground=colors["TEAL"],
                    state="disabled" if self._emergency_busy else "normal",
                )
            else:
                button.configure(
                    text="全停 %s" % account,
                    bg=colors["UP"],
                    fg="#ffffff",
                    activebackground=colors["UP"],
                    activeforeground="#ffffff",
                    highlightbackground=colors["UP"],
                    state="disabled" if self._emergency_busy else "normal",
                )

    def _emergency(self, account: str) -> None:
        if self._emergency_busy or account not in EMERGENCY_ACCOUNTS:
            return
        self._emergency_busy = True
        self._paint_emergency()
        kind = "emergency-on" if _emergency_state(account)["off"] else "emergency-off"
        self._jobs.put((kind, account))

    def _name_for_id(self, run_id: str) -> str:
        if run_id == "rx222-mirror":
            return "跟 rx000"
        if "-follow-" in run_id:
            return "跟 %s" % run_id.split("-follow-", 1)[1]
        return self._strategy().get("name") or "跟日间信号"

    def _stop_account(self, account: str) -> str:
        payload = self._get("/api/runs?account=%s" % account)
        if "runs" not in payload:
            return "%s 没读到策略列表，没有停止。" % account
        runs = payload.get("runs") or []
        copies = [run for run in runs if run.get("id") == "rx222-mirror" or (run.get("strategy") == "mirror" and (run.get("source") or "rx000") == "rx000")]
        runs = [run for run in runs if run not in copies]
        for run in copies:
            if _run_is_on(run):
                self._post("/api/runs/%s/pause" % run["id"], {})
        restore = [str(run["id"]) for run in runs if _run_is_on(run)]
        failed = []
        with _emergency_lock:
            _write_emergency(account, True, restore)
            for run_id in restore:
                result = self._post("/api/runs/%s/pause" % run_id, {})
                if not result.get("ok"):
                    failed.append(self._name_for_id(run_id))
        if not restore:
            text = "%s 当前没有在跑的策略，已锁住。再点一次才允许启动。" % account
        else:
            names = "、".join(self._name_for_id(run_id) for run_id in restore)
            text = "%s 已全部停止：%s。已经报出的单不会撤。" % (account, names)
        if failed:
            text += "没停下：%s。" % "、".join(failed)
        return text

    def _restore_account(self, account: str) -> str:
        failed = []
        restored = []
        with _emergency_lock:
            state = _emergency_state(account)
            _write_emergency(account, False, [])
            for run_id in state["restore"]:
                if run_id == "rx222-mirror":
                    continue
                result = self._post("/api/runs/%s/resume" % run_id, {})
                if result.get("ok"):
                    restored.append(run_id)
                else:
                    failed.append(self._name_for_id(run_id))
        if restored:
            names = "、".join(self._name_for_id(run_id) for run_id in restored)
            text = "%s 已恢复：%s。" % (account, names)
        else:
            text = "%s 已解除紧急停止。" % account
        if failed:
            text += "没恢复：%s。" % "、".join(failed)
        return text

    def _repause(self, account: str, runs: list) -> bool:
        with _emergency_lock:
            if not _emergency_state(account)["off"]:
                return False
            changed = False
            for run in runs:
                if not _emergency_state(account)["off"]:
                    return changed
                if _run_is_on(run):
                    result = self._post("/api/runs/%s/pause" % run["id"], {})
                    changed = changed or bool(result.get("ok"))
            return changed

    def _hold_others(self) -> None:
        if not _hold_due():
            return
        for account in EMERGENCY_ACCOUNTS:
            if account == self.account or not _emergency_state(account)["off"]:
                continue
            payload = self._get("/api/runs?account=%s" % account)
            if "runs" in payload:
                self._repause(account, payload.get("runs") or [])

    def _paint_log(self, run: dict | None) -> None:
        lines = (run or {}).get("log") or []
        text = "\n".join(lines)
        if getattr(self, "_log_text", None) == text:
            return
        self._log_text = text
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        if text:
            self.log.insert("1.0", text)
        self.log.configure(state="disabled")
        self.log.see("end")

    def _show_placeholder(self) -> None:
        self.box.delete("1.0", "end")
        self.box.insert("1.0", "在这里贴下单信号。需要交易日期、多头、空头。")
        self.box.configure(fg=self.palette["MUTED"])
        self._placeholder_on = True

    def _focus_in(self, _event=None) -> None:
        if self._placeholder_on:
            self.box.delete("1.0", "end")
            self.box.configure(fg=self.palette["INK"])
            self._placeholder_on = False

    def _focus_out(self, _event=None) -> None:
        if not self.box.get("1.0", "end").strip():
            self._show_placeholder()

    def _mark_dirty(self, _event=None) -> None:
        if self._placeholder_on:
            return
        self._dirty = True
        self._parsed_text = ""

    def _text(self) -> str:
        if self._placeholder_on:
            return ""
        return self.box.get("1.0", "end").strip()

    def _press(self, event, strategy: dict) -> None:
        self._drag = {"strategy": strategy, "x": event.x_root, "y": event.y_root, "ghost": None, "moved": False}

    def _drag_motion(self, event) -> None:
        drag = self._drag
        if not drag:
            return
        sid = str(drag["strategy"].get("id") or "")
        if sid not in ("account", "follow"):
            return
        if abs(event.x_root - drag["x"]) + abs(event.y_root - drag["y"]) < 8:
            return
        drag["moved"] = True
        ghost = drag.get("ghost")
        if ghost is None:
            ghost = tk.Toplevel(self)
            ghost.overrideredirect(True)
            ghost.attributes("-topmost", True)
            tk.Label(
                ghost,
                text=drag["strategy"]["name"],
                bg=self.palette["TEAL"],
                fg=self.palette["BG"],
                font=UI_B,
                padx=12,
                pady=6,
            ).pack()
            drag["ghost"] = ghost
            self.run_body.configure(highlightbackground=self.palette["TEAL"], highlightthickness=2)
        ghost.geometry("+%s+%s" % (event.x_root + 12, event.y_root + 12))

    def _drag_release(self, event) -> None:
        drag = self._drag
        if not drag:
            return
        self._drag = None
        ghost = drag.get("ghost")
        if ghost is not None:
            ghost.destroy()
        self.run_body.configure(highlightbackground=self.palette["LINE"], highlightthickness=1)
        sid = str(drag["strategy"].get("id") or "")
        if drag["moved"] and sid in ("account", "follow") and self._inside(self.run_body, event.x_root, event.y_root):
            self._drop(drag["strategy"])
        elif not drag["moved"]:
            self._choose(drag["strategy"].get("id") or "follow")

    def _inside(self, widget: tk.Widget, x_root: int, y_root: int) -> bool:
        if not widget.winfo_ismapped():
            return False
        left = widget.winfo_rootx()
        top = widget.winfo_rooty()
        return left <= x_root < left + widget.winfo_width() and top <= y_root < top + widget.winfo_height()

    def _rename_menu(self, event, strategy: dict) -> None:
        menu = tk.Menu(self, tearoff=0, bg=self.palette["BAR"], fg=self.palette["INK"], activebackground=self.palette["PICK"], bd=0)
        menu.add_command(label="重命名", command=lambda: self._rename(strategy))
        menu.tk_popup(event.x_root, event.y_root)

    def _rename(self, strategy: dict) -> None:
        colors = self.palette
        dialog = tk.Toplevel(self)
        dialog.title("重命名")
        dialog.configure(bg=colors["BAR"])
        dialog.resizable(False, False)
        dialog.transient(self.winfo_toplevel())
        tk.Label(dialog, text="策略名称", bg=colors["BAR"], fg=colors["INK"], font=UI).pack(anchor="w", padx=16, pady=(14, 6))
        var = tk.StringVar(value=strategy["name"])
        entry = tk.Entry(
            dialog,
            textvariable=var,
            width=22,
            font=UI,
            bg=colors["FIELD"],
            fg=colors["INK"],
            insertbackground=colors["TEAL"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
        )
        entry.pack(padx=16, ipady=3)
        entry.focus_set()
        entry.select_range(0, "end")

        def save() -> None:
            name = var.get().strip()
            if not name or len(name) > 16:
                return
            for row in self._catalog_rows:
                if row.get("id") == strategy["id"]:
                    row["name"] = name
            _save_catalog(self._catalog_rows)
            self._strategy_sig = None
            self._run_sig = None
            dialog.destroy()
            self._render()

        buttons = tk.Frame(dialog, bg=colors["BAR"])
        buttons.pack(pady=14)
        tk.Button(buttons, text="确定", command=save, bg=colors["TEAL"], fg=colors["BG"], relief="flat", padx=12, pady=2).pack(side="left", padx=6)
        tk.Button(buttons, text="取消", command=dialog.destroy, bg=colors["FIELD"], fg=colors["INK"], relief="flat", padx=12, pady=2).pack(side="left", padx=6)
        entry.bind("<Return>", lambda _event: save())
        dialog.grab_set()

    def _parse(self) -> None:
        text = self._text()
        if signal_rules is None:
            self._parsed = None
            self._show_preview(None)
            return
        parsed = signal_rules.interpret(signal_rules.normalize(text))
        self._parsed = parsed
        self._parsed_text = text
        self._show_preview(parsed)

    def _show_preview(self, parsed) -> None:
        for child in self.preview.winfo_children():
            child.destroy()
        colors = self.palette
        if signal_rules is None:
            self._line("读不到交易服务里的信号规则。%s" % _IMPORT_ERROR, colors["UP"])
            return
        if not parsed or not parsed.get("ok"):
            message = (parsed or {}).get("error") or ""
            if message:
                self._line(message, colors["UP"])
            return
        chosen = parsed["chosen"]
        long = chosen["long"]
        short = chosen["short"]
        open_at = signal_rules.parse_when(chosen["open_at"])
        close_at = signal_rules.parse_when(chosen["close_at"])
        scale = self._saved_signal_scale()
        long_follow = int(long["lots"]) * scale
        short_follow = int(short["lots"]) * scale
        self._line("交易日期  %s" % chosen["trade_date"], colors["INK"])
        if scale == 1:
            self._line("多头  %s %s  %s 手  买开" % (long["name"], long["display"], long["lots"]), colors["UP"])
            self._line("空头  %s %s  %s 手  卖开" % (short["name"], short["display"], short["lots"]), colors["DN"])
        else:
            self._line(
                "多头  %s %s  信号 %s 手，本账户 %s 手  买开" % (long["name"], long["display"], long["lots"], long_follow),
                colors["UP"],
            )
            self._line(
                "空头  %s %s  信号 %s 手，本账户 %s 手  卖开" % (short["name"], short["display"], short["lots"], short_follow),
                colors["DN"],
            )
            if long_follow > signal_rules.MAX_LOTS or short_follow > signal_rules.MAX_LOTS:
                self._line("放大后超过 %s 手，这一组发不出去。" % signal_rules.MAX_LOTS, colors["UP"])
        self._line(
            "开仓  %s %s      平仓  %s %s  平今"
            % (signal_rules.weekday_name(open_at), chosen["open_at"], signal_rules.weekday_name(close_at), chosen["close_at"]),
            colors["INK"],
        )
        if chosen["mode"] == "full":
            self._line("21:00 到 21:01 对着盘口开仓，3 秒不成交就再追。到 21:01 没建满就撤单平仓。交易日 14:55 平今。", colors["TEAL"])
        else:
            self._line("夜盘已过，不会补开仓。仓还在的话，只在平仓时间平今。", colors["GOLD"])
        for other in parsed.get("others") or []:
            self._line("%s  %s" % (other["trade_date"], other["reason"]), colors["MUTED"])

    def _line(self, text: str, color: str) -> None:
        label = tk.Label(self.preview, text=text, bg=self.palette["PANEL"], fg=color, font=UI, anchor="w")
        label.pack(fill="x")

    def _send(self) -> None:
        text = self._text()
        if signal_rules is None:
            self._set_notice("交易服务的信号规则没装上")
            return
        if not text or text != self._parsed_text or not self._parsed or not self._parsed.get("ok"):
            self._set_notice("先解析，确认下面这组单再发送")
            return
        run = self._run()
        if run is None:
            self._set_notice("先把策略拖到右上角的运行区")
            return
        chosen = self._parsed["chosen"]
        long = chosen["long"]
        short = chosen["short"]
        if chosen["mode"] == "full":
            plan = "会在 %s 开仓，%s 平今。" % (chosen["open_at"], chosen["close_at"])
        else:
            plan = "不会补开仓。若仓还在，会在 %s 平今。" % chosen["close_at"]
        extra = ""
        if self._parsed.get("others"):
            extra = "\n其余信号这次不提交。"
        scale = self._saved_signal_scale(run)
        long_follow = int(long["lots"]) * scale
        short_follow = int(short["lots"]) * scale
        if long_follow > signal_rules.MAX_LOTS or short_follow > signal_rules.MAX_LOTS:
            self._set_notice("放大后超过 %s 手" % signal_rules.MAX_LOTS)
            return
        if scale == 1:
            size = "多头 %s %s %s 手\n空头 %s %s %s 手" % (
                long["name"], long["display"], long["lots"],
                short["name"], short["display"], short["lots"],
            )
        else:
            size = "倍数 %s\n多头 %s %s 信号 %s 手，本账户 %s 手\n空头 %s %s 信号 %s 手，本账户 %s 手" % (
                scale,
                long["name"], long["display"], long["lots"], long_follow,
                short["name"], short["display"], short["lots"], short_follow,
            )
        pending = ""
        if self._signal_scale_dirty and self._box_signal_scale() != scale:
            pending = "\n框里的倍数还没应用，这次按 %s。" % scale
        agreed = messagebox.askokcancel(
            "发送执行",
            "账户 %s\n%s\n\n%s%s%s\n\n确认交给交易服务器 47.102.251.152？这组单不在这台电脑上下。"
            % (self.account, size, plan, extra, pending),
            parent=self.winfo_toplevel(),
        )
        if not agreed:
            return
        self._jobs.put(("signal", text))

    def _drop(self, strategy: dict) -> None:
        sid = str(strategy.get("id") or "")
        if sid == "account":
            self._add_follow_copy()
            return
        if self._copy_kind(sid):
            self._choose("account" if sid in ("account", "mirror") else sid)
            return
        self._choose("follow")
        self._jobs.put(("create",))

    def _add_follow_copy(self) -> None:
        if self.account not in _COPY_ACCOUNTS:
            self._set_notice("只有 rx222 和 rc20 能跟别的账户")
            return
        self._blank_seq += 1
        copy_id = "draft:%s" % self._blank_seq
        self._blank_follows.append({"id": copy_id, "source": ""})
        self._user_picked = True
        self._stash_draft()
        self._selected = copy_id
        self._multiple_dirty = False
        self._ticks_dirty = False
        self._delay_dirty = False
        self._sp_delay_dirty = False
        self._strategy_sig = None
        self._run_sig = None
        self._set_notice("已放进运行区。再拖一次再多一张。")
        self._render()

    def _start(self) -> None:
        self._act("start")

    def _pause(self) -> None:
        self._act("pause")

    def _resume(self) -> None:
        self._act("resume")

    def _withdraw(self) -> None:
        run = self._run()
        if run is None or not run.get("signal"):
            self._set_notice("没有待执行的下单指令")
            return
        signal = run["signal"]
        agreed = messagebox.askokcancel(
            "撤回下单指令",
            "账户 %s\n多 %s %s 手，空 %s %s 手\n开仓 %s\n平仓 %s\n\n撤回后这组指令不会再报单。确认撤回？"
            % (
                self.account,
                signal["long"]["display"],
                signal["long"]["lots"],
                signal["short"]["display"],
                signal["short"]["lots"],
                signal["open_at"],
                signal["close_at"],
            ),
            parent=self.winfo_toplevel(),
        )
        if not agreed:
            return
        self._jobs.put(("withdraw", run["id"]))

    def _remove(self) -> None:
        if str(self._selected).startswith("draft:"):
            if not messagebox.askokcancel("移除", "从运行区拿掉这张还没选账户的跟账户？", parent=self.winfo_toplevel()):
                return
            self._blank_follows = [row for row in self._blank_follows if row["id"] != self._selected]
            self._selected = self._ensure_source() if self.account in _COPY_ACCOUNTS else "follow"
            self._user_picked = True
            self._strategy_sig = None
            self._run_sig = None
            self._set_notice("")
            self._render()
            return
        source = self._current_source()
        if source == "rx000":
            self._set_notice("rx000 跟单不能从这里移除")
            return
        if source:
            run = self._run_by_source(source)
            if run is None:
                return
            question = "移除后 %s 不再跟 %s 的新成交。已经跟上的仓不会自动平。确认移除？" % (self.account, source)
            if not messagebox.askokcancel("移除", question, parent=self.winfo_toplevel()):
                return
            self._act("remove")
            return
        run = self._run()
        if run is None:
            return
        held = run.get("open_state") in ("sent", "already") and run.get("close_state") == "pending"
        question = "已有开仓时，移除后不会自动平仓。确认从本账户移除？" if held else "从本账户移除这个策略？"
        if not messagebox.askokcancel("移除", question, parent=self.winfo_toplevel()):
            return
        self._act("remove")

    def _act(self, action: str) -> None:
        if str(self._selected).startswith("src:"):
            run = self._run_by_source(self._selected.split(":", 1)[1])
        else:
            run = self._run()
        if run is None:
            self._set_notice("运行区里还没有策略")
            return
        self._jobs.put((action, run["id"]))

    def _set_notice(self, text: str) -> None:
        color = self.palette["GOLD"] if text else self.palette["MUTED"]
        self.notice.configure(text=text, fg=color)
        self.mirror_notice.configure(text=text, fg=color)

    def _worker(self) -> None:
        while True:
            try:
                job = self._jobs.get(timeout=1.0)
            except queue.Empty:
                job = None
            try:
                if job is not None:
                    self._do(job)
                else:
                    if self._want:
                        self._refresh()
            except Exception as exc:
                self._inbox.put(("notice", str(exc)))
                self._inbox.put(("emergency-done", ""))

    def _do(self, job) -> None:
        kind = job[0]
        emergency = kind in ("emergency-off", "emergency-on")
        if not self._ensure_server():
            text = "请重新登录后再连交易服务器" if not desk_auth.desk_token() else "交易服务器没连上"
            if emergency:
                self._inbox.put(("emergency-done", text))
            else:
                self._inbox.put(("notice", text))
            return
        if kind in ("start", "resume", "signal") and _emergency_state(self.account)["off"]:
            self._inbox.put(("notice", "%s 紧急停止中，先点恢复 %s" % (self.account, self.account)))
            self._refresh()
            return
        if kind == "emergency-off":
            self._inbox.put(("emergency-done", self._stop_account(job[1])))
        elif kind == "emergency-on":
            self._inbox.put(("emergency-done", self._restore_account(job[1])))
        elif kind == "create":
            payload = self._post("/api/runs", {"account": self.account, "strategy": "follow"})
            if not payload.get("ok"):
                self._inbox.put(("notice", payload.get("error") or "没放进去"))
            elif payload.get("already"):
                self._inbox.put(("notice", "这个账户已经挂着跟单策略"))
            else:
                self._inbox.put(("notice", "已放进运行区"))
        elif kind == "signal":
            run = self._current_remote()
            if run is None:
                self._inbox.put(("notice", "先把策略拖到运行区"))
                return
            payload = self._post("/api/runs/%s/signal" % run["id"], {"text": signal_rules.normalize(job[1])})
            if payload.get("ok"):
                self._inbox.put(("notice", "信号已交给交易服务器"))
                self._inbox.put(("clean", None))
            else:
                self._inbox.put(("notice", payload.get("error") or "没有送出"))
        elif kind == "withdraw":
            payload = self._post("/api/runs/%s/withdraw" % job[1], {})
            if payload.get("ok"):
                self._inbox.put(("notice", "下单指令已撤回，不会报单"))
            else:
                self._inbox.put(("notice", payload.get("error") or "没有撤回"))
        elif kind == "signal-scale":
            run = self._current_remote()
            if run is None:
                self._inbox.put(("notice", "先把策略拖到运行区"))
                return
            payload = self._post("/api/runs/%s/scale" % run["id"], {"scale": job[1]})
            if payload.get("ok"):
                saved = payload.get("run") or {}
                self._inbox.put(("signal-scale-saved", {"value": saved.get("signal_scale", job[1]), "run": saved}))
            else:
                self._inbox.put(("notice", payload.get("error") or "倍数没有改成"))
        elif kind == "backfill":
            source = job[1]
            payload = self._post("/api/runs/%s/backfill" % self._run_id(source), {})
            if payload.get("ok"):
                self._inbox.put(("notice", payload.get("message") or "已记下这次补录"))
            else:
                self._inbox.put(("notice", payload.get("error") or "补录没有记下"))
        elif kind == "multiple":
            source, number = job[1], job[2]
            payload = self._post("/api/runs/%s/multiple" % self._run_id(source), {"multiple": number})
            if payload.get("ok"):
                run = payload.get("run") or {}
                self._inbox.put(("multiple-saved", {"source": source, "value": run.get("ratio") or number, "run": run}))
            else:
                self._inbox.put(("notice", payload.get("error") or "倍数没有改成"))
        elif kind == "ticks":
            source, number = job[1], job[2]
            payload = self._post("/api/runs/%s/ticks" % self._run_id(source), {"ticks": number})
            if payload.get("ok"):
                run = payload.get("run") or {}
                self._inbox.put(("ticks-saved", {"source": source, "value": run.get("ticks_set", number), "run": run}))
            else:
                self._inbox.put(("notice", payload.get("error") or "跳数没有改成"))
        elif kind == "delay":
            source, number = job[1], job[2]
            payload = self._post("/api/runs/%s/delay" % self._run_id(source), {"delay": number})
            if payload.get("ok"):
                run = payload.get("run") or {}
                self._inbox.put(("delay-saved", {"source": source, "value": run.get("delay_set", number), "field": "delay", "run": run}))
            else:
                self._inbox.put(("notice", payload.get("error") or "延迟没有改成"))
        elif kind == "sp-delay":
            source, number = job[1], job[2]
            payload = self._post("/api/runs/%s/delay" % self._run_id(source), {"delay": number, "kind": "sp"})
            if payload.get("ok"):
                run = payload.get("run") or {}
                self._inbox.put(("delay-saved", {"source": source, "value": run.get("sp_delay_set", number), "field": "sp_delay", "run": run}))
            else:
                self._inbox.put(("notice", payload.get("error") or "SP延迟没有改成"))
        elif kind == "switch":
            source, field, on = job[1], job[2], job[3]
            payload = self._post("/api/runs/%s/switch" % self._run_id(source), {"field": field, "on": bool(on)})
            if payload.get("ok"):
                self._inbox.put(("switch-saved", {"source": source, "field": field, "on": bool(on), "run": payload.get("run") or {}}))
            else:
                self._inbox.put(("notice", payload.get("error") or "开关没有改成"))
        elif kind == "add-source":
            source = job[1]
            payload = self._post("/api/runs", {"account": self.account, "strategy": "mirror", "source": source})
            if payload.get("ok"):
                self._inbox.put(("notice", "已开始跟 %s。选用前已经在簿上的单不跟。" % source))
            else:
                self._inbox.put(("source-failed", source))
                self._inbox.put(("notice", payload.get("error") or "这个账户没有加上"))
        else:
            payload = self._post("/api/runs/%s/%s" % (job[1], kind), {})
            if payload.get("ok"):
                self._inbox.put(("notice", payload.get("message") or ""))
            else:
                self._inbox.put(("notice", payload.get("error") or "没有完成"))
        self._refresh()

    def _current_remote(self) -> dict | None:
        payload = self._get("/api/runs?account=%s" % self.account)
        for run in payload.get("runs") or []:
            if run.get("strategy") == "follow":
                return run
        return None

    def _refresh(self) -> None:
        health = self._get("/api/health")
        online = _is_trading_server(health)
        runs = []
        if online:
            payload = self._get("/api/runs?account=%s" % self.account)
            runs = payload.get("runs") or []
            if "runs" in payload and self._repause(self.account, runs):
                payload = self._get("/api/runs?account=%s" % self.account)
                runs = payload.get("runs") or []
            self._hold_others()
        self._inbox.put(("state", {"online": online, "runs": runs}))
        if self.account in _COPY_ACCOUNTS and time.time() - self._orders_at >= 5:
            self._orders_at = time.time()
            if online:
                payload = self._get("/api/follow-orders?account=%s" % self.account)
                if payload.get("ok"):
                    self._inbox.put(("orders", payload.get("orders") or []))
        if self.account in _COPY_ACCOUNTS and time.time() - self._follow_at >= 5:
            self._follow_at = time.time()
            self._inbox.put(("follow", desk_source.fetch_follow()))
        if self.account in _COPY_ACCOUNTS and not self._positions and time.time() - self._positions_at >= 5:
            self._positions_at = time.time()
            self._inbox.put(("positions", desk_source.fetch_account_positions(self.account)))
        if self.account in _COPY_ACCOUNTS and self._book_mode == "sources" and not self._source_positions and time.time() - self._source_positions_at >= 5:
            self._source_positions_at = time.time()
            self._inbox.put(("source-positions", desk_source.fetch_accounts_positions(self._tracked_sources())))

    def _ensure_server(self) -> bool:
        """The website API is the connection. This PC does not open an SSH tunnel."""
        if not desk_auth.desk_token():
            return False
        for _ in range(2):
            if _is_trading_server(self._get("/api/health", timeout=4)):
                return True
            time.sleep(0.3)
        return False

    def _endpoint(self) -> str:
        return desk_auth.QUANT_API

    def _call(self, path: str, body: dict | None, timeout: float) -> dict:
        token = desk_auth.desk_token()
        if not token:
            return {"ok": False, "error": "请重新登录"}
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "User-Agent": "mom-live-desk/1",
        }
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self._endpoint() + path,
            data=data,
            headers=headers,
            method="POST" if body is not None else "GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode("utf-8"))
            except (json.JSONDecodeError, OSError, UnicodeError):
                return {"ok": False, "error": "服务返回 %s" % exc.code}
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, UnicodeError):
            if body is None:
                return {}
            return {"ok": False, "error": "交易服务器没连上"}

    def _get(self, path: str, timeout: float = 6) -> dict:
        return self._call(path, None, timeout)

    def _post(self, path: str, body: dict) -> dict:
        return self._call(path, body, 12)

    def _accept_saved(self, field: str, payload: dict) -> None:
        source = payload.get("source") or ""
        value = payload.get("value")
        run = payload.get("run") or {}
        if source == self._current_source():
            if field == "multiple":
                self._multiple_dirty = False
                self._set_var(self.multiple_var, str(value))
                self._multiple_dirty = False
            elif field == "delay":
                self._delay_dirty = False
                self._set_var(self.delay_var, str(value))
                self._delay_dirty = False
            elif field == "sp_delay":
                self._sp_delay_dirty = False
                self._set_var(self.sp_delay_var, str(value))
                self._sp_delay_dirty = False
            else:
                self._ticks_dirty = False
                self._set_var(self.ticks_var, str(value))
                self._ticks_dirty = False
            self._refresh_hints(source)
        if source != "rx000":
            self._set_notice(run.get("message") or "已写在服务器上")
            return
        if field == "multiple":
            if run.get("multiple_on", True):
                self._set_notice("已改为 %s 倍。%s 下 1 手，本账户下 %s 手" % (value, source, value))
            else:
                self._set_notice("倍数仍关着，数字已记下为 %s。打开后按这个倍数。" % value)
        elif field == "delay":
            if run.get("delay_on", True):
                self._set_notice("延迟下单已改为 %s 秒。成交看到后等 %s 秒再下" % (value, value))
            else:
                self._set_notice("延迟仍关着，数字已记下为 %s 秒。打开后按这个秒数。" % value)
        elif field == "sp_delay":
            if run.get("sp_delay_on", False):
                self._set_notice("SP延迟已改为 %s 秒。套利单成交看到后等 %s 秒再下" % (value, value))
            else:
                self._set_notice("SP延迟仍关着，数字已记下为 %s 秒。打开后按这个秒数。" % value)
        elif run.get("ticks_on", True):
            self._set_notice("跳数偏好已改为 %s。单腿被动 %s 跳，价差有利 %s 跳才一起下" % (value, value, value))
        else:
            self._set_notice("跳数仍关着，数字已记下为 %s。打开后按这个跳数。" % value)

    def _accept_switch(self, payload: dict) -> None:
        source = payload.get("source") or ""
        run = payload.get("run") or {}
        if source == self._current_source():
            field = payload.get("field")
            if field == "multiple":
                button = self.b_multiple_on
            elif field == "delay":
                button = self.b_delay_on
            elif field == "sp":
                button = self.b_sp_on
            elif field == "sp_delay":
                button = self.b_sp_delay_on
            else:
                button = self.b_ticks_on
            self._paint_switch(button, bool(payload.get("on")))
            self._refresh_hints(source)
        if source != "rx000":
            self._set_notice(run.get("message") or "已写在服务器上")
            return
        label = {"multiple": "倍数", "ticks": "跳数", "delay": "延迟下单", "sp": "跟SP单", "sp_delay": "SP延迟"}.get(payload.get("field"), "跳数")
        self._set_notice("%s %s已%s" % (source, label, "开" if payload.get("on") else "关"))

    def _drain(self) -> None:
        if self._want and self.account in _COPY_ACCOUNTS:
            self._pull_desk_positions()
            if self._book_mode == "sources":
                self._pull_source_positions()
                self._show_source_positions()
        try:
            while True:
                kind, payload = self._inbox.get_nowait()
                if kind == "orders":
                    self._show_orders(list(payload or []))
                elif kind == "follow":
                    self._accept_follow(payload if isinstance(payload, dict) else {})
                elif kind == "positions":
                    rows = list(payload or [])
                    if rows:
                        self.set_positions(rows)
                    else:
                        self._pull_desk_positions()
                elif kind == "source-positions":
                    rows = list(payload or [])
                    if rows:
                        self._source_positions = [dict(row) for row in rows if isinstance(row, dict)]
                    else:
                        self._pull_source_positions()
                    if self._book_mode == "sources":
                        self._show_source_positions()
                elif kind == "state":
                    self._online = bool(payload.get("online"))
                    self._runs = list(payload.get("runs") or [])
                    if self._online:
                        self.link.configure(text="交易服务器已连接", fg=self.palette["TEAL"])
                    elif not desk_auth.desk_token():
                        self.link.configure(text="请重新登录后再连交易服务器", fg=self.palette["UP"])
                    else:
                        self.link.configure(text="交易服务器未连接", fg=self.palette["UP"])
                    self._render()
                elif kind == "notice":
                    self._set_notice(payload or "")
                elif kind == "clean":
                    self._dirty = False
                elif kind == "multiple-saved":
                    self._accept_saved("multiple", payload)
                elif kind == "signal-scale-saved":
                    self._accept_signal_scale(payload)
                elif kind == "ticks-saved":
                    self._accept_saved("ticks", payload)
                elif kind == "delay-saved":
                    self._accept_saved(payload.get("field") or "delay", payload)
                elif kind == "switch-saved":
                    self._accept_switch(payload)
                elif kind == "emergency-done":
                    self._emergency_busy = False
                    if payload:
                        self._set_notice(payload)
                    self._render()
                elif kind == "source-failed":
                    name = str(payload or "")
                    self._pending_sources.discard(name)
                    rebound = ""
                    for row in self._blank_follows:
                        if row.get("source") == name:
                            row["source"] = ""
                            rebound = row["id"]
                    if self._selected == "src:" + name:
                        self._selected = rebound or self._fallback_source()
                        self._user_picked = bool(rebound)
                    self._strategy_sig = None
                    self._render()
        except queue.Empty:
            pass
        self.after(200, self._drain)

