"""Closed UIA/RichEdit operations for a uniquely owned private-desktop document."""
import ctypes
from ctypes import wintypes
import hashlib
import time

from flowcraft.execution.file_policy import Conflict
from flowcraft.computer.private_desktop import DesktopAPI


def replace_text(control, text):
    send=ctypes.WinDLL('user32',use_last_error=True).SendMessageTimeoutW
    send.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t)]
    send.restype=wintypes.LPARAM
    value=ctypes.c_size_t()
    buffer=ctypes.create_unicode_buffer(text)
    for message,wparam,lparam in ((0x00B1,0,-1),(0x00C2,1,ctypes.addressof(buffer))):
        if not send(control.handle,message,wparam,lparam,2,1500,ctypes.byref(value)):
            raise TimeoutError('Task text control did not acknowledge the operation')


def check_window(window, identity, staged, *, control=None,check_tabs=True):
    import psutil
    import win32gui,win32process
    api=DesktopAPI()
    thread,pid=win32process.GetWindowThreadProcessId(window.handle)
    if (window.handle!=identity['hwnd'] or pid!=identity['pid'] or psutil.Process(pid).create_time()!=identity['created']
            or psutil.Process(pid).name().lower()!='notepad.exe'
            or api.thread_name(thread)!=identity['desktop'] or api.thread_name()!=identity['desktop']
            or api.input_name()==identity['desktop'] or staged.name not in win32gui.GetWindowText(window.handle)):
        raise Conflict('Private task window identity changed')
    if check_tabs:
        tabs=window.descendants(control_type='TabItem')
        if len(tabs)!=1 or staged.name not in tabs[0].window_text():
            raise Conflict('Private task window contains unowned tabs')
    if control is not None:
        thread,control_pid=win32process.GetWindowThreadProcessId(control.handle)
        if (control_pid!=pid or api.thread_name(thread)!=identity['desktop']
                or win32gui.GetAncestor(control.handle,2)!=window.handle):
            raise Conflict('Private task control identity changed')


def save_pattern(window, check, trace=lambda stage:None):
    check()
    trace('resolve_menu')
    items=window.descendants(control_type='MenuItem')
    direct=[i for i in items if i.window_text() in ('保存','Save','保存(S)')]
    if len(direct)==1:
        return direct[0].iface_invoke
    files=[i for i in items if i.window_text() in ('文件','File','文件(F)')]
    if len(files)!=1:
        raise Conflict('Private task Save menu is unavailable')
    check()
    trace('expand_menu')
    try:pattern=files[0].iface_expand_collapse
    except Exception as error:
        if type(error).__name__!='NoPatternInterfaceError':raise
        files[0].iface_invoke.Invoke()
    else:pattern.Expand()
    trace('menu_expanded')
    time.sleep(.08)
    check()
    from pywinauto import Desktop
    trace('read_menu')
    candidates=window.descendants(control_type='MenuItem')
    for popup in Desktop(backend='uia').windows(process=window.process_id()):
        if popup.handle!=window.handle and popup.class_name() in ('Xaml_WindowedPopupClass','#32768'):
            candidates.extend(popup.descendants(control_type='MenuItem'))
    matches={tuple(i.element_info.runtime_id):i for i in candidates
             if i.window_text() in ('保存','Save','保存(S)')}
    if len(matches)!=1:
        raise Conflict('Private task Save menu is ambiguous')
    trace('save_pattern_ready')
    return next(iter(matches.values())).iface_invoke


def capture_window(window, control, output):
    import win32gui,win32ui
    from PIL import Image
    left,top,right,bottom=win32gui.GetWindowRect(window.handle)
    width,height=right-left,bottom-top
    if not 1<=width<=8000 or not 1<=height<=8000 or width*height>32_000_000:
        raise Conflict('Private task preview exceeds the pixel bound')
    dc=win32gui.GetWindowDC(window.handle)
    source=win32ui.CreateDCFromHandle(dc)
    memory=source.CreateCompatibleDC()
    bitmap=win32ui.CreateBitmap();bitmap.CreateCompatibleBitmap(source,width,height)
    old=memory.SelectObject(bitmap)
    try:
        memory.FillSolidRect((0,0,width,height),0xFF00FF)
        function=ctypes.WinDLL('user32',use_last_error=True).PrintWindow
        function.argtypes=[wintypes.HWND,wintypes.HDC,wintypes.UINT];function.restype=wintypes.BOOL
        if not function(window.handle,memory.GetSafeHdc(),2):
            return False
        image=Image.frombuffer('RGB',(width,height),bitmap.GetBitmapBits(True),'raw','BGRX',0,1)
        rect=control.rectangle()
        bounds=(max(0,rect.left-left),max(0,rect.top-top),min(width,rect.right-left),min(height,rect.bottom-top))
        if not 0<=bounds[0]<bounds[2]<=width or not 0<=bounds[1]<bounds[3]<=height:
            return False
        # A blank opened document is legitimate; an unchanged magenta fill is not.
        if image.getextrema()==((255,255),(0,0),(255,255)):
            return False
        image.save(output)
        return True
    finally:
        memory.SelectObject(old);win32gui.DeleteObject(bitmap.GetHandle());memory.DeleteDC()
        win32gui.ReleaseDC(window.handle,dc)


def close_owned(window, identity, staged, *, timeout=3):
    import win32gui
    check_window(window,identity,staged,check_tabs=False)
    win32gui.PostMessage(window.handle,0x001F,0,0)  # Cancel the task's own menu mode.
    time.sleep(.08)
    check_window(window,identity,staged)
    win32gui.PostMessage(window.handle,0x0010,0,0)
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline and win32gui.IsWindow(window.handle):
        # Closing only this generated document is allowed even after cancellation
        # or a partial text insertion. Do not inspect or close any other window.
        check_window(window,identity,staged,check_tabs=False)
        discard=[b for b in window.descendants(control_type='Button')
                 if b.window_text() in ('不保存',"Don't save","Don't Save")]
        if len(discard)==1:discard[0].iface_invoke.Invoke()
        time.sleep(.08)
    return not win32gui.IsWindow(window.handle)
