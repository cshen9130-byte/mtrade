"""Live 操作账户 rows from the running Rohon risk client's memory.

The grid is account money, not contract positions. Each account record
keeps 上日结存 at a fixed offset after the pointer to the account id.
This process must be allowed to read the client (Run as administrator).
"""

from __future__ import annotations

import argparse
import bisect
import csv
import ctypes
import json
import logging
import os
import sqlite3
import re
import string
import struct
import threading
import time
from ctypes import wintypes
from pathlib import Path

import app_paths

OUT = app_paths.data_dir() / "holdings_live.csv"
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.restype = wintypes.HANDLE

MEM_COMMIT = 0x1000
PAGE_READWRITE = 0x04
PAGE_GUARD = 0x100
ACCT = re.compile(rb"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]{1,11})\x00")
ACCT_ID = re.compile(rb"^[A-Za-z][A-Za-z0-9]{1,11}$")
_LEG = rb"[A-Za-z]{1,3}\d{3,4}(?:[CP]\d{1,6}|-[CP]-\d{1,6})?"
INST = re.compile(rb"^" + _LEG + rb"$")
# A spread such as ``SP m2705&m2709``. The position grid shows the two legs.
COMBO = re.compile(rb"^(?:(?:SP[CSD]?|IPS|STD|STG|PRT) )?" + _LEG + rb"&" + _LEG + rb"$")


def instrument_id(raw: bytes) -> bool:
    """An outright contract, or a spread order id. Position rows stay outrights."""
    return bool(INST.fullmatch(raw) or COMBO.fullmatch(raw))


def _price_ok(price: float, instrument: bytes) -> bool:
    """Outrights are positive. A spread trades at the leg difference, which can be negative."""
    if price != price or not -1e7 < price < 1e7:
        return False
    if COMBO.fullmatch(instrument):
        return True
    return 0.01 <= price < 1e7


SIDE = {"0": "买", "1": "卖"}
HEDGE = {"1": "投机", "2": "套利", "3": "套保"}
# 当前持仓 is a std::map keyed by "合约+账号+方向". Its row object points at
# grid cells: volume int at cell +0x5c, margin and price*multiplier at +0xa8.
CELL_VT = 0x00735478
VKEY = re.compile(
    rb"(?<![A-Za-z0-9+])([A-Za-z]{1,3}\d{3,4}(?:[CP]\d{1,6}|-[CP]-\d{1,6})?)\+([A-Za-z][A-Za-z0-9]{1,11})\+([01])\x00"
)
# Contract multiplier, so 最新价 = 持仓市值 / 持仓 / 乘数. Case matches the feed.
MULTIPLIER = {
    "AP": 10, "CF": 5, "CJ": 5, "CY": 5, "FG": 20, "JR": 20, "LR": 20, "MA": 10,
    "OI": 10, "PF": 5, "PK": 5, "PM": 10, "RI": 20, "RM": 10, "RS": 10, "SA": 20,
    "SF": 5, "SH": 30, "SM": 5, "SR": 10, "TA": 5, "UR": 20, "WH": 20, "ZC": 100,
    "PX": 5,
    "a": 10, "b": 10, "c": 10, "cs": 10, "eb": 5, "eg": 10, "i": 100, "j": 100,
    "jm": 60, "l": 5, "lh": 16, "m": 10, "p": 10, "pg": 20, "pp": 5, "rr": 10,
    "v": 5, "y": 10,
    "ag": 15, "al": 5, "ao": 20, "au": 1000, "bc": 5, "br": 5, "bu": 10, "cu": 5,
    "fu": 10, "hc": 10, "ni": 1, "pb": 5, "rb": 10, "ru": 10, "sn": 1, "sp": 10,
    "ss": 5, "zn": 5,
    "lu": 10, "nr": 10, "sc": 1000,
    "IC": 200, "IF": 300, "IH": 300, "IM": 200, "T": 10000, "TF": 10000,
    "TL": 10000, "TS": 20000,
}

# Doubles start at the 上日结存 field. The account-id pointer is 0x78 before it.
PRE = 0x00
MARGIN = 0x08
POS_PNL = 0x10
CLOSE_PNL = 0x38
FEE = 0x30
AVAILABLE = 0x40
WITHDRAW = 0x48
DEPOSIT = 0x50
CASH_OUT = 0x58
FROZEN_MARGIN = 0x88
FROZEN_FEE = 0x90
WARN_LINE = 0xA8
FORCE_LINE = 0xB0
CASH_FLOW = 0xB8
NET_COST = 0x150
PREMIUM = 0x128
PTR_BACK = 0x78
SPAN = NET_COST + 8

COLUMNS = [
    "账号",
    "动态权益",
    "保证金",
    "持盈",
    "平盈",
    "手续费",
    "冻结保证金",
    "冻结手续费",
    "可用",
    "追保风险度",
    "强平风险度",
    "上日结存",
    "风险度",
    "持盈比例",
    "可取",
    "总出入金",
    "净持仓成本",
]


class MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_uint64),
        ("AllocationBase", ctypes.c_uint64),
        ("AllocationProtect", wintypes.DWORD),
        ("_pad1", wintypes.DWORD),
        ("RegionSize", ctypes.c_uint64),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("_pad2", wintypes.DWORD),
    ]


_CLIENT_EXES = (b"rohonserverriskcontrol.exe", b"rhfk.exe")
_CLIENT_EXE_NAMES = ("RohonServerRiskControl.exe", "rhfk.exe")
CLIENT_FILE = app_paths.data_dir() / "ronghang.json"
_RESOLVED: Path | None | bool = False


class _PE32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_char * 260),
    ]


def _risk_pids() -> list[int]:
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    entry = _PE32()
    entry.dwSize = ctypes.sizeof(_PE32)
    found: list[int] = []
    ok = kernel32.Process32First(snap, ctypes.byref(entry))
    while ok:
        if entry.szExeFile.lower() in _CLIENT_EXES:
            found.append(int(entry.th32ProcessID))
        ok = kernel32.Process32Next(snap, ctypes.byref(entry))
    kernel32.CloseHandle(snap)
    return found


def _risk_pid() -> int:
    pids = _risk_pids()
    return pids[0] if pids else 0


def _folder_key(path: Path) -> str:
    try:
        return str(path.resolve()).casefold()
    except OSError:
        return str(path).casefold()


def _same_folder(left: Path | None, right: Path | None) -> bool:
    if left is None or right is None:
        return False
    if _folder_key(left) == _folder_key(right):
        return True
    try:
        if os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right))):
            return True
    except OSError:
        pass
    # Junctions, subst drives, and VM shared folders can resolve to different
    # strings for the same install. The config.dat file is the install identity.
    try:
        left_cfg = Path(left) / "config.dat"
        right_cfg = Path(right) / "config.dat"
        if left_cfg.is_file() and right_cfg.is_file() and os.path.samefile(left_cfg, right_cfg):
            return True
    except OSError:
        pass
    return False


def _process_image(pid: int) -> Path | None:
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return Path(buf.value)
    finally:
        kernel32.CloseHandle(handle)


def _pid_folder(pid: int) -> Path | None:
    image = _process_image(pid)
    if image is None:
        return None
    return client_folder(image, require_exe=True) or client_folder(image)


def find_pid() -> int:
    """The risk-client process that belongs to the selected install."""
    pids = _risk_pids()
    if not pids:
        raise SystemExit("融航风控端没有打开")
    folder = find_client()
    matched: list[int] = []
    unknown: list[int] = []
    for pid in pids:
        got = _pid_folder(pid)
        image = _process_image(pid)
        belongs = folder is not None and (
            _same_folder(got, folder)
            or (image is not None and _same_folder(image.parent, folder))
        )
        if belongs:
            matched.append(pid)
        elif got is None and image is None:
            unknown.append(pid)
    if matched:
        return matched[0]
    if folder is not None:
        # One open client whose path cannot be read is the usual single-install
        # case. Two open clients must not be guessed between.
        if len(pids) == 1 and unknown:
            return unknown[0]
        raise SystemExit("所选融航风控端没有打开。请先打开该目录里的风控端。")
    if len(pids) == 1:
        return pids[0]
    raise SystemExit("这台电脑上开了多个融航风控端。请在设置里选择要读取的融航路径。")


def _has_client_exe(folder: Path) -> bool:
    return any((folder / name).is_file() for name in _CLIENT_EXE_NAMES)


def client_folder(path: Path | str | None, *, require_exe: bool = False) -> Path | None:
    """Install directory: the folder that contains config.dat."""
    if not path:
        return None
    try:
        folder = Path(path).expanduser()
        if folder.is_file():
            folder = folder.parent
        folder = folder.resolve()
    except OSError:
        return None
    if (folder / "config.dat").is_file() and (not require_exe or _has_client_exe(folder)):
        return folder
    if not folder.is_dir():
        return None
    try:
        children = [item for item in folder.iterdir() if item.is_dir()]
    except OSError:
        return None
    for child in children:
        if (child / "config.dat").is_file() and (not require_exe or _has_client_exe(child)):
            return child.resolve()
    return None


def saved_client() -> Path | None:
    try:
        data = json.loads(CLIENT_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    raw = data.get("path") if isinstance(data, dict) else None
    if not raw:
        return None
    # The saved choice is explicit. config.dat is enough to keep it, even if
    # the exe check that discovery uses is briefly unavailable.
    return client_folder(raw)


def save_client(path: Path | str) -> Path:
    folder = client_folder(path)
    if folder is None:
        raise ValueError(f"not a Ronghang client folder: {path}")
    CLIENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"path": str(folder)}, ensure_ascii=False, indent=2) + "\n"
    tmp = CLIENT_FILE.with_suffix(".json.tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(CLIENT_FILE)
    remembered = saved_client()
    if remembered is None or not _same_folder(remembered, folder):
        raise OSError(f"could not remember ronghang path {folder}")
    global _RESOLVED, _MULT_BY_INST, _TICK_BY_INST, _BOOK_CACHE, _LOG_PATHS
    _RESOLVED = folder
    _MULT_BY_INST = None
    _TICK_BY_INST = None
    _BOOK_CACHE = None
    _LOG_PATHS = []
    return folder


def running_clients() -> list[Path]:
    """Install folders of every risk client that is open."""
    found: list[Path] = []
    for pid in _risk_pids():
        folder = _pid_folder(pid)
        if folder is not None:
            found.append(folder)
    return _unique(found)


def running_client() -> Path | None:
    """Directory of the selected risk client, when that copy is open."""
    opened = running_clients()
    chosen = saved_client() or _forced_client()
    if chosen is not None:
        for folder in opened:
            if _same_folder(folder, chosen):
                return folder
        return None
    if len(opened) == 1:
        return opened[0]
    return None


def _reg_str(key, name: str) -> str:
    import winreg

    try:
        value, kind = winreg.QueryValueEx(key, name)
    except OSError:
        return ""
    if kind != winreg.REG_SZ or not isinstance(value, str):
        return ""
    return value


def _registry_clients() -> list[Path]:
    import winreg

    roots = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    found: list[Path] = []
    for hive, key_path in roots:
        try:
            root = winreg.OpenKey(hive, key_path)
        except OSError:
            continue
        try:
            count = winreg.QueryInfoKey(root)[0]
            for index in range(count):
                try:
                    sub = winreg.OpenKey(root, winreg.EnumKey(root, index))
                except OSError:
                    continue
                try:
                    name = _reg_str(sub, "DisplayName")
                    lowered = name.lower()
                    if "融航" not in name and "rohon" not in lowered and "风控端" not in name:
                        continue
                    for field in ("InstallLocation", "DisplayIcon"):
                        raw = _reg_str(sub, field).strip().strip('"')
                        raw = raw.split(",")[0].strip().strip('"')
                        folder = client_folder(raw, require_exe=True) if raw else None
                        if folder is not None:
                            found.append(folder)
                            break
                finally:
                    winreg.CloseKey(sub)
        finally:
            winreg.CloseKey(root)
    return found


def _lnk_exe(path: Path) -> Path | None:
    try:
        text = path.read_bytes().decode("utf-16le", "ignore")
    except OSError:
        return None
    for match in re.finditer(r"[A-Za-z]:\\(?:[^\\\x00-\x1f]+\\){0,16}[^\\\x00-\x1f]+\.exe", text, re.I):
        candidate = Path(match.group(0))
        if candidate.name.lower() in {name.lower() for name in _CLIENT_EXE_NAMES}:
            return candidate
    return None


def _shortcut_clients() -> list[Path]:
    roots: list[Path] = []
    appdata = os.environ.get("APPDATA")
    programdata = os.environ.get("ProgramData")
    if appdata:
        roots.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    if programdata:
        roots.append(Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    roots.append(Path.home() / "Desktop")
    found: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        try:
            links = list(root.rglob("*.lnk"))
        except OSError:
            continue
        for link in links:
            label = link.name
            if "融航" not in label and "Rohon" not in label and "风控" not in label:
                continue
            folder = client_folder(_lnk_exe(link), require_exe=True)
            if folder is not None:
                found.append(folder)
    return found


def _fixed_drives() -> list[Path]:
    kernel32.GetLogicalDrives.restype = wintypes.DWORD
    kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetDriveTypeW.restype = wintypes.UINT
    mask = kernel32.GetLogicalDrives()
    drives: list[Path] = []
    for index, letter in enumerate(string.ascii_uppercase):
        if not mask & (1 << index):
            continue
        root = f"{letter}:\\"
        # Fixed and removable only. Network drives can stall on exists().
        if kernel32.GetDriveTypeW(root) in (2, 3):
            drives.append(Path(root))
    return drives


def _known_folder_clients() -> list[Path]:
    roots: list[Path] = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        raw = os.environ.get(env)
        if raw:
            roots.append(Path(raw))
    roots.extend(_fixed_drives())
    found: list[Path] = []
    for root in roots:
        folder = client_folder(root / "融航期货交易平台风控端", require_exe=True)
        if folder is not None:
            found.append(folder)
    return found


def _wechat_file_clients(base: Path) -> list[Path]:
    """Green package dropped in a WeChat files folder. Lists directories only."""
    found: list[Path] = []
    if not base.is_dir():
        return found
    try:
        accounts = [item for item in base.iterdir() if item.is_dir()]
    except OSError:
        return found
    for account in accounts:
        file_root = account / "msg" / "file"
        if not file_root.is_dir():
            continue
        try:
            months = [item for item in file_root.iterdir() if item.is_dir()]
        except OSError:
            continue
        for month in months:
            try:
                packs = [item for item in month.iterdir() if item.is_dir()]
            except OSError:
                continue
            for pack in packs:
                spots = [pack, pack / "风控端"]
                try:
                    spots.extend(child for child in pack.iterdir() if child.is_dir())
                except OSError:
                    pass
                for spot in spots:
                    folder = client_folder(spot, require_exe=True)
                    if folder is not None:
                        found.append(folder)
    return found


def _wechat_clients() -> list[Path]:
    home = Path.home()
    bases = [
        home / "Documents" / "xwechat_files",
        home / "Documents" / "WeChat Files",
        home / "xwechat_files",
        home / "WeChat Files",
    ]
    for drive in _fixed_drives():
        bases.append(drive / "微信" / "documents" / "xwechat_files")
        bases.append(drive / "微信" / "Documents" / "xwechat_files")
    found: list[Path] = []
    for base in bases:
        found.extend(_wechat_file_clients(base))
    return found


def _unique(folders: list[Path]) -> list[Path]:
    seen: set[str] = set()
    unique: list[Path] = []
    for folder in folders:
        key = _folder_key(folder)
        if key in seen:
            continue
        seen.add(key)
        unique.append(folder)
    return unique


def _forced_client() -> Path | None:
    raw = os.environ.get("MOM_RONGHANG_CLIENT")
    return client_folder(raw) if raw else None


def client_candidates() -> list[Path]:
    """Every install this machine can see, running copies first."""
    folders: list[Path] = []
    folders.extend(running_clients())
    folders.extend(_registry_clients())
    folders.extend(_shortcut_clients())
    folders.extend(_known_folder_clients())
    folders.extend(_wechat_clients())
    saved = saved_client()
    if saved is not None:
        folders.append(saved)
    forced = _forced_client()
    if forced is not None:
        folders.append(forced)
    return _unique(folders)


def find_client() -> Path | None:
    """The client folder to read config.dat from.

    The folder saved under 设置 → 融航路径 wins. A running copy is used only
    when that choice is missing and this machine has a single install.
    Several installs, and no saved choice, need the desk to ask.
    """
    global _RESOLVED
    forced = _forced_client()
    if forced is not None:
        _RESOLVED = forced
        return forced
    if _RESOLVED is not False:
        return _RESOLVED
    saved = saved_client()
    if saved is not None:
        _RESOLVED = saved
        return saved
    found = client_candidates()
    if len(found) == 1:
        _RESOLVED = found[0]
        return found[0]
    _RESOLVED = None
    return None


def config_path() -> Path | None:
    folder = find_client()
    if folder is None:
        return None
    path = folder / "config.dat"
    return path if path.is_file() else None


_BOOK_CACHE: tuple[str, float, set[str]] | None = None


def operator_accounts() -> set[str]:
    """Account ids on the 操作账户 grid.

    The client stores that list in VirAccount. The memory scan also accepts
    other money records (a fund-level account, a leftover copy). One of those
    was carrying the same figure in 动态权益 and 持盈, so the 持盈 total sat
    above Ronghang while 保证金, 平盈 and 手续费 still matched.
    """
    global _BOOK_CACHE
    path = config_path()
    if path is None:
        return set()
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return set()
    key = str(path)
    if _BOOK_CACHE is not None and _BOOK_CACHE[0] == key and _BOOK_CACHE[1] == stamp:
        return _BOOK_CACHE[2]
    names: set[str] = set()
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=0.5)
    except sqlite3.Error:
        return set()
    try:
        con.text_factory = lambda raw: raw.decode("gbk", "replace") if isinstance(raw, bytes) else str(raw)
        for (account,) in con.execute("SELECT account FROM VirAccount"):
            text = str(account or "").strip().lower()
            if text:
                names.add(text)
    except sqlite3.Error:
        return set()
    finally:
        con.close()
    _BOOK_CACHE = (key, stamp, names)
    return names


def read(handle, address: int, size: int) -> bytes:
    buf = (ctypes.c_char * size)()
    n = ctypes.c_size_t(0)
    ok = kernel32.ReadProcessMemory(
        handle, ctypes.c_void_p(address), buf, size, ctypes.byref(n)
    )
    if not ok:
        return b""
    return bytes(buf[: n.value])


def regions(handle):
    address = 0
    info = MBI()
    while address < 0x100000000:
        if not kernel32.VirtualQueryEx(
            handle, ctypes.c_void_p(address), ctypes.byref(info), ctypes.sizeof(info)
        ):
            break
        base, size = info.BaseAddress, info.RegionSize
        if size == 0:
            break
        prot = info.Protect & 0xFF
        if (
            info.State == MEM_COMMIT
            and prot == PAGE_READWRITE
            and not (info.Protect & PAGE_GUARD)
            and 0 < size <= 64 * 1024 * 1024
        ):
            yield base, size
        nxt = base + size
        if nxt <= address:
            break
        address = nxt


def snap(value: float) -> float:
    return 0.0 if abs(value) < 1e-4 else value


def money(blob: bytes, at: int) -> dict | None:
    if at < 0 or at + SPAN > len(blob):
        return None
    pre, margin, pos = struct.unpack_from("<ddd", blob, at + PRE)
    fee = struct.unpack_from("<d", blob, at + FEE)[0]
    close = struct.unpack_from("<d", blob, at + CLOSE_PNL)[0]
    equity = struct.unpack_from("<d", blob, at + 0x20)[0]
    available = struct.unpack_from("<d", blob, at + AVAILABLE)[0]
    withdraw = struct.unpack_from("<d", blob, at + WITHDRAW)[0]
    frozen_m = struct.unpack_from("<d", blob, at + FROZEN_MARGIN)[0]
    frozen_f = struct.unpack_from("<d", blob, at + FROZEN_FEE)[0]
    warn = struct.unpack_from("<d", blob, at + WARN_LINE)[0]
    force = struct.unpack_from("<d", blob, at + FORCE_LINE)[0]
    cash = struct.unpack_from("<d", blob, at + CASH_FLOW)[0]
    cost = struct.unpack_from("<d", blob, at + NET_COST)[0]
    # A zero on the Ronghang grid is sometimes a float speck below zero.
    # rx084's 保证金 was -2.7e-12, which is 0.00 on screen, and `0 <= margin`
    # then dropped the whole account: about 19.67M of 动态权益, its 平盈 and
    # its 冻结保证金, so 合计 sat under the risk client.
    pre = snap(pre)
    margin = snap(margin)
    fee = snap(fee)
    warn = snap(warn)
    force = snap(force)
    premium = snap(struct.unpack_from("<d", blob, at + PREMIUM)[0])
    deposit = snap(struct.unpack_from("<d", blob, at + DEPOSIT)[0])
    cash_out = snap(struct.unpack_from("<d", blob, at + CASH_OUT)[0])
    frozen_m = snap(frozen_m)
    frozen_f = snap(frozen_f)
    if not (0 <= pre < 1e12 and 0 <= margin < 1e12 and 100 <= equity < 1e12):
        return None
    if not (-1e9 < pos < 1e9 and -1e9 < close < 1e9 and 0 <= fee < 1e9):
        return None
    if not (-1e9 < premium < 1e9 and 0 <= deposit < 1e12 and 0 <= cash_out < 1e12):
        return None
    if not (0 <= frozen_m < 1e12 and 0 <= frozen_f < 1e9):
        return None
    if abs(equity - (pre + deposit - cash_out + pos + close - fee + premium)) > 0.05:
        return None
    floating = pos if pos > 0 else 0.0
    # rx376's stored 可用 sits under this formula (12 yuan, later 73) while
    # 动态权益 still matches to the cent. A fixed 20 yuan cutoff dropped the
    # whole account, about 5.02M of equity. The equity identity above is the
    # real check; 可用 may drift by a small fraction of equity.
    avail_limit = max(20.0, equity * 1e-4)
    if abs(available - (equity - margin - floating - frozen_m - frozen_f)) > avail_limit:
        return None
    if not (0 <= warn < 1e12 and 0 <= force < 1e12):
        return None
    return {
        "pre": pre,
        "margin": margin,
        "pos": pos,
        "close": close,
        "fee": fee,
        "equity": equity,
        "available": available,
        "withdraw": withdraw,
        "frozen_m": frozen_m,
        "frozen_f": frozen_f,
        "warn": warn,
        "force": force,
        "cash": cash,
        "cost": cost,
    }


# The 操作账户 grid also keeps a row with the account id inline. rx405 and
# rx406 are on that grid, and in the position book, but the pointer-to-name
# money record the scan usually reads was never allocated for them.
# Offsets are from the account id. 上日结存 is -1 on the live copy, and the
# same figure is 静态权益 at +405 plus 手续费 minus 平盈.
INLINE_PRE = 37
INLINE_FROZEN_M = 85
INLINE_FROZEN_F = 101
INLINE_MARGIN = 109
INLINE_FEE = 125
INLINE_CLOSE = 133
INLINE_POS = 141
INLINE_CASH = 149
INLINE_AVAILABLE = 157
INLINE_WITHDRAW = 165
INLINE_STATIC = 405
INLINE_EQUITY = 421
INLINE_SPAN = INLINE_EQUITY + 8


def inline_money(blob: bytes, at: int) -> dict | None:
    """One 操作账户 grid row whose account id is stored in the row itself."""
    if at < 0 or at + INLINE_SPAN > len(blob):
        return None
    if at > 0 and blob[at - 1] in b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789":
        return None
    name = blob[at : at + 12].split(b"\x00", 1)[0]
    if not ACCT_ID.match(name):
        return None
    pre = snap(struct.unpack_from("<d", blob, at + INLINE_PRE)[0])
    frozen_m = snap(struct.unpack_from("<d", blob, at + INLINE_FROZEN_M)[0])
    frozen_f = snap(struct.unpack_from("<d", blob, at + INLINE_FROZEN_F)[0])
    margin = snap(struct.unpack_from("<d", blob, at + INLINE_MARGIN)[0])
    fee = snap(struct.unpack_from("<d", blob, at + INLINE_FEE)[0])
    close = struct.unpack_from("<d", blob, at + INLINE_CLOSE)[0]
    pos = struct.unpack_from("<d", blob, at + INLINE_POS)[0]
    cash = struct.unpack_from("<d", blob, at + INLINE_CASH)[0]
    available = struct.unpack_from("<d", blob, at + INLINE_AVAILABLE)[0]
    withdraw = struct.unpack_from("<d", blob, at + INLINE_WITHDRAW)[0]
    static = struct.unpack_from("<d", blob, at + INLINE_STATIC)[0]
    equity = struct.unpack_from("<d", blob, at + INLINE_EQUITY)[0]
    if pre < 100:
        pre = snap(static - close + fee)
    if not (0 <= pre < 1e12 and 0 <= margin < 1e12 and 100 <= equity < 1e12):
        return None
    if not (-1e9 < pos < 1e9 and -1e9 < close < 1e9 and 0 <= fee < 1e9):
        return None
    if not (0 <= frozen_m < 1e12 and 0 <= frozen_f < 1e9):
        return None
    if not (-1e12 < cash < 1e12 and 0 <= static < 1e12):
        return None
    if abs(equity - (static + pos)) > 0.05:
        return None
    if abs(equity - (pre + pos + close - fee)) > 0.05:
        return None
    floating = pos if pos > 0 else 0.0
    avail_limit = max(20.0, equity * 1e-4)
    if abs(available - (equity - margin - floating - frozen_m - frozen_f)) > avail_limit:
        return None
    return {
        "pre": pre,
        "margin": margin,
        "pos": pos,
        "close": close,
        "fee": fee,
        "equity": equity,
        "available": available,
        "withdraw": withdraw,
        "frozen_m": frozen_m,
        "frozen_f": frozen_f,
        "warn": 0.0,
        "force": 0.0,
        "cash": cash,
        "cost": 0.0,
        "account": name.decode("ascii"),
    }


def grid_accounts(blobs: list[tuple[int, bytes]], known: dict[str, dict]) -> list[dict]:
    """Grid rows for accounts the pointer scan did not return.

    Copies of a row sit in several places, and an older copy can still satisfy
    the equity check. The live copies are the ones whose 动态权益, 保证金 and
    持盈 match the pointer records. A missing account is taken from that same
    address span.
    """
    found: list[tuple[int, dict]] = []
    matched: list[int] = []
    for base, data in blobs:
        if len(data) < INLINE_SPAN:
            continue
        for match in ACCT.finditer(data):
            at = match.start(1)
            row = inline_money(data, at)
            if row is None:
                continue
            addr = base + at
            found.append((addr, row))
            prev = known.get(row["account"].lower())
            if prev is None:
                continue
            if (
                abs(prev["equity"] - row["equity"]) < 0.05
                and abs(prev["margin"] - row["margin"]) < 0.05
                and abs(prev["pos"] - row["pos"]) < 0.05
            ):
                matched.append(addr)
    if not matched:
        return []
    # Copies of the same account sit in several panes. The live 操作账户 copy
    # is the one whose neighbouring rows still match the pointer book. A wide
    # address span is not enough: another pane can sit inside that span and
    # carry a different 持盈.
    matched_set = set(matched)
    best: dict[str, tuple[int, int, int, dict]] = {}
    for addr, row in found:
        key = row["account"].lower()
        if key in known:
            continue
        near = 0
        for other, other_row in found:
            if other in matched_set and abs(other - addr) <= 0x3000:
                near += 1
        if near <= 0:
            continue
        row = dict(row)
        row["_addr"] = addr
        row["_inline"] = True
        filled = sum(1 for value in row.values() if isinstance(value, float) and value)
        prev = best.get(key)
        rank = (near, filled, addr)
        if prev is None or rank > prev[:3]:
            best[key] = (near, filled, addr, row)
    return [item[3] for item in best.values()]


def cstr(raw: bytes) -> bytes:
    return raw.split(b"\x00", 1)[0]


def parse_position(blob: bytes, off: int) -> dict | None:
    if off < 0 or off + 128 > len(blob):
        return None
    # Hedge byte 0 still carries the two open prices. It is not a grid row.
    if blob[off + 86] not in b"01" or blob[off + 87] not in b"0123":
        return None
    account = cstr(blob[off : off + 13])
    broker = cstr(blob[off + 13 : off + 24])
    product = cstr(blob[off + 24 : off + 55])
    inst = cstr(blob[off + 55 : off + 86])
    if not ACCT_ID.match(account) or not INST.match(inst):
        return None
    if product and not inst.lower().startswith(product.lower()):
        return None
    volume = struct.unpack_from("<i", blob, off + 88)[0]
    today = struct.unpack_from("<i", blob, off + 120)[0]
    margin, avg_price, last_price = struct.unpack_from("<ddd", blob, off + 96)
    if not (0 < volume <= 100000 and 0 <= today <= 100000):
        return None
    # A denormal double is > 0 and used to pass as an open price.
    if not (0.01 <= avg_price < 1e7):
        avg_price = 0.0
    if not (0 <= margin < 1e12 and 0.01 <= last_price < 1e7):
        return None
    return {
        "account": account.decode("ascii"),
        "broker": broker.decode("ascii", "replace"),
        "instrument": inst.decode("ascii"),
        "side": SIDE.get(chr(blob[off + 86]), "?"),
        "hedge": HEDGE.get(chr(blob[off + 87]), "投机"),
        "_price_only": blob[off + 87] == ord("0"),
        "volume": volume,
        "today": today,
        "today_known": True,
        "margin": margin,
        "avg_price": avg_price,
        "last_price": last_price,
        "market_value": 0.0,
    }


def _apply_open_prices(pos: dict, src: dict, replace_hedge: bool = True) -> None:
    """Copy 逐日开仓均价, 逐笔开仓均价 and 今仓 off a position callback.

    The callback stores margin, then priceByvol, then price. priceByvol is
    逐日开仓均价 and price is 逐笔开仓均价. The quote, not this record,
    supplies 最新价. Ronghang's 逐笔浮盈 is (最新价 - price) times the
    contract unit, so a detail record must not replace these two prices.
    """
    day = src.get("avg_price") or 0.0
    trade = src.get("last_price") or 0.0
    if day:
        pos["day_avg"] = day
        pos["avg_price"] = day
    if trade:
        pos["trade_avg"] = trade
    if day and trade:
        pos["_inline_avg"] = True
    today = src.get("today")
    if src.get("today_known") and today is not None and 0 <= today <= pos["volume"]:
        pos["today"] = today
        pos["today_known"] = True
    if replace_hedge:
        if src.get("hedge") and src["hedge"] != "?":
            pos["hedge"] = src["hedge"]
        if src.get("broker"):
            pos["broker"] = src["broker"]


def parse_detail(data: bytes, off: int, handle=None) -> dict | None:
    """持仓明细 record: two averages, two floating P&Ls, market value, and cost.

    Offsets are from the margin double. Volume sits 4 bytes before that double,
    and 今仓 is the int at +0x10. 持仓成本 is 逐笔均价 times the contract unit, so
    the multiplier check divides by 逐笔开仓均价. The P&L has to match the price
    move implied by 持仓市值, so a random run of doubles is rejected.
    """
    if off < 8 or off + 0xA8 > len(data):
        return None
    margin = struct.unpack_from("<d", data, off)[0]
    if not (1 <= margin < 1e12):
        return None
    volume = struct.unpack_from("<i", data, off - 4)[0]
    today, gap_v, repeat, gap_t = struct.unpack_from("<iiii", data, off + 0x10)
    if gap_v or gap_t or repeat != volume:
        return None
    if not (0 < volume <= 100000 and 0 <= today <= volume):
        return None
    day_avg, gap_a, trade_avg = struct.unpack_from("<ddd", data, off + 0x20)
    if not (0 < day_avg < 1e7 and abs(gap_a) < 1e-4 and 0 < trade_avg < 1e7):
        return None
    if abs(struct.unpack_from("<d", data, off + 0x08)[0]) > 1e-4:
        return None
    day_pnl, trade_pnl = struct.unpack_from("<dd", data, off + 0x48)
    if not (-1e9 < day_pnl < 1e9 and -1e9 < trade_pnl < 1e9):
        return None
    value = struct.unpack_from("<d", data, off + 0x68)[0]
    cost = struct.unpack_from("<d", data, off + 0xA0)[0]
    if not (0 < value < 1e12 and 0 < cost < 1e12):
        return None
    unit = cost / trade_avg
    multiple = unit / volume
    nearest = round(multiple)
    if not (1 <= nearest <= 100000 and abs(multiple - nearest) < 0.02):
        return None
    last = value / unit
    if not (0 < last < 1e7):
        return None
    long_pnl = (last - day_avg) * unit
    short_pnl = -long_pnl
    trade_move = (last - trade_avg) * unit
    # The live row writes profit a moment before market value, so the two
    # disagree while a price is moving. A named row is still that position.
    pnl_matches = (
        min(abs(day_pnl - long_pnl), abs(day_pnl - short_pnl)) <= 1
        and min(abs(trade_pnl - trade_move), abs(trade_pnl + trade_move)) <= 1
    )
    if not pnl_matches:
        if handle is None or off < 0x54:
            return None
        acct_ptr = struct.unpack_from("<I", data, off - 0x54)[0]
        inst_ptr = struct.unpack_from("<I", data, off - 0x34)[0]
        if _owner_text(handle, acct_ptr, inst_ptr) == ("", ""):
            return None
    side_b = data[off - 8]
    return {
        "volume": volume,
        "today": today,
        "margin": margin,
        "day_avg": day_avg,
        "trade_avg": trade_avg,
        "day_pnl": day_pnl,
        "trade_pnl": trade_pnl,
        "market_value": value,
        "cost": cost,
        "last": last,
        "side": SIDE.get(chr(side_b), "") if side_b in (ord("0"), ord("1")) else "",
        "mult": nearest,
        "unit": unit,
    }


class Image:
    def __init__(self, blobs: list[tuple[int, bytes]]):
        self.blobs = sorted(blobs, key=lambda item: item[0])
        self.bases = [item[0] for item in self.blobs]

    def read(self, addr: int, size: int) -> bytes:
        index = bisect.bisect_right(self.bases, addr) - 1
        if index < 0:
            return b""
        base, data = self.blobs[index]
        if addr < base or addr >= base + len(data):
            return b""
        off = addr - base
        return data[off : off + size]


def cell_value(image: Image, ptr: int) -> tuple[int, float] | None:
    blob = image.read(ptr, 0xB0)
    if len(blob) < 0xB0 or struct.unpack_from("<I", blob, 0)[0] != CELL_VT:
        return None
    return struct.unpack_from("<i", blob, 0x5C)[0], struct.unpack_from("<d", blob, 0xA8)[0]


_OPTION = re.compile(r"^[A-Za-z]{1,3}\d{3,4}(?:[CP]\d+|-[CP]-\d+)$")


def _is_option(instrument: str) -> bool:
    """True for a call or put such as SF701C6000. A plain future does not match."""
    return bool(_OPTION.match(instrument or ""))


def product_of(instrument: str) -> str:
    end = 0
    while end < len(instrument) and instrument[end].isalpha():
        end += 1
    return instrument[:end]


_MULT_BY_INST: dict[str, float] | None = None
_TICK_BY_INST: dict[str, float] | None = None


def _load_contracts() -> None:
    """Multiplier and minimum price step from the client instrument master."""
    global _MULT_BY_INST, _TICK_BY_INST
    if _MULT_BY_INST is not None and _TICK_BY_INST is not None:
        return
    mults: dict[str, float] = {}
    ticks: dict[str, float] = {}
    path = config_path()
    if path is not None:
        try:
            import sqlite3

            con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            for name, mult, tick in con.execute("select InstrumentName, volumemul, PriceTick from Instrument"):
                if isinstance(name, bytes):
                    name = name.decode("gbk", "replace")
                if not name:
                    continue
                if mult:
                    mults[str(name)] = float(mult)
                if tick:
                    ticks[str(name)] = float(tick)
            con.close()
        except (OSError, sqlite3.Error):
            mults, ticks = {}, {}
    _MULT_BY_INST = mults
    _TICK_BY_INST = ticks


def multiplier(instrument: str) -> float | None:
    """Contract multiplier. The client master wins; the table above fills gaps."""
    _load_contracts()
    looked = (_MULT_BY_INST or {}).get(instrument)
    if looked:
        return looked
    return MULTIPLIER.get(product_of(instrument))


def price_tick(instrument: str) -> float:
    """Minimum price step. 0 when the master has no row for this contract."""
    _load_contracts()
    return (_TICK_BY_INST or {}).get(instrument) or 0.0


def _on_tick(price: float, tick: float) -> bool:
    """True when price lands on the contract's minimum step. 最新价 always does."""
    if not tick or tick <= 0 or not price:
        return False
    stepped = round(price / tick) * tick
    return abs(price - stepped) <= max(tick * 1e-4, 1e-6)


def _near_cell(price: float, cell: float) -> bool:
    if not price or not (0 < price < 1e7):
        return False
    if not cell:
        return True
    return abs(price - cell) <= cell * 0.02


def _mark_price(cell: float, quote: float, detail: float, tick: float) -> float:
    """The 最新价 Ronghang multiplies into 逐日浮盈 and 逐笔浮盈.

    That price sits on the contract tick, a few steps from the 持仓市值 cell.
    A quote off the tick is a reused block: it moves both profit totals by
    the same amount and must not beat a real tick.
    """
    if _near_cell(quote, cell) and _on_tick(quote, tick):
        return quote
    if _near_cell(detail, cell) and _on_tick(detail, tick):
        if not cell or not tick or abs(detail - cell) >= tick * 0.5:
            return detail
    if quote and _near_cell(quote, cell):
        return quote
    if _near_cell(detail, cell) and _on_tick(detail, tick):
        return detail
    return cell


def _cents(value: float) -> float:
    """Round half away from zero to a fen, which is how the footer adds a column."""
    sign = 1.0 if value >= 0 else -1.0
    return sign * (int(abs(value) * 100 + 0.5) / 100.0)


def _pnl(price: float, avg: float, sign: int, mult: float, vol: float, tick: float) -> float:
    """Floating profit. Fills trade on the tick, so the result is a multiple of tick × multiplier.

    The monitor log keeps six decimals of the open average. On a bond future that
    cuts a fen or two off an otherwise whole number.
    """
    raw = (price - avg) * sign * mult * vol
    quantum = (tick or 0.0) * mult
    if quantum > 0:
        snapped = round(raw / quantum) * quantum
        if abs(raw - snapped) <= max(quantum * 0.2, 0.05):
            return _cents(snapped)
    return _cents(raw)


_QUOTE_CLOCK = re.compile(rb"^[0-2][0-9]:[0-5][0-9]:[0-5][0-9]$")
# Snapshot finds quotes in the first memory walk, then spends minutes on
# 持仓明细. The published 当前持仓 rows come from the live map during that
# walk, so they need these addresses before the snapshot returns.
_QUOTE_ADDRS: dict[str, list[int]] = {}


def parse_quote(data: bytes, at: int) -> dict | None:
    """One market quote. Offsets are from the contract id.

    最新价 is at +71 and 市场持仓量 is the double at +143. The update clock
    sits at +199. Several copies stay in memory; the caller keeps the newest.
    """
    if at < 0 or at + 208 > len(data):
        return None
    if data[at + 31 : at + 34] != b"\x00\x00\x00":
        return None
    instrument = cstr(data[at : at + 31])
    if not INST.fullmatch(instrument):
        return None
    clock = data[at + 199 : at + 207]
    if _QUOTE_CLOCK.fullmatch(clock) is None or data[at + 207] != 0:
        return None
    last = struct.unpack_from("<d", data, at + 71)[0]
    pre = struct.unpack_from("<d", data, at + 79)[0]
    high = struct.unpack_from("<d", data, at + 111)[0]
    low = struct.unpack_from("<d", data, at + 119)[0]
    oi = struct.unpack_from("<d", data, at + 143)[0]
    traded = struct.unpack_from("<i", data, at + 127)[0]

    def price(value: float) -> bool:
        return value == value and 0.5 < value < 1e7

    if not (price(last) and price(pre) and price(high) and price(low)):
        return None
    if not (oi == oi and 0 <= oi < 1e8 and abs(oi - round(oi)) < 0.05 and traded >= 0):
        return None
    return {
        "instrument": instrument.decode(),
        "last": last,
        "pre_settle": pre,
        "oi": int(round(oi)),
        "volume": traded,
        "clock": clock.decode(),
    }


def _keep_quote(quotes: dict, quote: dict) -> None:
    """Keep the newest on-tick copies. One address goes stale within a second."""
    aligned = _on_tick(quote["last"], price_tick(quote["instrument"]))
    rank = (1 if aligned else 0, _quote_rank(quote["clock"]), quote["volume"])
    bucket = quotes.setdefault(quote["instrument"], [])
    bucket.append((rank, quote))
    bucket.sort(key=lambda item: item[0], reverse=True)
    del bucket[8:]
    addr = quote.get("_addr") or 0
    if addr:
        _QUOTE_ADDRS[quote["instrument"]] = [item[1]["_addr"] for item in bucket if item[1].get("_addr")]


def _bind_quote_addrs(pos: dict) -> None:
    """Give a map row the quote copies found by the current scan."""
    cached = list(_QUOTE_ADDRS.get(pos.get("instrument") or "") or [])
    current = list(pos.get("_quote_addrs") or [])
    single = pos.get("_quote") or 0
    if single and single not in current:
        current.insert(0, single)
    if not cached and not current:
        return
    merged: list[int] = []
    for addr in cached + current:
        if addr and addr not in merged:
            merged.append(addr)
    pos["_quote_addrs"] = merged[:8]
    if merged:
        pos["_quote"] = merged[0]


def _freshest_quote(handle, pos: dict) -> dict | None:
    """The quote copy whose clock is newest and whose last is on the tick."""
    _bind_quote_addrs(pos)
    addrs = list(pos.get("_quote_addrs") or [])
    single = pos.get("_quote") or 0
    if single and single not in addrs:
        addrs.insert(0, single)
    inst = pos.get("instrument") or ""
    tick = price_tick(inst)
    best = None
    best_rank = None
    for addr in addrs:
        quote = _read_quote(handle, addr)
        if quote is None or quote["instrument"] != inst:
            continue
        rank = (1 if _on_tick(quote["last"], tick) else 0, _quote_rank(quote["clock"]), quote["volume"])
        if best_rank is None or rank > best_rank:
            best_rank = rank
            quote["_addr"] = addr
            best = quote
    return best


def _quote_rank(clock: str) -> int:
    """Prefer the quote whose clock is closest to now. Higher is newer."""
    hour, minute, second = (int(part) for part in clock.split(":"))
    stamp = hour * 3600 + minute * 60 + second
    now = time.localtime()
    now_s = now.tm_hour * 3600 + now.tm_min * 60 + now.tm_sec
    age = now_s - stamp
    if age < -120:
        age += 86400
    return -max(age, 0)


def parse_virtual(image: Image, data: bytes, off: int, inst: str, account: str, side_ch: str) -> dict | None:
    """One 当前持仓 row. `off` is the map node's key string (pointer, size, capacity)."""
    if off + 0x3C > len(data):
        return None
    size_s, cap = struct.unpack_from("<II", data, off + 4)
    expect = len(inst) + len(account) + 3
    if size_s != expect or not expect <= cap <= 64:
        return None
    row = image.read(struct.unpack_from("<I", data, off + 0x0C)[0], 0x30)
    if len(row) < 0x30:
        return None
    slots = image.read(struct.unpack_from("<I", row, 0x2C)[0], 28)
    if len(slots) < 28:
        return None
    vol_ptr = struct.unpack_from("<I", slots, 8)[0]
    mar_ptr = struct.unpack_from("<I", slots, 20)[0]
    val_ptr = struct.unpack_from("<I", slots, 24)[0]
    volume_cell = cell_value(image, vol_ptr)
    margin_cell = cell_value(image, mar_ptr)
    value_cell = cell_value(image, val_ptr)
    if volume_cell is None or margin_cell is None:
        return None
    volume = volume_cell[0]
    margin = margin_cell[1]
    if not (0 < volume <= 100000 and 0 <= margin < 1e12):
        return None
    # The pointer at string+0x28 is not 今仓. Leave it unknown until the
    # detail record, which stores 今仓 at a fixed offset, is bound.
    today = 0
    last = 0.0
    market_value = 0.0
    multiple = MULTIPLIER.get(product_of(inst))
    if value_cell is not None and value_cell[1] > 0:
        market_value = value_cell[1]
        if multiple:
            price = (value_cell[1] / volume) / multiple
            if 0 < price < 1e7:
                last = round(price, 4)
    return {
        "account": account,
        "broker": "",
        "instrument": inst,
        "side": SIDE.get(side_ch, "?"),
        "hedge": "投机",
        "volume": volume,
        "today": today,
        "today_known": False,
        "margin": margin,
        "avg_price": 0.0,
        "last_price": last,
        "market_value": market_value,
        # The grid cell is the 持仓市值 Ronghang sums. A quote pointer goes
        # stale within a minute and must not replace it.
        "_cell_mv": market_value,
        "_vol_cell": vol_ptr,
        "_mar_cell": mar_ptr,
        "_val_cell": val_ptr,
    }


def _owner_text(handle, acct_ptr: int, inst_ptr: int) -> tuple[str, str]:
    """Account and contract named by the live 持仓明细 row."""
    def text(ptr: int) -> str:
        if ptr < 0x10000:
            return ""
        blob = read(handle, ptr, 24)
        cut = blob.find(b"\x00")
        if not (0 < cut <= 16):
            return ""
        try:
            return blob[:cut].decode("ascii")
        except UnicodeDecodeError:
            return ""

    account, inst = text(acct_ptr), text(inst_ptr)
    if ACCT_ID.fullmatch(account.encode()) and INST.fullmatch(inst.encode()):
        return account, inst
    return "", ""


def _from_fills(pos: dict, fills: dict) -> dict | None:
    """今仓, 昨仓 and the two open prices, from the open fills of one position.

    逐笔 is the volume-weighted trade price. 逐日 uses that price for lots
    opened today and 昨结算 for lots carried overnight. Ronghang's 当前持仓
    is that pair, so the floating profit follows from the latest price.
    """
    hedge = pos.get("hedge") or ""
    rows = [
        fill
        for fill in fills.values()
        if fill["account"] == pos["account"]
        and fill["instrument"] == pos["instrument"]
        and fill["side"] == pos["side"]
        and (not hedge or hedge == "?" or fill["hedge"] == hedge)
    ]
    if not rows:
        return None
    volume = sum(fill["volume"] for fill in rows)
    if volume != pos["volume"]:
        return None
    today = sum(fill["volume"] for fill in rows if fill["kind"] == "今仓")
    covered = {"today": today, "today_known": True}
    if any(fill["kind"] != "今仓" and not (fill["pre_settle"] > 0) for fill in rows):
        return covered
    trade_cash = 0.0
    day_cash = 0.0
    for fill in rows:
        trade_cash += fill["open_price"] * fill["volume"]
        if fill["kind"] == "今仓":
            day_cash += fill["open_price"] * fill["volume"]
        else:
            day_cash += fill["pre_settle"] * fill["volume"]
    covered["trade_avg"] = trade_cash / volume
    covered["day_avg"] = day_cash / volume
    covered["avg_price"] = covered["day_avg"]
    return covered


_POS_CB = re.compile(
    rb"OnR(?:tn|spQry)InvestorPosition - "
    rb"\[(?P<account>[^\[\]]*)\]\[(?P<broker>[^\[\]]*)\]\[(?P<instrument>[^\[\]]*)\], "
    rb"'(?P<direction>.)', '(?P<hedge>.)', "
    rb"(?P<volume>-?\d+), (?P<today>-?\d+), (?P<frozen>-?\d+), "
    rb"(?P<margin>-?\d+(?:\.\d+)?), (?P<day>-?\d+(?:\.\d+)?), "
    rb"(?P<trade>-?\d+(?:\.\d+)?)"
)
_LOG_BOOK: dict[tuple, tuple] = {}
_LOG_CLOSED: set[tuple] = set()
_LOG_HEDGES: dict[tuple, set] = {}
# (account, instrument, side) -> hedge names. 当前持仓 checks this instead of
# scanning every callback key once per row.
_LOG_OPEN_SIDES: dict[tuple, set] = {}
_LOG_CLOSED_SIDES: dict[tuple, set] = {}
_LOG_STAMP: tuple | None = None
_LOG_PATHS: list[Path] = []
_LOG_SCAN = 0.0
_LOG_NEXT: dict[str, int] = {}
_LOG_FILES: tuple[str, ...] = ()
_LOG_CHECK = 0.0
_LOG_LOCK = threading.RLock()


def _monitor_logs() -> list[Path]:
    """Every RHMonitor log, oldest first. Scanned at most every few seconds.

    A new day starts a short file. That file only repeats the contracts that
    just changed, so the newest file alone drops the rest of the open prices
    and 逐笔浮盈 collapses toward 逐日浮盈.
    """
    global _LOG_PATHS, _LOG_SCAN
    now = time.perf_counter()
    if _LOG_PATHS and now - _LOG_SCAN < 5:
        return _LOG_PATHS
    _LOG_SCAN = now
    folder = find_client()
    if folder is None:
        _LOG_PATHS = []
        return []
    logs = [
        path
        for path in (folder / "log_files").rglob("RHMonitor_*.log")
        if path.is_file() and path.stat().st_size > 0
    ]
    logs.sort(key=lambda path: path.stat().st_mtime)
    _LOG_PATHS = logs
    return logs


def _hot_logs(paths: list[Path]) -> list[Path]:
    """Today and yesterday. Night session files keep growing after midnight.

    Older files stay in the open-price book from the first read. Stating
    every historical file on each tick made 最新价 sit still for minutes.
    """
    today = time.strftime("%Y-%m-%d")
    yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
    hot = []
    for path in paths:
        text = str(path)
        if today in text or yesterday in text:
            hot.append(path)
    return hot


def _apply_pos_chunk(data: bytes, book: dict, closed: set, hedges: dict) -> None:
    """Fold callback lines into the open-price book. Later lines win."""
    for match in _POS_CB.finditer(data):
        account = match.group("account").decode("ascii", "ignore")
        inst = match.group("instrument").decode("ascii", "ignore")
        side = SIDE.get(chr(match.group("direction")[0]), "")
        hedge = HEDGE.get(chr(match.group("hedge")[0]), "")
        volume = int(match.group("volume"))
        day = float(match.group("day"))
        trade = float(match.group("trade"))
        if not account or not inst or not side or not hedge:
            continue
        key = (account, inst, side, hedge)
        # A close prints volume 0 and zero prices. That line has to drop
        # the contract. Skipping it left the old size in the book, and the
        # leftover struct still became a 当前持仓 row after VirPosDlg
        # removed the map record. rx084 pp2705 closed at 10:35 this way.
        if volume <= 0:
            book.pop(key, None)
            closed.add(key)
            used = hedges.get((account, inst, side))
            if used is not None:
                used.discard(hedge)
            continue
        if not (0 < day < 1e7 and 0 < trade < 1e7):
            continue
        today = int(match.group("today"))
        frozen = int(match.group("frozen"))
        book[key] = (day, trade, volume, today, frozen)
        closed.discard(key)
        hedges.setdefault((account, inst, side), set()).add(hedge)


def _alias_opens(book: dict, hedges: dict) -> None:
    """One hedge on a contract is also stored without the hedge byte."""
    for key in [key for key in book if not key[3]]:
        book.pop(key, None)
    for (account, inst, side), used in hedges.items():
        if len(used) == 1:
            row = book.get((account, inst, side, next(iter(used))))
            if row is not None:
                book[(account, inst, side, "")] = row


def _index_log_sides() -> None:
    """Remember which hedges are open or closed on each account contract."""
    global _LOG_OPEN_SIDES, _LOG_CLOSED_SIDES
    open_sides: dict[tuple, set] = {}
    closed_sides: dict[tuple, set] = {}
    for account, inst, side, hedge in _LOG_BOOK:
        if hedge:
            open_sides.setdefault((account, inst, side), set()).add(hedge)
    for account, inst, side, hedge in _LOG_CLOSED:
        if hedge:
            closed_sides.setdefault((account, inst, side), set()).add(hedge)
    _LOG_OPEN_SIDES = open_sides
    _LOG_CLOSED_SIDES = closed_sides


def _consume_log(path: Path, start: int) -> tuple[bytes, int]:
    """Complete lines appended after `start`. A partial last line stays put."""
    try:
        with path.open("rb") as handle:
            handle.seek(start)
            data = handle.read()
    except OSError:
        return b"", start
    if not data:
        return b"", start
    if data[-1:] != b"\n":
        cut = data.rfind(b"\n")
        if cut < 0:
            return b"", start
        data = data[: cut + 1]
    return data, start + len(data)


def _refresh_logged_opens() -> None:
    """Bring the open-price book up to the logs.

    The first pass reads every RHMonitor file, oldest first, the same way a
    full scan does. After that only appended lines are applied, so a tick
    does not reread the history. A new file is read from the start. A
    shortened file rebuilds the book, because those are no longer a pure append.
    """
    global _LOG_BOOK, _LOG_CLOSED, _LOG_HEDGES, _LOG_STAMP, _LOG_NEXT, _LOG_FILES
    paths = _monitor_logs()
    if not paths:
        return
    names = tuple(str(path) for path in paths)

    def rebuild() -> bool:
        global _LOG_BOOK, _LOG_CLOSED, _LOG_HEDGES, _LOG_STAMP, _LOG_NEXT, _LOG_FILES
        book: dict[tuple, tuple] = {}
        closed: set[tuple] = set()
        hedges: dict[tuple, set] = {}
        nxt: dict[str, int] = {}
        for path in paths:
            name = str(path)
            data, offset = _consume_log(path, 0)
            _apply_pos_chunk(data, book, closed, hedges)
            nxt[name] = offset
        if not book and not closed:
            return False
        _alias_opens(book, hedges)
        _LOG_BOOK = book
        _LOG_CLOSED = closed
        _LOG_HEDGES = hedges
        _LOG_NEXT = nxt
        _LOG_FILES = names
        _LOG_STAMP = names
        _index_log_sides()
        return True

    if _LOG_STAMP is None:
        rebuild()
        return
    known = set(_LOG_FILES)
    changed = False
    for path in paths:
        name = str(path)
        if name in known:
            continue
        data, offset = _consume_log(path, 0)
        _LOG_NEXT[name] = offset
        if data:
            _apply_pos_chunk(data, _LOG_BOOK, _LOG_CLOSED, _LOG_HEDGES)
            changed = True
    try:
        for path in _hot_logs(paths):
            name = str(path)
            size = path.stat().st_size
            done = _LOG_NEXT.get(name, 0)
            if size < done:
                rebuild()
                return
            if size <= done:
                continue
            data, offset = _consume_log(path, done)
            if not data:
                continue
            _apply_pos_chunk(data, _LOG_BOOK, _LOG_CLOSED, _LOG_HEDGES)
            _LOG_NEXT[name] = offset
            changed = True
    except OSError:
        return
    _LOG_FILES = names
    if changed:
        _alias_opens(_LOG_BOOK, _LOG_HEDGES)
        _index_log_sides()


def _logged_opens(force: bool = False) -> dict[tuple, tuple]:
    """Latest callback open prices, keyed by account, contract, side, hedge.

    The line is `[account][broker][instrument], direction, hedge, volume,
    today, frozen, margin, 逐日开仓均价, 逐笔开仓均价`. `today` is 今仓 and
    `frozen` is 冻结持仓. A position
    struct left in memory often keeps the first price and replaces the second
    with it, so 逐笔浮盈 collapses toward 逐日浮盈 and the footer runs high.
    Later files override earlier ones.

    One refresh serves every position on the tick. The bytes applied are the
    same lines a full reread would see.
    """
    global _LOG_CHECK
    with _LOG_LOCK:
        now = time.perf_counter()
        if force or _LOG_STAMP is None or now - _LOG_CHECK >= 0.2:
            _refresh_logged_opens()
            # Stamp after the read. A refresh slower than the cache window used
            # to expire immediately, so every position restatted the log folder.
            _LOG_CHECK = time.perf_counter()
        return _LOG_BOOK


def _position_closed(pos: dict) -> bool:
    """True when the latest callback flattened this contract.

    Ronghang drops it from 当前持仓. The old struct can still sit in memory
    with the previous size, which is the extra product on the desk.
    """
    with _LOG_LOCK:
        if _LOG_STAMP is None:
            _logged_opens()
        account = pos.get("account") or ""
        inst = pos.get("instrument") or ""
        side = pos.get("side") or ""
        hedge = pos.get("hedge") or ""
        if (account, inst, side, hedge) in _LOG_CLOSED:
            return True
        key = (account, inst, side)
        return bool(_LOG_CLOSED_SIDES.get(key)) and not _LOG_OPEN_SIDES.get(key)


def _use_logged_opens(pos: dict) -> None:
    """Prefer the callback's two open prices when the position size still matches."""
    with _LOG_LOCK:
        book = _LOG_BOOK if _LOG_STAMP is not None else _logged_opens()
        if not book:
            return
        key = (pos.get("account") or "", pos.get("instrument") or "", pos.get("side") or "", pos.get("hedge") or "")
        row = book.get(key)
        if row is None:
            row = book.get((key[0], key[1], key[2], ""))
    if row is None or row[2] != pos.get("volume"):
        return
    day, trade, logged_today, frozen = row[0], row[1], row[3], row[4]
    # 今仓 is this count. A virtual row leaves it unknown, so 今仓 and 昨仓
    # both stay blank while 持仓量 is filled. 昨仓 is 持仓量 minus 今仓.
    if 0 <= logged_today <= pos["volume"]:
        pos["today"] = logged_today
        pos["today_known"] = True
    # The third integer on the callback is 冻结持仓. The grid cell does not
    # carry it, so a row stayed at 0 while Ronghang showed the frozen lots.
    if 0 <= frozen:
        pos["frozen_vol"] = frozen
    # The log prints six decimals. The callback double is exact while it still
    # holds both prices. A collapsed copy repeats 逐日 in the 逐笔 slot, and
    # that copy must not replace the log. TF2703's 0.02 comes from this cut.
    if "_mem_day" not in pos:
        pos["_mem_day"] = pos.get("day_avg") or 0.0
        pos["_mem_trade"] = pos.get("trade_avg") or 0.0
    mem_day = pos.get("_mem_day") or 0.0
    mem_trade = pos.get("_mem_trade") or 0.0
    if (
        mem_day
        and mem_trade
        and abs(mem_day - mem_trade) > 1e-8
        and abs(mem_day - day) < 5e-4
        and abs(mem_trade - trade) < 5e-4
    ):
        day, trade = mem_day, mem_trade
    pos["day_avg"] = day
    pos["avg_price"] = day
    pos["trade_avg"] = trade
    pos["_inline_avg"] = True


def reprice(pos: dict) -> None:
    """Fill 最新价, 持仓市值 and the two floating profits.

    持仓市值 is the grid cell, which is the number Ronghang adds up. 逐日浮盈
    and 逐笔浮盈 use 最新价. That price is on the contract tick and a few
    steps from the cell. A quote off the tick is a reused address.
    """
    _use_logged_opens(pos)
    mult = pos.get("mult") or multiplier(pos["instrument"])
    if mult:
        pos["mult"] = mult
    vol = pos.get("volume") or 0
    cell = pos.get("_cell_mv") or 0.0
    quoted = pos.get("quote_last") or 0.0
    detail_px = pos.get("_detail_px") or 0.0
    value = pos.get("market_value") or 0.0
    last = 0.0
    if cell and mult and vol:
        price = (cell / vol) / mult
        if 0 < price < 1e7:
            last = price
            pos["market_value"] = cell
    elif value and mult and vol:
        price = (value / vol) / mult
        if 0 < price < 1e7:
            last = price
    tick = price_tick(pos["instrument"])
    day = pos.get("day_avg") or 0.0
    trade = pos.get("trade_avg") or 0.0
    pre = pos.get("pre_settle") or 0.0
    today = pos.get("today") if pos.get("today_known") else None
    # An option callback often repeats the premium in both price slots, so
    # 逐日浮盈 would copy 逐笔浮盈. Rebuild 逐日 from 昨结算 for that case.
    # A future keeps the callback average even when the two prices match:
    # eg2701 on rx338 is 5314.25 in both slots against a settle of 5313, and
    # Ronghang's footer uses 5314.25. Rebuilding it added 37.50.
    if (
        _is_option(pos["instrument"])
        and today is not None
        and vol
        and today < vol
        and day
        and trade
        and pre
        and abs(day - trade) <= 1e-4
        and _on_tick(pre, tick)
    ):
        day = (today * trade + (vol - today) * pre) / vol
        pos["day_avg"] = day
    pnl_price = _mark_price(last, quoted, detail_px, tick)
    # A 昨仓 with no quote and no grid price still has 昨结算 in 逐日开仓均价.
    # Ronghang's footer keeps that contract; leaving the profit blank drops it.
    if not pnl_price and not pos.get("today") and day:
        pnl_price = day
    if not cell and (last or quoted) and pnl_price and mult and vol:
        pos["market_value"] = pnl_price * mult * vol
    if 0 < pnl_price < 1e7:
        pos["last_price"] = pnl_price
    if not (pnl_price and mult and vol and (day or trade)):
        # Keep a profit already computed for this row. Blanking it drops the
        # contract from the footer on the next tick.
        return
    sign = 1 if pos["side"] == "买" else -1
    # 持仓成本 follows 逐笔开仓均价. Both floating profits follow 最新价.
    if trade:
        pos["cost"] = trade * mult * vol
    elif day:
        pos["cost"] = day * mult * vol
    if day:
        # Ronghang leaves 逐日浮盈 at 0 on an option, including one opened
        # today. The premium move is only in 逐笔浮盈. Counting overnight
        # options made rx107's footer 600 high. AP705C7000 on rx317 was
        # opened today and still shows 0 there, which left our footer 90 low.
        if _is_option(pos["instrument"]):
            pos["day_pnl"] = 0.0
        else:
            pos["day_pnl"] = _pnl(pnl_price, day, sign, mult, vol, tick)
    if trade:
        pos["trade_pnl"] = _pnl(pnl_price, trade, sign, mult, vol, tick)


# Investor position detail, offsets from the contract id. Exchange id sits at 0x98.
FILL_SPAN = 0xF0
FILL_EXCHANGE = {
    b"SHFE": "上海期货交易所",
    b"DCE": "大连商品交易所",
    b"CZCE": "郑州商品交易所",
    b"CFFEX": "中国金融交易所",
    b"INE": "上海国际能源交易中心",
    b"GFEX": "广州期货交易所",
}
_FILL_MARKS = tuple(code + b"\x00" for code in FILL_EXCHANGE)


def parse_fill(data: bytes, off: int) -> dict | None:
    """One 持仓明细 row: a single open fill, not the summed 当前持仓."""
    if off < 0 or off + FILL_SPAN > len(data):
        return None
    if not (65 <= data[off] <= 122):
        return None
    exchange = cstr(data[off + 0x98 : off + 0xA1])
    if exchange not in FILL_EXCHANGE:
        return None
    instrument = cstr(data[off : off + 31])
    account = cstr(data[off + 42 : off + 55])
    if not (INST.fullmatch(instrument) and ACCT_ID.fullmatch(account)):
        return None
    hedge, direction = data[off + 55], data[off + 56]
    if hedge not in (ord("1"), ord("2"), ord("3")) or direction not in (ord("0"), ord("1")):
        return None
    opened, trading_day = data[off + 57 : off + 65], data[off + 104 : off + 112]
    if not (opened.isdigit() and trading_day.isdigit() and data[off + 86] == 0):
        return None
    trade_id = cstr(data[off + 66 : off + 87]).decode("ascii", "ignore").strip()
    if not trade_id.isdigit():
        return None
    volume = struct.unpack_from("<i", data, off + 88)[0]
    open_price = struct.unpack_from("<d", data, off + 96)[0]
    margin = struct.unpack_from("<d", data, off + 200)[0]
    pre_settle = struct.unpack_from("<d", data, off + 232)[0]
    if not (0 < volume <= 100000 and 0.01 <= open_price < 1e7 and 0 <= margin < 1e12):
        return None
    if not (pre_settle == pre_settle and 0 <= pre_settle < 1e7):
        return None
    return {
        "account": account.decode(),
        "instrument": instrument.decode(),
        "side": SIDE.get(chr(direction), "?"),
        "hedge": HEDGE.get(chr(hedge), ""),
        "volume": volume,
        "open_price": open_price,
        "trade_id": trade_id,
        "margin": margin,
        "open_date": opened.decode(),
        "trading_day": trading_day.decode(),
        "kind": "今仓" if opened == trading_day else "昨仓",
        "exchange": FILL_EXCHANGE[exchange],
        "pre_settle": pre_settle,
    }


# 成交明细. Offsets are from the HH:MM:SS field of one trade record.
_TRADE_TIME = re.compile(rb"(?<![0-9])([0-2][0-9]:[0-5][0-9]:[0-5][0-9])\x00")
_TRADE_OFFSET = {
    ord("0"): "开仓",
    ord("1"): "平仓",
    ord("2"): "强平",
    ord("3"): "平今",
    ord("4"): "平昨",
}


def parse_trade(data: bytes, tm: int) -> dict | None:
    """One 成交明细 row. `tm` is the trade clock HH:MM:SS."""
    if tm < 210 or tm + 9 > len(data):
        return None
    traded = data[tm - 9 : tm - 1]
    if not (len(traded) == 8 and traded.isdigit() and traded.startswith(b"20")):
        return None
    volume = struct.unpack_from("<i", data, tm - 13)[0]
    price = struct.unpack_from("<d", data, tm - 21)[0]
    offset, hedge = data[tm - 23], data[tm - 22]
    direction = data[tm - 99]
    if offset not in _TRADE_OFFSET or chr(hedge) not in HEDGE or direction not in (ord("0"), ord("1")):
        return None
    if not (0 < volume <= 100000 and price == price and -1e7 < price < 1e7):
        return None
    trade_id = cstr(data[tm - 120 : tm - 99]).decode("ascii", "ignore").strip()
    order_id = cstr(data[tm - 98 : tm - 77]).decode("ascii", "ignore").strip()
    instrument = cstr(data[tm - 189 : tm - 158])
    account = cstr(data[tm - 202 : tm - 189])
    if not (trade_id.isdigit() and order_id.isdigit()):
        return None
    if not (instrument_id(instrument) and ACCT_ID.fullmatch(account) and _price_ok(price, instrument)):
        return None
    return {
        "account": account.decode(),
        "instrument": instrument.decode(),
        "side": SIDE.get(chr(direction), "?"),
        "offset": _TRADE_OFFSET[offset],
        "price": price,
        "volume": volume,
        "hedge": HEDGE[chr(hedge)],
        "trade_id": trade_id,
        "order_id": order_id,
        "when": data[tm : tm + 8].decode(),
    }


# 所有报单. Offsets are from the insert clock. Update time is 27 bytes later:
# insert, an empty active time, an empty suspend time, then the update time.
_ORDER_STATUS = {
    ord("0"): "全部成交",
    ord("1"): "部分成交还在队列",
    ord("2"): "部分成交不在队列",
    ord("3"): "未成交还在队列",
    ord("4"): "未成交不在队列",
    ord("5"): "撤单",
}
# 本地报单 uses the client's longer labels. A force-close order this terminal
# submitted carries status 'd', and that grid shows it as 全部成交.
_LOCAL_STATUS = {
    ord("0"): "全部成交",
    ord("1"): "部分成交还在队列中",
    ord("2"): "部分成交不在队列中",
    ord("3"): "未成交还在队列中",
    ord("4"): "未成交不在队列中",
    ord("5"): "撤单",
    ord("a"): "未知",
    ord("b"): "尚未触发",
    ord("c"): "已触发",
    ord("d"): "全部成交",
}
_ORDER_CLOCK = re.compile(rb"^[0-2][0-9]:[0-5][0-9]:[0-5][0-9]$")


def parse_order(data: bytes, tm: int) -> dict | None:
    """One 所有报单 row. `tm` is the insert clock HH:MM:SS."""
    if tm < 326 or tm + 36 > len(data):
        return None
    updated = data[tm + 27 : tm + 35]
    if data[tm + 35] != 0 or _ORDER_CLOCK.fullmatch(updated) is None:
        return None
    traded = struct.unpack_from("<i", data, tm - 17)[0]
    remain = struct.unpack_from("<i", data, tm - 13)[0]
    original = struct.unpack_from("<i", data, tm - 233)[0]
    if not (0 < original <= 100000 and traded >= 0 and remain >= 0 and traded + remain == original):
        return None
    source = data[tm - 20]
    status = data[tm - 19]
    local = source == ord("3")
    if status not in _ORDER_STATUS and not (local and status in _LOCAL_STATUS):
        return None
    price = struct.unpack_from("<d", data, tm - 241)[0]
    if not (price == price and -1e7 < price < 1e7):
        return None
    direction, offset, hedge = data[tm - 252], data[tm - 251], data[tm - 246]
    if direction not in (ord("0"), ord("1")) or offset not in _TRADE_OFFSET or chr(hedge) not in HEDGE:
        return None
    order_id = cstr(data[tm - 41 : tm - 20]).decode("ascii", "ignore").strip()
    if order_id != "-1" and not order_id.isdigit():
        return None
    instrument = cstr(data[tm - 313 : tm - 282])
    account = cstr(data[tm - 326 : tm - 313])
    exchange = cstr(data[tm - 152 : tm - 143])
    if exchange not in FILL_EXCHANGE:
        return None
    if not (instrument_id(instrument) and ACCT_ID.fullmatch(account) and _price_ok(price, instrument)):
        return None
    opened = data[tm - 9 : tm - 1]
    if not (opened.isdigit() and opened.startswith(b"20")):
        return None
    return {
        "account": account.decode(),
        "instrument": instrument.decode(),
        "side": SIDE[chr(direction)],
        "offset": _TRADE_OFFSET[offset],
        "price": price,
        "hedge": HEDGE[chr(hedge)],
        "traded": traded,
        "order_id": order_id,
        "status": _ORDER_STATUS[status] if status in _ORDER_STATUS else _LOCAL_STATUS[status],
        "local_status": _LOCAL_STATUS.get(status, ""),
        "listed": status in _ORDER_STATUS,
        "local": local,
        "kind": "强平报单" if offset == ord("2") else "第三方报单",
        "remain": remain,
        "original": original,
        "when": data[tm : tm + 8].decode(),
        "updated": updated.decode(),
        "exchange": FILL_EXCHANGE[exchange],
        "order_ref": cstr(data[tm - 282 : tm - 269]).decode("ascii", "ignore").strip(),
    }


def deal_book(handle, pump=None, live_accounts: list | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    """成交明细, 所有报单, and 本地报单, without the position-detail walk.

    Memory only keeps the fills for the account last queried. pack_deals adds
    the other accounts from today's QryTrade log. A full snapshot spends a
    long time on 持仓明细 after this book is already known, so the desk can
    publish these rows on their own.
    """
    trades: dict[tuple, dict] = {}
    orders: dict[tuple, dict] = {}
    local_orders: dict[tuple, dict] = {}
    next_pump = time.perf_counter()
    for base, size in regions(handle):
        if pump is not None and live_accounts and time.perf_counter() >= next_pump:
            pump(live_accounts)
            next_pump = time.perf_counter() + 0.05
        data = read(handle, base, size)
        # A large region can take longer than a tick to copy and walk.
        if pump is not None and live_accounts and time.perf_counter() >= next_pump:
            pump(live_accounts)
            next_pump = time.perf_counter() + 0.05
        if len(data) < 220:
            continue
        seen = 0
        for match in _TRADE_TIME.finditer(data):
            seen += 1
            if pump is not None and live_accounts and seen % 200 == 0 and time.perf_counter() >= next_pump:
                pump(live_accounts)
                next_pump = time.perf_counter() + 0.05
            at = match.start(1)
            trade = parse_trade(data, at)
            if trade is not None:
                trade["_addr"] = base + at
                ident = (trade["account"], trade["instrument"], trade["trade_id"], trade["when"])
                prev_trade = trades.get(ident)
                if prev_trade is None or trade["_addr"] > prev_trade["_addr"]:
                    trades[ident] = trade
            order = parse_order(data, at)
            if order is None:
                continue
            order["_addr"] = base + at
            order_ident = (
                order["account"], order["instrument"], order["order_id"],
                order["order_ref"], order["when"], order["price"],
            )
            prev_order = orders.get(order_ident)
            if order["listed"] and (prev_order is None or order["_addr"] > prev_order["_addr"]):
                orders[order_ident] = order
            if order["local"]:
                prev_local = local_orders.get(order_ident)
                if prev_local is None or order["_addr"] > prev_local["_addr"]:
                    local_orders[order_ident] = order
    return pack_deals(trades, orders, local_orders)


def _leg_names(instrument: str) -> list[str]:
    """Near and far legs of a spread. Empty for an outright."""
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


def _vwap(rows: list[dict]) -> float | None:
    cash = 0.0
    volume = 0
    for row in rows:
        lots = int(row.get("volume") or 0)
        price = row.get("price")
        if lots <= 0 or isinstance(price, bool) or not isinstance(price, (int, float)) or price != price:
            continue
        cash += float(price) * lots
        volume += lots
    if not volume:
        return None
    return cash / volume


def _deal_prices(orders: dict, fills: dict) -> None:
    """成交均价 for the 关注 column. The order limit in 价格 is left alone.

    A spread's fills are the two legs. Their average is not the spread:
    2842 and 2960 is -118, not 2901. An outright uses its own fills.
    """
    grouped: dict[tuple[str, str], list[dict]] = {}
    for fill in fills.values():
        account = str(fill.get("account") or "")
        order_id = str(fill.get("order_id") or "")
        if not account or not order_id or order_id in ("-1", "0"):
            continue
        grouped.setdefault((account, order_id), []).append(fill)
    for order in orders.values():
        if int(order.get("traded") or 0) <= 0 or str(order.get("order_id") or "") == "-1":
            order["deal_price"] = None
            continue
        bucket = grouped.get((str(order.get("account") or ""), str(order.get("order_id") or "")), [])
        instrument = str(order.get("instrument") or "")
        legs = _leg_names(instrument)
        price = None
        if len(legs) == 2:
            near = _vwap([row for row in bucket if str(row.get("instrument") or "") == legs[0]])
            far = _vwap([row for row in bucket if str(row.get("instrument") or "") == legs[1]])
            if near is not None and far is not None:
                price = near - far
            else:
                # A fill already stored as the spread, not as the two legs.
                price = _vwap([row for row in bucket if str(row.get("instrument") or "") == instrument])
        else:
            same = [row for row in bucket if str(row.get("instrument") or "") == instrument]
            price = _vwap(same or bucket)
        order["deal_price"] = price


def _order_averages(orders: dict, trades: dict) -> None:
    """成交均价 is the volume-weighted price of the trades under that 报单编号."""
    dealt: dict[tuple, tuple[float, int]] = {}
    for trade in trades.values():
        key = (trade["account"], trade["order_id"])
        cash, vol = dealt.get(key, (0.0, 0))
        dealt[key] = (cash + trade["price"] * trade["volume"], vol + trade["volume"])
    for order in orders.values():
        if order["traded"] <= 0 or order["order_id"] == "-1":
            order["avg_price"] = 0.0
            continue
        got = dealt.get((order["account"], order["order_id"]))
        if got and got[1]:
            order["avg_price"] = got[0] / got[1]
        elif "avg_price" not in order:
            order["avg_price"] = None


# 所有报单 is the account Ronghang last queried. That book is not left in the
# CTP order record the memory scan knows, but every QryOrder response is
# written to Rohonlog. One query replaces that account's rows.
_QRY_REQ = re.compile(r"\[(0x[0-9A-Fa-f]+)\]<Req> ReqQryOrder \[([A-Za-z0-9]+)\]")
_QRY_ROW = re.compile(
    r"\[(0x[0-9A-Fa-f]+)\]<Rsp> QryOrder \[([A-Za-z0-9]+)\]\[([^\[\]]+)\]"
    r"\[orderSysID:(-?\d+)\]\[Status:\s*([0-9a-d])\]\[offset:\s*(\d)\]\[direc:\s*([01])\]"
    r"\[price:\s*(-?[0-9.]+)\]\[total:\s*(\d+)\]\[origa:\s*(\d+)\]\[traded:\s*(\d+)\]"
    r"\[([0-2][0-9]:[0-5][0-9]:[0-5][0-9])\]\[([0-2][0-9]:[0-5][0-9]:[0-5][0-9])\]\[hf:([123])\]"
)
_QRY_DONE = re.compile(r"\[(0x[0-9A-Fa-f]+)\]<Rsp> QryOrder finished")
_QRY_ERR = re.compile(r"\[(0x[0-9A-Fa-f]+)\]<Error> OnRspQryOrder")
# Live pushes. Ronghang writes every OnRtnOrder into RHMonitor, including
# accounts it never opened in 所有报单. The last line for an order is its state.
_RTN_ORDER = re.compile(
    r"RtnOrder- \[[^\]]*\]\[([A-Za-z0-9]+)\]\[([^\[\]]+)\]\[([^\]]*)\]\[[^\]]*\] "
    r"'[^']*''([01])'\[(\d)\]\[(\d)\] (-?[0-9.]+)\s+(\d+) "
    r".*?\[(-?\d+)\]'([0-9a-d])''([0-9a-d])'\s+'[0-9]'\s+(\d+)\s+(\d+)\s+"
    r"\[(\d{8})\]\[([0-2][0-9]:[0-5][0-9]:[0-5][0-9])\]\s+\[[^\]]*\]\[[^\]]*\]\[([0-2][0-9]:[0-5][0-9]:[0-5][0-9])\]"
)
# 成交明细 query. A filled order often never lands in the order struct, but
# every fill of it is in this response. Grouped later by 报单编号.
_TRD_REQ = re.compile(r"\[(0x[0-9A-Fa-f]+)\] ReqQryTrade \[([A-Za-z0-9]+)\]")
_TRD_ROW = re.compile(
    r"\[(0x[0-9A-Fa-f]+)\] OnRspQryTrade \[([ 0-9]+)\]\[([A-Za-z0-9]+)\]\[([^\[\]]+)\]"
    r"\['([01])'\]\[(\d+)\]\[Pri:(-?[0-9.]+)\]\[Of:(\d)\]\[hed:(\d)\]\[sys:(-?\d+)\]"
    r"\[time:([0-2][0-9]:[0-5][0-9]:[0-5][0-9])\]"
)
_TRD_END = re.compile(r"\[(0x[0-9A-Fa-f]+)\].*OnRspQryTrade \[(-?\d+)\]")
_EXCH_BY_INST: dict[str, str] | None = None


def _exchange_of(instrument: str) -> str:
    global _EXCH_BY_INST
    if _EXCH_BY_INST is None:
        found: dict[str, str] = {}
        path = config_path()
        if path is not None:
            try:
                import sqlite3

                con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
                for name, exch in con.execute("select InstrumentName, ExchangeID from Instrument"):
                    if isinstance(name, bytes):
                        name = name.decode("gbk", "replace")
                    label = FILL_EXCHANGE.get(str(exch or "").encode(), "")
                    if name and label:
                        found[str(name)] = label
                con.close()
            except (OSError, sqlite3.Error):
                found = {}
        _EXCH_BY_INST = found
    return _EXCH_BY_INST.get(instrument, "")


def _status_text(status: str, traded: int, remain: int) -> str:
    code = ord(status)
    if code in _ORDER_STATUS:
        return _ORDER_STATUS[code]
    if status == "d":
        # The push uses 'd' for 报单已提交, before the exchange accepts it.
        # The local grid only shows that byte once the order has filled.
        if traded > 0 and remain <= 0:
            return "全部成交"
        if traded > 0:
            return "部分成交还在队列"
        return "已提交"
    return _LOCAL_STATUS.get(code, status)


def _order_record(
    account: str,
    instrument: str,
    side: str,
    offset: str,
    price: float,
    hedge: str,
    traded: int,
    order_id: str,
    status: str,
    remain: int,
    original: int,
    when: str,
    updated: str,
    order_ref: str = "",
    avg_price: float | None = None,
    from_fills: bool = False,
) -> dict:
    row = {
        "account": account,
        "instrument": instrument,
        "side": side,
        "offset": offset,
        "price": price,
        "hedge": hedge,
        "traded": traded,
        "order_id": order_id,
        "status": status,
        "local_status": "",
        "listed": True,
        "local": False,
        "kind": "强平报单" if offset == "强平" else "第三方报单",
        "remain": remain,
        "original": original,
        "when": when,
        "updated": updated,
        "exchange": _exchange_of(instrument),
        "order_ref": order_ref,
        "avg_price": avg_price,
    }
    # A row built only from 成交 has fill clocks in `when`. It has no insert time.
    if from_fills:
        row["from_fills"] = True
    return row


def _order_key(row: dict) -> tuple:
    return (
        row["account"], row["instrument"], row["order_id"],
        row["order_ref"], row["when"], row["price"],
    )


def _order_from_log(match: re.Match) -> dict:
    (
        _req, account, instrument, order_id, status, offset, direc, price,
        remain, original, traded, when, updated, hedge,
    ) = match.groups()
    status_b = ord(status)
    return {
        "account": account,
        "instrument": instrument,
        "side": SIDE.get(direc, "?"),
        "offset": _TRADE_OFFSET.get(ord(offset), offset),
        "price": float(price),
        "hedge": HEDGE.get(hedge, ""),
        "traded": int(traded),
        "order_id": order_id,
        "status": _ORDER_STATUS.get(status_b, _LOCAL_STATUS.get(status_b, status)),
        "local_status": _LOCAL_STATUS.get(status_b, ""),
        "listed": True,
        "local": False,
        "kind": "强平报单" if offset == "2" else "第三方报单",
        "remain": int(remain),
        "original": int(original),
        "when": when,
        "updated": updated,
        "exchange": _exchange_of(instrument),
        "order_ref": "",
    }


class _OrderLog:
    """Latest 所有报单 snapshot per account, tailed from today's Rohonlog."""

    def __init__(self) -> None:
        self.pos: dict[str, int] = {}
        self.rest: dict[str, bytes] = {}
        self.batches: dict[str, list[dict]] = {}
        self.batch_account: dict[str, str] = {}
        self.by_account: dict[str, list[dict]] = {}
        self.trade_batches: dict[str, list[dict]] = {}
        self.trade_account: dict[str, str] = {}
        self.fills_by_account: dict[str, list[dict]] = {}
        # Latest OnRtnOrder per account and 报单编号.
        self.pushes: dict[tuple[str, str], dict] = {}

    def _commit(self, req: str) -> None:
        account = self.batch_account.get(req)
        rows = self.batches.pop(req, None)
        if account is None or rows is None:
            return
        self.by_account[account] = rows

    def _line(self, line: str) -> None:
        req = _QRY_REQ.search(line)
        if req is not None:
            ident, account = req.group(1), req.group(2)
            self.batches[ident] = []
            self.batch_account[ident] = account
            return
        row = _QRY_ROW.search(line)
        if row is not None:
            ident, account = row.group(1), row.group(2)
            instrument = row.group(3)
            if not instrument_id(instrument.encode()):
                return
            self.batch_account[ident] = account
            self.batches.setdefault(ident, []).append(_order_from_log(row))
            return
        done = _QRY_DONE.search(line)
        if done is not None:
            self._commit(done.group(1))
            return
        err = _QRY_ERR.search(line)
        if err is not None:
            ident = err.group(1)
            # 没有报单记录. An empty batch replaces that account's previous rows.
            self.batches.setdefault(ident, [])
            self._commit(ident)

    def _commit_trades(self, req: str) -> None:
        account = self.trade_account.get(req)
        rows = self.trade_batches.pop(req, None)
        if account is None or rows is None:
            return
        # A later 成交明细 query can return a short page. Keep fills already
        # seen today so 关注 does not lose the other watched accounts.
        if not rows:
            self.fills_by_account.setdefault(account, [])
            return
        merged = {row["trade_id"]: row for row in self.fills_by_account.get(account) or []}
        for row in rows:
            merged[row["trade_id"]] = row
        self.fills_by_account[account] = list(merged.values())

    def _trade(self, line: str) -> None:
        req = _TRD_REQ.search(line)
        if req is not None:
            ident, account = req.group(1), req.group(2)
            self.trade_batches[ident] = []
            self.trade_account[ident] = account
            return
        row = _TRD_ROW.search(line)
        if row is not None:
            ident = row.group(1)
            account, instrument = row.group(3), row.group(4)
            self.trade_account[ident] = account
            if not (ACCT_ID.fullmatch(account.encode()) and instrument_id(instrument.encode())):
                return
            price = float(row.group(7))
            if not _price_ok(price, instrument.encode()):
                return
            offset = _TRADE_OFFSET.get(ord(row.group(8)), row.group(8))
            self.trade_batches.setdefault(ident, []).append({
                "account": account,
                "instrument": instrument,
                "side": SIDE.get(row.group(5), "?"),
                "offset": offset,
                "price": price,
                "volume": int(row.group(6)),
                "hedge": HEDGE.get(row.group(9), ""),
                "trade_id": row.group(2).strip(),
                "order_id": row.group(10),
                "when": row.group(11),
            })
            return
        end = _TRD_END.search(line)
        if end is not None:
            self._commit_trades(end.group(1))
            return
        if "OnRspQryTrade finish" in line:
            for ident in list(self.trade_batches):
                self._commit_trades(ident)

    def _push(self, line: str) -> None:
        match = _RTN_ORDER.search(line)
        if match is None:
            return
        (
            account, instrument, order_ref, direc, offset, hedge, price, original,
            order_id, _source, status, traded, remain, _day, when, updated,
        ) = match.groups()
        if not (ACCT_ID.fullmatch(account.encode()) and instrument_id(instrument.encode())):
            return
        if not _price_ok(float(price), instrument.encode()):
            return
        if order_id != "-1" and not order_id.isdigit():
            return
        traded_n, remain_n, original_n = int(traded), int(remain), int(original)
        offset_text = _TRADE_OFFSET.get(ord(offset), offset)
        self.pushes[(account, order_id)] = _order_record(
            account, instrument, SIDE.get(direc, "?"), offset_text, float(price),
            HEDGE.get(hedge, ""), traded_n, order_id,
            _status_text(status, traded_n, remain_n), remain_n, original_n,
            when, updated, order_ref,
        )

    def _read(self, path: Path) -> None:
        key = str(path)
        try:
            size = path.stat().st_size
        except OSError:
            return
        offset = self.pos.get(key, 0)
        if size < offset:
            offset = 0
            self.rest[key] = b""
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read()
                self.pos[key] = handle.tell()
        except OSError:
            return
        data = self.rest.get(key, b"") + chunk
        if data and not data.endswith(b"\n"):
            cut = data.rfind(b"\n")
            if cut < 0:
                self.rest[key] = data
                return
            self.rest[key] = data[cut + 1 :]
            data = data[:cut]
        else:
            self.rest[key] = b""
        if not data:
            return
        for line in data.decode("gbk", "replace").splitlines():
            if "QryOrder" in line or "OnRspQryOrder" in line:
                self._line(line)
            if "RtnOrder-" in line:
                self._push(line)
            if "QryTrade" in line or "OnRspQryTrade" in line:
                self._trade(line)

    def _log_paths(self) -> list[Path]:
        folder = find_client()
        if folder is None:
            return []
        day = time.strftime("%Y-%m-%d")
        year, month, _day = day.split("-")
        directory = folder / "log_files" / f"logfiles-{year}" / month / day
        paths: list[Path] = []
        try:
            paths.extend(sorted(directory.glob("Rohonlog_*.log")))
            paths.extend(sorted(directory.glob("RHMonitor_*.log")))
        except OSError:
            return paths
        return paths

    def poll(self) -> dict[str, list[dict]]:
        for path in self._log_paths():
            self._read(path)
        return self.by_account


_ORDER_LOG = _OrderLog()


def _index_orders(orders: dict) -> dict[tuple[str, str], list]:
    found: dict[tuple[str, str], list] = {}
    for key, row in orders.items():
        found.setdefault((row["account"], row["order_id"]), []).append(key)
    return found


def _put_order(orders: dict, index: dict[tuple[str, str], list], row: dict) -> None:
    ident = (row["account"], row["order_id"])
    for key in index.get(ident, ()):
        orders.pop(key, None)
    key = _order_key(row)
    orders[key] = row
    index[ident] = [key]


def _push_is_newer(push: dict, old: dict) -> bool:
    """A later push fills more, or cancels volume the snapshot still had working."""
    if push["traded"] > old["traded"]:
        return True
    if push["traded"] == old["traded"] and push["remain"] < old["remain"]:
        return True
    return push["status"] == "撤单" and old["status"] != "撤单" and push["traded"] >= old["traded"]


def _orders_from_fills(fills: dict) -> list[dict]:
    """One 全部成交 row per 报单编号, from the fills under it."""
    grouped: dict[tuple[str, str], list[dict]] = {}
    for fill in fills.values():
        order_id = str(fill.get("order_id") or "")
        if not order_id.isdigit():
            continue
        grouped.setdefault((fill["account"], order_id), []).append(fill)
    built: list[dict] = []
    for (account, order_id), bucket in grouped.items():
        volume = sum(row["volume"] for row in bucket)
        if volume <= 0:
            continue
        cash = sum(row["price"] * row["volume"] for row in bucket)
        price = cash / volume
        when = min(row["when"] for row in bucket)
        updated = max(row["when"] for row in bucket)
        head = bucket[0]
        built.append(_order_record(
            account, head["instrument"], head["side"], head["offset"], price,
            head.get("hedge") or "", volume, order_id, "全部成交", 0, volume,
            when, updated, avg_price=price, from_fills=True,
        ))
    return built


def _latest_clock(times: list[str]) -> str:
    """Latest HH:MM:SS. A clock before 06:00 still belongs to the night session."""
    best = ""
    best_key = None
    for text in times:
        try:
            hour, minute, second = (int(part) for part in str(text).split(":"))
        except ValueError:
            continue
        if not (0 <= hour < 24 and 0 <= minute < 60 and 0 <= second < 60):
            continue
        clock = hour * 3600 + minute * 60 + second
        key = clock + 86400 if clock < 6 * 3600 else clock
        if best_key is None or key > best_key:
            best_key = key
            best = str(text)
    return best


def _stamp_dealt(orders: dict, fills: dict) -> None:
    """成交时间 is the last fill under that 报单编号. Blank when nothing has traded."""
    clocks: dict[tuple[str, str], list[str]] = {}
    for fill in fills.values():
        order_id = str(fill.get("order_id") or "")
        when = str(fill.get("when") or "")
        account = str(fill.get("account") or "")
        if not account or not order_id or order_id in ("-1", "0") or not when:
            continue
        clocks.setdefault((account, order_id), []).append(when)
    for order in orders.values():
        times = clocks.get((str(order.get("account") or ""), str(order.get("order_id") or "")))
        order["dealt"] = _latest_clock(times or [])


def _blend_logged_orders(orders: dict, trades: dict | None = None) -> None:
    """Fill 账户报单 from every order source the client has written today.

    A 所有报单 query replaces that account. Live OnRtnOrder pushes then raise
    the traded volume. Fills add any 报单编号 the snapshot did not return.
    """
    logged = _ORDER_LOG.poll()
    covered = set(logged)
    stale = [key for key, row in orders.items() if row["account"] in covered]
    for key in stale:
        del orders[key]
    for rows in logged.values():
        for row in rows:
            orders[_order_key(row)] = row
    index = _index_orders(orders)
    for push in _ORDER_LOG.pushes.values():
        ident = (push["account"], push["order_id"])
        keys = index.get(ident) or ()
        old = orders[keys[0]] if keys else None
        if old is None or _push_is_newer(push, old):
            _put_order(orders, index, push)
    # A 所有报单 snapshot is authoritative for the order ids it returned.
    # Filled orders often never appear there, so fills still add any id the
    # snapshot does not already contain.
    fills: dict[tuple, dict] = {}
    for rows in _ORDER_LOG.fills_by_account.values():
        for row in rows:
            fills[(row["account"], row["trade_id"])] = row
    for trade in (trades or {}).values():
        fills[(trade["account"], trade["trade_id"])] = trade
    for row in _orders_from_fills(fills):
        ident = (row["account"], row["order_id"])
        if index.get(ident):
            continue
        _put_order(orders, index, row)
    _stamp_dealt(orders, fills)
    _deal_prices(orders, fills)


def _published_trades(trades: dict) -> dict:
    """成交明细 for every account Ronghang has already queried today.

    Memory only keeps the account last shown in 成交明细. The query log still
    has the other watched accounts, including the rx222 copies of rx388.
    """
    published: dict[tuple, dict] = {}
    for trade in trades.values():
        ident = (trade["account"], str(trade.get("trade_id") or "").strip())
        published[ident] = trade
    _ORDER_LOG.poll()
    for rows in _ORDER_LOG.fills_by_account.values():
        for row in rows:
            ident = (row["account"], str(row.get("trade_id") or "").strip())
            published.setdefault(ident, row)
    return published


def pack_deals(trades: dict, orders: dict, local_orders: dict) -> tuple[list[dict], list[dict], list[dict]]:
    _blend_logged_orders(orders, trades)
    published = _published_trades(trades)
    _order_averages(orders, published)
    trade_rows = list(published.values())
    trade_rows.sort(key=lambda row: (row["account"], row["instrument"], row["trade_id"]))
    order_rows = list(orders.values())
    order_rows.sort(key=lambda row: (row["account"], row["instrument"], row["when"], row["order_id"]))
    local_rows = list(local_orders.values())
    local_rows.sort(key=lambda row: (row["account"], row["order_id"]))
    return trade_rows, order_rows, local_rows


def snapshot(handle, with_details: bool = True, pump=None, live_accounts: list | None = None, on_deals=None) -> tuple[list[dict], list[dict], list[dict], list[dict], list[dict], list[dict]]:
    blobs: list[tuple[int, bytes]] = []
    names: dict[int, str] = {}
    vkeys: dict[int, tuple[str, str, str]] = {}
    next_pump = time.perf_counter()
    for base, size in regions(handle):
        # Keep the account grid live while the rest of memory is being read.
        if pump is not None and live_accounts and time.perf_counter() >= next_pump:
            pump(live_accounts)
            next_pump = time.perf_counter() + 0.05
        data = read(handle, base, size)
        if pump is not None and live_accounts and time.perf_counter() >= next_pump:
            pump(live_accounts)
            next_pump = time.perf_counter() + 0.05
        if len(data) < SPAN + PTR_BACK:
            continue
        blobs.append((base, data))
        for match in ACCT.finditer(data):
            names[base + match.start(1)] = match.group(1).decode("ascii")
        for match in VKEY.finditer(data):
            vkeys[base + match.start()] = (
                match.group(1).decode("ascii"),
                match.group(2).decode("ascii"),
                match.group(3).decode("ascii"),
            )
    image = Image(blobs)
    best: dict[str, tuple[int, int, dict]] = {}
    held: dict[tuple, tuple[int, dict]] = {}
    # A later callback copy can sit at a higher address and still show an old
    # size. rx405 hc2705's newest copy was 41 lots while the account margin
    # and the monitor log were still on 50.
    sized: dict[tuple, tuple[int, dict]] = {}
    _logged_opens()
    virtual: dict[tuple, tuple[tuple, dict]] = {}
    fills: dict[tuple, dict] = {}
    quotes: dict[str, list] = {}
    trades: dict[tuple, dict] = {}
    orders: dict[tuple, dict] = {}
    local_orders: dict[tuple, dict] = {}
    need = PTR_BACK + SPAN
    for base, data in blobs:
        limit = len(data) - 4
        for off in range(0, limit + 1, 4):
            # This walk is the long part of a snapshot. Without a tick here the
            # desk keeps the last 最新价 until the walk finishes.
            if pump is not None and live_accounts and (off & 0x1FFF) == 0 and time.perf_counter() >= next_pump:
                pump(live_accounts)
                next_pump = time.perf_counter() + 0.05
            ptr = struct.unpack_from("<I", data, off)[0]
            if off + need <= len(data):
                account = names.get(ptr)
                if account is not None:
                    row = money(data, off + PTR_BACK)
                    if row is not None:
                        row["account"] = account
                        row["_addr"] = base + off + PTR_BACK
                        filled = sum(1 for value in row.values() if isinstance(value, float) and value)
                        # rx000 and RX000 are the same 操作账户. A second spelling
                        # would be summed again into 持盈 and 动态权益.
                        key = account.lower()
                        prev = best.get(key)
                        if prev is None or filled > prev[0] or (filled == prev[0] and base + off > prev[1]):
                            best[key] = (filled, base + off, row)
            vkey = vkeys.get(ptr)
            if vkey is not None:
                pos = parse_virtual(image, data, off, *vkey)
                if pos is not None:
                    ident = (pos["account"], pos["instrument"], pos["side"])
                    rank = (pos["margin"], base + off)
                    prev_v = virtual.get(ident)
                    if prev_v is None or rank > prev_v[0]:
                        virtual[ident] = (rank, pos)
            pos = parse_position(data, off)
            if pos is None:
                continue
            key = (pos["account"], pos["broker"], pos["instrument"], pos["side"], pos["hedge"])
            addr = base + off
            prev_pos = held.get(key)
            if prev_pos is None or addr > prev_pos[0]:
                held[key] = (addr, pos)
            logged = _LOG_BOOK.get((pos["account"], pos["instrument"], pos["side"], pos["hedge"]))
            if logged is not None and logged[2] == pos["volume"]:
                prev_sized = sized.get(key)
                if prev_sized is None or addr > prev_sized[0]:
                    sized[key] = (addr, pos)
        if len(data) < FILL_SPAN:
            continue
        for mark in _FILL_MARKS:
            start = 0
            while True:
                if pump is not None and live_accounts and time.perf_counter() >= next_pump:
                    pump(live_accounts)
                    next_pump = time.perf_counter() + 0.05
                at = data.find(mark, start)
                if at < 0:
                    break
                start = at + 1
                fill = parse_fill(data, at - 0x98)
                if fill is None:
                    continue
                fill["_addr"] = base + at - 0x98
                ident = (fill["account"], fill["instrument"], fill["trade_id"], fill["open_date"])
                prev_fill = fills.get(ident)
                if prev_fill is None or fill["_addr"] > prev_fill["_addr"]:
                    fills[ident] = fill
        if len(data) < 220:
            continue
        seen = 0
        for match in _TRADE_TIME.finditer(data):
            seen += 1
            if pump is not None and live_accounts and seen % 500 == 0 and time.perf_counter() >= next_pump:
                pump(live_accounts)
                next_pump = time.perf_counter() + 0.05
            at = match.start(1)
            quote = parse_quote(data, at - 199)
            if quote is not None:
                quote["_addr"] = base + at - 199
                _keep_quote(quotes, quote)
            trade = parse_trade(data, at)
            if trade is not None:
                trade["_addr"] = base + at
                ident = (trade["account"], trade["instrument"], trade["trade_id"], trade["when"])
                prev_trade = trades.get(ident)
                if prev_trade is None or trade["_addr"] > prev_trade["_addr"]:
                    trades[ident] = trade
            order = parse_order(data, at)
            if order is None:
                continue
            order["_addr"] = base + at
            order_ident = (
                order["account"], order["instrument"], order["order_id"],
                order["order_ref"], order["when"], order["price"],
            )
            prev_order = orders.get(order_ident)
            if order["listed"] and (prev_order is None or order["_addr"] > prev_order["_addr"]):
                orders[order_ident] = order
            if order["local"]:
                prev_local = local_orders.get(order_ident)
                if prev_local is None or order["_addr"] > prev_local["_addr"]:
                    local_orders[order_ident] = order
    rows = [item[2] for item in best.values()]
    known = {row["account"].lower(): row for row in rows}
    rows.extend(grid_accounts(blobs, known))
    book = operator_accounts()
    if book:
        visible = [
            row
            for row in rows
            if row["account"].lower() in book or row.get("_inline")
        ]
        if visible:
            dropped = sorted(
                row["account"]
                for row in rows
                if row["account"].lower() not in book and not row.get("_inline")
            )
            if dropped:
                logging.info("outside 操作账户: %s", ", ".join(dropped))
            rows = visible
    rows.sort(key=lambda row: (-row["equity"], row["account"]))
    if pump is not None and rows:
        pump(rows)
        next_pump = time.perf_counter() + 0.05
    # 成交明细 is already in this image. Publish it before the 持仓明细 walk,
    # which is most of the scan and used to hold these rows back.
    trade_rows, order_rows, local_rows = pack_deals(trades, orders, local_orders)
    if on_deals is not None:
        on_deals(trade_rows, order_rows, local_rows)
    details: dict[tuple, dict] = {}
    if with_details:
        for base, data in blobs:
            end = len(data) - 0xA8
            step = 0
            # Small regions never reach 8000 steps. Pump on the clock as well,
            # or a slow 持仓明细 walk holds the last account tick until it ends.
            if pump is not None and rows and time.perf_counter() >= next_pump:
                pump(rows)
                next_pump = time.perf_counter() + 0.05
            for off in range(0, end, 8):
                step += 1
                # parse_detail can sit on the process for a long time. Yield on
                # the clock so 最新价 does not wait for the next 8000 steps.
                if pump is not None and rows and time.perf_counter() >= next_pump:
                    pump(rows)
                    next_pump = time.perf_counter() + 0.05
                detail = parse_detail(data, off, handle)
                if detail is None:
                    continue
                detail["_addr"] = base + off
                acct_ptr = inst_ptr = active = 0
                if off >= 0x58:
                    active, acct_ptr = struct.unpack_from("<II", data, off - 0x58)
                    inst_ptr = struct.unpack_from("<I", data, off - 0x34)[0]
                detail["_active"] = active > 0x10000
                if acct_ptr > 0x10000 and inst_ptr > 0x10000:
                    detail["_account"], detail["_instrument"] = _owner_text(handle, acct_ptr, inst_ptr)
                else:
                    detail["_account"], detail["_instrument"] = "", ""
                key = (
                    round(detail["margin"], 2),
                    detail["volume"],
                    round(detail["market_value"], 2),
                    detail["_account"],
                    detail["_instrument"],
                )
                prev = details.get(key)
                if prev is None or (detail["_active"], detail["_addr"]) > (bool(prev.get("_active")), prev["_addr"]):
                    details[key] = detail
    # Named copies are the real rows. Watch them once: the live row's profit
    # changes, and the leftover copies stay put.
    live_addrs: set[int] = set()
    named = [item for item in details.values() if item.get("_account")]
    if named:
        before = {item["_addr"]: _pnl_pair(handle, item["_addr"]) for item in named}
        until = time.perf_counter() + 0.45
        while time.perf_counter() < until:
            if pump is not None and rows:
                pump(rows)
            time.sleep(0.05)
        for addr, prev in before.items():
            now = _pnl_pair(handle, addr)
            if prev is not None and now is not None and now != prev:
                live_addrs.add(addr)
    known = {row["account"] for row in rows}
    mapped = {item[1]["account"] for item in virtual.values()}
    inline_match: dict[tuple, list[dict]] = {}
    # Hedge byte 0 keeps the open prices but the side byte does not match the
    # grid, so these never become their own 当前持仓 row.
    loose_price: dict[tuple, dict] = {}
    chosen: dict[tuple, dict] = {}
    for key, item in held.items():
        pos = item[1]
        if pos["account"] not in known:
            continue
        if pos["account"] not in mapped and key in sized:
            pos = sized[key][1]
        if pos.get("_price_only"):
            loose_price[(pos["account"], pos["instrument"], round(pos["margin"], 2), pos["volume"])] = pos
            continue
        ident = (pos["account"], pos["instrument"], pos["side"])
        chosen[(*ident, pos["hedge"])] = pos
        inline_match.setdefault(ident, []).append(pos)
    for ident, item in virtual.items():
        pos = item[1]
        if pos["account"] not in known:
            continue
        same = inline_match.get(ident)
        if same:
            best_inline = min(same, key=lambda old: abs(old["margin"] - pos["margin"]))
            _apply_open_prices(pos, best_inline)
        else:
            loose = loose_price.get((pos["account"], pos["instrument"], round(pos["margin"], 2), pos["volume"]))
            if loose is not None:
                _apply_open_prices(pos, loose, replace_hedge=False)
        for old in same or ():
            chosen.pop((*ident, old["hedge"]), None)
        chosen[(*ident, pos["hedge"])] = pos
    _logged_opens(force=True)
    # Hedge byte 0 is not a 当前持仓 row, and its side byte can disagree with
    # the callback log. rx406's live ru2705 row is one of these, and that
    # account has no map key, so the row never reached the book. Take the
    # side from the log when the log still shows that size open.
    covered = {(pos["account"], pos["instrument"], pos["side"]) for pos in chosen.values()}
    for item in held.values():
        pos = item[1]
        if not pos.get("_price_only") or pos["account"] not in known or pos["account"] in mapped:
            continue
        if pos.get("margin", 0) <= 0 or pos.get("volume", 0) <= 0:
            continue
        opens = [
            key
            for key, logged in _LOG_BOOK.items()
            if key[0] == pos["account"]
            and key[1] == pos["instrument"]
            and key[3]
            and logged[2] == pos["volume"]
        ]
        if len(opens) != 1:
            continue
        key = opens[0]
        if (key[0], key[1], key[2]) in covered:
            continue
        row = dict(pos)
        row["side"] = key[2]
        row["hedge"] = key[3]
        chosen[(key[0], key[1], key[2], key[3])] = row
        covered.add((key[0], key[1], key[2]))
    positions = [pos for pos in chosen.values() if not _position_closed(pos)]
    grouped: dict[tuple, list[dict]] = {}
    for detail in details.values():
        if not detail.get("_account"):
            continue
        grouped.setdefault((detail["_account"], detail["_instrument"], detail["volume"]), []).append(detail)
    for pos in positions:
        found = [
            item
            for item in grouped.get((pos["account"], pos["instrument"], pos["volume"]), [])
            if abs(item["margin"] - pos["margin"]) < 1
        ]
        detail = None
        mult = pos.get("mult") or multiplier(pos["instrument"])
        if found and mult:
            priced = []
            for item in found:
                if item.get("side") and item["side"] != pos["side"]:
                    continue
                unit = item.get("unit") or 0.0
                if abs(unit - pos["volume"] * mult) < 0.5:
                    priced.append(item)
            movers = [item for item in priced if item["_addr"] in live_addrs]
            active = [item for item in priced if item.get("_active")]
            # A frozen named copy still has the open price. Only a row Ronghang
            # is still writing may supply 逐日浮盈 and 逐笔浮盈.
            pool = active or movers
            cell = _read_cell(handle, pos.get("_val_cell") or 0)
            target = cell[1] if cell is not None and cell[1] > 0 else (pos.get("market_value") or 0.0)
            seen: set[int] = set()
            watch: list[dict] = []
            for item in active + movers:
                if item["_addr"] in seen:
                    continue
                seen.add(item["_addr"])
                watch.append(item)
            for item in watch:
                raw = read(handle, item["_addr"] + 0x68, 8)
                if len(raw) == 8:
                    value = struct.unpack("<d", raw)[0]
                    if value == value and 0 < value < 1e12:
                        item["market_value"] = value
                        unit = item.get("unit") or 0.0
                        if unit:
                            item["last"] = value / unit
                pair = _pnl_pair(handle, item["_addr"])
                if pair is not None:
                    item["day_pnl"], item["trade_pnl"] = pair
            tick = price_tick(pos["instrument"])
            cell_px = (target / pos["volume"]) / mult if target and mult and pos.get("volume") else 0.0
            # The moving row's price is 最新价. The copy that matches 持仓市值
            # is the cell itself, a few ticks behind, so it is not the mark.
            away = [
                item
                for item in movers
                if _on_tick(item.get("last") or 0.0, tick)
                and _near_cell(item.get("last") or 0.0, cell_px)
                and (not cell_px or not tick or abs(item["last"] - cell_px) >= tick * 0.5)
            ]
            if away:
                mark = min(away, key=lambda item: (abs(item["last"] - cell_px) if cell_px else 0, -item["_addr"]))
                pos["_detail_px"] = mark["last"]
                pos["_pnl_src"] = mark["_addr"]
            if pool:
                detail = min(
                    pool,
                    key=lambda item: (
                        abs(item["market_value"] - target) if target > 0 else 0,
                        -item["_addr"],
                    ),
                )
            elif priced:
                detail = priced[0]
                detail["_frozen"] = True
        bucket = quotes.get(pos["instrument"])
        if bucket:
            chosen_quote = bucket[0][1]
            pos["market_oi"] = chosen_quote["oi"]
            pos["quote_last"] = chosen_quote["last"]
            pos["pre_settle"] = chosen_quote["pre_settle"]
            pos["_quote"] = chosen_quote["_addr"]
            # Several copies stay in memory. The live one moves to a different
            # address, so a later tick has to see more than the first hit.
            pos["_quote_addrs"] = [item[1]["_addr"] for item in bucket]
        if not pos.get("_inline_avg") and not pos.get("_vol_cell"):
            # This row is the callback itself. Its last_price field is 逐笔开仓均价.
            held_day = pos.get("avg_price") or 0.0
            held_trade = pos.get("last_price") or 0.0
            if held_day and held_trade:
                _apply_open_prices(
                    pos,
                    {"avg_price": held_day, "last_price": held_trade, "today": pos.get("today"), "today_known": pos.get("today_known")},
                    replace_hedge=False,
                )
        if detail is not None:
            pos["today"] = detail["today"]
            pos["today_known"] = True
            # The callback's two averages are what 当前持仓 adds up. The detail
            # copy's 逐笔均价 is a different number and pulls the total off Ronghang.
            if not pos.get("_inline_avg"):
                pos["avg_price"] = detail["day_avg"]
                pos["day_avg"] = detail["day_avg"]
                pos["trade_avg"] = detail["trade_avg"]
            pos["cost"] = detail["cost"]
            if detail.get("mult"):
                pos["mult"] = detail["mult"]
            if not detail.get("_frozen") and pos.get("market_value"):
                # 今仓 and the multiplier come from this record. Floating profit
                # follows the callback averages and the live quote.
                pos["_detail"] = detail["_addr"]
            elif not pos.get("last_price"):
                pos["last_price"] = round(detail["last"], 4)
        else:
            covered = _from_fills(pos, fills)
            if covered and not pos.get("_inline_avg"):
                pos.update(covered)
            if not pos.get("day_avg"):
                avg = pos.get("avg_price") or 0.0
                pos["day_avg"] = avg or None
                pos["trade_avg"] = pos.get("trade_avg") or avg or None
        reprice(pos)
    positions.sort(key=lambda row: (-row["margin"], row["account"], row["instrument"]))
    fill_rows = list(fills.values())
    fill_rows.sort(key=lambda row: (row["account"], row["instrument"], row["trade_id"]))
    trade_rows, order_rows, local_rows = pack_deals(trades, orders, local_orders)
    remember_mapped(positions)
    return rows, positions, fill_rows, trade_rows, order_rows, local_rows


# Accounts whose 当前持仓 rows come from the map. A later live read can
# replace those rows without waiting for the next full memory snapshot.
_MAP_ACCOUNTS: set[str] = set()
_KEEP_FROM_OLD = (
    "day_avg", "trade_avg", "avg_price", "today", "today_known", "mult",
    "quote_last", "pre_settle", "market_oi", "_quote", "_quote_addrs",
    "_detail", "_detail_px", "_inline_avg", "_pnl_src",
)


def remember_mapped(positions: list[dict]) -> None:
    """Remember which accounts the last full scan found on the 当前持仓 map."""
    for pos in positions:
        if pos.get("_vol_cell"):
            _MAP_ACCOUNTS.add(str(pos.get("account") or "").lower())


def positions_behind(accounts: list[dict], positions: list[dict]) -> bool:
    """True when an account has 保证金 and no 当前持仓 rows.

    A locked long and short only charges margin on one side, so the sum of
    row margins stays above the account. Comparing those two numbers kept a
    full memory locate running for minutes after every open.
    """
    held: set[str] = set()
    for pos in positions:
        if float(pos.get("volume") or 0) <= 0:
            continue
        held.add(str(pos.get("account") or "").lower())
    for row in accounts:
        name = str(row.get("account") or "").lower()
        if float(row.get("margin") or 0.0) > 1.0 and name not in held:
            return True
    return False


# MSVC std::map node. The key string starts 16 bytes in. The head node has
# an empty key, and the root's parent is that head.
_MAP_HEAD = 0
_MAP_LAST = 0
_MAP_MISS = 0


class _LiveImage:
    def __init__(self, handle):
        self.handle = handle

    def read(self, addr: int, size: int) -> bytes:
        return read(self.handle, addr, size)


def map_tree_ready() -> bool:
    return bool(_MAP_HEAD)


def _node_fields(handle, addr: int):
    blob = read(handle, addr, 16 + 0x3C)
    if len(blob) < 16 + 0x10:
        return None
    left, parent, right = struct.unpack_from("<III", blob, 0)
    ptr, size_s, cap = struct.unpack_from("<III", blob, 16)
    return left, parent, right, ptr, size_s, cap, blob


def _remember_map_node(handle, node: int) -> None:
    """Cache the 当前持仓 map head from any live node."""
    global _MAP_HEAD
    if not node:
        return
    seen: set[int] = set()
    cur = node
    for _ in range(64):
        if not cur or cur in seen:
            return
        seen.add(cur)
        fields = _node_fields(handle, cur)
        if fields is None:
            return
        parent = fields[1]
        parent_fields = _node_fields(handle, parent)
        if parent_fields is None:
            return
        if parent_fields[4] == 0 and parent_fields[5] == 0:
            _MAP_HEAD = parent
            return
        cur = parent


def _walk_position_map(handle) -> list[dict] | None:
    """Read 当前持仓 by walking the map. None means the head moved."""
    global _MAP_HEAD, _MAP_LAST
    head = _MAP_HEAD
    if not head:
        return None
    head_fields = _node_fields(handle, head)
    if head_fields is None:
        return None
    if head_fields[4] != 0 or head_fields[5] != 0:
        _MAP_HEAD = 0
        return None
    root = head_fields[1]
    root_fields = _node_fields(handle, root) if root and root != head else None
    if root_fields is None:
        return None
    if root_fields[1] != head:
        _MAP_HEAD = 0
        return None
    image = _LiveImage(handle)
    found: dict[tuple, tuple[tuple, dict]] = {}
    stack = [root]
    seen: set[int] = set()
    while stack:
        addr = stack.pop()
        if not addr or addr == head or addr in seen:
            continue
        seen.add(addr)
        if len(seen) > 20000:
            _MAP_HEAD = 0
            return None
        fields = _node_fields(handle, addr)
        if fields is None:
            continue
        left, _parent, right, ptr, size_s, cap, blob = fields
        stack.append(left)
        stack.append(right)
        if not (0 < size_s <= 48 and size_s <= cap <= 64):
            continue
        key_addr = ptr if cap >= 16 else addr + 16
        text = read(handle, key_addr, size_s + 1)
        match = VKEY.search(b" " + text)
        if match is None:
            continue
        pos = parse_virtual(
            image, blob[16:], 0,
            match.group(1).decode("ascii"),
            match.group(2).decode("ascii"),
            match.group(3).decode("ascii"),
        )
        if pos is None:
            continue
        pos["_map_node"] = addr
        ident = (pos["account"], pos["instrument"], pos["side"])
        rank = (pos["margin"], addr)
        prev = found.get(ident)
        if prev is None or rank > prev[0]:
            found[ident] = (rank, pos)
    rows = [item[1] for item in found.values()]
    if not rows:
        return None
    if _MAP_LAST and len(rows) * 2 < _MAP_LAST:
        return None
    _MAP_LAST = len(rows)
    return rows


def _map_nodes(data: bytes, vkeys: dict[int, tuple[str, str, str]]):
    """Yield aligned offsets whose pointer is a 当前持仓 map key."""
    try:
        import numpy as np
    except Exception:
        np = None
    if np is not None and not hasattr(np, "frombuffer"):
        np = None
    if np is not None and len(data) >= 4 and vkeys:
        words = np.frombuffer(data[: len(data) // 4 * 4], dtype="<u4")
        keys = np.fromiter(vkeys, dtype="<u4", count=len(vkeys))
        for index in np.nonzero(np.isin(words, keys))[0]:
            off = int(index) * 4
            yield off, vkeys[int(words[index])]
        return
    unpack = struct.unpack_from
    limit = len(data) - 4
    for off in range(0, limit + 1, 4):
        key = vkeys.get(unpack("<I", data, off)[0])
        if key is not None:
            yield off, key


def locate_virtual(handle, tick=None) -> list[dict] | None:
    """Read the live 当前持仓 map. None means the read did not produce a book.

    Once the map head is known, the tree is a few dozen milliseconds. Copying
    every memory region is only the way to find that head the first time.
    """
    global _MAP_HEAD, _MAP_LAST, _MAP_MISS
    walked = _walk_position_map(handle)
    if walked is None and _MAP_HEAD:
        walked = _walk_position_map(handle)
    if walked is not None:
        _MAP_MISS = 0
        return walked
    if _MAP_HEAD:
        # A missed read used to clear the head and copy every region again.
        # That copy is what left 当前持仓 behind the account grid.
        _MAP_MISS += 1
        if _MAP_MISS < 8:
            return None
        _MAP_HEAD = 0
        _MAP_MISS = 0
    blobs: list[tuple[int, bytes]] = []
    vkeys: dict[int, tuple[str, str, str]] = {}
    next_tick = time.perf_counter()
    for base, size in regions(handle):
        if tick is not None and time.perf_counter() >= next_tick:
            tick()
            next_tick = time.perf_counter() + 0.05
        data = bytearray()
        remain = size
        at = base
        while remain > 0:
            piece = read(handle, at, min(remain, 4 * 1024 * 1024))
            if not piece:
                break
            data.extend(piece)
            at += len(piece)
            remain -= len(piece)
            if tick is not None and time.perf_counter() >= next_tick:
                tick()
                next_tick = time.perf_counter() + 0.05
        data = bytes(data)
        if len(data) < 16:
            continue
        blobs.append((base, data))
        for match in VKEY.finditer(data):
            vkeys[base + match.start()] = (
                match.group(1).decode("ascii"),
                match.group(2).decode("ascii"),
                match.group(3).decode("ascii"),
            )
    if not blobs or not vkeys:
        return None
    image = Image(blobs)
    found: dict[tuple, tuple[tuple, dict]] = {}
    for base, data in blobs:
        if tick is not None and time.perf_counter() >= next_tick:
            tick()
            next_tick = time.perf_counter() + 0.05
        walked = 0
        for off, key in _map_nodes(data, vkeys):
            walked += 1
            if tick is not None and walked % 400 == 0 and time.perf_counter() >= next_tick:
                tick()
                next_tick = time.perf_counter() + 0.05
            pos = parse_virtual(image, data, off, *key)
            if pos is None:
                continue
            node = base + off - 16
            pos["_map_node"] = node
            if not _MAP_HEAD:
                _remember_map_node(handle, node)
            ident = (pos["account"], pos["instrument"], pos["side"])
            rank = (pos["margin"], base + off)
            prev = found.get(ident)
            if prev is None or rank > prev[0]:
                found[ident] = (rank, pos)
    if not found:
        return None
    rows = [item[1] for item in found.values()]
    if rows:
        _MAP_LAST = len(rows)
    return rows


def merge_live_positions(accounts: list[dict], positions: list[dict], virtual: list[dict]) -> list[dict]:
    """Put live map rows on the book and keep accounts that have no map key."""
    known = {str(row.get("account") or "").lower(): row.get("account") for row in accounts}
    mapped_now: set[str] = set()
    fresh: list[dict] = []
    previous = {
        (str(pos.get("account") or "").lower(), pos.get("instrument"), pos.get("side")): pos
        for pos in positions
    }
    for raw in virtual:
        name = known.get(str(raw.get("account") or "").lower())
        if not name:
            continue
        pos = dict(raw)
        pos["account"] = name
        mapped_now.add(name.lower())
        old = previous.get((name.lower(), pos["instrument"], pos["side"]))
        if old is not None and old.get("volume") == pos.get("volume"):
            for field in _KEEP_FROM_OLD:
                if pos.get(field) in (None, "", 0, 0.0, False) and old.get(field) not in (None, ""):
                    pos[field] = old[field]
        _bind_quote_addrs(pos)
        if _position_closed(pos):
            continue
        reprice(pos)
        fresh.append(pos)
    _MAP_ACCOUNTS.update(mapped_now)
    margin_of = {
        str(row.get("account") or "").lower(): float(row.get("margin") or 0.0)
        for row in accounts
    }
    kept = []
    for pos in positions:
        name = str(pos.get("account") or "").lower()
        if name in mapped_now:
            continue
        # A torn map walk must not blank an account that still has 保证金.
        if name not in _MAP_ACCOUNTS or margin_of.get(name, 0.0) > 1.0:
            kept.append(pos)
    merged = kept + fresh
    merged.sort(key=lambda row: (-row["margin"], row["account"], row["instrument"]))
    return merged


def sync_live_positions(handle, accounts: list[dict], positions: list[dict], tick=None) -> list[dict]:
    """Refresh 当前持仓 from the live map. The previous rows stay if the read fails."""
    if not accounts:
        return positions
    started = time.perf_counter()
    _logged_opens(force=not map_tree_ready())
    virtual = locate_virtual(handle, tick=tick)
    if virtual is None:
        return positions
    # A torn read can miss the map for a moment. Keep the book that still
    # matches 保证金 rather than publishing an empty 当前持仓.
    if positions and len(virtual) * 2 < sum(1 for pos in positions if pos.get("_vol_cell")):
        live_margin = sum(float(pos.get("margin") or 0.0) for pos in virtual)
        book_margin = sum(float(row.get("margin") or 0.0) for row in accounts)
        if book_margin > 1.0 and live_margin < book_margin * 0.5:
            return positions
    merged = merge_live_positions(accounts, positions, virtual)
    elapsed = time.perf_counter() - started
    if len(merged) != len(positions) or elapsed >= 1.0:
        logging.info(
            "live positions %s in %.3fs",
            len(merged), elapsed,
        )
    return merged


def _pnl_pair(handle, addr: int):
    blob = read(handle, addr + 0x48, 16)
    if len(blob) < 16:
        return None
    return struct.unpack("<dd", blob)


def _read_cell(handle, ptr: int):
    if not ptr:
        return None
    blob = read(handle, ptr, 0xB0)
    if len(blob) < 0xB0 or struct.unpack_from("<I", blob, 0)[0] != CELL_VT:
        return None
    return struct.unpack_from("<i", blob, 0x5C)[0], struct.unpack_from("<d", blob, 0xA8)[0]


def _read_quote(handle, addr: int) -> dict | None:
    if not addr:
        return None
    blob = read(handle, addr, 210)
    if len(blob) < 210:
        return None
    return parse_quote(blob, 0)


def _read_stored_pnl(handle, pos: dict):
    """Ronghang's 逐日浮盈, 逐笔浮盈, and the market value stored beside them."""
    addr = pos.get("_detail") or 0
    if not addr:
        return None
    blob = read(handle, addr + 0x48, 0x28)
    if len(blob) < 0x28:
        return None
    day, trade = struct.unpack_from("<dd", blob, 0)
    value = struct.unpack_from("<d", blob, 0x20)[0]
    if day != day or trade != trade or value != value:
        return None
    if not (-1e9 < day < 1e9 and -1e9 < trade < 1e9 and 0 < value < 1e12):
        return None
    return day, trade, value


_INLINE_SCAN = 0.0
_INLINE_PREV: dict[int, tuple] = {}
_INLINE_REGIONS: list[tuple[int, int]] = []
_INLINE_MISS = 0


def _inline_stamp(row: dict) -> tuple:
    return (
        round(row["equity"], 2),
        round(row["pos"], 2),
        round(row["margin"], 2),
        round(row["fee"], 2),
    )


def _scan_inline(handle, wanted: set[str], regions_only: bool) -> tuple[dict[int, dict], list[tuple[int, int]]]:
    found: dict[int, dict] = {}
    hit_regions: list[tuple[int, int]] = []
    spans = _INLINE_REGIONS if regions_only and _INLINE_REGIONS else list(regions(handle))
    for base, size in spans:
        data = read(handle, base, size)
        if len(data) < INLINE_SPAN:
            continue
        hit = False
        for match in ACCT.finditer(data):
            name = match.group(1).decode("ascii").lower()
            if name not in wanted:
                continue
            row = inline_money(data, match.start(1))
            if row is None:
                continue
            found[base + match.start(1)] = row
            hit = True
        if hit:
            hit_regions.append((base, size))
    return found, hit_regions


def refresh_inline_accounts(handle, accounts: list[dict]) -> None:
    """Follow 操作账户 rows that have no pointer record.

    Those grid rows move when Ronghang rewrites the pane. A stale copy keeps
    the old 持盈, and the address itself can disappear between ticks.
    The live copy is the one whose money just changed.
    """
    global _INLINE_SCAN, _INLINE_PREV, _INLINE_REGIONS, _INLINE_MISS
    wanted = {str(row.get("account") or "").lower() for row in accounts if row.get("_inline")}
    if not wanted:
        return
    now = time.perf_counter()
    if _INLINE_PREV and now - _INLINE_SCAN < 0.8:
        return
    _INLINE_SCAN = now
    found, hit_regions = _scan_inline(handle, wanted, True)
    missing = wanted - {row["account"].lower() for row in found.values()}
    if missing:
        found, hit_regions = _scan_inline(handle, wanted, False)
    if hit_regions:
        _INLINE_REGIONS = hit_regions
    if not _INLINE_PREV:
        _INLINE_PREV = {addr: _inline_stamp(row) for addr, row in found.items()}
        _INLINE_MISS = 0 if not missing else _INLINE_MISS + 1
        return
    changed: dict[str, list[tuple[int, dict]]] = {}
    for addr, row in found.items():
        stamp = _inline_stamp(row)
        if _INLINE_PREV.get(addr) != stamp:
            changed.setdefault(row["account"].lower(), []).append((addr, row))
    _INLINE_PREV = {addr: _inline_stamp(row) for addr, row in found.items()}
    chosen: dict[str, tuple[int, dict]] = {}
    for key, rows in changed.items():
        counts: dict[tuple, int] = {}
        for _addr, row in rows:
            stamp = _inline_stamp(row)
            counts[stamp] = counts.get(stamp, 0) + 1
        best = max(rows, key=lambda item: (counts[_inline_stamp(item[1])], item[0]))
        chosen[key] = best
    missing_now = 0
    for row in accounts:
        if not row.get("_inline"):
            continue
        key = str(row.get("account") or "").lower()
        hit = chosen.get(key)
        if hit is None:
            addr = row.get("_addr") or 0
            current = found.get(addr)
            if current is None:
                missing_now += 1
                continue
            hit = (addr, current)
        addr, parsed = hit
        parsed = dict(parsed)
        parsed["account"] = row["account"]
        parsed["_addr"] = addr
        parsed["_inline"] = True
        row.clear()
        row.update(parsed)
    _INLINE_MISS = _INLINE_MISS + 1 if missing_now else 0


def retick_accounts(handle, accounts: list[dict]) -> bool:
    """Reread 操作账户 money, including 持盈. False means the addresses moved.

    This is the block Ronghang adds into the 合计 row. It does not depend on
    the position walk or the monitor logs.
    """
    refresh_inline_accounts(handle, accounts)
    bad = 0
    for row in accounts:
        addr = row.get("_addr") or 0
        inline = bool(row.get("_inline"))
        if inline:
            blob = read(handle, addr, INLINE_SPAN) if addr else b""
            parsed = inline_money(blob, 0) if len(blob) >= INLINE_SPAN else None
            # The grid slot can be reused by the next account. Keeping the old
            # id and copying that row's money put rx405 on another account.
            if parsed is not None and parsed.get("account", "").lower() != str(row.get("account") or "").lower():
                parsed = None
        else:
            blob = read(handle, addr, SPAN) if addr else b""
            parsed = money(blob, 0) if len(blob) >= SPAN else None
        if parsed is None:
            bad += 1
            # Keep the last inline money. The row may have moved, and the
            # refresh above picks it up on the next pass.
            continue
        parsed["account"] = row["account"]
        parsed["_addr"] = addr
        if inline:
            parsed["_inline"] = True
        # refresh may already have written this row. The address reread is
        # the newer of the two when the slot is still this account.
        row.clear()
        row.update(parsed)
    if _INLINE_MISS >= 3:
        return False
    return not accounts or bad <= max(3, len(accounts) // 8)


def retick_positions(handle, positions: list[dict]) -> bool:
    """Reread located position cells and quotes. False means the addresses moved."""
    _logged_opens()
    bad_pos = 0
    watched = 0
    for pos in positions:
        vol_ptr = pos.get("_vol_cell") or 0
        if not vol_ptr and not pos.get("_detail"):
            # Map rows still have a live quote even when the grid cell is gone.
            quote = _freshest_quote(handle, pos)
            if quote is not None:
                pos["market_oi"] = quote["oi"]
                pos["pre_settle"] = quote["pre_settle"]
                pos["quote_last"] = quote["last"]
                pos["_quote"] = quote["_addr"]
            reprice(pos)
            continue
        watched += 1
        cell_value = 0.0
        if vol_ptr:
            vol = _read_cell(handle, vol_ptr)
            mar = _read_cell(handle, pos.get("_mar_cell") or 0)
            val = _read_cell(handle, pos.get("_val_cell") or 0)
            if vol is None or mar is None or not (0 < vol[0] <= 100000) or not (0 <= mar[1] < 1e12):
                bad_pos += 1
            else:
                pos["volume"] = vol[0]
                pos["margin"] = mar[1]
                if val is not None and val[1] > 0:
                    cell_value = val[1]
        quote = _freshest_quote(handle, pos)
        if quote is not None:
            pos["market_oi"] = quote["oi"]
            pos["pre_settle"] = quote["pre_settle"]
            pos["quote_last"] = quote["last"]
            pos["_quote"] = quote["_addr"]
        src = pos.get("_pnl_src") or 0
        if src:
            raw = read(handle, src + 0x68, 8)
            if len(raw) == 8:
                value = struct.unpack("<d", raw)[0]
                mult = pos.get("mult") or multiplier(pos["instrument"])
                vol = pos.get("volume") or 0
                if value == value and mult and vol and 0 < value < 1e12:
                    px = value / (mult * vol)
                    if 0 < px < 1e7:
                        pos["_detail_px"] = px
        stored = _read_stored_pnl(handle, pos)
        if stored is not None and not (pos.get("day_avg") or pos.get("trade_avg")):
            pos["day_pnl"], pos["trade_pnl"] = stored[0], stored[1]
        elif pos.get("_detail") and not (pos.get("day_avg") or pos.get("trade_avg")):
            bad_pos += 1
            continue
        elif cell_value:
            mult = MULTIPLIER.get(product_of(pos["instrument"]))
            vol = pos.get("volume") or 0
            if vol and (not mult or 0 < (cell_value / vol) / mult < 1e7):
                pos["market_value"] = cell_value
                pos["_cell_mv"] = cell_value
        reprice(pos)
    if watched and bad_pos > max(8, watched // 5):
        return False
    return True


def retick(handle, accounts: list[dict], positions: list[dict]) -> bool:
    """Reread the located account and position records. False means the addresses moved."""
    if not retick_accounts(handle, accounts):
        return False
    return retick_positions(handle, positions)


def remember_prices(positions: list[dict]) -> dict:
    kept = {}
    for pos in positions:
        if pos.get("day_avg") or pos.get("_detail"):
            kept[(pos["account"], pos["instrument"], pos["side"])] = (
                pos.get("day_avg"),
                pos.get("trade_avg"),
                pos.get("today", 0),
                bool(pos.get("today_known")),
                pos.get("_detail") or 0,
            )
    return kept


def restore_prices(positions: list[dict], kept: dict) -> None:
    _logged_opens(force=True)
    for pos in positions:
        saved = kept.get((pos["account"], pos["instrument"], pos["side"]))
        if not saved:
            continue
        day_avg, trade_avg, today, today_known, detail = saved
        if not pos.get("day_avg") and day_avg:
            pos["day_avg"] = day_avg
            pos["trade_avg"] = trade_avg
            pos["today"] = today
            pos["today_known"] = today_known
            pos["avg_price"] = day_avg or 0.0
        if detail:
            pos["_detail"] = detail
        reprice(pos)


def risk_text(row: dict) -> str:
    ratio = (row["margin"] + row["frozen_m"]) / row["equity"] if row["equity"] else 0.0
    return f"{ratio * 100:.2f}%"


def pos_ratio_text(row: dict) -> str:
    ratio = row["pos"] / row["margin"] if row["margin"] else 0.0
    return f"{ratio * 100:.2f}%"


def write_csv(rows: list[dict]) -> None:
    with OUT.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "账号": row["account"],
                    "动态权益": f"{row['equity']:.2f}",
                    "保证金": f"{row['margin']:.2f}",
                    "持盈": f"{row['pos']:.2f}",
                    "平盈": f"{row['close']:.2f}",
                    "手续费": f"{row['fee']:.2f}",
                    "冻结保证金": f"{row['frozen_m']:.2f}",
                    "冻结手续费": f"{row['frozen_f']:.2f}",
                    "可用": f"{row['available']:.2f}",
                    "追保风险度": f"{row['warn']:.2f}",
                    "强平风险度": f"{row['force']:.2f}",
                    "上日结存": f"{row['pre']:.2f}",
                    "风险度": risk_text(row),
                    "持盈比例": pos_ratio_text(row),
                    "可取": f"{row['withdraw']:.2f}",
                    "总出入金": f"{row['cash']:.2f}",
                    "净持仓成本": f"{row['cost']:.2f}",
                }
            )


def show(rows: list[dict], elapsed: float) -> None:
    import os

    os.system("cls")
    stamp = time.strftime("%H:%M:%S")
    equity = sum(row["equity"] for row in rows)
    print(
        f"{stamp}  操作账户  {len(rows)} accounts  equity {equity:,.0f}  scan {elapsed:.1f}s"
    )
    print(
        f"{'账号':<10}{'动态权益':>16}{'保证金':>14}{'持盈':>12}{'平盈':>12}"
        f"{'手续费':>10}{'可用':>16}{'风险度':>8}{'上日结存':>16}"
    )
    for row in rows[:24]:
        print(
            f"{row['account']:<10}{row['equity']:>16,.2f}{row['margin']:>14,.2f}"
            f"{row['pos']:>12,.2f}{row['close']:>12,.2f}{row['fee']:>10,.2f}"
            f"{row['available']:>16,.2f}{risk_text(row):>8}{row['pre']:>16,.2f}"
        )
    if len(rows) > 24:
        print(f"... {len(rows) - 24} more in {OUT}")


# The trade and order views each keep one account name. Pointing that name at
# the next account and pressing 刷新 is the same query the risk client runs
# when that grid is refreshed. The response is written to Rohonlog, which the
# order blend already reads.
_MONEY_SEEN: dict[str, tuple] = {}
_REFRESH_AT: dict[str, float] = {}
_MONEY_DIRTY: set[str] = set()
_ORDER_LOADED: set[str] = set()
_ACCOUNT_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,11}$")


def _user32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    return user32


def _window_text(user32, hwnd, class_name: bool = False) -> str:
    buf = ctypes.create_unicode_buffer(256)
    if class_name:
        user32.GetClassNameW(hwnd, buf, 256)
    else:
        user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def _client_hwnds(user32) -> list[int]:
    pid = find_pid()
    found: list[int] = []
    enum = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def collect(hwnd, _lparam):
        got = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(got))
        if got.value == pid:
            found.append(hwnd)
            user32.EnumChildWindows(hwnd, enum(collect), 0)
        return True

    user32.EnumWindows(enum(collect), 0)
    return found


def _refresh_button(user32, sibling: str) -> int | None:
    """The 刷新 button that sits next to `sibling` (同委托合计 or 强撤)."""
    hwnds = _client_hwnds(user32)
    texts = {hwnd: _window_text(user32, hwnd) for hwnd in hwnds}
    classes = {hwnd: _window_text(user32, hwnd, class_name=True) for hwnd in hwnds}
    by_parent: dict[int, list[int]] = {}
    for hwnd in hwnds:
        by_parent.setdefault(user32.GetParent(hwnd) or 0, []).append(hwnd)
    for group in by_parent.values():
        labels = {texts.get(hwnd, "") for hwnd in group}
        if "刷新" not in labels or sibling not in labels:
            continue
        for hwnd in group:
            if classes.get(hwnd) == "Button" and texts.get(hwnd) == "刷新":
                return hwnd
    return None


def _combo_accounts(user32) -> list[str]:
    """Account ids from the 帐号 combo. The first entry is 全部."""
    hwnds = _client_hwnds(user32)
    classes = {hwnd: _window_text(user32, hwnd, class_name=True) for hwnd in hwnds}
    for hwnd, name in classes.items():
        if name != "ComboBox":
            continue
        count = user32.SendMessageW(hwnd, 0x0146, 0, 0)
        if not (50 <= count <= 500):
            continue
        user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, ctypes.c_void_p]
        n = user32.SendMessageW(hwnd, 0x0149, 0, None)
        if n < 0 or n > 40:
            user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
            continue
        buf = ctypes.create_unicode_buffer(int(n) + 1)
        user32.SendMessageW(hwnd, 0x0148, 0, ctypes.cast(buf, ctypes.c_void_p))
        user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
        if buf.value != "全部":
            continue
        names: list[str] = []
        user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, ctypes.c_void_p]
        for index in range(1, int(count)):
            n = user32.SendMessageW(hwnd, 0x0149, index, None)
            if n < 0 or n > 40:
                continue
            item = ctypes.create_unicode_buffer(int(n) + 1)
            user32.SendMessageW(hwnd, 0x0148, index, ctypes.cast(item, ctypes.c_void_p))
            if _ACCOUNT_NAME.fullmatch(item.value):
                names.append(item.value)
        user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
        return names
    return []


def _write_mem(handle, addr: int, data: bytes) -> None:
    kernel32.WriteProcessMemory.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.LPCVOID, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)
    ]
    kernel32.WriteProcessMemory.restype = wintypes.BOOL
    wrote = ctypes.c_size_t()
    ok = kernel32.WriteProcessMemory(handle, ctypes.c_void_p(addr), data, len(data), ctypes.byref(wrote))
    if not ok or wrote.value != len(data):
        raise OSError(f"write {addr:#x} failed ({ctypes.get_last_error()})")


# Account the 刷新 button sends. The view keeps it in a CString. An empty
# field points at MFC's shared nil string (nRefs -1, no room to write).
_TRADE_ACCOUNT = 0x11E0
_ORDER_ACCOUNT = 0xD24
_OWNED_ACCOUNT: dict[int, int] = {}


def _image_span(handle) -> tuple[int, int]:
    """Base and size of the 32-bit risk client. Vtables sit in that image."""
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    if struct.calcsize("P") == 8:
        ntdll.NtQueryInformationProcess.argtypes = [
            wintypes.HANDLE, ctypes.c_uint, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p
        ]
        peb = ctypes.c_ulonglong()
        status = ntdll.NtQueryInformationProcess(handle, 26, ctypes.byref(peb), ctypes.sizeof(peb), None)
        peb_addr = peb.value
    else:
        class _PBI(ctypes.Structure):
            _fields_ = [
                ("ExitStatus", ctypes.c_long),
                ("PebBaseAddress", ctypes.c_void_p),
                ("AffinityMask", ctypes.c_size_t),
                ("BasePriority", ctypes.c_long),
                ("UniqueProcessId", ctypes.c_size_t),
                ("InheritedFromUniqueProcessId", ctypes.c_size_t),
            ]

        ntdll.NtQueryInformationProcess.argtypes = [
            wintypes.HANDLE, ctypes.c_uint, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p
        ]
        info = _PBI()
        status = ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(info), ctypes.sizeof(info), None)
        peb_addr = int(info.PebBaseAddress or 0)
    if status != 0 or not peb_addr:
        return 0x400000, 0x4C0000
    raw = read(handle, peb_addr + 8, 4)
    if len(raw) < 4:
        return 0x400000, 0x4C0000
    base = struct.unpack("<I", raw)[0]
    if not (0x10000 <= base < 0x80000000):
        return 0x400000, 0x4C0000
    return base, 0x4C0000


def _cstring(handle, ptr: int) -> tuple[int, int, int, str] | None:
    """nRefs, length, alloc, text. The shared nil string has nRefs -1.

    A live account name is one CString shared by several views, so its
    refcount climbs well past a handful. An empty field is the nil string,
    or a private buffer that has not been filled in yet.
    """
    if ptr < 0x10000:
        return None
    header = read(handle, ptr - 12, 12 + 32)
    if len(header) < 16:
        return None
    refs, length, alloc = struct.unpack_from("<iii", header)
    if refs < -1 or length < 0 or length > 32 or alloc < 0 or length > alloc or alloc > 256:
        return None
    raw = header[12 : 12 + length]
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    if text:
        if not (1 <= refs <= 1024) or _ACCOUNT_NAME.fullmatch(text) is None:
            return None
    elif refs != -1 and not (1 <= refs <= 8 and alloc > 0):
        return None
    return refs, length, alloc, text


def _view_hwnds(button: int) -> list[int]:
    """The view that owns 刷新, then the frame wrapped around it.

    The button's parent is sometimes an inner pane. The account CString
    lives on that pane or on the view just outside it.
    """
    user32 = _user32()
    found: list[int] = []
    hwnd = int(user32.GetParent(button) or 0)
    while hwnd and len(found) < 3:
        if not _window_text(user32, hwnd, class_name=True).startswith("Afx"):
            break
        found.append(hwnd & 0xFFFFFFFF)
        hwnd = int(user32.GetParent(hwnd) or 0)
    return found


def _account_slot(handle, button: int, offset: int) -> int | None:
    """Address of the CString pointer the refresh reads.

    Several CWnds can hold the same window handle. The first one in memory
    is not always the view: a hit counts only when this offset is an account
    CString. A named account beats an empty field, and the inner view beats
    the frame around it.
    """
    hwnds = _view_hwnds(button)
    if not hwnds:
        return None
    image, size = _image_span(handle)
    needles = {hwnd: hwnd.to_bytes(4, "little") for hwnd in hwnds}
    hits: list[tuple[bool, int, int]] = []
    for base, region in regions(handle):
        data = read(handle, base, region)
        if len(data) < 0x40:
            continue
        for index, hwnd in enumerate(hwnds):
            needle = needles[hwnd]
            start = 0
            while True:
                at = data.find(needle, start)
                if at < 0:
                    break
                start = at + 1
                if at < 0x20 or (base + at) % 4:
                    continue
                vtable = struct.unpack_from("<I", data, at - 0x20)[0]
                if not (image <= vtable < image + size):
                    continue
                slot = base + at - 0x20 + offset
                ptr = read(handle, slot, 4)
                if len(ptr) < 4:
                    continue
                info = _cstring(handle, struct.unpack("<I", ptr)[0])
                if info is None:
                    continue
                # The inner view already holding an account name is the slot.
                if info[3] and index == 0:
                    return slot
                hits.append((bool(info[3]), index, slot))
    if not hits:
        return None
    hits.sort(key=lambda item: (not item[0], item[1]))
    return hits[0][2]


def _snapshot_account(handle, slot: int) -> tuple[bytes, bytes | None]:
    """The slot pointer, and the buffer bytes when that buffer can be edited."""
    pointer = read(handle, slot, 4)
    if len(pointer) < 4:
        return b"", None
    ptr = struct.unpack("<I", pointer)[0]
    info = _cstring(handle, ptr)
    body = None
    if info and info[0] >= 1 and info[2] > 0:
        body = read(handle, ptr - 12, 12 + info[2] + 1)
    return pointer, body


def _restore_account(handle, slot: int, pointer: bytes, body: bytes | None) -> None:
    now = read(handle, slot, 4)
    if body and now == pointer:
        ptr = struct.unpack("<I", pointer)[0]
        _write_mem(handle, ptr - 12, body)
    elif pointer and now != pointer:
        _write_mem(handle, slot, pointer)


def _assign_account(handle, slot: int, account: str) -> None:
    """Point the view's account CString at `account`.

    A buffer this view alone owns is overwritten. A shared name, and the nil
    string, are left alone: a private buffer is installed in the slot instead.
    nRefs stays above 1 so the view copies that buffer on the next assign
    instead of freeing the page.
    """
    raw = account.encode("ascii")
    if len(raw) > 63:
        raise ValueError(account)
    current = read(handle, slot, 4)
    ptr = struct.unpack("<I", current)[0] if len(current) == 4 else 0
    info = _cstring(handle, ptr)
    # refs == 1 is this view's own buffer. A shared name (the account on
    # screen, copied into other views) must not be overwritten in place.
    if info is not None and info[0] == 1 and info[2] > len(raw):
        _write_mem(handle, ptr - 8, struct.pack("<i", len(raw)))
        _write_mem(handle, ptr, raw + b"\x00")
        return
    owned = _OWNED_ACCOUNT.get(slot)
    if not owned:
        kernel32.VirtualAllocEx.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD
        ]
        kernel32.VirtualAllocEx.restype = ctypes.c_void_p
        page = kernel32.VirtualAllocEx(handle, None, 0x1000, 0x3000, 0x04)
        page = int(ctypes.cast(page, ctypes.c_void_p).value or 0) & 0xFFFFFFFF
        if not page:
            raise OSError(f"account buffer alloc failed ({ctypes.get_last_error()})")
        owned = page + 12
        _OWNED_ACCOUNT[slot] = owned
    _write_mem(handle, owned - 12, struct.pack("<iii", 2, len(raw), 64) + raw + b"\x00")
    _write_mem(handle, slot, struct.pack("<I", owned))


def _log_sizes() -> dict[str, int]:
    sizes: dict[str, int] = {}
    folder = find_client()
    if folder is None:
        return sizes
    day = time.strftime("%Y-%m-%d")
    year, month, _day = day.split("-")
    directory = folder / "log_files" / f"logfiles-{year}" / month / day
    try:
        paths = list(directory.glob("Rohonlog_*.log"))
    except OSError:
        return sizes
    for path in paths:
        try:
            sizes[str(path)] = path.stat().st_size
        except OSError:
            continue
    return sizes


def _log_new(sizes: dict[str, int]) -> str:
    chunks: list[str] = []
    folder = find_client()
    if folder is None:
        return ""
    day = time.strftime("%Y-%m-%d")
    year, month, _day = day.split("-")
    directory = folder / "log_files" / f"logfiles-{year}" / month / day
    try:
        paths = list(directory.glob("Rohonlog_*.log"))
    except OSError:
        return ""
    for path in paths:
        key = str(path)
        try:
            size = path.stat().st_size
        except OSError:
            continue
        offset = sizes.get(key, 0)
        if size < offset:
            offset = 0
        if size == offset:
            continue
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                chunks.append(handle.read().decode("gbk", "replace"))
        except OSError:
            continue
        sizes[key] = size
    return "".join(chunks)


def _query_account(user32, handle, button: int, slot: int, account: str, done: tuple[str, ...]) -> bool:
    sizes = _log_sizes()
    _assign_account(handle, slot, account)
    user32.SendMessageW(button, 0x00F5, 0, 0)
    marker = f"[{account}]"
    deadline = time.perf_counter() + 8
    seen = ""
    while time.perf_counter() < deadline:
        seen += _log_new(sizes)
        if marker in seen and any(flag in seen for flag in done):
            return True
        time.sleep(0.05)
    return marker in seen and any(flag in seen for flag in done)


def load_missing_orders(only: list[str] | None = None, *, force: bool = False, include_orders: bool = True, on_progress=None) -> int:
    """Query 成交明细, and 所有报单, for accounts the log does not have yet.

    `only` limits the pass to those accounts. `force` queries them again even
    when today's log already answered. Returns how many accounts were queried.
    """
    import logging

    user32 = _user32()
    trade_button = _refresh_button(user32, "同委托合计")
    if not trade_button:
        logging.info("order load skipped, trade refresh button not found")
        return 0
    pid = find_pid()
    handle = kernel32.OpenProcess(0x0410 | 0x0020 | 0x0008, False, pid)
    if not handle:
        logging.info("order load skipped, cannot write the client (%s)", ctypes.get_last_error())
        return 0
    queried = 0
    try:
        trade_slot = _account_slot(handle, trade_button, _TRADE_ACCOUNT)
        if trade_slot is None:
            logging.info("order load skipped, account field not found")
            return 0
        trade_ptr = struct.unpack("<I", read(handle, trade_slot, 4))[0]
        current = _cstring(handle, trade_ptr)
        if current is None:
            return 0
        _refs, _length, _alloc, original = current
        trade_saved, trade_body = _snapshot_account(handle, trade_slot)
        order_button = _refresh_button(user32, "强撤") if include_orders else None
        order_slot = _account_slot(handle, order_button, _ORDER_ACCOUNT) if order_button else None
        order_saved, order_body = _snapshot_account(handle, order_slot) if order_slot else (b"", None)
        if only is None:
            names = _combo_accounts(user32)
        else:
            names = [name for name in only if _ACCOUNT_NAME.fullmatch(name)]
        _ORDER_LOG.poll()
        have_trades = set(_ORDER_LOG.fills_by_account)
        have_orders = set(_ORDER_LOG.by_account)
        pending = []
        for name in names:
            need_trade = force or name not in have_trades
            need_order = include_orders and (force or name not in have_orders)
            if need_trade or need_order:
                pending.append((name, need_trade, need_order))
        logging.info("order load %s accounts", len(pending))
        try:
            for index, (name, need_trade, need_order) in enumerate(pending, start=1):
                if need_trade and not _query_account(
                    user32, handle, trade_button, trade_slot, name,
                    ("OnRspQryTrade finish", "查询成交单结束"),
                ):
                    logging.info("order load trade %s timed out", name)
                if need_order and order_button and order_slot:
                    if not _query_account(
                        user32, handle, order_button, order_slot, name,
                        ("QryOrder finished", "OnRspQryOrder"),
                    ):
                        logging.info("order load orders %s timed out", name)
                queried += 1
                if index == 1 or index == len(pending) or index % 10 == 0:
                    logging.info("order load %s/%s %s", index, len(pending), name)
                    if on_progress is not None:
                        on_progress()
        finally:
            _restore_account(handle, trade_slot, trade_saved, trade_body)
            if order_slot and order_slot != trade_slot:
                _restore_account(handle, order_slot, order_saved, order_body)
            if original:
                sizes = _log_sizes()
                user32.SendMessageW(trade_button, 0x00F5, 0, 0)
                marker = f"[{original}]"
                deadline = time.perf_counter() + 8
                seen = ""
                while time.perf_counter() < deadline:
                    seen += _log_new(sizes)
                    if marker in seen and ("OnRspQryTrade finish" in seen or "查询成交单结束" in seen):
                        break
                    time.sleep(0.05)
            logging.info("order load restored %s", original)
    finally:
        kernel32.CloseHandle(handle)
    return queried


def _watch_names() -> set[str]:
    """Accounts the 关注 tab is showing. Re-read so a saved list applies immediately."""
    path = app_paths.data_dir() / "watch_accounts.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8")).get("accounts", [])
    except (OSError, json.JSONDecodeError, AttributeError, TypeError):
        return set()
    if not isinstance(raw, list):
        return set()
    return {str(item).strip() for item in raw if str(item).strip()}


def note_order_refresh(name: str, *, ok: bool) -> None:
    """Call after the query for the account `accounts_to_refresh` returned.

    A failed query waits out the gap and then tries again. The money change
    stays pending. A success is what takes a watched account off the catch-up
    list.
    """
    if not name:
        return
    _REFRESH_AT[name] = time.perf_counter()
    if ok:
        _MONEY_DIRTY.discard(name)
        _ORDER_LOADED.add(name)


def accounts_to_refresh(accounts: list[dict], *, min_gap: float = 20, baseline: bool = False) -> list[str]:
    """The next account to query, or nothing.

    Fee, close profit, or frozen margin changing marks that account until that
    query succeeds. Marking every changed account used to drop the rest: only
    the first was queried, and their new money was already recorded, so 关注
    never got its turn. A watched account that has not been queried yet is
    queued ahead of the others.

    `baseline` records the money after a full load and queues nothing.
    """
    watch = _watch_names()
    now = time.perf_counter()
    for row in accounts:
        name = row.get("account") or ""
        if not name:
            continue
        key = (
            round(float(row.get("fee") or 0), 2),
            round(float(row.get("close") or 0), 2),
            round(float(row.get("frozen_m") or 0), 2),
        )
        prev = _MONEY_SEEN.get(name)
        _MONEY_SEEN[name] = key
        if baseline or prev is None:
            _MONEY_DIRTY.discard(name)
            continue
        if prev != key:
            _MONEY_DIRTY.add(name)
    if baseline:
        return []
    ready: list[tuple[int, float, str]] = []
    seen: set[str] = set()
    for name in _MONEY_DIRTY:
        if now - _REFRESH_AT.get(name, 0.0) < min_gap:
            continue
        ready.append((0 if name in watch else 1, _REFRESH_AT.get(name, 0.0), name))
        seen.add(name)
    for name in watch:
        if name in seen or name not in _MONEY_SEEN or name in _ORDER_LOADED:
            continue
        if now - _REFRESH_AT.get(name, 0.0) < min_gap:
            continue
        ready.append((0, _REFRESH_AT.get(name, 0.0), name))
    if not ready:
        return []
    ready.sort()
    return [ready[0][2]]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()
    pid = find_pid()
    handle = kernel32.OpenProcess(0x0410, False, pid)
    if not handle:
        raise SystemExit(
            f"OpenProcess failed ({ctypes.get_last_error()}). Run this script as administrator."
        )
    try:
        while True:
            started = time.perf_counter()
            rows, _positions, _fills, _trades, _orders, _local_orders = snapshot(handle)
            elapsed = time.perf_counter() - started
            write_csv(rows)
            if args.once:
                print(f"accounts {len(rows)} scan {elapsed:.1f}s csv {OUT}")
                for row in rows:
                    if row["account"] in {"rx322", "rx330", "rx323", "rx383"}:
                        print(
                            f"{row['account']} equity {row['equity']:.2f} margin {row['margin']:.2f} "
                            f"pos {row['pos']:.2f} close {row['close']:.2f} fee {row['fee']:.2f} "
                            f"pre {row['pre']:.2f} avail {row['available']:.2f} "
                            f"warn {row['warn']:.2f} force {row['force']:.2f} cash {row['cash']:.2f}"
                        )
                return
            show(rows, elapsed)
            time.sleep(args.interval)
    finally:
        kernel32.CloseHandle(handle)


if __name__ == "__main__":
    main()
