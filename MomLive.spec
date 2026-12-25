# -*- mode: python ; coding: utf-8 -*-
"""Windows build of the desk. Run with: pyinstaller --noconfirm --clean MomLive.spec"""

import json
import struct
from pathlib import Path

root = Path(SPECPATH)
meta = json.loads((root / "version.json").read_text(encoding="utf-8"))
version_name = str(meta.get("versionName") or "1.0.1")
parts = [int(piece) if piece.isdigit() else 0 for piece in version_name.split(".")]
while len(parts) < 4:
    parts.append(0)
file_vers = tuple(parts[:4])
product = "事件视界量化系统"

png = (root / "assets" / "logo.png").read_bytes()
if png[12:16] != b"IHDR":
    raise SystemExit("assets/logo.png is not a PNG")
width, height = struct.unpack(">II", png[16:24])


def _dim(value: int) -> int:
    return 0 if value >= 256 else value


ico = root / "assets" / "logo.ico"
ico.write_bytes(
    struct.pack("<HHH", 0, 1, 1)
    + struct.pack("<BBBBHHII", _dim(width), _dim(height), 0, 0, 1, 32, len(png), 22)
    + png
)

build = root / "build"
build.mkdir(exist_ok=True)
version_file = build / "file_version_info.txt"
strings = [
    ("CompanyName", "Mom Live"),
    ("FileDescription", product),
    ("FileVersion", version_name),
    ("InternalName", "MomLive"),
    ("OriginalFilename", "MomLive.exe"),
    ("ProductName", product),
    ("ProductVersion", version_name),
]
rows = ",\n".join(f"        StringStruct({key!r}, {value!r})" for key, value in strings)
version_file.write_text(
    "VSVersionInfo(\n"
    "  ffi=FixedFileInfo(\n"
    f"    filevers={file_vers},\n"
    f"    prodvers={file_vers},\n"
    "    mask=0x3f,\n"
    "    flags=0x0,\n"
    "    OS=0x40004,\n"
    "    fileType=0x1,\n"
    "    subtype=0x0,\n"
    "    date=(0, 0),\n"
    "  ),\n"
    "  kids=[\n"
    "    StringFileInfo([\n"
    "      StringTable(\n"
    "        '040904B0',\n"
    "        [\n"
    f"{rows}\n"
    "        ],\n"
    "      )\n"
    "    ]),\n"
    "    VarFileInfo([VarStruct('Translation', [1033, 1200])]),\n"
    "  ],\n"
    ")\n",
    encoding="utf-8",
)

datas = [
    (str(root / "version.json"), "."),
    (str(root / "quant_catalog.json"), "."),
    (str(root / "assets"), "assets"),
]
hidden = ["app_paths", "desk_auth", "desk_link", "desk_source", "desk_update", "exposure_page", "live_positions", "live_scan", "option_open_dates", "psycopg2", "quant_page", "sector_page", "signal_rules", "var_page"]

a = Analysis(
    [str(root / "win_desk.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MomLive",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    hide_console="hide-early",
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # asInvoker. requireAdministrator paints the UAC shield on the shortcut.
    # The installed app relaunches itself elevated from win_desk instead.
    uac_admin=False,
    icon=str(ico),
    version=str(version_file),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MomLive",
)
