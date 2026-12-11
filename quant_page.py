"""Quant page for one account: strategy list, live runs, signal parameters."""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox

import app_paths

SERVER = Path(r"D:\coding\mom_trading_server")
# Orders are placed by quant_service on the ECS, never by a copy on this PC.
# The desk reaches that service through an SSH tunnel to its localhost port.
TRADING_SSH = "trading-ecs"
TRADING_HOST = "izu599vtldpfiiz"
TUNNEL_PORT = 8772
REMOTE_PORT = 8771
_SSH = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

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


_revive_lock = threading.Lock()
_revive_not_before = 0.0
_tunnel_lock = threading.Lock()
_tunnel_proc = None
UI = ("Microsoft YaHei UI", 9)
UI_B = ("Microsoft YaHei UI", 10)
UI_S = ("Microsoft YaHei UI", 8)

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
        rows.insert(0, {"id": "follow", "name": "跟单策略"})
    return rows


def _save_catalog(rows: list[dict]) -> None:
    _catalog_path().write_text(
        json.dumps({"strategies": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _ssh_bin() -> str:
    return str(_SSH if _SSH.is_file() else "ssh")


def _is_trading_server(health: dict) -> bool:
    host = str(health.get("host") or "").lower()
    return health.get("service") == "quant" and host == TRADING_HOST


def _start_remote_service() -> None:
    """Ask the ECS scheduled task to run quant_service. A second start exits."""
    subprocess.Popen(
        [
            _ssh_bin(),
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=15",
            TRADING_SSH,
            "powershell -NoProfile -ExecutionPolicy Bypass -File C:\\mom_trading\\start_quant.ps1",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x08000000,
    )


def _start_tunnel() -> None:
    """Forward this PC's 8772 to the service on the trading server."""
    global _tunnel_proc
    with _tunnel_lock:
        if _tunnel_proc is not None and _tunnel_proc.poll() is None:
            return
        _tunnel_proc = subprocess.Popen(
            [
                _ssh_bin(),
                "-o", "BatchMode=yes",
                "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=30",
                "-o", "ServerAliveCountMax=4",
                "-N",
                "-L", "127.0.0.1:%s:127.0.0.1:%s" % (TUNNEL_PORT, REMOTE_PORT),
                TRADING_SSH,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )


class QuantPage(tk.Frame):
    def __init__(self, master, account: str, palette: dict):
        super().__init__(master, bg=palette["BG"])
        self.account = account
        self.palette = dict(palette)
        self._catalog_rows = _catalog()
        self._runs: list[dict] = []
        self._online = False
        self._want = False
        self._dirty = False
        self._placeholder_on = False
        self._parsed = None
        self._parsed_text = ""
        self._selected = "follow"
        self._user_picked = False
        self._running_ids: tuple[str, ...] = ()
        self._multiple_dirty = False
        self._ticks_dirty = False
        self._strategy_sig = None
        self._run_sig = None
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
        self._build()
        self.bind_all("<B1-Motion>", self._drag_motion, add="+")
        self.bind_all("<ButtonRelease-1>", self._drag_release, add="+")
        threading.Thread(target=self._worker, daemon=True).start()
        self.after(200, self._drain)

    def notify_shown(self) -> None:
        self._want = True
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
        self.box.configure(fg=colors["MUTED"] if self._placeholder_on else colors["INK"])
        if self._online:
            self.link.configure(fg=colors["TEAL"])
        else:
            self.link.configure(fg=colors["UP"])
        self._strategy_sig = None
        self._run_sig = None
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
        self.run_body = tk.Frame(run_wrap, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        self.run_body.pack(fill="both", expand=True, padx=8, pady=8)
        self._panels.append(self.run_body)
        self._outlines.append(self.run_body)

        param = tk.Frame(right, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        param.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        self._panels.append(param)
        self._outlines.append(param)
        self.param_title = self._head(param, "参数", "")
        body = tk.Frame(param, bg=colors["PANEL"])
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self._panels.append(body)
        self.signal_form = tk.Frame(body, bg=colors["PANEL"])
        self._panels.append(self.signal_form)
        self.rules = tk.Label(
            self.signal_form,
            text=(
                "每日一组，一多一空，上期所有色：CU 铜、AL 铝、ZN 锌、PB 铅、NI 镍、SN 锡。"
                "交易日期是日盘那天。开仓窗口是前一晚 21:00 到 21:10，两腿行情都到了就一起开，过了 21:10 不再补开。"
                "当天 14:55 平今。所以 12-11 的信号在 12-10 晚上这个窗口开仓。周六日盘从周五 21:00 开始。"
                "休市日和节后没有夜盘的交易日不会下单。"
                "rx222 的跟单若在服务器上跑着，这对单不会按 rx000 的价格立刻复制："
                "它要等任一腿比 rx000 的价格有利若干跳，再两腿按当时市价一起下。跳数在 rx222 的账户跟单策略里设置。"
            ),
            bg=colors["PANEL"],
            fg=colors["MUTED"],
            font=UI_S,
            justify="left",
            anchor="w",
            wraplength=640,
        )
        self.rules.pack(fill="x", pady=(8, 6))
        self._panels.append(self.rules)
        self._mutes.append(self.rules)
        body.bind("<Configure>", lambda event: self.rules.configure(wraplength=max(280, event.width - 8)))

        self.box = tk.Text(
            self.signal_form,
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
            padx=8,
            pady=6,
        )
        self.box.pack(fill="x")
        self._fields.append(self.box)
        self.box.bind("<Key>", self._mark_dirty)
        self.box.bind("<<Paste>>", self._mark_dirty)
        self.box.bind("<FocusIn>", self._focus_in)
        self.box.bind("<FocusOut>", self._focus_out)
        self._show_placeholder()

        row = tk.Frame(self.signal_form, bg=colors["PANEL"])
        row.pack(fill="x", pady=8)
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
        self.mirror_rules = tk.Label(
            self.mirror_form,
            text=(
                "在服务器上跟 rx000，不在这台电脑上下单。启动时已经在簿上的单不跟。"
                "单独一笔开仓比 rx000 被动下面设置的跳数。"
                "15 秒内一多一空，哪怕不同合约，先不挂单，等任一腿比 rx000 有利同样的跳数，再两腿按当时市价一起下。"
                "同一合约、同样手数、3 秒内的反向开仓按市价立即下。"
                "平仓只平这台跟单自己开过的那一侧。"
                "倍数 1 是同样手数。已经跟出的单不因改倍数或改跳数而改量改价。"
                "暂停后，还没开始跟的新单不再跟；已经在等的价差单仍会按上面的规则下出。"
            ),
            bg=colors["PANEL"],
            fg=colors["MUTED"],
            font=UI_S,
            justify="left",
            anchor="w",
            wraplength=640,
        )
        self.mirror_rules.pack(fill="x", pady=(8, 6))
        self._panels.append(self.mirror_rules)
        self._mutes.append(self.mirror_rules)
        multiple_row = tk.Frame(self.mirror_form, bg=colors["PANEL"])
        multiple_row.pack(fill="x", pady=(4, 0))
        self._panels.append(multiple_row)
        multiple_label = tk.Label(multiple_row, text="跟单倍数", bg=colors["PANEL"], fg=colors["INK"], font=UI)
        multiple_label.pack(side="left")
        self._inks.append(multiple_label)
        self.multiple_var = tk.StringVar(value="1")
        self.multiple_var.trace_add("write", self._mark_multiple)
        self.multiple_box = tk.Spinbox(
            multiple_row,
            from_=1,
            to=10,
            textvariable=self.multiple_var,
            width=6,
            font=UI,
            bg=colors["FIELD"],
            fg=colors["INK"],
            buttonbackground=colors["BAR"],
            relief="flat",
            justify="center",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
        )
        self.multiple_box.pack(side="left", padx=(10, 8))
        self._fields.append(self.multiple_box)
        self.b_multiple = self._button(multiple_row, "应用倍数", self._apply_multiple, primary=True)
        ticks_row = tk.Frame(self.mirror_form, bg=colors["PANEL"])
        ticks_row.pack(fill="x", pady=(8, 0))
        self._panels.append(ticks_row)
        ticks_label = tk.Label(ticks_row, text="跳数偏好", bg=colors["PANEL"], fg=colors["INK"], font=UI)
        ticks_label.pack(side="left")
        self._inks.append(ticks_label)
        self.ticks_var = tk.StringVar(value="3")
        self.ticks_var.trace_add("write", self._mark_ticks)
        self.ticks_box = tk.Spinbox(
            ticks_row,
            from_=0,
            to=10,
            textvariable=self.ticks_var,
            width=6,
            font=UI,
            bg=colors["FIELD"],
            fg=colors["INK"],
            buttonbackground=colors["BAR"],
            relief="flat",
            justify="center",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
        )
        self.ticks_box.pack(side="left", padx=(10, 8))
        self._fields.append(self.ticks_box)
        self.b_ticks = self._button(ticks_row, "应用跳数", self._apply_ticks, primary=True)
        self.ticks_hint = tk.Label(
            self.mirror_form,
            text="单腿被动 3 跳；价差有利 3 跳才一起下",
            bg=colors["PANEL"],
            fg=colors["TEAL"],
            font=UI,
            anchor="w",
        )
        self.ticks_hint.pack(fill="x", pady=(8, 0))
        self._panels.append(self.ticks_hint)
        self.mirror_hint = tk.Label(
            self.mirror_form,
            text="rx000 下 1 手，本账户下 1 手",
            bg=colors["PANEL"],
            fg=colors["TEAL"],
            font=UI,
            anchor="w",
        )
        self.mirror_hint.pack(fill="x", pady=(8, 0))
        self._panels.append(self.mirror_hint)
        self.mirror_notice = tk.Label(self.mirror_form, text="", bg=colors["PANEL"], fg=colors["MUTED"], font=UI_S, anchor="w")
        self.mirror_notice.pack(fill="x", pady=(6, 0))
        self._panels.append(self.mirror_notice)
        self._mutes.append(self.mirror_notice)
        self.log = tk.Text(
            body,
            height=6,
            font=UI_S,
            bg=colors["FIELD"],
            fg=colors["MUTED"],
            relief="flat",
            highlightthickness=1,
            highlightbackground=colors["LINE"],
            highlightcolor=colors["TEAL"],
            wrap="word",
            padx=8,
            pady=4,
        )
        self.log.pack(fill="both", expand=True, pady=(8, 0))
        self.log.configure(state="disabled")
        self._fields.append(self.log)
        self._render()
        if _IMPORT_ERROR:
            self._show_preview(None)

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
        return {"id": "follow", "name": "跟单策略"}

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

    def _list_items(self) -> list[dict]:
        items = []
        if self.account == "rx222":
            items.append({"id": "mirror", "name": "账户跟单策略", "hint": "跟 rx000，价差等 3 跳"})
        follow = self._strategy()
        items.append({"id": "follow", "name": follow["name"], "hint": "夜盘对冲  ·  右键可改名"})

        def rank(item: dict) -> int:
            status = (self._run_for(item["id"]) or {}).get("status") or ""
            if status == "running":
                return 0
            if status == "paused":
                return 1
            if self._run_for(item["id"]) is not None:
                return 2
            return 3

        items.sort(key=rank)
        return items

    def _render(self) -> None:
        strategy = self._strategy()
        items = self._list_items()
        running_ids = tuple(
            item["id"]
            for item in items
            if (self._run_for(item["id"]) or {}).get("status") == "running"
        )
        if not self._user_picked and items:
            self._selected = running_ids[0] if running_ids else items[0]["id"]
        elif running_ids and running_ids != self._running_ids:
            self._selected = running_ids[0]
        self._running_ids = running_ids
        kind = "mirror" if self._selected == "mirror" and self.account == "rx222" else "follow"
        self._selected = kind
        if kind == "mirror":
            self._param_label.configure(text="参数  ·  账户跟单策略")
        else:
            self._param_label.configure(text="参数  ·  %s" % strategy["name"])
        self._show_form(kind)
        strat_sig = (
            tuple((item["id"], item["name"]) for item in items),
            kind,
            self.palette["PANEL"],
        )
        if strat_sig != self._strategy_sig:
            self._strategy_sig = strat_sig
            self._fill_strategies(items, kind)
        runs = [run for run in self._runs if self.account == "rx222" or run.get("strategy") != "mirror"]
        selected = self._mirror_run() if kind == "mirror" else self._run()
        if kind == "mirror":
            self._sync_multiple(selected or {})
            self._sync_ticks(selected or {})
        payload = {"runs": runs, "kind": kind, "name": strategy["name"]}
        run_sig = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        theme = self.palette["PANEL"]
        if (run_sig, theme) != self._run_sig:
            self._run_sig = (run_sig, theme)
            self._fill_runs(runs, kind, strategy["name"])
        self._paint_actions(selected)
        self._paint_log(selected)

    def _show_form(self, kind: str) -> None:
        if kind == "mirror":
            if self.signal_form.winfo_manager():
                self.signal_form.pack_forget()
            if not self.mirror_form.winfo_manager():
                self.mirror_form.pack(fill="x", before=self.log)
            return
        if self.mirror_form.winfo_manager():
            self.mirror_form.pack_forget()
        if not self.signal_form.winfo_manager():
            self.signal_form.pack(fill="x", before=self.log)

    def _choose(self, kind: str) -> None:
        self._user_picked = True
        if kind != "mirror" or self.account != "rx222":
            kind = "follow"
        if kind == self._selected:
            return
        self._selected = kind
        self._strategy_sig = None
        self._run_sig = None
        self._render()

    def _mark_multiple(self, *_args) -> None:
        hint = getattr(self, "mirror_hint", None)
        if hint is None:
            return
        self._multiple_dirty = True
        try:
            number = int(float(self.multiple_var.get()))
        except (TypeError, ValueError):
            number = 1
        if number < 1:
            number = 1
        if number > 10:
            number = 10
        hint.configure(text="rx000 下 1 手，本账户下 %s 手" % number)

    def _sync_multiple(self, run: dict) -> None:
        if self._multiple_dirty:
            return
        number = int(run.get("multiple") or 1)
        if self.multiple_var.get() != str(number):
            self.multiple_var.set(str(number))
            self._multiple_dirty = False
        self.mirror_hint.configure(text="rx000 下 1 手，本账户下 %s 手" % number)

    def _apply_multiple(self) -> None:
        try:
            number = int(float(self.multiple_var.get()))
        except (TypeError, ValueError):
            self._set_notice("倍数要是 1 到 10 的整数")
            return
        if number < 1 or number > 10:
            self._set_notice("倍数要是 1 到 10 的整数")
            return
        self._jobs.put(("multiple", number))

    def _mark_ticks(self, *_args) -> None:
        hint = getattr(self, "ticks_hint", None)
        if hint is None:
            return
        self._ticks_dirty = True
        try:
            number = int(float(self.ticks_var.get()))
        except (TypeError, ValueError):
            number = 3
        if number < 0:
            number = 0
        if number > 10:
            number = 10
        hint.configure(text="单腿被动 %s 跳；价差有利 %s 跳才一起下" % (number, number))

    def _sync_ticks(self, run: dict) -> None:
        if self._ticks_dirty:
            return
        number = run.get("ticks")
        number = 3 if number is None else int(number)
        if self.ticks_var.get() != str(number):
            self.ticks_var.set(str(number))
            self._ticks_dirty = False
        self.ticks_hint.configure(text="单腿被动 %s 跳；价差有利 %s 跳才一起下" % (number, number))

    def _apply_ticks(self) -> None:
        try:
            number = int(float(self.ticks_var.get()))
        except (TypeError, ValueError):
            self._set_notice("跳数要是 0 到 10 的整数")
            return
        if number < 0 or number > 10:
            self._set_notice("跳数要是 0 到 10 的整数")
            return
        self._jobs.put(("ticks", number))

    def _fill_strategies(self, items: list[dict], selected: str) -> None:
        colors = self.palette
        for child in self.strategy_box.winfo_children():
            child.destroy()
        for item in items:
            picked = item["id"] == selected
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
        for run in runs:
            mirror = run.get("strategy") == "mirror"
            title = "账户跟单策略" if mirror else follow_name
            picked = (mirror and kind == "mirror") or (not mirror and kind == "follow")
            card = tk.Frame(
                self.run_body,
                bg=colors["FIELD"],
                highlightthickness=2 if picked else 1,
                highlightbackground=colors["TEAL"] if picked else colors["LINE"],
                cursor="hand2",
            )
            card.pack(fill="x", pady=(0, 6))
            top = tk.Frame(card, bg=colors["FIELD"])
            top.pack(fill="x", padx=10, pady=(8, 0))
            tk.Label(top, text=title, bg=colors["FIELD"], fg=colors["INK"], font=UI_B).pack(side="left")
            status = STATUS_TEXT.get(run.get("status"), run.get("status") or "")
            if mirror and run.get("status") == "standby":
                status = "未运行"
            tone = colors["TEAL"] if run.get("status") == "running" else colors["GOLD"] if run.get("status") in ("standby", "paused") else colors["UP"] if run.get("status") == "error" else colors["MUTED"]
            tk.Label(top, text=status, bg=colors["FIELD"], fg=tone, font=UI).pack(side="right")
            if mirror:
                multiple = int(run.get("multiple") or 1)
                ticks = run.get("ticks")
                ticks = 3 if ticks is None else int(ticks)
                summary = "跟 rx000。价差单等 %s 跳有利再一起下" % ticks
                when = "倍数 %s，跳数 %s：rx000 下 1 手，本账户下 %s 手" % (multiple, ticks, multiple)
            else:
                signal = run.get("signal") or {}
                if signal:
                    long = signal["long"]
                    short = signal["short"]
                    summary = "多 %s %s %s 手     空 %s %s %s 手" % (
                        long["name"], long["display"], long["lots"], short["name"], short["display"], short["lots"],
                    )
                    when = "%s 开      %s 平" % (signal["open_at"], signal["close_at"])
                else:
                    summary = "还没有信号"
                    when = "贴上信号并发送后，才会等到点报单"
            summary_label = tk.Label(card, text=summary, bg=colors["FIELD"], fg=colors["INK"], font=UI, anchor="w")
            summary_label.pack(fill="x", padx=10, pady=(4, 0))
            when_label = tk.Label(card, text=when, bg=colors["FIELD"], fg=colors["MUTED"], font=UI_S, anchor="w")
            when_label.pack(fill="x", padx=10)
            message = run.get("message") or ""
            message_label = tk.Label(card, text=message, bg=colors["FIELD"], fg=colors["MUTED"], font=UI_S, anchor="w", wraplength=640, justify="left")
            message_label.pack(fill="x", padx=10, pady=(2, 8))
            choice = "mirror" if mirror else "follow"
            for widget in (card, top, summary_label, when_label, message_label):
                widget.bind("<Button-1>", lambda _event, item=choice: self._choose(item))
            for child in top.winfo_children():
                child.bind("<Button-1>", lambda _event, item=choice: self._choose(item))

    def _mirror_run(self) -> dict | None:
        for run in self._runs:
            if run.get("strategy") == "mirror":
                return run
        return None

    def _paint_actions(self, run: dict | None) -> None:
        if run and run.get("strategy") == "mirror":
            alive = bool(run.get("working"))
            status = run.get("status") or ""
            self.b_start.configure(state="normal" if alive and status != "running" else "disabled")
            self.b_pause.configure(state="normal" if alive and status == "running" else "disabled")
            self.b_resume.configure(state="normal" if alive and status == "paused" else "disabled")
            self.b_remove.configure(state="disabled")
            self.b_withdraw.configure(state="disabled")
            return
        status = run.get("status") if run else ""
        self.b_start.configure(state="normal" if run and status != "running" else "disabled")
        self.b_pause.configure(state="normal" if status == "running" else "disabled")
        self.b_resume.configure(state="normal" if status == "paused" else "disabled")
        self.b_remove.configure(state="normal" if run else "disabled")
        armed = bool(run and run.get("signal") and run.get("open_state") not in ("sent", "already"))
        self.b_withdraw.configure(state="normal" if armed else "disabled")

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
        if not drag or drag["strategy"].get("id") == "mirror":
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
        if drag["moved"] and drag["strategy"].get("id") != "mirror" and self._inside(self.run_body, event.x_root, event.y_root):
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
        parsed = signal_rules.interpret(text)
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
        self._line("交易日期  %s" % chosen["trade_date"], colors["INK"])
        self._line("多头  %s %s  %s 手  买开" % (long["name"], long["display"], long["lots"]), colors["UP"])
        self._line("空头  %s %s  %s 手  卖开" % (short["name"], short["display"], short["lots"]), colors["DN"])
        self._line(
            "开仓  %s %s      平仓  %s %s  平今"
            % (signal_rules.weekday_name(open_at), chosen["open_at"], signal_rules.weekday_name(close_at), chosen["close_at"]),
            colors["INK"],
        )
        if chosen["mode"] == "full":
            self._line("21:00 到 21:10 两腿行情齐了就一起开仓，交易日 14:55 一起平今。", colors["TEAL"])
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
        agreed = messagebox.askokcancel(
            "发送执行",
            "账户 %s\n多头 %s %s %s 手\n空头 %s %s %s 手\n\n%s%s\n\n确认交给交易服务器 47.102.251.152？这组单不在这台电脑上下。"
            % (
                self.account,
                long["name"],
                long["display"],
                long["lots"],
                short["name"],
                short["display"],
                short["lots"],
                plan,
                extra,
            ),
            parent=self.winfo_toplevel(),
        )
        if not agreed:
            return
        self._jobs.put(("signal", text))

    def _drop(self, strategy: dict) -> None:
        if strategy.get("id") == "mirror":
            self._choose("mirror")
            return
        self._choose("follow")
        self._jobs.put(("create",))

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
        run = self._run()
        if run is None:
            return
        held = run.get("open_state") in ("sent", "already") and run.get("close_state") == "pending"
        question = "已有开仓时，移除后不会自动平仓。确认从本账户移除？" if held else "从本账户移除这个策略？"
        if not messagebox.askokcancel("移除", question, parent=self.winfo_toplevel()):
            return
        self._act("remove")

    def _act(self, action: str) -> None:
        run = self._mirror_run() if self._selected == "mirror" else self._run()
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
                    self._revive()
                    if self._want:
                        self._refresh()
            except Exception as exc:
                self._inbox.put(("notice", str(exc)))

    def _do(self, job) -> None:
        kind = job[0]
        if not self._ensure_server():
            self._inbox.put(("notice", "交易服务器没连上"))
            return
        if kind == "create":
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
            payload = self._post("/api/runs/%s/signal" % run["id"], {"text": job[1]})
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
        elif kind == "multiple":
            payload = self._post("/api/runs/rx222-mirror/multiple", {"multiple": job[1]})
            if payload.get("ok"):
                run = payload.get("run") or {}
                self._inbox.put(("multiple-saved", run.get("multiple") or job[1]))
            else:
                self._inbox.put(("notice", payload.get("error") or "倍数没有改成"))
        elif kind == "ticks":
            payload = self._post("/api/runs/rx222-mirror/ticks", {"ticks": job[1]})
            if payload.get("ok"):
                run = payload.get("run") or {}
                saved = run.get("ticks")
                self._inbox.put(("ticks-saved", job[1] if saved is None else saved))
            else:
                self._inbox.put(("notice", payload.get("error") or "跳数没有改成"))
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
        self._inbox.put(("state", {"online": online, "runs": runs}))

    def _revive(self) -> None:
        global _revive_not_before
        now = time.time()
        with _revive_lock:
            if now < _revive_not_before:
                return
            _revive_not_before = now + 5
        if _is_trading_server(self._get("/api/health")):
            return
        self._ensure_server()

    def _ensure_server(self) -> bool:
        """Connect to the trading server. Never starts quant_service on this PC."""
        if _is_trading_server(self._get("/api/health")):
            return True
        _start_remote_service()
        _start_tunnel()
        for _ in range(40):
            time.sleep(0.25)
            if _is_trading_server(self._get("/api/health")):
                return True
        return False

    def _endpoint(self) -> str:
        return "http://127.0.0.1:%s" % TUNNEL_PORT

    def _get(self, path: str) -> dict:
        try:
            with urllib.request.urlopen(self._endpoint() + path, timeout=2) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            return {}

    def _post(self, path: str, body: dict) -> dict:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self._endpoint() + path,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode("utf-8"))
            except (json.JSONDecodeError, OSError):
                return {"ok": False, "error": "服务返回 %s" % exc.code}
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            return {"ok": False, "error": "交易服务器没连上"}

    def _drain(self) -> None:
        try:
            while True:
                kind, payload = self._inbox.get_nowait()
                if kind == "state":
                    self._online = bool(payload.get("online"))
                    self._runs = list(payload.get("runs") or [])
                    if self._online:
                        self.link.configure(text="交易服务器已连接", fg=self.palette["TEAL"])
                    else:
                        self.link.configure(text="交易服务器未连接", fg=self.palette["UP"])
                    self._render()
                elif kind == "notice":
                    self._set_notice(payload or "")
                elif kind == "clean":
                    self._dirty = False
                elif kind == "multiple-saved":
                    self._multiple_dirty = False
                    self.multiple_var.set(str(payload))
                    self._multiple_dirty = False
                    self._set_notice("已改为 %s 倍。rx000 下 1 手，本账户下 %s 手" % (payload, payload))
                elif kind == "ticks-saved":
                    self._ticks_dirty = False
                    self.ticks_var.set(str(payload))
                    self._ticks_dirty = False
                    self._set_notice("跳数偏好已改为 %s。单腿被动 %s 跳，价差有利 %s 跳才一起下" % (payload, payload, payload))
        except queue.Empty:
            pass
        self.after(200, self._drain)

