"""Check and install desk updates published at https://8.154.33.143/app/desk/."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import ssl
import subprocess
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tkinter import messagebox

import app_paths

SERVER = "https://8.154.33.143"
VERSION_URL = SERVER + "/app/desk/version.json"
APP_NAME = "事件视界量化系统"
INSTALLER_NAME = "mom-live-setup.exe"
LOCAL_VERSION = app_paths.bundle_dir() / "version.json"
PREFS = app_paths.data_dir() / "desk_update.json"
MAX_BYTES = 1024 * 1024 * 1024


class UpdateError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def local_version() -> tuple[int, str]:
    try:
        data = json.loads(LOCAL_VERSION.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0, "未标明"
    code = data.get("versionCode") if isinstance(data, dict) else 0
    name = data.get("versionName") if isinstance(data, dict) else ""
    if not isinstance(code, int) or isinstance(code, bool) or code < 0:
        code = 0
    if not isinstance(name, str) or not name.strip():
        name = str(code) if code else "未标明"
    return code, name.strip()


def app_title() -> str:
    _code, name = local_version()
    if name and name != "未标明":
        return f"{APP_NAME} v{name}"
    return APP_NAME


def auto_enabled() -> bool:
    try:
        data = json.loads(PREFS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("auto") is True


def set_auto(enabled: bool) -> None:
    try:
        PREFS.write_text(json.dumps({"auto": bool(enabled)}), encoding="utf-8")
    except OSError:
        logging.exception("could not save update preference")


def installer_url(raw: str) -> str:
    """Accept only this server's desk installer. Reject other hosts and file types."""
    try:
        parsed = urllib.parse.urlparse(raw.strip())
    except ValueError as exc:
        raise UpdateError("安装包地址不正确") from exc
    host = (parsed.hostname or "").lower()
    path = urllib.parse.unquote(parsed.path or "")
    if parsed.scheme != "https" or host != "8.154.33.143":
        raise UpdateError("安装包地址不在更新服务器上")
    if parsed.username or parsed.password or parsed.port not in (None, 443):
        raise UpdateError("安装包地址不正确")
    if not path.startswith("/app/desk/") or not path.lower().endswith(".exe"):
        raise UpdateError("安装包地址不正确")
    if ".." in path.split("/"):
        raise UpdateError("安装包地址不正确")
    return urllib.parse.urlunparse(("https", "8.154.33.143", path, "", "", ""))


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect)


def _read_json(url: str, timeout: int) -> dict:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "mom-live-desk/1"},
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read(65536)
            status = getattr(response, "status", None) or response.getcode()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("更新服务器上还没有安装包") from exc
        raise UpdateError(f"无法读取版本信息（HTTP {exc.code}）") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLError):
            raise UpdateError("更新服务器证书校验失败") from exc
        raise UpdateError("无法连接更新服务器") from exc
    except TimeoutError as exc:
        raise UpdateError("连接更新服务器超时") from exc
    except OSError as exc:
        raise UpdateError("无法连接更新服务器") from exc
    if status != 200:
        raise UpdateError(f"无法读取版本信息（HTTP {status}）")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("版本信息不是有效 JSON") from exc
    if not isinstance(data, dict):
        raise UpdateError("版本信息不完整")
    return data


def fetch_remote() -> dict:
    data = _read_json(VERSION_URL + "?t=" + str(int(time.time())), 20)
    code = data.get("versionCode")
    if isinstance(code, bool) or not isinstance(code, int) or code < 1:
        raise UpdateError("服务器上的版本信息不完整")
    name = data.get("versionName")
    if not isinstance(name, str) or not name.strip():
        name = str(code)
    notes = data.get("notes") if isinstance(data.get("notes"), str) else ""
    size = data.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        size = 0
    digest = data.get("sha256")
    if not isinstance(digest, str):
        digest = ""
    digest = digest.strip().lower()
    url = data.get("url") if isinstance(data.get("url"), str) else ""
    return {
        "versionCode": code,
        "versionName": name.strip(),
        "notes": notes.strip(),
        "url": url.strip(),
        "size": size,
        "sha256": digest,
    }


def is_newer(remote: dict) -> bool:
    return int(remote["versionCode"]) > local_version()[0]


def can_install(remote: dict) -> str:
    """Empty string when the package can be installed, otherwise the reason."""
    if not is_newer(remote):
        return "已是最新版本"
    if not remote.get("url") or not remote.get("sha256") or not remote.get("size"):
        return "新版本已登记，安装包还未上传"
    if len(remote["sha256"]) != 64 or any(ch not in "0123456789abcdef" for ch in remote["sha256"]):
        return "版本信息缺少安装包校验"
    if remote["size"] > MAX_BYTES:
        return "安装包过大"
    try:
        installer_url(remote["url"])
    except UpdateError as exc:
        return str(exc)
    return ""


def download(remote: dict, on_progress, cancel: threading.Event) -> Path:
    reason = can_install(remote)
    if reason:
        raise UpdateError(reason)
    url = installer_url(remote["url"])
    request = urllib.request.Request(url, headers={"User-Agent": "mom-live-desk/1"})
    try:
        response = _opener().open(request, timeout=60)
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"无法下载安装包（HTTP {exc.code}）") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ssl.SSLError):
            raise UpdateError("更新服务器证书校验失败") from exc
        raise UpdateError("无法下载安装包") from exc
    except (TimeoutError, OSError) as exc:
        raise UpdateError("无法下载安装包") from exc
    folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "mom_live" / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"mom-live-setup-{remote['versionCode']}.exe"
    partial = dest.with_suffix(".exe.part")
    digest = hashlib.sha256()
    got = 0
    expected = int(remote["size"])
    try:
        with response:
            length = response.headers.get("Content-Length")
            if length:
                try:
                    announced = int(length)
                except ValueError:
                    announced = 0
                if announced and announced != expected:
                    raise UpdateError("安装包大小与版本信息不一致")
            with partial.open("wb") as handle:
                while True:
                    if cancel.is_set():
                        raise UpdateError("已取消下载")
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > expected or got > MAX_BYTES:
                        raise UpdateError("安装包大小与版本信息不一致")
                    digest.update(chunk)
                    handle.write(chunk)
                    if on_progress is not None:
                        on_progress(got, expected)
        if got != expected or digest.hexdigest() != remote["sha256"]:
            raise UpdateError("安装包校验失败，已取消安装")
        partial.replace(dest)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return dest


def launch_installer(path: Path) -> None:
    subprocess.Popen(
        [str(path)],
        close_fds=True,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )


def open_dialog(
    parent: tk.Misc,
    colors: dict[str, str],
    logo: tk.PhotoImage | None = None,
    icon: tk.PhotoImage | None = None,
    pending: dict | None = None,
    on_installed=None,
) -> None:
    existing = getattr(parent, "_update_dialog", None)
    if existing is not None:
        try:
            if existing.winfo_exists():
                existing.lift()
                existing.focus_force()
                return
        except tk.TclError:
            pass

    code, name = local_version()
    box = tk.Toplevel(parent)
    parent._update_dialog = box
    box.title("更新")
    box.configure(bg=colors["BG"])
    box.resizable(False, False)
    box.transient(parent)
    box._icon = icon
    if icon is not None:
        try:
            box.iconphoto(False, icon)
        except tk.TclError:
            pass
    cancel = threading.Event()
    state = {"busy": False, "remote": pending}

    bar = tk.Frame(box, bg=colors["BAR"])
    bar.pack(fill="x")
    brand = tk.Frame(bar, bg=colors["BAR"])
    brand.pack(fill="x", padx=16, pady=14)
    if logo is not None:
        tk.Label(brand, image=logo, bg=colors["BAR"], bd=0).pack(side="left", padx=(0, 12))
    titles = tk.Frame(brand, bg=colors["BAR"])
    titles.pack(side="left", fill="x")
    tk.Label(
        titles,
        text=APP_NAME,
        bg=colors["BAR"], fg=colors["INK"],
        font=("Microsoft YaHei UI", 12),
    ).pack(anchor="w")
    tk.Label(
        titles,
        text="软件更新",
        bg=colors["BAR"], fg=colors["MUTED"],
        font=("Microsoft YaHei UI", 9),
    ).pack(anchor="w", pady=(2, 0))
    tk.Frame(box, bg=colors["TEAL"], height=2).pack(fill="x")

    body = tk.Frame(box, bg=colors["BG"])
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

    auto_var = tk.BooleanVar(value=auto_enabled())

    def save_auto() -> None:
        set_auto(bool(auto_var.get()))

    version_row = tk.Frame(form, bg=colors["PANEL"])
    version_row.pack(fill="x")
    tk.Label(
        version_row, text="当前版本", bg=colors["PANEL"], fg=colors["MUTED"],
        font=("Microsoft YaHei UI", 9),
    ).pack(side="left")
    tk.Label(
        version_row, text=name, bg=colors["PANEL"], fg=colors["TEAL"],
        font=("Microsoft YaHei UI", 12),
    ).pack(side="right")
    tk.Frame(form, bg=colors["LINE"], height=1).pack(fill="x", pady=12)

    auto_row = tk.Frame(form, bg=colors["PANEL"], cursor="hand2")
    auto_row.pack(fill="x")
    auto_text = tk.Label(
        auto_row, text="自动更新", bg=colors["PANEL"], fg=colors["INK"],
        font=("Microsoft YaHei UI", 11), cursor="hand2",
    )
    auto_text.pack(side="left")
    auto_mark = tk.Label(
        auto_row, text="", width=2, bg=colors["FIELD"], fg=colors["ON_TEAL"],
        font=("Microsoft YaHei UI", 10, "bold"), cursor="hand2",
        highlightthickness=1, highlightbackground=colors["LINE"],
    )
    auto_mark.pack(side="right")

    def paint_auto() -> None:
        on = bool(auto_var.get())
        auto_mark.configure(
            text="✓" if on else "",
            bg=colors["TEAL"] if on else colors["FIELD"],
            highlightbackground=colors["TEAL"] if on else colors["LINE"],
        )

    def toggle_auto(_event=None) -> None:
        auto_var.set(not bool(auto_var.get()))
        save_auto()
        paint_auto()

    for widget in (auto_row, auto_text, auto_mark):
        widget.bind("<Button-1>", toggle_auto)
    paint_auto()
    tk.Label(
        form,
        text="开启后，每次启动会检查更新。发现新版本时提示安装，不会直接覆盖正在使用的程序。",
        bg=colors["PANEL"], fg=colors["MUTED"],
        font=("Microsoft YaHei UI", 9),
        wraplength=340, justify="left", anchor="w",
    ).pack(anchor="w", pady=(6, 0))
    tk.Frame(form, bg=colors["LINE"], height=1).pack(fill="x", pady=12)

    status = tk.Label(
        form, text="", bg=colors["PANEL"], fg=colors["INK"],
        font=("Microsoft YaHei UI", 10), wraplength=340, justify="left", anchor="w",
    )
    status.pack(fill="x")
    notes = tk.Label(
        form, text="", bg=colors["PANEL"], fg=colors["MUTED"],
        font=("Microsoft YaHei UI", 9), wraplength=340, justify="left", anchor="w",
    )
    notes.pack(fill="x", pady=(4, 14))

    buttons = form

    def ui(fn) -> None:
        try:
            box.after(0, fn)
        except tk.TclError:
            return

    def set_status(text: str, mute: bool = False) -> None:
        status.configure(text=text, fg=colors["MUTED"] if mute else colors["INK"])

    def paint_install(enabled: bool, text: str | None = None) -> None:
        install_btn.configure(
            bg=colors["TEAL"] if enabled else colors["FIELD"],
            fg=colors["ON_TEAL"] if enabled else colors["MUTED"],
            highlightbackground=colors["TEAL"] if enabled else colors["LINE"],
            cursor="hand2" if enabled else "arrow",
        )
        if text is not None:
            install_btn.configure(text=text)
        install_btn.unbind("<Button-1>")
        if enabled:
            install_btn.bind("<Button-1>", lambda _event: install())

    def apply_remote(remote: dict | None, message: str = "") -> None:
        state["busy"] = False
        state["remote"] = remote
        check_btn.configure(state="normal", text="检查更新")
        if remote is None:
            paint_install(False)
            notes.configure(text="")
            set_status(message)
            return
        if is_newer(remote):
            reason = can_install(remote)
            set_status(reason or f"发现新版本  {remote['versionName']}")
            notes.configure(text=remote.get("notes") or "")
            paint_install(not reason)
            return
        notes.configure(text="")
        paint_install(False)
        set_status(f"已是最新版本  {name}", mute=True)

    def check() -> None:
        if state["busy"]:
            return
        state["busy"] = True
        paint_install(False)
        check_btn.configure(state="disabled", text="正在检查…")
        set_status("正在连接更新服务器…", mute=True)
        notes.configure(text="")

        def work() -> None:
            try:
                remote = fetch_remote()
            except UpdateError as exc:
                ui(lambda message=str(exc): apply_remote(None, message))
                return
            except Exception:
                logging.exception("update check failed")
                ui(lambda: apply_remote(None, "无法连接更新服务器"))
                return
            ui(lambda found=remote: apply_remote(found))

        threading.Thread(target=work, daemon=True).start()

    def install() -> None:
        remote = state.get("remote")
        if state["busy"] or not isinstance(remote, dict) or can_install(remote):
            return
        if not messagebox.askokcancel(
            "更新",
            f"将关闭本程序并安装 {remote['versionName']}。\n正在看的行情会停止。是否继续？",
            parent=box,
        ):
            return
        state["busy"] = True
        check_btn.configure(state="disabled")
        paint_install(True, "正在下载…")

        def progress(got: int, expected: int) -> None:
            pct = int(got * 100 / expected) if expected else 0
            ui(lambda value=pct: install_btn.configure(text=f"正在下载  {value}%"))

        def work() -> None:
            try:
                path = download(remote, progress, cancel)
                launch_installer(path)
            except UpdateError as exc:
                ui(lambda message=str(exc): fail(message))
                return
            except Exception:
                logging.exception("update install failed")
                ui(lambda: fail("安装包未能启动"))
                return
            ui(finish)

        threading.Thread(target=work, daemon=True).start()

    def fail(message: str) -> None:
        state["busy"] = False
        check_btn.configure(state="normal")
        paint_install(True, "下载并安装")
        set_status(message)
        status.configure(fg=colors["UP"])

    def finish() -> None:
        if on_installed is not None:
            on_installed()
        else:
            box.destroy()

    def close() -> None:
        cancel.set()
        if getattr(parent, "_update_dialog", None) is box:
            parent._update_dialog = None
        box.destroy()

    check_btn = tk.Button(
        buttons, text="检查更新", command=check,
        bg=colors["TEAL"], fg=colors["ON_TEAL"],
        activebackground=colors["TEAL"], activeforeground=colors["ON_TEAL"],
        relief="flat", bd=0, cursor="hand2",
        font=("Microsoft YaHei UI", 11),
    )
    check_btn.pack(fill="x", ipady=6)
    install_btn = tk.Label(
        buttons, text="下载并安装",
        bg=colors["FIELD"], fg=colors["MUTED"],
        highlightthickness=1, highlightbackground=colors["LINE"],
        font=("Microsoft YaHei UI", 11), cursor="arrow",
    )
    install_btn.pack(fill="x", pady=(8, 0), ipady=6)

    box.protocol("WM_DELETE_WINDOW", close)
    box.bind("<Escape>", lambda _event: close())
    box.update_idletasks()
    try:
        box.tk.eval(f"tk::PlaceWindow {box} center")
    except tk.TclError:
        pass
    if code <= 0:
        set_status("当前程序没有版本号", mute=True)
    if pending is not None:
        apply_remote(pending)
    box.focus_force()
