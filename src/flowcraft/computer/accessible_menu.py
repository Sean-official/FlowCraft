"""Read the immediate MSAA command items of one already-owned popup HWND."""

import ctypes
from ctypes import wintypes


def _client(hwnd):
    from comtypes import GUID
    from comtypes.client import GetModule
    interface = GetModule('oleacc.dll').IAccessible
    obj = ctypes.POINTER(interface)()
    get = ctypes.oledll.oleacc.AccessibleObjectFromWindow
    get.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.POINTER(interface))]
    get(hwnd, 0xfffffffc, ctypes.byref(interface._iid_), ctypes.byref(obj))  # OBJID_CLIENT
    return obj, interface


def has_menu_role(hwnd):
    from comtypes import COMError
    try:
        obj, _ = _client(hwnd)
        return int(obj.accRole[0]) == 11  # ROLE_SYSTEM_MENUPOPUP
    except (OSError, COMError, ValueError, TypeError):
        return False


def command_items(hwnd):
    """Return None on incomplete enumeration. No global accessibility tree or input."""
    from comtypes import COMError
    from comtypes.automation import VARIANT
    try:
        menu, interface = _client(hwnd)
        count = int(menu.accChildCount)
        if int(menu.accRole[0]) != 11 or not 0 < count <= 128:
            return None
        items = (VARIANT * count)()
        actual = ctypes.c_long()
        enum = ctypes.oledll.oleacc.AccessibleChildren
        enum.argtypes = [ctypes.POINTER(interface), ctypes.c_long, ctypes.c_long,
                         ctypes.POINTER(VARIANT), ctypes.POINTER(ctypes.c_long)]
        enum(menu, 0, count, items, ctypes.byref(actual))
        if actual.value != count:
            return None
        result = []
        for item in items:
            value = item.value
            obj, index = (menu, value) if type(value) is int else (value.QueryInterface(interface), 0)
            role, state = int(obj.accRole[index]), int(obj.accState[index])
            if role == 21 or state & 0x18000:  # separator, invisible or offscreen
                continue
            if role != 12 or state & 0x20000000:  # only unprotected ROLE_SYSTEM_MENUITEM
                return None
            name = obj.accName[index]
            if not isinstance(name, str) or not 0 < len(name) <= 256:
                return None
            result.append((name, tuple(obj.accLocation(index)), state))
        return result
    except (OSError, COMError, ValueError, AttributeError, TypeError):
        return None
