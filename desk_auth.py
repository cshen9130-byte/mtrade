"""Login gate. The desk asks the live 母基金AI投研系统 whether this account may enter.

Passwords are sent only to that site over HTTPS and are not stored.
"""

from __future__ import annotations

import json
import logging
import ssl
import threading
import tkinter as tk
import urllib.error
import urllib.request

import app_paths
import desk_update

AUTH_URL = "https://8.154.33.143/api/auth/login"
# Login stays on Hangzhou. Quant status and control go to Shanghai directly.
QUANT_SESSION = "https://8.154.33.143/api/desk/quant"
QUANT_API = "https://47.102.251.152/api/quant"
REMEMBERED = app_paths.data_dir() / "desk_login.json"

_session_lock = threading.Lock()
_session_token = ""

_PALETTES = {
    "dark": {
        "BG": "#0e1218",
        "BAR": "#10151c",
        "PANEL": "#161b22",
        "FIELD": "#1c2430",
        "INK": "#e7ebf0",
        "MUTED": "#8b95a7",
        "LINE": "#2a3340",
        "UP": "#ff5d5d",
        "TEAL": "#fb923c",
        "ON_TEAL": "#1c1008",
    },
    "light": {
        "BG": "#e8edf3",
        "BAR": "#f7f9fb",
        "PANEL": "#ffffff",
        "FIELD": "#ffffff",
        "INK": "#1c2430",
        "MUTED": "#667085",
        "LINE": "#e3e8ef",
        "UP": "#d92d20",
        "TEAL": "#ea580c",
        "ON_TEAL": "#ffffff",
    },
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def _palette() -> dict[str, str]:
    name = "light"
    try:
        saved = json.loads((app_paths.data_dir() / "desk_theme.json").read_text(encoding="utf-8"))
        if saved.get("theme") in _PALETTES:
            name = saved["theme"]
    except (OSError, json.JSONDecodeError):
        pass
    return _PALETTES[name]


def _remembered_name() -> str:
    try:
        saved = json.loads(REMEMBERED.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    name = saved.get("identifier") if isinstance(saved, dict) else ""
    return name.strip() if isinstance(name, str) else ""


def _remember(identifier: str) -> None:
    try:
        REMEMBERED.write_text(
            json.dumps({"identifier": identifier}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        logging.exception("could not remember account name")


def _error_text(status: int, raw: bytes) -> str:
    message = ""
    try:
        payload = json.loads(raw.decode("utf-8"))
        if isinstance(payload, dict) and isinstance(payload.get("error"), str):
            message = payload["error"].strip()
    except (UnicodeDecodeError, json.JSONDecodeError):
        message = ""
    if message:
        return message[:80]
    if status == 401:
        return "账号或密码错误"
    if status >= 500:
        return "投研系统暂时不可用"
    return "投研系统拒绝了这次登录"


def desk_token() -> str:
    """Token for the quant API. Empty until a trading login opens a session."""
    with _session_lock:
        return _session_token


def _open_quant_session(identifier: str, password: str) -> None:
    """Ask the website gate for a quant token. A failure leaves the rest of the desk usable."""
    global _session_token
    body = json.dumps({"identifier": identifier, "password": password}).encode("utf-8")
    request = urllib.request.Request(
        QUANT_SESSION + "/session",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "mom-live-desk/1",
        },
        method="POST",
    )
    token = ""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=20) as response:
            raw = response.read(65536)
        payload = json.loads(raw.decode("utf-8"))
        if isinstance(payload, dict) and payload.get("ok") is True and isinstance(payload.get("token"), str):
            token = payload["token"].strip()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, UnicodeError):
        logging.info("quant session was not opened")
    with _session_lock:
        _session_token = token


def authorize(identifier: str, password: str) -> tuple[str | None, str]:
    """Ask the live site. Returns (display name, "") or (None, reason)."""
    body = json.dumps({
        "identifier": identifier,
        "password": password,
        "client": "trading-desk",
    }).encode("utf-8")
    request = urllib.request.Request(
        AUTH_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "mom-live-desk/1",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=20) as response:
            raw = response.read(65536)
            status = getattr(response, "status", None) or response.getcode()
    except urllib.error.HTTPError as exc:
        raw = exc.read(4096)
        logging.info("desk login rejected status=%s account=%s", exc.code, identifier)
        return None, _error_text(exc.code, raw)
    except urllib.error.URLError as exc:
        logging.info("desk login unreachable: %s", exc.reason)
        if isinstance(exc.reason, ssl.SSLError):
            return None, "投研系统证书校验失败，已拒绝登录"
        return None, "无法连接母基金AI投研系统"
    except TimeoutError:
        logging.info("desk login timed out")
        return None, "连接母基金AI投研系统超时"
    except OSError:
        logging.exception("desk login failed")
        return None, "无法连接母基金AI投研系统"

    if status != 200:
        return None, _error_text(status, raw)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "投研系统返回了无法识别的结果"
    user = payload.get("user") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("ok") is not True or not isinstance(user, dict):
        return None, "投研系统未授权该账户"
    name = user.get("name") or user.get("email") or identifier
    if not isinstance(name, str) or not name.strip():
        name = identifier
    if not _trading_allowed(user):
        logging.info("desk login denied no trading access account=%s", name.strip())
        return None, "该账户没有交易权限"
    logging.info("desk login ok account=%s", name.strip())
    _open_quant_session(identifier, password)
    return name.strip(), ""


def _trading_allowed(user: dict) -> bool:
    """Same rule as the admin page: admins have every permission, others need 交易权限."""
    if user.get("role") == "admin":
        return True
    permissions = user.get("permissions")
    return isinstance(permissions, dict) and permissions.get("tradingDesk") is True


def _window_icon() -> tk.PhotoImage | None:
    folder = app_paths.bundle_dir() / "assets"
    try:
        return tk.PhotoImage(file=str(folder / "logo.png"))
    except tk.TclError:
        logging.exception("logo failed")
        return None


def require_login() -> str | None:
    """Show the login box. Returns the account name, or None if the window is closed."""
    colors = _palette()
    root = tk.Tk()
    root.title("登录")
    root.configure(bg=colors["BG"])
    root.resizable(False, False)
    root.attributes("-topmost", True)
    mark = _window_icon()
    root._mark = mark
    if mark is not None:
        root.iconphoto(True, mark)

    accepted: dict[str, str | None] = {"name": None}
    state = {"busy": False}

    bar = tk.Frame(root, bg=colors["BAR"])
    bar.pack(fill="x")
    brand = tk.Frame(bar, bg=colors["BAR"])
    brand.pack(fill="x", padx=16, pady=14)
    titles = tk.Frame(brand, bg=colors["BAR"])
    titles.pack(side="left")
    tk.Label(
        titles,
        text=desk_update.app_title(),
        bg=colors["BAR"],
        fg=colors["INK"],
        font=("Microsoft YaHei UI", 12),
    ).pack(anchor="w")
    tk.Label(
        titles,
        text="使用母基金AI投研系统账户登录",
        bg=colors["BAR"],
        fg=colors["MUTED"],
        font=("Microsoft YaHei UI", 9),
    ).pack(anchor="w", pady=(2, 0))
    tk.Frame(root, bg=colors["TEAL"], height=2).pack(fill="x")

    body = tk.Frame(root, bg=colors["BG"])
    body.pack(fill="x", padx=18, pady=16)
    card = tk.Frame(
        body,
        bg=colors["PANEL"],
        highlightthickness=1,
        highlightbackground=colors["LINE"],
        highlightcolor=colors["LINE"],
    )
    card.pack(fill="x")
    form = tk.Frame(card, bg=colors["PANEL"])
    form.pack(fill="x", padx=22, pady=18)

    tk.Label(
        form,
        text="账户名",
        bg=colors["PANEL"],
        fg=colors["MUTED"],
        font=("Microsoft YaHei UI", 9),
    ).pack(anchor="w")
    name_var = tk.StringVar(value=_remembered_name())
    name_entry = tk.Entry(
        form,
        textvariable=name_var,
        width=34,
        bg=colors["FIELD"],
        fg=colors["INK"],
        insertbackground=colors["TEAL"],
        relief="flat",
        highlightthickness=1,
        highlightbackground=colors["LINE"],
        highlightcolor=colors["TEAL"],
        font=("Microsoft YaHei UI", 11),
    )
    name_entry.pack(fill="x", ipady=6, pady=(4, 12))

    tk.Label(
        form,
        text="密码",
        bg=colors["PANEL"],
        fg=colors["MUTED"],
        font=("Microsoft YaHei UI", 9),
    ).pack(anchor="w")
    password_entry = tk.Entry(
        form,
        width=34,
        show="●",
        bg=colors["FIELD"],
        fg=colors["INK"],
        insertbackground=colors["TEAL"],
        relief="flat",
        highlightthickness=1,
        highlightbackground=colors["LINE"],
        highlightcolor=colors["TEAL"],
        font=("Microsoft YaHei UI", 11),
    )
    password_entry.pack(fill="x", ipady=6, pady=(4, 4))

    error = tk.Label(
        form,
        text="",
        bg=colors["PANEL"],
        fg=colors["UP"],
        font=("Microsoft YaHei UI", 9),
        wraplength=360,
        justify="left",
        anchor="w",
        height=1,
    )
    error.pack(fill="x", pady=(0, 8))

    button = tk.Button(
        form,
        text="登录",
        bg=colors["TEAL"],
        fg=colors["ON_TEAL"],
        activebackground=colors["TEAL"],
        activeforeground=colors["ON_TEAL"],
        relief="flat",
        bd=0,
        cursor="hand2",
        font=("Microsoft YaHei UI", 11),
        command=lambda: submit(),
    )
    button.pack(fill="x", ipady=6)

    def finish(name: str | None) -> None:
        accepted["name"] = name
        # Destroy the window instead of quit(). quit() sets a process-wide
        # flag, and on some Python builds the next mainloop returns at once,
        # so the desk appears and immediately closes.
        try:
            root.destroy()
        except tk.TclError:
            pass

    def apply_result(name: str | None, reason: str) -> None:
        state["busy"] = False
        try:
            if not root.winfo_exists():
                return
        except tk.TclError:
            return
        if name:
            finish(name)
            return
        error.configure(text=reason)
        name_entry.configure(state="normal")
        password_entry.configure(state="normal")
        password_entry.delete(0, "end")
        button.configure(state="normal", text="登录")
        password_entry.focus_set()

    def submit() -> None:
        if state["busy"]:
            return
        identifier = name_var.get().strip()
        password = password_entry.get()
        if not identifier or not password:
            error.configure(text="请输入账户名和密码")
            return
        if len(identifier) > 200:
            error.configure(text="账户名过长")
            return
        state["busy"] = True
        error.configure(text="")
        name_entry.configure(state="disabled")
        password_entry.configure(state="disabled")
        button.configure(state="disabled", text="正在验证…")
        _remember(identifier)

        def work() -> None:
            name, reason = authorize(identifier, password)
            try:
                root.after(0, lambda n=name, r=reason: apply_result(n, r))
            except tk.TclError:
                return

        threading.Thread(target=work, daemon=True).start()

    root.protocol("WM_DELETE_WINDOW", lambda: finish(None))
    root.bind("<Return>", lambda _event: submit())
    root.bind("<Escape>", lambda _event: finish(None))

    root.update_idletasks()
    try:
        root.eval("tk::PlaceWindow . center")
    except tk.TclError:
        pass
    if name_var.get().strip():
        password_entry.focus_set()
    else:
        name_entry.focus_set()
    root.mainloop()
    name = accepted["name"]
    try:
        root.destroy()
    except tk.TclError:
        pass
    return name
