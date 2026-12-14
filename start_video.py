"""Startup picture while the first Ronghang memory read is still running.

Tk cannot play a film on its own, and a 720p frame is too slow to repaint from
Python. Windows Media Foundation decodes the file; the picture is handed to
GDI so the desk window can show it until the book arrives.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

import app_paths

VIDEO = "start.mp4"
STREAM = 0xFFFFFFFC
MF_VERSION = 0x00020070
MFSTARTUP_NOSOCKET = 1
EOS = 0x2
ERROR = 0x1
TYPE_CHANGED = 0x20
TICK = 0x100
VT_I8 = 20
SRCCOPY = 0x00CC0020
HALFTONE = 4
BLACK_BRUSH = 4
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_SIZE = 0x0005
GWLP_WNDPROC = -4
GWL_STYLE = -16
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_CLIPCHILDREN = 0x02000000
WS_CLIPSIBLINGS = 0x04000000
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
COLORONCOLOR = 3

_ole32 = ctypes.WinDLL("ole32")
_mfplat = ctypes.WinDLL("mfplat")
_mfread = ctypes.WinDLL("mfreadwrite")
_user32 = ctypes.WinDLL("user32")
_gdi32 = ctypes.WinDLL("gdi32")


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.USHORT),
        ("r1", wintypes.WORD),
        ("r2", wintypes.WORD),
        ("r3", wintypes.WORD),
        ("val", ctypes.c_longlong),
        ("pad", ctypes.c_longlong),
    ]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", ctypes.c_void_p),
        ("erase", wintypes.BOOL),
        ("paint", RECT),
        ("restore", wintypes.BOOL),
        ("inc", wintypes.BOOL),
        ("reserved", wintypes.BYTE * 32),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _guid(data1: int, data2: int, data3: int, data4: bytes) -> GUID:
    value = GUID()
    value.Data1 = data1
    value.Data2 = data2
    value.Data3 = data3
    value.Data4 = (wintypes.BYTE * 8)(*data4)
    return value


# Media Foundation keys. The tail of a video subtype is the MEDIATYPE GUID.
_MEDIA = bytes((0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71))
MAJOR_VIDEO = _guid(0x73646976, 0x0000, 0x0010, _MEDIA)
SUB_RGB32 = _guid(22, 0x0000, 0x0010, _MEDIA)
MT_MAJOR = _guid(0x48EBA18E, 0xF8C9, 0x4687, bytes((0xBF, 0x11, 0x0A, 0x74, 0xC9, 0xF9, 0x6A, 0x8F)))
MT_SUB = _guid(0xF7E34C9A, 0x42E8, 0x4714, bytes((0xB7, 0x4B, 0xCB, 0x29, 0xD7, 0x2C, 0x35, 0xE5)))
MT_SIZE = _guid(0x1652C33D, 0xD6B2, 0x4012, bytes((0xB8, 0x34, 0x72, 0x03, 0x08, 0x49, 0xA3, 0x7D)))
MT_STRIDE = _guid(0x644B4E48, 0x1E02, 0x4516, bytes((0xB0, 0xEB, 0xC0, 0x1C, 0xA9, 0xD4, 0x9A, 0xC6)))
READER_VIDEO = _guid(0xFB394F3D, 0xCCF1, 0x42EE, bytes((0xBB, 0xB3, 0xF9, 0xB8, 0x45, 0xD5, 0x68, 0x1D)))
GUID_NULL = _guid(0, 0, 0, bytes(8))

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
)

_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoUninitialize.argtypes = []
_ole32.CoUninitialize.restype = None
_mfplat.MFStartup.argtypes = [wintypes.ULONG, wintypes.DWORD]
_mfplat.MFStartup.restype = ctypes.c_long
_mfplat.MFShutdown.argtypes = []
_mfplat.MFShutdown.restype = ctypes.c_long
_mfplat.MFCreateAttributes.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.UINT]
_mfplat.MFCreateAttributes.restype = ctypes.c_long
_mfplat.MFCreateMediaType.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
_mfplat.MFCreateMediaType.restype = ctypes.c_long
_mfread.MFCreateSourceReaderFromURL.argtypes = [
    wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
]
_mfread.MFCreateSourceReaderFromURL.restype = ctypes.c_long

_user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
_user32.GetClientRect.restype = wintypes.BOOL
_user32.BeginPaint.argtypes = [ctypes.c_void_p, ctypes.POINTER(PAINTSTRUCT)]
_user32.BeginPaint.restype = ctypes.c_void_p
_user32.EndPaint.argtypes = [ctypes.c_void_p, ctypes.POINTER(PAINTSTRUCT)]
_user32.EndPaint.restype = wintypes.BOOL
_user32.FillRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT), ctypes.c_void_p]
_user32.FillRect.restype = ctypes.c_int
_user32.InvalidateRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL]
_user32.InvalidateRect.restype = wintypes.BOOL
_user32.CallWindowProcW.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
]
_user32.CallWindowProcW.restype = ctypes.c_ssize_t
_user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.GetWindowLongPtrW.restype = ctypes.c_void_p
_user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
_user32.SetWindowLongPtrW.restype = ctypes.c_void_p
_gdi32.GetStockObject.argtypes = [ctypes.c_int]
_gdi32.GetStockObject.restype = ctypes.c_void_p
_gdi32.SetStretchBltMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
_gdi32.SetStretchBltMode.restype = ctypes.c_int
_gdi32.SetBrushOrgEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
_gdi32.SetBrushOrgEx.restype = wintypes.BOOL
_gdi32.StretchDIBits.argtypes = [
    ctypes.c_void_p,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, wintypes.DWORD,
]
_gdi32.StretchDIBits.restype = ctypes.c_int
_gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
_gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
_gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
_gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_gdi32.SelectObject.restype = ctypes.c_void_p
_gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
_gdi32.DeleteObject.restype = wintypes.BOOL
_gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.BitBlt.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
_gdi32.BitBlt.restype = wintypes.BOOL
_user32.GetDC.argtypes = [ctypes.c_void_p]
_user32.GetDC.restype = ctypes.c_void_p
_user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_user32.ReleaseDC.restype = ctypes.c_int
_user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
]
_user32.CreateWindowExW.restype = ctypes.c_void_p
_user32.DestroyWindow.argtypes = [ctypes.c_void_p]
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.MoveWindow.argtypes = [
    ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL,
]
_user32.MoveWindow.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_user32.LoadCursorW.restype = ctypes.c_void_p
_kernel32 = ctypes.WinDLL("kernel32")
_kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
_kernel32.GetModuleHandleW.restype = ctypes.c_void_p


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


# Tk repaints its own widgets with GetDC, which skips a subclassed WM_PAINT and
# wipes the frame. The film is a child window Tk does not own.
_SURFACES: dict[int, "StartVideo"] = {}
_CLASS_READY = False
_VIDEO_PROC = WNDPROC(lambda hwnd, msg, wparam, lparam: _surface_proc(hwnd, msg, wparam, lparam))


def _surface_proc(hwnd, msg, wparam, lparam):
    film = _SURFACES.get(hwnd or 0)
    if film is not None:
        try:
            return film._on_surface(hwnd, msg, wparam, lparam)
        except Exception:
            logging.exception("start video paint failed")
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def _register_surface() -> None:
    global _CLASS_READY
    if _CLASS_READY:
        return
    _user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    _user32.RegisterClassW.restype = wintypes.ATOM
    klass = WNDCLASSW()
    klass.lpfnWndProc = _VIDEO_PROC
    klass.hInstance = _kernel32.GetModuleHandleW(None)
    klass.hCursor = _user32.LoadCursorW(None, 32512)
    klass.lpszClassName = "MomLiveStartVideo"
    if not _user32.RegisterClassW(ctypes.byref(klass)):
        raise OSError("RegisterClassW failed")
    _CLASS_READY = True


def _fail(hr: int, what: str) -> None:
    if hr < 0:
        raise OSError(f"{what} 0x{hr & 0xFFFFFFFF:08X}")


def _method(ptr: int, index: int, restype, *argtypes):
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    addr = ctypes.cast(table, ctypes.POINTER(ctypes.c_void_p))[index]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(addr)


def _release(ptr: int | None) -> None:
    if ptr:
        _method(ptr, 2, wintypes.ULONG)(ptr)


def _set_guid(obj: int, key: GUID, value: GUID) -> None:
    hr = _method(obj, 24, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(GUID))(
        obj, ctypes.byref(key), ctypes.byref(value),
    )
    _fail(hr, "SetGUID")


def _set_uint32(obj: int, key: GUID, value: int) -> None:
    hr = _method(obj, 21, ctypes.c_long, ctypes.POINTER(GUID), wintypes.UINT)(
        obj, ctypes.byref(key), value,
    )
    _fail(hr, "SetUINT32")


def _get_uint32(obj: int, key: GUID) -> int | None:
    raw = wintypes.UINT()
    hr = _method(obj, 7, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(wintypes.UINT))(
        obj, ctypes.byref(key), ctypes.byref(raw),
    )
    if hr < 0:
        return None
    return int(raw.value)


def _get_uint64(obj: int, key: GUID) -> int | None:
    raw = ctypes.c_uint64()
    hr = _method(obj, 8, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint64))(
        obj, ctypes.byref(key), ctypes.byref(raw),
    )
    if hr < 0:
        return None
    return int(raw.value)


def _pack(addr: int, width: int, height: int, stride: int) -> bytearray:
    """Copy one RGB32 frame into tightly packed top-down bytes."""
    row = width * 4
    out = bytearray(row * height)
    view = (ctypes.c_char * len(out)).from_buffer(out)
    if stride == row:
        ctypes.memmove(view, addr, len(out))
        return out
    if stride > 0:
        src0 = addr
        step = stride
    else:
        step = stride
        src0 = addr + (height - 1) * (-stride)
    base = ctypes.addressof(view)
    for y in range(height):
        ctypes.memmove(base + y * row, src0 + y * step, row)
    return out


class _Reader:
    """Pulls RGB32 frames from the startup film and loops at the end."""

    def __init__(self, path: Path):
        if ctypes.sizeof(PROPVARIANT) != 24:
            raise OSError("PROPVARIANT layout")
        self._com = False
        self._started = False
        self._reader = 0
        self._width = 0
        self._height = 0
        self._stride = 0
        hr = _ole32.CoInitializeEx(None, 0)
        if hr < 0 and (hr & 0xFFFFFFFF) != 0x80010106:
            _fail(hr, "CoInitializeEx")
        self._com = hr >= 0
        _fail(_mfplat.MFStartup(MF_VERSION, MFSTARTUP_NOSOCKET), "MFStartup")
        self._started = True
        attrs = ctypes.c_void_p()
        _fail(_mfplat.MFCreateAttributes(ctypes.byref(attrs), 1), "MFCreateAttributes")
        try:
            _set_uint32(attrs.value, READER_VIDEO, 1)
            reader = ctypes.c_void_p()
            _fail(
                _mfread.MFCreateSourceReaderFromURL(str(path), attrs, ctypes.byref(reader)),
                "MFCreateSourceReaderFromURL",
            )
        finally:
            _release(attrs.value)
        self._reader = reader.value
        self._use_rgb32()

    def close(self) -> None:
        reader = self._reader
        self._reader = 0
        _release(reader)
        if self._started:
            _mfplat.MFShutdown()
            self._started = False
        if self._com:
            _ole32.CoUninitialize()
            self._com = False

    def _use_rgb32(self) -> None:
        kind = ctypes.c_void_p()
        _fail(_mfplat.MFCreateMediaType(ctypes.byref(kind)), "MFCreateMediaType")
        try:
            _set_guid(kind.value, MT_MAJOR, MAJOR_VIDEO)
            _set_guid(kind.value, MT_SUB, SUB_RGB32)
            hr = _method(
                self._reader, 7, ctypes.c_long, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
            )(self._reader, STREAM, None, kind.value)
            _fail(hr, "SetCurrentMediaType")
        finally:
            _release(kind.value)
        self._measure()

    def _measure(self) -> None:
        kind = ctypes.c_void_p()
        hr = _method(
            self._reader, 6, ctypes.c_long, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
        )(self._reader, STREAM, ctypes.byref(kind))
        _fail(hr, "GetCurrentMediaType")
        try:
            size = _get_uint64(kind.value, MT_SIZE)
            if not size:
                raise OSError("frame size missing")
            self._width = int((size >> 32) & 0xFFFFFFFF)
            self._height = int(size & 0xFFFFFFFF)
            stride = _get_uint32(kind.value, MT_STRIDE)
            if stride is None:
                self._stride = self._width * 4
            else:
                self._stride = ctypes.c_int32(stride).value
        finally:
            _release(kind.value)
        if self._width <= 0 or self._height <= 0:
            raise OSError("empty frame")

    def _seek_start(self) -> None:
        pos = PROPVARIANT()
        pos.vt = VT_I8
        hr = _method(
            self._reader, 8, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT),
        )(self._reader, ctypes.byref(GUID_NULL), ctypes.byref(pos))
        _fail(hr, "SetCurrentPosition")

    def read(self) -> tuple[bytearray, int, int, float, bool]:
        """Next picture. The last flag is true when this frame restarts the film."""
        looped = False
        for _ in range(32):
            flags = wintypes.DWORD()
            stamp = ctypes.c_longlong()
            sample = ctypes.c_void_p()
            hr = _method(
                self._reader, 9, ctypes.c_long,
                wintypes.DWORD, wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                ctypes.POINTER(ctypes.c_longlong), ctypes.POINTER(ctypes.c_void_p),
            )(self._reader, STREAM, 0, None, ctypes.byref(flags), ctypes.byref(stamp), ctypes.byref(sample))
            _fail(hr, "ReadSample")
            flag = int(flags.value)
            if flag & ERROR:
                _release(sample.value)
                raise OSError("start video read failed")
            if flag & TYPE_CHANGED:
                self._measure()
            if flag & EOS:
                _release(sample.value)
                self._seek_start()
                looped = True
                continue
            if not sample.value or flag & TICK:
                _release(sample.value)
                continue
            try:
                when = stamp.value / 10_000_000 if stamp.value > 0 else 0.0
                return (*self._copy(sample.value), when, looped)
            finally:
                _release(sample.value)
        raise OSError("start video produced no picture")

    def _copy(self, sample: int) -> tuple[bytearray, int, int]:
        # IMFSample starts after IUnknown and the 30 IMFAttributes methods.
        buf = ctypes.c_void_p()
        hr = _method(sample, 41, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
            sample, ctypes.byref(buf),
        )
        _fail(hr, "ConvertToContiguousBuffer")
        try:
            data = ctypes.POINTER(ctypes.c_ubyte)()
            current = wintypes.DWORD()
            hr = _method(
                buf.value, 3, ctypes.c_long,
                ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
                ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
            )(buf.value, ctypes.byref(data), None, ctypes.byref(current))
            _fail(hr, "Lock")
            try:
                addr = ctypes.cast(data, ctypes.c_void_p).value or 0
                packed = _pack(addr, self._width, self._height, self._stride)
            finally:
                _method(buf.value, 4, ctypes.c_long)(buf.value)
            return packed, self._width, self._height
        finally:
            _release(buf.value)


class StartVideo:
    """Covers the desk until the caller closes it."""

    def __init__(self, master: tk.Misc, path: Path):
        self._master = master
        self._path = path
        self._closed = False
        self._stop = threading.Event()
        self._frames: queue.Queue = queue.Queue(maxsize=2)
        self._pixels: bytearray | None = None
        self._size = (0, 0)
        self._lock = threading.Lock()
        self._hwnd = 0
        self._stage_hwnd = 0
        self._mem = None
        self._bmp = None
        self._oldbmp = None
        self._buf_size = (0, 0)
        self._child_size = (0, 0)
        self._geo = ""
        self._esc = None
        self._placed = None
        self._black = _gdi32.GetStockObject(BLACK_BRUSH)
        self._info = BITMAPINFOHEADER()

        self.win = tk.Toplevel(master)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg="#000000")
        try:
            self.win.transient(master)
        except tk.TclError:
            logging.exception("start video transient failed")
        bar = tk.Frame(self.win, bg="#000000")
        bar.pack(side="bottom", fill="x")
        line = tk.Frame(bar, bg="#3ecfb2", height=2)
        line.pack_propagate(False)
        line.pack(fill="x")
        tk.Label(
            bar, text="正在读取融航内存", bg="#000000", fg="#e7ebf0",
            font=("Microsoft YaHei UI", 14),
        ).pack(pady=(16, 0))
        hint = tk.Label(
            bar, text="点击跳过", bg="#000000", fg="#8b95a7",
            font=("Microsoft YaHei UI", 9), cursor="hand2",
        )
        hint.pack(pady=(4, 18))
        hint.bind("<Button-1>", lambda _event: self.close())
        self._stage = tk.Frame(self.win, bg="#000000", highlightthickness=0, bd=0)
        self._stage.pack(fill="both", expand=True)
        self.win.bind("<Escape>", lambda _event: self.close())
        self._esc = master.bind("<Escape>", lambda _event: self.close(), add="+")
        self._placed = master.bind("<Configure>", self._follow, add="+")
        try:
            self._follow()
            self.win.deiconify()
            self.win.lift()
            self.win.update_idletasks()
            self._hook()
            threading.Thread(target=self._decode, name="start-video", daemon=True).start()
            self.win.after(20, self._tick)
            self.win.after(250, self._follow)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        self._unhook()
        if self._esc is not None:
            try:
                self._master.unbind("<Escape>", self._esc)
            except tk.TclError:
                pass
            self._esc = None
        if self._placed is not None:
            try:
                self._master.unbind("<Configure>", self._placed)
            except tk.TclError:
                pass
            self._placed = None
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    def _follow(self, _event=None) -> None:
        if self._closed:
            return
        try:
            width = self._master.winfo_width()
            height = self._master.winfo_height()
            if width < 200 or height < 200:
                return
            x = self._master.winfo_rootx()
            y = self._master.winfo_rooty()
            geo = f"{width}x{height}+{x}+{y}"
            if geo != self._geo:
                self._geo = geo
                self.win.geometry(geo)
                self.win.lift()
        except tk.TclError:
            logging.exception("start video place failed")

    def _hook(self) -> None:
        self._stage_hwnd = int(self._stage.winfo_id())
        style = int(_user32.GetWindowLongPtrW(self._stage_hwnd, GWL_STYLE) or 0)
        _user32.SetWindowLongPtrW(self._stage_hwnd, GWL_STYLE, style | WS_CLIPCHILDREN)
        _user32.SetWindowPos(
            self._stage_hwnd, None, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        _register_surface()
        rect = RECT()
        _user32.GetClientRect(self._stage_hwnd, ctypes.byref(rect))
        width = max(rect.right, 1)
        height = max(rect.bottom, 1)
        hwnd = _user32.CreateWindowExW(
            0, "MomLiveStartVideo", "",
            WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS,
            0, 0, width, height,
            self._stage_hwnd, None, _kernel32.GetModuleHandleW(None), None,
        )
        if not hwnd:
            raise OSError("start video window failed")
        self._hwnd = int(hwnd)
        self._child_size = (width, height)
        _SURFACES[self._hwnd] = self

    def _unhook(self) -> None:
        hwnd = self._hwnd
        self._hwnd = 0
        if hwnd:
            _SURFACES.pop(hwnd, None)
            _user32.DestroyWindow(hwnd)
        self._drop_buffer()

    def _on_surface(self, hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_SIZE:
            self._child_size = (int(lparam) & 0xFFFF, (int(lparam) >> 16) & 0xFFFF)
            self._drop_buffer()
            return 0
        if msg == WM_PAINT:
            self._paint(hwnd)
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _drop_buffer(self) -> None:
        if self._mem and self._oldbmp:
            _gdi32.SelectObject(self._mem, self._oldbmp)
        if self._bmp:
            _gdi32.DeleteObject(self._bmp)
        if self._mem:
            _gdi32.DeleteDC(self._mem)
        self._mem = None
        self._bmp = None
        self._oldbmp = None
        self._buf_size = (0, 0)

    def _compose(self) -> None:
        """Draw the current frame into an off-screen bitmap, then show that bitmap whole."""
        if not self._hwnd:
            return
        rect = RECT()
        _user32.GetClientRect(self._hwnd, ctypes.byref(rect))
        cw = rect.right - rect.left
        ch = rect.bottom - rect.top
        if cw < 8 or ch < 8:
            return
        if self._buf_size != (cw, ch):
            self._drop_buffer()
            screen = _user32.GetDC(self._hwnd)
            try:
                self._mem = _gdi32.CreateCompatibleDC(screen)
                self._bmp = _gdi32.CreateCompatibleBitmap(screen, cw, ch)
                self._oldbmp = _gdi32.SelectObject(self._mem, self._bmp)
            finally:
                _user32.ReleaseDC(self._hwnd, screen)
            self._buf_size = (cw, ch)
        area = RECT(0, 0, cw, ch)
        _user32.FillRect(self._mem, ctypes.byref(area), self._black)
        with self._lock:
            pixels = self._pixels
            width, height = self._size
        if pixels and width > 0 and height > 0:
            scale = min(cw / width, ch / height)
            dw = max(1, int(width * scale))
            dh = max(1, int(height * scale))
            dx = (cw - dw) // 2
            dy = (ch - dh) // 2
            info = self._info
            info.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            info.biWidth = width
            info.biHeight = -height
            info.biPlanes = 1
            info.biBitCount = 32
            info.biCompression = 0
            info.biSizeImage = width * height * 4
            _gdi32.SetStretchBltMode(self._mem, HALFTONE)
            _gdi32.SetBrushOrgEx(self._mem, 0, 0, None)
            bits = (ctypes.c_char * len(pixels)).from_buffer(pixels)
            _gdi32.StretchDIBits(
                self._mem, dx, dy, dw, dh, 0, 0, width, height,
                bits, ctypes.byref(info), 0, SRCCOPY,
            )

    def _paint(self, hwnd) -> None:
        ps = PAINTSTRUCT()
        hdc = _user32.BeginPaint(hwnd, ctypes.byref(ps))
        try:
            rect = RECT()
            _user32.GetClientRect(hwnd, ctypes.byref(rect))
            cw = rect.right - rect.left
            ch = rect.bottom - rect.top
            if self._mem and self._buf_size == (cw, ch) and hdc:
                _gdi32.BitBlt(hdc, 0, 0, cw, ch, self._mem, 0, 0, SRCCOPY)
            elif hdc:
                _user32.FillRect(hdc, ctypes.byref(rect), self._black)
        finally:
            _user32.EndPaint(hwnd, ctypes.byref(ps))

    def _fit_child(self) -> None:
        if not self._hwnd or not self._stage_hwnd:
            return
        rect = RECT()
        _user32.GetClientRect(self._stage_hwnd, ctypes.byref(rect))
        width = rect.right
        height = rect.bottom
        if width < 8 or height < 8 or (width, height) == self._child_size:
            return
        _user32.MoveWindow(self._hwnd, 0, 0, width, height, False)
        self._child_size = (width, height)
        self._compose()
        _user32.InvalidateRect(self._hwnd, None, False)

    def _tick(self) -> None:
        if self._closed:
            return
        frame = None
        try:
            while True:
                frame = self._frames.get_nowait()
        except queue.Empty:
            pass
        self._fit_child()
        if frame is not None:
            pixels, width, height = frame
            with self._lock:
                self._pixels = pixels
                self._size = (width, height)
            self._compose()
            if self._hwnd:
                _user32.InvalidateRect(self._hwnd, None, False)
        try:
            self.win.after(15, self._tick)
        except tk.TclError:
            pass

    def _decode(self) -> None:
        reader = None
        try:
            reader = _Reader(self._path)
            origin = time.perf_counter()
            zero = 0.0
            have = False
            while not self._stop.is_set():
                pixels, width, height, stamp, looped = reader.read()
                if self._stop.is_set():
                    break
                if looped or not have:
                    origin = time.perf_counter()
                    zero = stamp
                    have = True
                wait = origin + (stamp - zero) - time.perf_counter()
                if wait > 0 and self._stop.wait(wait):
                    break
                while not self._stop.is_set():
                    try:
                        self._frames.put((pixels, width, height), timeout=0.05)
                        break
                    except queue.Full:
                        continue
        except Exception:
            logging.exception("start video failed")
            try:
                self._master.after(0, self.close)
            except tk.TclError:
                self._stop.set()
        finally:
            if reader is not None:
                reader.close()


def open_start_video(master: tk.Misc) -> StartVideo | None:
    path = app_paths.bundle_dir() / "assets" / VIDEO
    if not path.is_file():
        logging.info("start video missing %s", path)
        return None
    try:
        film = StartVideo(master, path)
    except Exception:
        logging.exception("start video failed to open")
        return None
    logging.info("start video %s", path.name)
    return film
