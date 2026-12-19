"""Resolve a standard File > Open dialog command without expanding a system menu."""

import ctypes
from ctypes import wintypes as wt
from dataclasses import dataclass
from functools import lru_cache
import re


@dataclass(frozen=True)
class OpenMenu:
    bar: int
    submenu: int
    position: int
    command: int
    label: str
    bounds: tuple[int, int, int, int]


@dataclass(frozen=True)
class _Item:
    name: str
    command: int
    child: int
    enabled: bool


class _MenuInfo(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("mask", wt.DWORD), ("style", wt.DWORD), ("height", wt.UINT),
                ("background", wt.HANDLE), ("help", wt.DWORD), ("data", ctypes.c_size_t)]


class _ItemInfo(ctypes.Structure):
    _fields_ = [("size", wt.UINT), ("mask", wt.UINT), ("kind", wt.UINT), ("state", wt.UINT),
                ("command", wt.UINT), ("child", wt.HANDLE), ("checked", wt.HANDLE),
                ("unchecked", wt.HANDLE), ("data", ctypes.c_size_t), ("text", wt.LPWSTR),
                ("length", wt.UINT), ("bitmap", wt.HANDLE)]


@lru_cache(maxsize=1)
def _native():
    user = ctypes.WinDLL("user32")
    user.GetMenu.argtypes, user.GetMenu.restype = [wt.HWND], wt.HANDLE
    user.GetMenuItemCount.argtypes = [wt.HANDLE]
    user.GetMenuInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_MenuInfo)]
    user.GetMenuItemRect.argtypes = [wt.HWND, wt.HANDLE, wt.UINT, ctypes.POINTER(wt.RECT)]
    user.GetMenuItemInfoW.argtypes = [wt.HANDLE, wt.UINT, wt.BOOL, ctypes.POINTER(_ItemInfo)]
    return user


def _items(menu):
    user = _native()
    info = _MenuInfo(ctypes.sizeof(_MenuInfo), 0x10)  # MIM_STYLE
    count = user.GetMenuItemCount(menu)
    if not 0 < count <= 128 or not user.GetMenuInfo(menu, ctypes.byref(info)) or info.style & 0x08000000:
        return ()  # MNS_NOTIFYBYPOS uses WM_MENUCOMMAND, not WM_COMMAND.
    items = []
    for index in range(count):
        text = ctypes.create_unicode_buffer(256)
        row = _ItemInfo(ctypes.sizeof(_ItemInfo), 0x147)  # FTYPE | STRING | SUBMENU | ID | STATE
        row.text = ctypes.cast(text, wt.LPWSTR)
        row.length = len(text)
        if not user.GetMenuItemInfoW(menu, index, True, ctypes.byref(row)) or row.length >= len(text) - 1:
            return ()
        items.append(_Item(text.value, row.command, row.child or 0,
                           not (row.state & 3 or row.kind & 0x800)))  # disabled, grayed, separator
    return items


def _label(name):
    name = name.partition("\t")[0].strip()
    name = re.sub(r"(?:\.\.\.|…)$", "", name).rstrip()
    name = re.sub(r"\(&[A-Za-z]\)$", "", name).replace("&", "").strip()
    return re.sub(r"(?:\.\.\.|…)$", "", name).strip()


def resolve_open_menu(hwnd: int) -> OpenMenu | None:
    """Caller verifies ownership. No path, arbitrary command ID or raw menu text leaves the driver."""
    if not hwnd:
        return None
    bar = _native().GetMenu(hwnd)
    if not bar:
        return None
    menus = [(i, m) for i, m in enumerate(_items(bar))
             if m.child and _label(m.name).casefold() in {"file", "文件"}]
    if len(menus) != 1 or not menus[0][1].enabled:
        return None
    slot, menu = menus[0]
    rect = wt.RECT()
    if not _native().GetMenuItemRect(hwnd, bar, slot, ctypes.byref(rect)):
        return None
    bounds = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    if min(bounds[2:]) <= 0:
        return None
    submenu = menu.child
    items = _items(submenu)
    names = {"open", "open file", "open archive", "打开", "打开文件", "打开压缩文件", "打开压缩包"}
    candidates = [(i, m) for i, m in enumerate(items) if not m.child and _label(m.name).casefold() in names]
    if len(candidates) != 1:
        return None
    index, row = candidates[0]
    if (not row.enabled or not 0 < row.command < 0xF000
            or sum(m.command == row.command for m in items) != 1):
        return None
    return OpenMenu(bar, submenu, index, row.command, _label(row.name), bounds)
