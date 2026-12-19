"""Experimental observe/act/verify for owned windows on a non-input Desktop.

These are window messages and control patterns, not OS hardware input. No
workflow tool or HTTP endpoint grants access to this experimental layer.
"""
from __future__ import annotations
from dataclasses import asdict,dataclass
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import time
import uuid

from flowcraft.execution.file_policy import Conflict,Denied,ReplayBlocked
from flowcraft.execution.failures import tagged
from flowcraft.computer.diagnostic_stages import failure_point
from flowcraft.computer.private_desktop import DesktopAPI, validate_desktop_name, window_thread_matches_desktop
from flowcraft.computer.protocol import PIXEL_CLICK_MESSAGES
from flowcraft.records import durable_json


KEYS={'Enter':13,'Backspace':8,'Delete':46,'ArrowLeft':37,'ArrowRight':39,
      'ArrowUp':38,'ArrowDown':40,'Home':36,'End':35,'Tab':9,'Escape':27,'Space':32}


class PixelClickDispatch:
    """In-memory outcomes of one prepared click, separate from its approval data."""
    def __init__(self, button, image_point, client_point, receiver_kind, receiver_class):
        self.names = PIXEL_CLICK_MESSAGES[button]
        self.states = ['not_attempted'] * len(self.names)
        self.image_point = tuple(image_point)
        self.client_point = tuple(client_point)
        self.receiver_kind = receiver_kind
        self.receiver_class = receiver_class

    def snapshot(self):
        return {'kind':'window_message_click', 'receiver_kind':self.receiver_kind,
                'receiver_class':self.receiver_class, 'image_point':list(self.image_point),
                'client_point':list(self.client_point),
                'messages':[{'message':name, 'state':state} for name,state in zip(self.names,self.states)]}


def _pixel_window_family(name):
    """Application-defined class names may contain private values. Return only fixed categories."""
    name = name.casefold()
    if name in {'microsoft.ui.content.desktopchildsitebridge', 'windows.ui.composition.desktopwindowcontentbridge',
                'windows.ui.xaml.hosting.desktopwindowxamlsource'}:
        return 'xaml_bridge'
    if name in {'microsoft.ui.content.inputsite.windowclass', 'windows.ui.input.inputsite.windowclass'}:
        return 'input_site'
    if name.startswith('qt') and 'qwindow' in name:
        return 'qt'
    if name.startswith('windowsforms10.'):
        return 'winforms'
    if name in {'#32768','#32770','button','edit','listbox','combobox','static','scrollbar','systreeview32',
                'syslistview32','toolbarwindow32','systabcontrol32'}:
        return 'standard'
    return 'other'


class WindowRenderUnavailable(Conflict):
    """The bound window rendered no usable pixels. Ownership errors use a different path."""

    def __init__(self, method, reason, attempts=()):
        self.method = method
        self.reason = reason
        self.render_attempts = tuple(attempts) or ((method, reason),)
        super().__init__(f'Owned window could not render a usable frame ({method}: {reason})')
        tagged(self, 'CU_WINDOW_FRAME_UNAVAILABLE')


def _rendered_window_pixels(method, draw, client):
    """Require the renderer to paint the requested extent, independently of its background."""
    def suspect_regions(image, fill):
        width, height = image.size
        regions = {'left': (0, 0, 1, height), 'right': (width - 1, 0, width, height),
                   'top': (0, 0, width, 1), 'bottom': (0, height - 1, width, height)}
        if client[2] > client[0] and client[3] > client[1]:
            regions['client'] = client
        bounds = tuple((value, value) for value in fill)
        return {name for name, (l, t, r, b) in regions.items()
                if image.getpixel(((l + r) // 2, (t + b) // 2)) == fill
                and image.crop((l, t, r, b)).getextrema() == bounds}

    fill = (255, 0, 255)
    image = draw(fill)
    if all(lo == hi for lo, hi in image.getextrema()):
        raise WindowRenderUnavailable(method, 'uniform_pixels')
    if suspect_regions(image, fill):
        # A genuinely painted magenta region stays magenta. An untouched strip
        # follows the second backing color, including a target rendered at logical DPI.
        probe = (0, 255, 0)
        already_green = suspect_regions(image, probe)
        image = draw(probe)
        missing = suspect_regions(image, probe) - already_green
        if all(lo == hi for lo, hi in image.getextrema()):
            raise WindowRenderUnavailable(method, 'uniform_pixels')
        if missing:
            raise WindowRenderUnavailable(method, 'client_unpainted' if 'client' in missing else 'surface_partially_drawn')
    return image


@contextmanager
def input_lock(directory):
    import os
    with (directory/'.input.lock').open('a+b') as stream:
        if stream.tell()==0:stream.write(b'0');stream.flush()
        stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:raise Conflict('Another experiment owns this window executor') from None
        try:yield
        finally:
            stream.seek(0)
            if os.name=='nt':msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(stream,fcntl.LOCK_UN)


@dataclass(frozen=True)
class WindowBinding:
    hwnd:int
    pid:int
    created:float
    desktop:str


@dataclass(frozen=True)
class EditState:
    value:str
    length:int
    selection:tuple[int,int]
    can_undo:bool


class NativeWindow:
    def __init__(self,binding,*,check=lambda:None):
        self.binding=binding;self.check_run=check;self.api=DesktopAPI()
        self.user=ctypes.WinDLL('user32',use_last_error=True)
        signatures={
            'SendMessageTimeoutW':([wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM,
                                    wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t)],wintypes.LPARAM),
            'PostMessageW':([wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM],wintypes.BOOL),
            'PrintWindow':([wintypes.HWND,wintypes.HDC,wintypes.UINT],wintypes.BOOL),
            'MapVirtualKeyW':([wintypes.UINT,wintypes.UINT],wintypes.UINT),
            'IsWindowUnicode':([wintypes.HWND],wintypes.BOOL),
            'AttachThreadInput':([wintypes.DWORD,wintypes.DWORD,wintypes.BOOL],wintypes.BOOL),
            'SetFocus':([wintypes.HWND],wintypes.HWND),
            'SetActiveWindow':([wintypes.HWND],wintypes.HWND),
            'GetKeyboardState':([ctypes.POINTER(ctypes.c_ubyte)],wintypes.BOOL),
            'SetKeyboardState':([ctypes.POINTER(ctypes.c_ubyte)],wintypes.BOOL),
        }
        for name,(args,result) in signatures.items():
            function=getattr(self.user,name);function.argtypes=args;function.restype=result
        self.check()

    def check(self,hwnd=None):
        self.check_run()
        self.check_owner(hwnd)

    @failure_point('owner')
    def check_owner(self,hwnd=None):
        import psutil,win32gui,win32process
        b=self.binding;validate_desktop_name(b.desktop)
        if (self.api.thread_name()!=b.desktop or self.api.input_name()==b.desktop
                or not win32gui.IsWindow(b.hwnd) or psutil.Process(b.pid).create_time()!=b.created):
            raise Conflict('Background window or private desktop identity changed')
        for candidate in {b.hwnd,hwnd or b.hwnd}:
            thread,pid=win32process.GetWindowThreadProcessId(candidate)
            if (pid != b.pid or win32gui.GetAncestor(candidate, 2) != b.hwnd
                    or not window_thread_matches_desktop(self.api, candidate, thread, pid, b.desktop)):
                raise Denied('Only this owned private-window subtree is accepted')

    def geometry(self):
        import win32gui
        self.check();return list(win32gui.GetWindowRect(self.binding.hwnd))

    def controls(self):
        import win32gui
        self.check();found=[]
        def add(hwnd,_=None):
            self.check(hwnd)
            if win32gui.IsWindowVisible(hwnd):
                found.append({'hwnd':hwnd,'class':win32gui.GetClassName(hwnd),
                              'rect':list(win32gui.GetWindowRect(hwnd)),
                              'enabled':bool(win32gui.IsWindowEnabled(hwnd))})
        add(self.binding.hwnd);win32gui.EnumChildWindows(self.binding.hwnd,add,None)
        return found

    def private_shell_namespace(self):
        """Only read window classes within a private common dialog, including visual-only sessions."""
        import win32gui
        self.check()
        root = self.binding.hwnd
        if win32gui.GetClassName(root) != '#32770':
            return False
        private = False
        inspected = 0
        def inspect(hwnd, _):
            nonlocal inspected, private
            if private:
                return True
            inspected += 1
            self.check(hwnd)
            private = (inspected > 256 or win32gui.GetClassName(hwnd).casefold() in {
                'namespacetreecontrol', 'shelldll_defview', 'explorerbrowsercontrol', 'breadcrumb parent'})
            return True
        win32gui.EnumChildWindows(root, inspect, None)
        self.check()
        return private

    def send(self,hwnd,message,wparam=0,lparam=0):
        self.check(hwnd);result=ctypes.c_size_t();ctypes.set_last_error(0)
        if not self.user.SendMessageTimeoutW(hwnd,message,wparam,lparam,0x22,1000,ctypes.byref(result)):
            raise TimeoutError('Owned window did not acknowledge a bounded message')
        return result.value

    def hit(self,x,y):
        import win32gui
        self.check();left,top,_,_=self.geometry();point=(left+x,top+y);hwnd=self.binding.hwnd
        for _ in range(16):
            client=win32gui.ScreenToClient(hwnd,point)
            child=win32gui.ChildWindowFromPointEx(hwnd,client,7)
            if not child or child==hwnd:break
            self.check(child);hwnd=child
        self.check(hwnd)
        if not win32gui.IsWindowEnabled(hwnd):raise Denied('Selected background control is disabled')
        return hwnd,win32gui.ScreenToClient(hwnd,point)

    @failure_point('hit_test')
    def screenshot_hit(self, x, y):
        """Resolve one enabled private client receiver without consulting the input desktop."""
        import win32con, win32gui
        left, top, right, bottom = self.geometry()
        if not (0 <= x < right-left and 0 <= y < bottom-top):
            raise Denied('Pixel is outside the owned window')
        screen_point = left+x, top+y
        hwnd = self.binding.hwnd
        for _ in range(16):
            self.check(hwnd)
            point = win32gui.ScreenToClient(hwnd,screen_point)
            l,t,r,b = win32gui.GetClientRect(hwnd)
            if (not win32gui.IsWindowVisible(hwnd) or not win32gui.IsWindowEnabled(hwnd)
                    or not (l <= point[0] < r and t <= point[1] < b)):
                raise Denied('Pixel is outside an enabled owned client area')
            target = None
            child = win32gui.GetTopWindow(hwnd)
            siblings = 0
            while child:
                siblings += 1
                if siblings > 512:
                    raise Denied('Private window hit route is too large to verify')
                if win32gui.IsWindowVisible(child):
                    l,t,r,b = win32gui.GetWindowRect(child)
                    if l <= screen_point[0] < r and t <= screen_point[1] < b:
                        self.check(child)
                        if target is not None:
                            raise Denied('Several child windows cover the selected pixel')
                        target = child
                child = win32gui.GetWindow(child,win32con.GW_HWNDNEXT)
            if target is None:
                self.check(hwnd)
                return hwnd, point
            hwnd = target
        raise Denied('Private window hit route exceeds the ownership bound')

    def popup_owners(self):
        """Read the bound window's verified Win32 owner chain on its private desktop."""
        import win32con, win32gui, win32process
        self.check()
        current = self.binding.hwnd
        owners = []
        for _ in range(8):
            current = win32gui.GetWindow(current,win32con.GW_OWNER)
            if not current:
                return tuple(owners)
            thread,pid = win32process.GetWindowThreadProcessId(current)
            if pid!=self.binding.pid or self.api.thread_name(thread)!=self.binding.desktop:
                return tuple(owners)
            owners.append(current)
        raise Denied('Private popup owner chain exceeds the verification bound')

    def application_named_dialog(self, title):
        """Check a private modal caption against its actual executable, without exporting its path."""
        import psutil, win32gui
        self.check()
        hwnd = self.binding.hwnd
        if (not title or win32gui.GetClassName(hwnd) != '#32770'
                or win32gui.GetWindowText(hwnd) != title or not self.popup_owners()):
            return False
        try:
            name = Path(psutil.Process(self.binding.pid).exe()).stem
        except (psutil.Error, OSError):
            return False
        self.check()
        return title.casefold() == name.casefold()

    def is_system_menu(self):
        import win32gui
        self.check()
        return win32gui.GetClassName(self.binding.hwnd)=='#32768'

    def file_open_menu(self):
        """Read only the standard File > Open command of this private top-level window."""
        import win32gui
        from flowcraft.computer.file_menu import resolve_open_menu

        self.check()
        hwnd = self.binding.hwnd
        menu = (resolve_open_menu(hwnd) if win32gui.IsWindowVisible(hwnd)
                and win32gui.IsWindowEnabled(hwnd) and not win32gui.GetWindow(hwnd, 4) else None)
        self.check()
        return menu

    def post_file_open_menu(self, expected):
        """Re-resolve the menu; caller cannot specify a message or command ID."""
        menu = self.file_open_menu()
        if menu is None or menu != expected:
            raise Conflict('Observed file open menu changed before dispatch')
        self.check()
        if not self.user.PostMessageW(self.binding.hwnd, 0x0111, menu.command, 0):  # WM_COMMAND
            raise Conflict('Owned file open command could not be queued')

    def screenshot_focus(self):
        """Return the exact, already focused receiver without activating any window."""
        self.check()
        root = self.binding.hwnd
        focused = self.focused_hwnd(root)
        if not focused or self._gui_thread_info(root).active != root:
            raise Denied('Screenshot key needs focus in the active private task window')
        self.check(focused)
        return focused

    def screenshot_key(self, receiver, key):
        if key!='F12' or self.screenshot_focus()!=receiver:
            raise Denied('This key or focused receiver was not admitted')
        vk = 0x7b
        scan = self.user.MapVirtualKeyW(vk,0)
        if not scan:
            raise Conflict('No physical key mapping for the private shortcut')
        down = 1 | (scan<<16)
        for message,param in ((0x100,down),(0x101,down|0xc0000000)):
            self.check(receiver)
            if not self.user.PostMessageW(receiver,message,vk,param):
                raise Conflict('The owned receiver could not queue the screenshot key')

    def dpi(self, hwnd=None):
        hwnd=self.binding.hwnd if hwnd is None else hwnd
        self.check(hwnd)
        dpi=self.user.GetDpiForWindow
        dpi.argtypes=[wintypes.HWND];dpi.restype=wintypes.UINT
        value=dpi(hwnd)
        if not value:raise Conflict('Owned window has no DPI')
        return value

    def drag_geometry(self,hwnd):
        import win32gui,win32process
        root_dpi,target_dpi=self.dpi(),self.dpi(hwnd)
        origin=self._window_logical_point(hwnd,win32gui.ClientToScreen(hwnd,(0,0)))
        return (tuple(self.geometry()),root_dpi,target_dpi,
                origin,tuple(win32gui.GetClientRect(hwnd)),
                win32process.GetWindowThreadProcessId(hwnd)[0],win32gui.GetClassName(hwnd))

    def _window_logical_point(self,hwnd,screen):
        convert=self.user.PhysicalToLogicalPointForPerMonitorDPI
        convert.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.POINT)];convert.restype=wintypes.BOOL
        point=wintypes.POINT(*screen)
        if not convert(hwnd,ctypes.byref(point)):raise Conflict('Owned pointer DPI conversion failed')
        return point.x,point.y

    @contextmanager
    def _target_render_scale(self, hwnd, dc, width, height):
        # Request a new draw by the target into a physical-resolution memory DC.
        # The logical extent comes from the identified HWND, never from image content.
        self.check(hwnd)
        left, top, right, bottom = self.geometry()
        a, b = self._window_logical_point(hwnd, (left, top)), self._window_logical_point(hwnd, (right - 1, bottom - 1))
        logical = b[0] - a[0] + 1, b[1] - a[1] + 1
        if (right - left, bottom - top) != (width, height):
            raise Conflict('Window moved before DPI-aware rendering')
        if logical == (width, height) or min(logical) < 1:
            raise WindowRenderUnavailable('wm_print_dpi', 'dpi_mapping_unavailable')
        saved = dc.SaveDC()
        try:
            dc.SetMapMode(8)  # MM_ANISOTROPIC
            dc.SetWindowExt(logical)
            dc.SetViewportExt((width, height))
            self.check(hwnd)
            yield
        finally:
            dc.RestoreDC(saved)

    def drag_client_point(self,hwnd,point,geometry):
        self.check(hwnd)
        # Screenshots and UIA use physical pixels. The target procedure consumes
        # client coordinates in its own DPI context, which may be DPI-unaware.
        left,top,_,_=geometry[0]
        origin_x,origin_y=geometry[3]
        x,y=self._window_logical_point(hwnd,(left+point[0],top+point[1]))
        return x-origin_x,y-origin_y

    def private_focus(self,hwnd):
        """Attach only two threads already proven to share this private Desktop."""
        import win32api,win32gui,win32process
        self.check(hwnd);current=win32api.GetCurrentThreadId();target,_=win32process.GetWindowThreadProcessId(hwnd)
        if current != target and self.api.thread_name(target) != self.binding.desktop:
            raise Denied('Only a directly verified private thread may share the observer input queue')
        # A USER call creates this thread's message queue before attachment.
        win32gui.PeekMessage(None,0,0,0)
        attached=current!=target
        if attached and not self.user.AttachThreadInput(current,target,True):
            raise Conflict('Private input queues could not be attached')
        try:
            self.check(hwnd);self.user.SetActiveWindow(self.binding.hwnd);self.user.SetFocus(hwnd)
            self.check(hwnd)
        finally:
            if attached and not self.user.AttachThreadInput(current,target,False):
                raise Conflict('Private input queues could not be detached')

    def _gui_thread_info(self,hwnd):
        import win32process
        thread,_=win32process.GetWindowThreadProcessId(hwnd)
        if not thread:raise Conflict('Owned window has no GUI thread')
        class Info(ctypes.Structure):
            _fields_=[('cbSize',wintypes.DWORD),('flags',wintypes.DWORD),
                      ('active',wintypes.HWND),('focus',wintypes.HWND),('capture',wintypes.HWND),
                      ('menu',wintypes.HWND),('move',wintypes.HWND),('caret',wintypes.HWND),('rect',wintypes.RECT)]
        info=Info();info.cbSize=ctypes.sizeof(info)
        function=self.user.GetGUIThreadInfo;function.argtypes=[wintypes.DWORD,ctypes.POINTER(Info)];function.restype=wintypes.BOOL
        if not function(thread,ctypes.byref(info)):raise ctypes.WinError(ctypes.get_last_error())
        return info

    def focused(self,hwnd):
        import win32gui
        self.check(hwnd);info=self._gui_thread_info(hwnd)
        return int(info.focus or 0)==hwnd or bool(info.focus and win32gui.IsChild(hwnd,info.focus))

    def focused_hwnd(self, hwnd):
        """Read the exact receiver on an owned GUI thread without changing focus."""
        from pywintypes import error as Win32Error
        import win32gui
        self.check(hwnd)
        try:
            info = self._gui_thread_info(hwnd)
            receiver = int(info.focus or 0)
            # Moving a window or routing keys to menus overrides ordinary focus.
            if info.flags & 0x1e or not receiver or win32gui.GetAncestor(receiver, 2) != self.binding.hwnd:
                return 0
        except Win32Error as error:
            raise OSError('Owned keyboard receiver is unavailable') from error
        self.check(receiver)
        return receiver

    def standard_listview(self, hwnd):
        import win32gui
        self.check(hwnd)
        if not win32gui.IsWindowVisible(hwnd) or not win32gui.IsWindowEnabled(hwnd):return False
        if win32gui.GetClassName(hwnd).lower() == 'syslistview32':return True
        # The accessibility type query also identifies superclassed common controls.
        return self.send(hwnd, 0x003d, 0, -12) == 65536 + 19  # WM_GETOBJECT / OBJID_QUERYCLASSNAMEIDX

    def listview_selection(self, hwnd):
        """Read complete selection and active-row indices using scalar messages."""
        if not self.standard_listview(hwnd):return None
        if self.send(hwnd, 0x1032) != 1:return None  # LVM_GETSELECTEDCOUNT
        selected = ctypes.c_int(self.send(hwnd, 0x100c, -1, 0x2)).value  # LVM_GETNEXTITEM / LVNI_SELECTED
        focused = ctypes.c_int(self.send(hwnd, 0x100c, -1, 0x1)).value  # LVNI_FOCUSED
        return (selected, focused) if selected >= 0 else None

    def listview_default(self, hwnd, point):
        """Address the standard ListView's default-action message to its own window."""
        if not self.standard_listview(hwnd):raise Conflict('Owned ListView changed before its default action')
        x, y = point
        if not 0 <= x <= 32767 or not 0 <= y <= 32767:
            raise Denied('Owned ListView point exceeds the allowed client coordinates')
        self.send(hwnd, 0x0203, 1, x | y << 16)  # WM_LBUTTONDBLCLK / MK_LBUTTON

    def pointer_capture(self,hwnd):
        # Read-only even after a stop request. Never release another window's capture.
        self.check_owner(hwnd)
        return int(self._gui_thread_info(hwnd).capture or 0)

    def _editable(self,hwnd):
        import win32gui
        self.check(hwnd)
        return (win32gui.GetClassName(hwnd).lower()=='edit' and self.user.IsWindowUnicode(hwnd)
                and win32gui.IsWindowVisible(hwnd) and win32gui.IsWindowEnabled(hwnd)
                and not (win32gui.GetWindowLong(hwnd,-16) & (0x20 | 0x800)))  # ES_PASSWORD | ES_READONLY

    def read_edit_text(self, hwnd):
        """Bounded readback of a visible standard Unicode edit, including read-only documents."""
        import win32gui
        self.check(hwnd)
        if (win32gui.GetClassName(hwnd).lower() != 'edit' or not self.user.IsWindowUnicode(hwnd)
                or not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindowLong(hwnd, -16) & 0x20):
            return None
        if self.send(hwnd,0xD2):return None  # EM_GETPASSWORDCHAR
        if self.send(hwnd,0xE)>2048:return None  # WM_GETTEXTLENGTH
        buffer=ctypes.create_unicode_buffer(2049)
        length=self.send(hwnd,0xD,len(buffer),ctypes.addressof(buffer))  # WM_GETTEXT
        value=buffer.value
        try: encoded=value.encode('utf-16-le')
        except UnicodeEncodeError: return None
        if length>2048 or length!=self.send(hwnd,0xE) or len(encoded)!=2*length:return None
        return value

    def edit_state(self,hwnd):
        if not self._editable(hwnd):return None
        value = self.read_edit_text(hwnd)
        if value is None:return None
        length = len(value.encode('utf-16-le')) // 2
        packed=self.send(hwnd,0xB0)  # EM_GETSEL with null pointer arguments
        selection=(packed & 0xffff,(packed >> 16) & 0xffff)
        if not 0<=selection[0]<=selection[1]<=length:return None
        return EditState(value,length,selection,bool(self.send(hwnd,0xC6)))  # EM_CANUNDO

    def edit_shortcut(self,hwnd,shortcut):
        if not self._editable(hwnd):raise Denied('Shortcut requires an owned writable standard edit control')
        if shortcut=='select_all':
            self.send(hwnd,0xB1,0,-1)  # EM_SETSEL
        elif shortcut=='undo':
            if not self.send(hwnd,0xC7):raise Conflict('Native edit control did not acknowledge undo')  # EM_UNDO
        else:
            raise Denied('Unsupported native edit shortcut')

    def edit_select_range(self, hwnd, start, end):
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= 2048
                or not self._editable(hwnd)):
            raise Denied('Selection requires a bounded range in an owned writable standard edit')
        self.send(hwnd, 0xB1, start, end)  # EM_SETSEL, native UTF-16 offsets.

    def legacy_replace(self,hwnd,text):
        """Replace one legacy editor through only its owned private input queue."""
        import win32api,win32gui,win32process
        self.private_focus(hwnd)
        current=win32api.GetCurrentThreadId();thread,_=win32process.GetWindowThreadProcessId(hwnd)
        win32gui.PeekMessage(None,0,0,0)
        self.check(hwnd);attached=current!=thread
        if attached and not self.user.AttachThreadInput(current,thread,True):
            raise Conflict('Private editor input queues could not be attached')
        state_type=ctypes.c_ubyte*256;previous=state_type()
        try:
            if not self.user.GetKeyboardState(previous):raise Conflict('Private keyboard state could not be read')
            try:
                self.check(hwnd);state=state_type();state[0x11]=0x80
                if not self.user.SetKeyboardState(state):raise Conflict('Private selection key state could not be set')
                self.send(hwnd,0x100,0x41,1)
                self.send(hwnd,0x102,1,1)
                self.send(hwnd,0x101,0x41,0xC0000001)
                if not self.user.SetKeyboardState(state_type()):raise Conflict('Private typing key state could not be set')
                self.text(hwnd,text,'wm_char')
            finally:
                if not self.user.SetKeyboardState(previous):raise Conflict('Private keyboard state could not be restored')
        finally:
            if attached and not self.user.AttachThreadInput(current,thread,False):
                raise Conflict('Private editor input queues could not be detached')

    def pixel_receiver_class(self, hwnd):
        import win32gui
        self.check(hwnd)
        return _pixel_window_family(win32gui.GetClassName(hwnd))

    def post_pixel_click(self, hwnd, point, button, trace=None):
        x,y = point
        if button not in ('left','right') or not 0 <= x <= 32767 or not 0 <= y <= 32767:
            raise Denied('Pixel click is outside the supported button or client bounds')
        packed = x | (y << 16)
        buttons = ((0x204,2),(0x205,0)) if button=='right' else ((0x201,1),(0x202,0))
        post = self.user.PostMessageW
        for index,(message,flags) in enumerate(((0x200,0),*buttons)):
            self.check(hwnd)
            # If the call raises, the queue's state cannot be inferred. An explicit
            # FALSE is different from an exception and from a pre-dispatch identity failure.
            if trace is not None:
                trace.states[index] = 'unknown'
            queued = post(hwnd,message,flags,packed)
            if trace is not None:
                trace.states[index] = 'queued' if queued else 'rejected'
            if not queued:
                raise Conflict('Owned pixel click could not be queued')

    def click(self,hwnd,point,method):
        if method in {'pixel_left','pixel_right'}:
            self.post_pixel_click(hwnd,point,'right' if method=='pixel_right' else 'left')
        elif method=='messages':
            x,y=point
            if not 0<=x<=32767 or not 0<=y<=32767:raise Denied('Client click is outside the supported bound')
            packed=x|(y<<16)
            for message,flags in ((0x200,0),(0x201,1),(0x202,0)):
                self.send(hwnd,message,flags,packed)
        elif method=='button':
            import win32gui
            if win32gui.GetClassName(hwnd).lower()!='button':raise Denied('BM_CLICK needs a native Button control')
            self.send(hwnd,0xF5)
        elif method=='uia_invoke':
            client,module,element=self._uia(hwnd)
            element.GetCurrentPattern(module.UIA_InvokePatternId).QueryInterface(module.IUIAutomationInvokePattern).Invoke()
        else:raise Denied('Unsupported background click method')

    def _uia(self,hwnd):
        import comtypes,comtypes.client
        self.check(hwnd);module=comtypes.client.GetModule('UIAutomationCore.dll')
        modern=comtypes.CoCreateInstance(module.CUIAutomation8._reg_clsid_,interface=module.IUIAutomation2,
                                        clsctx=comtypes.CLSCTX_INPROC_SERVER)
        modern.AutoSetFocus=False
        if modern.AutoSetFocus:raise Conflict('UIA automatic focus could not be disabled')
        return modern,module,modern.ElementFromHandle(hwnd)

    def text(self,hwnd,text,method):
        if method=='wm_char':
            raw=text.encode('utf-16-le')
            for i in range(0,len(raw),2):self.send(hwnd,0x102,int.from_bytes(raw[i:i+2],'little'),1)
        elif method=='post_ascii':
            for character in text:
                vk=ord(character.upper());scan=self.user.MapVirtualKeyW(vk,0);param=1|(scan<<16)
                for message,value in ((0x100,param),(0x101,param|0xC0000000)):
                    self.check(hwnd)
                    if not self.user.PostMessageW(hwnd,message,vk,value):raise Conflict('Literal ASCII key could not be queued')
        elif method=='edit_replace':
            import win32gui
            name=win32gui.GetClassName(hwnd).lower()
            if name!='edit' and not name.startswith('richedit'):raise Denied('Edit replacement needs a native text control')
            buffer=ctypes.create_unicode_buffer(text)
            self.send(hwnd,0xB1,0,-1);self.send(hwnd,0xC2,1,ctypes.addressof(buffer))
        elif method=='uia_value':
            client,module,element=self._uia(hwnd)
            element.GetCurrentPattern(module.UIA_ValuePatternId).QueryInterface(module.IUIAutomationValuePattern).SetValue(text)
        else:raise Denied('Unsupported background text method')

    def key(self,hwnd,key,method):
        vk=KEYS[key];scan=self.user.MapVirtualKeyW(vk,0)
        extended=key in {'Delete','ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'}
        param=1|(scan<<16)|(int(extended)<<24)
        if method=='send':
            self.send(hwnd,0x100,vk,param);self.send(hwnd,0x101,vk,param|0xC0000000)
        elif method=='post':
            for message,value in ((0x100,param),(0x101,param|0xC0000000)):
                self.check(hwnd)
                if not self.user.PostMessageW(hwnd,message,vk,value):raise Conflict('Owned key message could not be queued')
        else:raise Denied('Unsupported background key method')

    def text_value(self,hwnd):
        self.check(hwnd);buffer=ctypes.create_unicode_buffer(513)
        self.send(hwnd,0xD,513,ctypes.addressof(buffer));return buffer.value

    def pixels(self,method):
        import win32api,win32gui,win32ui,win32con
        from PIL import Image
        self.check();left,top,right,bottom=self.geometry();width,height=right-left,bottom-top
        if not 1<=width<=4096 or not 1<=height<=4096 or width*height>8_000_000:
            raise Denied('Background capture exceeds the pixel bound')
        hwnd=self.binding.hwnd;dc=win32gui.GetWindowDC(hwnd)
        if not dc:
            raise WindowRenderUnavailable(method, 'window_dc_unavailable')
        source=win32ui.CreateDCFromHandle(dc);memory=source.CreateCompatibleDC()
        bitmap=win32ui.CreateBitmap();bitmap.CreateCompatibleBitmap(source,width,height)
        old=memory.SelectObject(bitmap)
        def draw(fill):
            self.check()
            memory.FillSolidRect((0,0,width,height),win32api.RGB(*fill))
            if method in {'printwindow','printwindow_full'}:
                returned=bool(self.user.PrintWindow(hwnd,memory.GetSafeHdc(),2 if method.endswith('_full') else 0))
            elif method in {'wm_print','wm_print_dpi'}:
                try:
                    if method=='wm_print_dpi':
                        with self._target_render_scale(hwnd,memory,width,height):
                            self.send(hwnd,0x317,memory.GetSafeHdc(),0x1E)
                    else:
                        self.send(hwnd,0x317,memory.GetSafeHdc(),0x1E)
                except TimeoutError as error:
                    raise WindowRenderUnavailable(method, 'renderer_timeout') from error
                returned=True
            elif method=='bitblt':
                memory.BitBlt((0,0),(width,height),source,(0,0),win32con.SRCCOPY);returned=True
            else:raise Denied('Unsupported background capture method')
            image=Image.frombuffer('RGB',(width,height),bitmap.GetBitmapBits(True),'raw','BGRX',0,1)
            self.check()
            if not returned:
                raise WindowRenderUnavailable(method, 'renderer_declined')
            return image
        try:
            x1,y1,x2,y2=win32gui.GetClientRect(hwnd)
            origin=win32gui.ClientToScreen(hwnd,(x1,y1))
            end=win32gui.ClientToScreen(hwnd,(x2,y2))
            client=(max(0,origin[0]-left),max(0,origin[1]-top),min(width,end[0]-left),min(height,end[1]-top))
            return _rendered_window_pixels(method,draw,client)
        finally:
            memory.SelectObject(old);win32gui.DeleteObject(bitmap.GetHandle());memory.DeleteDC()
            win32gui.ReleaseDC(hwnd,dc)


class BackgroundWindow:
    """One-shot observations, durable actions and mandatory caller verification."""
    def __init__(self,binding:WindowBinding,directory:Path,*,check=lambda:None,native=None,max_age_s=5):
        validate_desktop_name(binding.desktop)
        if not 0<max_age_s<=15:raise ValueError('Observation lifetime must be bounded')
        self.binding,self.directory,self.check_run,self.max_age_s=binding,Path(directory),check,max_age_s
        self.native=native or NativeWindow(binding,check=check);self.frame=None
        if self.directory.resolve()!=self.directory.absolute():raise Denied('Experiment directory cannot be redirected')
        self.directory.mkdir(parents=True,exist_ok=True)

    def observe(self,method='printwindow_full'):
        self.check_run();self.native.check();before=self.native.geometry()
        image=self.native.pixels(method);controls=self.native.controls()
        if self.native.geometry()!=before:raise Conflict('Window moved during capture')
        frame_id=str(uuid.uuid4());path=self.directory/(frame_id+'.png');image.save(path)
        frame={'frame_id':frame_id,'binding':asdict(self.binding),'geometry':before,'method':method,
               'width':image.width,'height':image.height,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
               'controls':controls,'captured_monotonic':time.monotonic(),
               'content_freshness':'candidate_requires_application_verification'}
        durable_json(path.with_suffix('.json'),frame);self.frame=json.loads(json.dumps(frame))
        return frame

    def _fresh(self,frame_id):
        self.check_run();self.native.check();f=self.frame
        if (not f or f['frame_id']!=frame_id or time.monotonic()-f['captured_monotonic']>self.max_age_s
                or self.native.geometry()!=f['geometry']):raise Conflict('Reobserve before acting on this window')
        path=self.directory/(frame_id+'.png')
        if hashlib.sha256(path.read_bytes()).hexdigest()!=f['sha256']:raise Conflict('Observation PNG changed')
        if json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))!=f:
            raise Conflict('Observation metadata changed')
        if self.native.controls()!=f['controls']:raise Conflict('Window controls changed; reobserve')
        return f

    def _target(self,frame,hwnd):
        if not any(c['hwnd']==hwnd and c['enabled'] for c in frame['controls']):
            raise Denied('Target is absent from the current owned observation')
        self.native.check(hwnd)

    def _act(self,frame_id,action_id,kind,metadata,operation,verify):
        with input_lock(self.directory):
            return self._act_locked(frame_id,action_id,kind,metadata,operation,verify)

    def _act_locked(self,frame_id,action_id,kind,metadata,operation,verify):
        frame=self._fresh(frame_id);action_id=str(uuid.UUID(action_id));path=self.directory/(action_id+'.action.json')
        if not callable(verify):raise Denied('An independent effect verifier is required')
        if path.exists():raise ReplayBlocked('Action identity was already used; no automatic replay')
        for old in self.directory.glob('*.action.json'):
            saved=json.loads(old.read_text(encoding='utf-8'))
            if saved.get('binding')==asdict(self.binding) and saved.get('state')!='VERIFIED':
                raise ReplayBlocked('An unconfirmed window action requires review before another action')
        intent={'binding':asdict(self.binding),'action_id':action_id,'frame_id':frame_id,
                'frame_sha256':frame['sha256'],'kind':kind,**metadata}
        durable_json(path,{'state':'IN_FLIGHT',**intent});self.frame=None
        try:
            operation();self.check_run();self.native.check()
            deadline=time.monotonic()+2;passed=False
            while time.monotonic()<deadline:
                self.check_run();self.native.check()
                if verify():passed=True;break
                time.sleep(.03)
            if not passed:raise Conflict('Dispatched input was not confirmed by the independent oracle')
            result={'state':'VERIFIED',**intent};durable_json(path,result);return result
        except Exception as error:
            durable_json(path,{'state':'UNKNOWN',**intent,'error_type':type(error).__name__});raise

    def click(self,frame_id,x,y,*,method='messages',verify,action_id=None,private_focus=False):
        if method not in {'messages','button','uia_invoke'}:raise Denied('Unsupported click method')
        frame=self._fresh(frame_id)
        if type(x)is not int or type(y)is not int or not 0<=x<frame['width'] or not 0<=y<frame['height']:
            raise Denied('Click must be inside the current target screenshot')
        hwnd,point=self.native.hit(x,y);self._target(frame,hwnd)
        def operation():
            if private_focus:self.native.private_focus(hwnd)
            self.native.click(hwnd,point,method)
        return self._act(frame_id,action_id or str(uuid.uuid4()),'click',
                         {'method':method,'hwnd':hwnd,'x':x,'y':y,'private_focus':private_focus},operation,verify)

    def type_text(self,frame_id,hwnd,text,*,method='wm_char',verify,action_id=None,private_focus=False):
        if method not in {'wm_char','post_ascii','edit_replace','uia_value'}:raise Denied('Unsupported text method')
        if (not isinstance(text,str) or not 1<=len(text)<=256
                or any(ord(c)<32 or ord(c)==127 or 0xD800<=ord(c)<=0xDFFF for c in text)):
            raise Denied('Text requires 1–256 literal characters without controls')
        if method=='post_ascii' and any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789 ' for c in text):
            raise Denied('Queued ASCII keys support only lowercase letters, digits and spaces without modifiers')
        frame=self._fresh(frame_id);self._target(frame,hwnd)
        def operation():
            if private_focus:self.native.private_focus(hwnd)
            self.native.text(hwnd,text,method)
        return self._act(frame_id,action_id or str(uuid.uuid4()),'text',
                         {'method':method,'hwnd':hwnd,'characters':len(text),'text_sha256':hashlib.sha256(text.encode()).hexdigest(),
                          'private_focus':private_focus},operation,verify)

    def press_key(self,frame_id,hwnd,key,*,method='send',verify,action_id=None,private_focus=False):
        if key not in KEYS or method not in {'send','post'}:raise Denied('Only bounded navigation keys are supported')
        frame=self._fresh(frame_id);self._target(frame,hwnd)
        def operation():
            if private_focus:self.native.private_focus(hwnd)
            self.native.key(hwnd,key,method)
        return self._act(frame_id,action_id or str(uuid.uuid4()),'key',
                         {'method':method,'hwnd':hwnd,'key':key,'private_focus':private_focus},operation,verify)
