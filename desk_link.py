"""Reach the trading server and the settlement database from any PC.

The machine this desk was first written on had an SSH host alias and a
website folder beside the project. Another computer has neither. The host,
user, and port stay the same. The login key is whichever copy is already in
the user profile or next to the desk data.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import threading
import urllib.parse
from pathlib import Path

import app_paths

TRADING_IP = "47.102.251.152"
TRADING_USER = "Administrator"
TRADING_ALIAS = "trading-ecs"

DB_IP = "8.154.33.143"
DB_USER = "root"
DB_REMOTE_PORT = 5432

_db_lock = threading.Lock()
_db_proc: subprocess.Popen | None = None


def _ssh_bin() -> str:
    bundled = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")
    return str(bundled if bundled.is_file() else "ssh")


def _ssh_dirs() -> list[Path]:
    folders = [Path.home() / ".ssh", app_paths.data_dir()]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        folders.append(Path(local) / "mom_live")
    if app_paths.frozen():
        folders.append(app_paths.bundle_dir() / "ssh")
    seen: list[Path] = []
    for folder in folders:
        if folder not in seen:
            seen.append(folder)
    return seen


def _first_file(names: tuple[str, ...]) -> Path | None:
    for folder in _ssh_dirs():
        for name in names:
            path = folder / name
            if path.is_file():
                return path
    return None


def trading_ssh_target() -> list[str]:
    """Arguments after the ssh options: identity, then user@host.

    A key in the user profile is enough. No SSH config file is required.
    The alias is only a fallback for the computer that already defined it.
    """
    key = _first_file(("aliyun_ecs_trading", "trading_ecs_ed25519"))
    if key is not None:
        return ["-i", str(key), "-o", "IdentitiesOnly=yes", f"{TRADING_USER}@{TRADING_IP}"]
    logging.info("no trading key in the user profile; trying ssh alias %s", TRADING_ALIAS)
    return [TRADING_ALIAS]


def trading_key_missing() -> bool:
    return _first_file(("aliyun_ecs_trading", "trading_ecs_ed25519")) is None


def _ssh_base() -> list[str]:
    return [
        _ssh_bin(),
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=15",
    ]


def trading_ssh_command(remote_command: str | None = None, forward: str | None = None) -> list[str]:
    command = _ssh_base()
    if forward:
        command += [
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=4",
            "-N",
            "-L", forward,
        ]
    command += trading_ssh_target()
    if remote_command:
        command.append(remote_command)
    return command


def _env_files() -> list[Path]:
    here = Path(__file__).resolve().parent
    roots = [
        app_paths.data_dir(),
        here,
        here.parent / "market_website",
        here.parent / "market_dashboard_website",
        here.parent.parent / "market_website",
        here.parent.parent / "market_dashboard_website",
    ]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.insert(0, Path(local) / "mom_live")
    files: list[Path] = []
    for root in roots:
        files.append(root / "database.url")
        files.append(root / ".env.local")
    return files


def _url_in(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    if path.name == "database.url":
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
        return ""
    for line in text.splitlines():
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def database_url() -> str:
    env = os.environ.get("DATABASE_URL", "").strip()
    if env:
        return env
    for path in _env_files():
        found = _url_in(path)
        if found:
            return found
    return ""


def _local_port(url: str) -> int | None:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost") or not parsed.port:
        return None
    return parsed.port


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), 0.4):
            return True
    except OSError:
        return False


def prepare_database() -> str:
    """Return the database URL, opening the local tunnel when the URL needs one."""
    url = database_url()
    port = _local_port(url) if url else None
    if port is None:
        return url
    if _port_open(port):
        return url
    key = _first_file(("id_ed25519_server", "id_ed25519"))
    if key is None:
        logging.info("database tunnel key is not in the user profile")
        return url
    global _db_proc
    with _db_lock:
        if _port_open(port):
            return url
        if _db_proc is not None and _db_proc.poll() is None:
            return url
        _db_proc = subprocess.Popen(
            _ssh_base()
            + [
                "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=30",
                "-o", "ServerAliveCountMax=4",
                "-N",
                "-L", f"127.0.0.1:{port}:127.0.0.1:{DB_REMOTE_PORT}",
                "-i", str(key),
                "-o", "IdentitiesOnly=yes",
                f"{DB_USER}@{DB_IP}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000,
        )
    for _ in range(40):
        if _port_open(port):
            return url
        if _db_proc.poll() is not None:
            break
        threading.Event().wait(0.25)
    logging.info("database tunnel did not open")
    return url
