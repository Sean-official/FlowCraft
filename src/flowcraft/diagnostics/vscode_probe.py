"""Closed VS Code background-CU experiments on fresh private profiles/desktops.

All document operations use synthetic .txt files. No terminal, extension command,
debug execution, personal profile, global input or production tool is exposed.
"""
from __future__ import annotations
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

from flowcraft.execution.file_policy import Conflict,Denied,DesktopStopped
from flowcraft.computer.window_messages import BackgroundWindow, NativeWindow, WindowBinding
from flowcraft.records import durable_json
from flowcraft.execution.process_environment import helper_environment
from flowcraft.computer.input_observation import InputIsolationMonitor
from flowcraft.diagnostics.acceptance import assess
from flowcraft.execution.control import executor_lock
from flowcraft.paths import PROJECT_ROOT
from flowcraft.computer.private_desktop import DesktopAPI,enable_physical_dpi,validate_desktop_name

BASE=PROJECT_ROOT/'.runtime/vscode-cu'
MODULE='flowcraft.diagnostics.vscode_probe'
METHODS=('inventory','native-menu','native-palette','native-char','native-edit','native-post','uia','cdp')
VIEW_PROBE_RESULTS={'native-menu':'menu_passed','native-palette':'palette_passed'}
SEEDED_METHODS={'native-edit',*VIEW_PROBE_RESULTS}
EXPECTED='flowcraft vscode 12 中文🙂'
EDIT_ORIGINAL='preserve this header\nstatus: X!\npreserve this footer\n'
EDIT_AFTER_DELETE='preserve this header\nstatus: !\npreserve this footer\n'
EDIT_EXPECTED='preserve this header\nstatus: 中文🙂!\npreserve this footer\n'
PALETTE_PROMPT='Type the name of a command to run.'
PALETTE_QUERY='Toggle Status Bar Visibility'
PALETTE_COMMAND='View: Toggle Status Bar Visibility'
DIRECTORIES={'--user-data-dir':'user-data','--extensions-dir':'extensions','--shared-data-dir':'shared-data',
             '--agent-plugins-dir':'agent-plugins','--agents-user-data-dir':'agents-data',
             '--agents-extensions-dir':'agents-extensions'}


def owned_directory(value):
    path=Path(value).absolute()
    if path.parent!=BASE or str(uuid.UUID(path.name))!=path.name:raise Denied('Not an owned VS Code experiment directory')
    if any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() or p.resolve()!=p for p in (path,*path.parents)):
        raise Denied('VS Code experiment paths cannot be redirected')
    return path


def executable():
    command=shutil.which('code.cmd') or shutil.which('code')
    if not command:raise Denied('Installed VS Code CLI was not found')
    path=Path(command).resolve().parent.parent/'Code.exe'
    if not path.is_file() or (path.parent/'data').exists():raise Denied('Portable or unknown VS Code installation is not accepted')
    return path


def private_environment(directory):
    env=helper_environment();home=directory/'home'
    private={'USERPROFILE':home,'APPDATA':home/'AppData/Roaming','LOCALAPPDATA':home/'AppData/Local',
             'TEMP':directory/'tmp','TMP':directory/'tmp'}
    for value in private.values():value.mkdir(parents=True,exist_ok=True)
    # Only this child gets a synthetic home. Never assign PowerShell $HOME or
    # mutate the parent/system environment or a user's VS Code argv/settings.
    env={key:value for key,value in env.items() if key.upper() not in private and key.upper() not in {'HOME','HOMEPATH','HOMEDRIVE'}}
    env.update({key:str(value) for key,value in private.items()})
    return env


def synthetic_document(directory):
    return directory/'workspace'/('FlowCraft-VSCode-'+directory.name+'.txt')


def prepare(directory,method,software):
    directory=owned_directory(directory);directory.mkdir(parents=True,exist_ok=False)
    for name in DIRECTORIES.values():(directory/name).mkdir()
    (directory/'workspace').mkdir();(directory/'user-data/User').mkdir()
    document=synthetic_document(directory)
    document.write_bytes(EDIT_ORIGINAL.encode('utf-8') if method in SEEDED_METHODS else b'')
    settings={'window.title':'FlowCraft VSCode '+directory.name+' ${activeEditorShort}',
              'window.restoreWindows':'none','workbench.startupEditor':'none','workbench.tips.enabled':False,
              'files.autoSave':'off','files.eol':'\n','files.insertFinalNewline':False,
              'editor.fontSize':20,'editor.minimap.enabled':False,'editor.accessibilitySupport':'on',
              'breadcrumbs.enabled':False,
              'window.menuBarVisibility':'visible','chat.disableAIFeatures':True,
              'telemetry.telemetryLevel':'off','update.mode':'none','extensions.autoUpdate':False,
              'extensions.autoCheckUpdates':False,'workbench.enableExperiments':False}
    if method=='native-palette':
        settings.update({'workbench.statusBar.visible': True, 'workbench.reduceMotion': 'on',
                         'workbench.commandPalette.showAskInChat': False,
                         'workbench.commandPalette.experimental.enableNaturalLanguageSearch': False})
    durable_json(directory/'user-data/User/settings.json',settings)
    env=private_environment(directory);argv_dir=directory/'home/.vscode';argv_dir.mkdir()
    durable_json(argv_dir/'argv.json',{})
    args=[str(executable()),'--new-window','--disable-extensions','--skip-welcome','--skip-release-notes',
          '--skip-add-to-recently-opened','--force-renderer-accessibility','--locale','en-US']
    for flag,name in DIRECTORIES.items():args.extend([flag,str(directory/name)])
    if software:args.append('--disable-gpu')
    if method=='cdp':args.append('--remote-debugging-port=0')
    args.append(str(document))
    return args,env,document


class PrivateProcess:
    def __init__(self,args,desktop,*,env=None):
        import psutil,win32process
        startup=win32process.STARTUPINFO();startup.lpDesktop='WinSta0\\'+validate_desktop_name(desktop)
        self.handle,thread,self.pid,_=win32process.CreateProcess(None,subprocess.list2cmdline([str(a) for a in args]),
                 None,None,False,subprocess.CREATE_NO_WINDOW,env,str(PROJECT_ROOT),startup)
        thread.Close();self.created=psutil.Process(self.pid).create_time()
    def poll(self):
        import win32event,win32process
        return win32process.GetExitCodeProcess(self.handle) if win32event.WaitForSingleObject(self.handle,0)==0 else None
    def wait(self,seconds):
        import win32event
        return win32event.WaitForSingleObject(self.handle,int(seconds*1000))==0
    def terminate_helper(self):
        import psutil,win32process
        if self.poll() is not None:return
        process=psutil.Process(self.pid);args=process.cmdline()
        module=args.index('-m')+1 if '-m' in args else len(args)
        if process.create_time()!=self.created or module>=len(args) or args[module]!=MODULE:
            raise Conflict('Only the exact owned VS Code Python helper can be stopped')
        win32process.TerminateProcess(self.handle,124);self.wait(3)
    def close(self):self.handle.Close()


def code_identity(directory,identity):
    import psutil,win32gui,win32process
    api=DesktopAPI();request=json.loads((directory/'request.json').read_text(encoding='utf-8'))
    process=psutil.Process(identity['pid']);args=process.cmdline()
    if (process.create_time()!=identity['created'] or process.name().lower()!='code.exe'
            or Path(process.exe()).resolve()!=Path(request['args'][0]).resolve()
            or any(process.pid==p['pid'] and process.create_time()==p['created'] for p in request['protected'])):
        raise Conflict('VS Code process ownership changed')
    for flag,name in DIRECTORIES.items():
        if flag not in args or args[args.index(flag)+1]!=str(directory/name):raise Conflict('VS Code profile is not isolated')
    if identity['desktop']!=request['desktop'] or api.thread_name()!=identity['desktop'] or api.input_name()==identity['desktop']:
        raise Conflict('VS Code is not on its assigned non-input Desktop')
    thread,pid=win32process.GetWindowThreadProcessId(identity['hwnd'])
    if (pid!=identity['pid'] or api.thread_name(thread)!=identity['desktop']
            or directory.name not in win32gui.GetWindowText(identity['hwnd'])):raise Conflict('VS Code window identity changed')
    return process


def owned_code_processes(directory,request):
    """Match this fresh profile, then bind installed descendants by PID/time."""
    import psutil
    found={};expected=Path(request['args'][0]).resolve();profile=str(directory/'user-data')
    for process in psutil.process_iter(['name']):
        try:
            if (process.info['name'] or '').lower()!='code.exe':continue
            args=process.cmdline()
            same=('--user-data-dir' in args and args[args.index('--user-data-dir')+1]==profile) or '--user-data-dir='+profile in args
            if not same or Path(process.exe()).resolve()!=expected:continue
            if any(process.pid==p['pid'] and process.create_time()==p['created'] for p in request['protected']):
                raise Conflict('A protected VS Code process uses this experiment profile')
            found[process.pid]={'pid':process.pid,'created':process.create_time()}
            for member in process.children(recursive=True):
                try:
                    if Path(member.exe()).resolve()==expected and member.create_time()>=process.create_time():
                        found[member.pid]={'pid':member.pid,'created':member.create_time()}
                except psutil.NoSuchProcess:continue
        except (psutil.NoSuchProcess,IndexError):continue
        except psutil.AccessDenied:raise Conflict('VS Code process audit is incomplete') from None
    return list(found.values())


class Accessibility:
    def __init__(self,identity):
        import comtypes,comtypes.client
        self.identity=identity;self.module=comtypes.client.GetModule('UIAutomationCore.dll')
        self.client=comtypes.CoCreateInstance(self.module.CUIAutomation8._reg_clsid_,interface=self.module.IUIAutomation2,
                                              clsctx=comtypes.CLSCTX_INPROC_SERVER)
        self.client.AutoSetFocus=False
        if self.client.AutoSetFocus:raise Conflict('UIA auto focus could not be disabled')
    def items(self,hwnd=None):
        root=self.client.ElementFromHandle(hwnd or self.identity['hwnd'])
        found=root.FindAll(4,self.client.CreateTrueCondition())
        if found.Length>1600:raise Conflict('VS Code accessibility tree exceeds the experiment bound')
        values=[]
        for index in range(found.Length):
            try:
                element=found.GetElement(index);rect=element.CurrentBoundingRectangle
                values.append((element,{'name':element.CurrentName[:180],'role':int(element.CurrentControlType),
                     'class':element.CurrentClassName[:100],'pid':int(element.CurrentProcessId),
                     'hwnd':int(element.CurrentNativeWindowHandle or 0),
                     'rect':[rect.left,rect.top,rect.right,rect.bottom],
                     'focused':bool(element.CurrentHasKeyboardFocus),'enabled':bool(element.CurrentIsEnabled)}))
            except Exception:continue
        return values
    def editor(self):
        choices=[(element,info) for element,info in self.items()
                 if info['role'] in {50004,50030} and ('editor content' in info['name'].lower()
                    or info['class']=='native-edit-context' and info['name'].startswith('FlowCraft-VSCode-'))]
        if len(choices)!=1:raise Conflict('VS Code editor accessibility target is unavailable or ambiguous')
        return choices[0]
    def text(self,element):
        # Monaco's native edit context includes the line terminator for even
        # an empty single-line document. Disk verification remains byte exact.
        try:value=element.GetCurrentPattern(self.module.UIA_ValuePatternId).QueryInterface(self.module.IUIAutomationValuePattern).CurrentValue
        except Exception:value=element.GetCurrentPattern(self.module.UIA_TextPatternId).QueryInterface(self.module.IUIAutomationTextPattern).DocumentRange.GetText(1024)
        return value.rstrip('\r\n')
    def invoke(self,element):
        element.GetCurrentPattern(self.module.UIA_InvokePatternId).QueryInterface(self.module.IUIAutomationInvokePattern).Invoke()


class CodeWindow(NativeWindow):
    """Electron-only subtree binding; never relax NativeWindow for other apps."""
    def __init__(self,binding,directory,*,check):
        self.experiment=directory;self.children={}
        super().__init__(binding,check=check)
    def check(self,hwnd=None):
        import psutil,win32gui,win32process
        # The root retains the existing strict native identity check.
        super().check()
        root=code_identity(self.experiment,asdict(self.binding))
        if not hwnd or hwnd==self.binding.hwnd:return
        thread,pid=win32process.GetWindowThreadProcessId(hwnd)
        if pid==self.binding.pid:
            super().check(hwnd);return
        child=psutil.Process(pid)
        if (self.api.thread_name(thread)!=self.binding.desktop or win32gui.GetAncestor(hwnd,2)!=self.binding.hwnd
                or Path(child.exe()).resolve()!=Path(root.exe()).resolve()
                or child.create_time()<self.binding.created):
            raise Denied('VS Code renderer is outside the owned private subtree')
        ancestry=child.parents()
        if not any(p.pid==root.pid and p.create_time()==self.binding.created for p in ancestry):
            raise Denied('VS Code renderer is not descended from this instance')
        created=child.create_time()
        if pid in self.children and self.children[pid]!=created:raise Conflict('VS Code renderer PID was reused')
        self.children[pid]=created
    def hit(self,x,y):
        import win32gui
        self.check();left,top,_,_=self.geometry();point=(left+x,top+y)
        renderers=[item for item in self.controls() if item['class']=='Chrome_RenderWidgetHostHWND'
                   and item['enabled'] and item['rect'][0]<=point[0]<item['rect'][2]
                   and item['rect'][1]<=point[1]<item['rect'][3]]
        if len(renderers)!=1:raise Denied('VS Code renderer input target is unavailable or ambiguous')
        hwnd=renderers[0]['hwnd'];self.check(hwnd)
        return hwnd,win32gui.ScreenToClient(hwnd,point)


def close_owned(directory):
    import psutil,win32gui,win32process
    path=directory/'target.json'
    if not path.exists():return not DesktopAPI().windows(DesktopAPI().thread_handle())
    identity=json.loads(path.read_text(encoding='utf-8'))
    if not win32gui.IsWindow(identity['hwnd']):return True
    code_identity(directory,identity);win32gui.PostMessage(identity['hwnd'],0x10,0,0)
    deadline=time.monotonic()+6;filename='FlowCraft-VSCode-'+directory.name+'.txt';api=DesktopAPI()
    while time.monotonic()<deadline and win32gui.IsWindow(identity['hwnd']):
        for hwnd in api.windows(api.thread_handle()):
            _,pid=win32process.GetWindowThreadProcessId(hwnd)
            if pid!=identity['pid']:continue
            code_identity(directory,identity)
            entries=Accessibility(identity).items(hwnd)
            if filename not in ' '.join(info['name'] for _,info in entries):continue
            buttons=[element for element,info in entries if info['role']==50000 and info['name'] in {"Don't Save",'不保存','Do not save'}]
            if len(buttons)==1:
                code_identity(directory,identity);Accessibility(identity).invoke(buttons[0])
        time.sleep(.06)
    return not win32gui.IsWindow(identity['hwnd'])


def checked_synthetic_document(directory,requested_path):
    document=synthetic_document(directory)
    if Path(requested_path)!=document or document.resolve(strict=True)!=document:
        raise Conflict('Seeded VS Code document is outside the owned workspace')
    return document


def edit_existing_document(target,hwnd,editor_text,result):
    keys=['ArrowDown','End','ArrowLeft','ArrowLeft','Delete']
    frame=target.observe()
    target._target(frame,hwnd)

    def delete_marker():
        for key in keys:
            target.native.key(hwnd,key,'send')

    target._act(frame['frame_id'],str(uuid.uuid4()),'navigation',
                {'method':'send','hwnd':hwnd,'keys':keys},delete_marker,
                lambda:editor_text()==EDIT_AFTER_DELETE.rstrip('\n'))
    target.type_text(target.observe()['frame_id'],hwnd,'中文🙂',method='wm_char',
                     verify=lambda:editor_text()==EDIT_EXPECTED.rstrip('\n'))
    result['in_document_edit_verified']=True


def native_actions(directory,request,identity,check,result):
    binding=WindowBinding(**identity)
    target=BackgroundWindow(binding,directory/'actions',check=check,native=CodeWindow(binding,directory,check=check))
    initial=target.observe();result['initial_frame']=initial
    a11y=Accessibility(identity);deadline=time.monotonic()+12
    while True:
        check();items=a11y.items();durable_json(directory/'accessibility.json',[info for _,info in items])
        try:element,info=a11y.editor();break
        except Conflict:
            if time.monotonic()>deadline:raise
            time.sleep(.15)
    result['native_controls']=initial['controls'];result['editor']=info
    initial_text=a11y.text(element)
    result['initial_editor_text']=initial_text[:200]
    if request['method']=='inventory':result['inventory_passed']=True;return
    menu_only=request['method']=='native-menu'
    seeded=request['method'] in SEEDED_METHODS
    document=checked_synthetic_document(directory,request['document']) if seeded else Path(request['document'])
    original=EDIT_ORIGINAL.encode('utf-8') if seeded else b''
    if seeded:
        if document.read_bytes()!=original:raise Conflict('Seeded VS Code document has unexpected bytes')
        result['seeded_sha256']=hashlib.sha256(original).hexdigest()
    elif initial_text:raise Conflict('Synthetic VS Code document was not empty')
    if request['method']=='native-palette':
        run_command_palette(target,a11y,document,original,result)
        return
    if menu_only:
        open_and_close_file_menu(target,a11y,result)
        items=a11y.items();_,info=a11y.editor()
    rectangle=info['rect']
    if rectangle==[0,0,0,0]:
        surfaces=[i for _,i in items if i['class'].startswith('monaco-editor ') and i['rect'][2]>i['rect'][0]]
        if len(surfaces)!=1:raise Conflict('VS Code editor geometry is ambiguous')
        rectangle=surfaces[0]['rect'];rectangle=[rectangle[0]+100,rectangle[1],rectangle[2],rectangle[3]]
    left,top,right,bottom=rectangle
    frame=target.observe();x,y,_,_=frame['geometry']
    px,py=(left+min(24,max(1,(right-left)//2))-x,top+min(12,max(1,(bottom-top)//2))-y)
    def editor_text():return a11y.text(a11y.editor()[0]).replace('\r\n','\n')
    def focused():
        return bool(a11y.editor()[0].CurrentHasKeyboardFocus) and (
            not seeded or editor_text()==EDIT_ORIGINAL.rstrip('\n'))
    target.click(frame['frame_id'],int(px),int(py),verify=focused)
    if menu_only:
        if document.read_bytes()!=original:raise Conflict('VS Code menu interaction changed the document')
        result.update(menu_passed=True,editor_focus_restored=True,final_frame=target.observe())
        return
    def observe():return target.observe()['frame_id']
    hwnd,_=target.native.hit(int(px),int(py))
    if seeded:
        result['initial_editor_text']=editor_text()
        edit_existing_document(target,hwnd,editor_text,result)
    else:
        edit_empty_document(target,hwnd,observe,a11y,element,request,result)
    result['input_passed']=True;result['final_frame']=target.observe()
    expected=(EDIT_EXPECTED if seeded else EXPECTED).encode('utf-8')
    save_native_document(target,a11y,document,original,expected,result)


def edit_empty_document(target,hwnd,observe,a11y,element,request,result):
    if request['method']=='uia':
        def value_write():
            element.GetCurrentPattern(a11y.module.UIA_ValuePatternId).QueryInterface(a11y.module.IUIAutomationValuePattern).SetValue('flowcraft vscode 123')
        target._act(observe(),str(uuid.uuid4()),'text',{'method':'uia_value_virtual'},value_write,
                    lambda:a11y.text(element)=='flowcraft vscode 123')
    else:
        target.type_text(observe(),hwnd,'flowcraft vscode 123',method='post_ascii' if request['method']=='native-post' else 'wm_char',
                         verify=lambda:a11y.text(element)=='flowcraft vscode 123')
    result['ascii_passed']=True
    def navigate_delete():
        target.native.key(hwnd,'ArrowLeft','send');target.native.key(hwnd,'Delete','send')
    target._act(observe(),str(uuid.uuid4()),'navigation',{'method':'send','keys':['ArrowLeft','Delete']},
                navigate_delete,lambda:a11y.text(element)=='flowcraft vscode 12')
    def end_unicode():
        target.native.key(hwnd,'End','send');target.native.text(hwnd,' 中文🙂','wm_char')
    target._act(observe(),str(uuid.uuid4()),'text',{'method':'End+wm_char','characters':4},
                end_unicode,lambda:a11y.text(element)==EXPECTED)


def file_menu(a11y):
    files=[i for e,i in a11y.items() if i['name']=='File' and i['role'] in {50000,50011}]
    if len(files)!=1:raise Conflict('Owned VS Code File menu is unavailable or ambiguous')
    return files[0]


def save_menu_items(a11y):
    return [i for e,i in a11y.items()
            if i['name'] in {'Save','Save File','Save Ctrl+S'} and i['role'] in {50000,50011}]


def click_menu_item(target,info,verify,*,frame=None):
    if frame is None:frame=target.observe()
    left,top,right,bottom=info['rect'];x,y,_,_=frame['geometry']
    if right<=left or bottom<=top:raise Conflict('Owned VS Code menu item is not visible')
    target.click(frame['frame_id'],int((left+right)/2-x),int((top+bottom)/2-y),verify=verify)


def open_and_close_file_menu(target,a11y,result):
    if save_menu_items(a11y):raise Conflict('VS Code File menu was already open')
    click_menu_item(target,file_menu(a11y),lambda:len(save_menu_items(a11y))==1)
    result['menu_opened_frame']=target.observe()
    result['menu_opened_verified']=True
    click_menu_item(target,file_menu(a11y),lambda:not save_menu_items(a11y))
    result['menu_closed_frame']=target.observe()
    result['menu_closed_verified']=True


def visible_accessibility(a11y):
    items = []
    for element, info in a11y.items():
        left, top, right, bottom = info['rect']
        if info['enabled'] and right > left and bottom > top:
            items.append((element, info))
    return items


def palette_field(items):
    fields = [(element, info) for element, info in items
              if info['role'] in {50003, 50004} and info['name'] == PALETTE_PROMPT]
    if len(fields) > 1:
        raise Conflict('VS Code Command Palette input is ambiguous')
    return fields[0] if fields else None


def palette_rows(items):
    lists = [info for _, info in items if info['role'] == 50008 and info['name'] == PALETTE_PROMPT
             and 'monaco-list' in info['class'].split()]
    if len(lists) != 1:
        return []
    left, top, right, bottom = lists[0]['rect']
    rows = []
    for _, info in items:
        if info['role'] == 50007 and 'monaco-list-row' in info['class'].split():
            row_left, row_top, row_right, row_bottom = info['rect']
            if left <= row_left < row_right <= right and top <= row_top < row_bottom <= bottom:
                rows.append(info)
    return rows


def palette_menu_items(items):
    return [info for _, info in items if info['role'] in {50000, 50011}
            and ' '.join(info['name'].replace('…', '...').split()) in {
                'Command Palette...', 'Command Palette... Ctrl+Shift+P'}]


def workbench_parts(items, name):
    return [info for _, info in items if info['class'].split()[:2] == ['part', name]]


def run_command_palette(target, a11y, document, original, result):
    """Run the fixed workbench presentation command in the isolated profile."""
    def editor_unchanged():
        editor, _ = a11y.editor()
        text = a11y.text(editor).replace('\r\n', '\n')
        return text == original.decode('utf-8').rstrip('\n') and document.read_bytes() == original

    frame = target.observe()
    items = visible_accessibility(a11y)
    views = [info for _, info in items if info['role'] == 50011 and info['name'] == 'View'
             and info['class'] == 'menubar-menu-button']
    editors = workbench_parts(items, 'editor')
    if (len(views) != 1 or len(editors) != 1 or len(workbench_parts(items, 'statusbar')) != 1
            or palette_menu_items(items) or palette_field(items) or not editor_unchanged()):
        raise Conflict('VS Code Command Palette probe did not find its initial workbench state')
    initial_editor_bottom = editors[0]['rect'][3]

    def visible_palette_menu():
        return palette_menu_items(visible_accessibility(a11y))

    click_menu_item(target, views[0], lambda: len(visible_palette_menu()) == 1, frame=frame)
    frame = target.observe()
    choices = visible_palette_menu()
    if len(choices) != 1:
        raise Conflict('VS Code Command Palette menu entry is unavailable or ambiguous')

    def ready_search_field():
        items = visible_accessibility(a11y)
        field = palette_field(items)
        if not field or a11y.text(field[0]) != '>':
            return None
        # Chromium exposes the input's active descendant as the UIA focus.
        active_rows = [row for row in palette_rows(items) if row['focused'] and 'focused' in row['class'].split()]
        return field[1] if field[1]['focused'] or len(active_rows) == 1 else None

    click_menu_item(target, choices[0], lambda: ready_search_field() is not None, frame=frame)
    result['palette_opened_verified'] = True
    frame = target.observe()
    result['palette_opened_frame'] = frame
    info = ready_search_field()
    if not info:
        raise Conflict('VS Code Command Palette lost its verified search input')
    left, top, right, bottom = info['rect']
    x, y, _, _ = frame['geometry']
    receiver, _ = target.native.hit((left + right) // 2 - x, (top + bottom) // 2 - y)

    def matching_command():
        items = visible_accessibility(a11y)
        field = palette_field(items)
        if not field or a11y.text(field[0]) != '>' + PALETTE_QUERY:
            return None
        rows = [info for info in palette_rows(items) if info['name'].split(', ', 1)[0] == PALETTE_COMMAND]
        return rows[0] if len(rows) == 1 else None

    target.type_text(frame['frame_id'], receiver, PALETTE_QUERY, verify=lambda: matching_command() is not None)
    frame = target.observe()
    result.update(palette_search_verified=True, palette_results_frame=frame, palette_query=PALETTE_QUERY)
    command = matching_command()
    if not command:
        raise Conflict('VS Code Command Palette no longer has a unique matching command')

    def command_applied():
        items = visible_accessibility(a11y)
        editors = workbench_parts(items, 'editor')
        return (not palette_field(items) and not workbench_parts(items, 'statusbar') and len(editors) == 1
                and editors[0]['rect'][3] > initial_editor_bottom and editor_unchanged())

    click_menu_item(target, command, command_applied, frame=frame)
    result.update(palette_command_verified=True, palette_command=PALETTE_COMMAND,
                  editor_text_unchanged=True, final_frame=target.observe(), palette_passed=True)


def save_native_document(target,a11y,document,original,expected,result):
    if document.read_bytes()!=original:raise Conflict('VS Code saved without the explicit save action')
    click_menu_item(target,file_menu(a11y),lambda:len(save_menu_items(a11y))==1)
    click_menu_item(target,save_menu_items(a11y)[0],lambda:document.read_bytes()==expected)
    result.update(save_passed=True,save_via='WM mouse File/Save (UIA coordinates)',
                  saved_sha256=hashlib.sha256(document.read_bytes()).hexdigest(),saved_frame=target.observe())


def cdp_actions(directory,request,identity,check,result):
    import psutil
    root=code_identity(directory,identity);deadline=time.monotonic()+8;port=None
    while time.monotonic()<deadline:
        check();listeners=[c for c in root.net_connections(kind='tcp') if c.status==psutil.CONN_LISTEN]
        # A fresh profile and a port selected by Electron, never attach to an
        # existing debugging endpoint or trust an arbitrary endpoint argument.
        if any(c.laddr.ip!='127.0.0.1' for c in listeners):raise Denied('VS Code debug listener is not loopback-only')
        if len(listeners)==1:port=listeners[0].laddr.port;break
        if len(listeners)>1:raise Conflict('VS Code debug listener is ambiguous')
        time.sleep(.08)
    if not port:raise Conflict('Owned VS Code debug listener was not found')
    result['debug_listener']={'pid':root.pid,'created':root.create_time(),'address':'127.0.0.1','port':port}
    durable_json(directory/'debug-listener.json',result['debug_listener'])
    payload={'endpoint':f'http://127.0.0.1:{port}','directory':str(directory),'file':request['document'],'token':directory.name}
    def heartbeat():
        check();durable_json(directory/'owner-heartbeat.json',{**request['owner'],'checked_ms':int(time.time()*1000)})
    heartbeat()
    with (directory/'helper-output.json').open('w',encoding='utf-8') as output, (directory/'helper-stderr.txt').open('w',encoding='utf-8') as errors:
        process=subprocess.Popen([shutil.which('node'),str(PROJECT_ROOT/'scripts/vscode_cdp_probe.mjs')],
               stdin=subprocess.PIPE,stdout=output,stderr=errors,encoding='utf-8',
               env=private_environment(directory),creationflags=subprocess.CREATE_NO_WINDOW)
        process.stdin.write(json.dumps(payload)+'\n');process.stdin.close()
        while process.poll() is None:
            try:heartbeat()
            except Exception:
                (directory/'stop.flag').touch()
                # The helper cooperatively observes stop.flag before each
                # CDP request, then disconnects. Never kill the editor/Node.
                process.wait(8);raise
            time.sleep(.1)
    check()
    output=directory/'helper-output.json'
    if output.stat().st_size>100_000:raise Conflict('VS Code helper result exceeds its bound')
    cdp=json.loads(output.read_text(encoding='utf-8'));result['cdp']=cdp
    result['input_passed']=bool(cdp.get('passed'));result['save_passed']=bool(cdp.get('exact_file_bytes_verified'))
    if not cdp.get('passed'):result['error_type']=cdp.get('error_type','CDPFailed')
    if result['save_passed'] and Path(request['document']).read_bytes()!=EXPECTED.encode('utf-8'):
        raise Conflict('Independent VS Code disk oracle disagrees')


def worker(directory,*,cleanup=False):
    import psutil,win32api,win32gui,win32process
    directory=owned_directory(directory);request=json.loads((directory/'request.json').read_text(encoding='utf-8'))
    if cleanup:return close_owned(directory)
    result={'method':request['method'],'input_passed':False,'save_passed':False,'target_closed':False}
    process=None;identity=None;api=DesktopAPI();deadline=time.monotonic()+65
    def check():
        owner=psutil.Process(request['owner']['pid'])
        if owner.create_time()!=request['owner']['created'] or (directory/'stop.flag').exists():raise DesktopStopped('VS Code test owner stopped')
        if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:raise DesktopStopped('VS Code private desktop changed')
        if time.monotonic()>deadline:raise TimeoutError('VS Code experiment exceeded its deadline')
    try:
        check();env=private_environment(directory)
        durable_json(directory/'launch-intent.json',{'state':'IN_FLIGHT','profile':str(directory/'user-data'),'document':request['document']})
        process=PrivateProcess(request['args'],request['desktop'],env=env)
        while time.monotonic()<deadline:
            check();matches=[h for h in api.windows(api.thread_handle()) if directory.name in win32gui.GetWindowText(h)]
            if len(matches)>1:raise Conflict('VS Code private window is ambiguous')
            if matches:
                _,pid=win32process.GetWindowThreadProcessId(matches[0]);p=psutil.Process(pid)
                identity={'hwnd':matches[0],'pid':pid,'created':p.create_time(),'desktop':request['desktop']}
                code_identity(directory,identity);durable_json(directory/'target.json',identity);result['target']=identity
                version=win32api.GetFileVersionInfo(p.exe(),'\\');ms,ls=version['FileVersionMS'],version['FileVersionLS']
                result['version']='.'.join(str(v) for v in (ms>>16,ms&65535,ls>>16,ls&65535));break
            if process.poll() is not None and not any(p.name().lower()=='code.exe' and p.create_time()>=process.created for p in psutil.process_iter()):
                raise Conflict('VS Code exited before opening its private window')
            time.sleep(.08)
        if not identity:raise TimeoutError('VS Code private window did not appear')
        time.sleep(1)
        if request['method']=='cdp':cdp_actions(directory,request,identity,check,result)
        else:native_actions(directory,request,identity,check,result)
    except Exception as error:
        import traceback
        result['error_type']=type(error).__name__
        result['error_trace']=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(error.__traceback__)]
        if identity and request['method']!='cdp':
            try:
                code_identity(directory,identity)
                durable_json(directory/'failure-accessibility.json',[info for _,info in Accessibility(identity).items()])
                binding=WindowBinding(**identity)
                result['failure_frame']=BackgroundWindow(binding,directory/'failure-frames',
                    check=check,native=CodeWindow(binding,directory,check=check)).observe()
            except Exception as diagnostic:result['diagnostic_error']=type(diagnostic).__name__
    finally:
        try:durable_json(directory/'code-family.json',owned_code_processes(directory,request))
        except Exception as error:result['family_audit_error']=type(error).__name__
        try:result['target_closed']=close_owned(directory)
        except Exception as error:result['cleanup_error']=type(error).__name__
        if process:process.close()
        durable_json(directory/'worker-report.json',result)
    return result


def run(method='inventory',*,software=False,correlate_pointer_motion=False):
    import psutil,win32gui,win32process
    directory=BASE/str(uuid.uuid4());args,_,document=prepare(directory,method,software)
    api=DesktopAPI();name='FlowCraft-'+uuid.uuid4().hex;host=api.input_name()
    protected=[{'pid':p.pid,'created':p.create_time()} for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower()=='code.exe']
    request={'method':method,'software_rendering':software,'args':args,'document':str(document),'desktop':name,'protected':protected,
             'owner':{'pid':os.getpid(),'created':psutil.Process().create_time()}}
    durable_json(directory/'request.json',request)
    result={'method':method,'directory':str(directory),'model_calls':0,'input_desktop_changed':False,'target_escaped_to_host':False}
    monitor=InputIsolationMonitor(correlate_pointer_motion=correlate_pointer_motion)
    desktop=process=None;owned={}
    try:
        with monitor:
            desktop=api.create(name)
            process=PrivateProcess([sys.executable,'-X','utf8','-m',MODULE,'--worker',directory],name)
            deadline=time.monotonic()+78
            while process.poll() is None:
                if api.input_name()!=host:result['input_desktop_changed']=True;(directory/'stop.flag').touch()
                for member in owned_code_processes(directory,request):owned[member['pid']]=member
                current={process.pid,*owned}
                for hwnd in api.windows(api.thread_handle()):
                    pid=win32process.GetWindowThreadProcessId(hwnd)[1]
                    if pid in current and (pid==process.pid or psutil.Process(pid).create_time()==owned[pid]['created']):
                        result['target_escaped_to_host']=True;(directory/'stop.flag').touch()
                if time.monotonic()>deadline:
                    result['worker_timeout']=True;(directory/'stop.flag').touch()
                    if not process.wait(3):process.terminate_helper()
                    break
                time.sleep(.1)
            path=directory/'worker-report.json'
            if path.exists():result['worker']=json.loads(path.read_text(encoding='utf-8'))
    except Exception as error:
        result['error_type']=type(error).__name__;(directory/'stop.flag').touch()
        if process and process.poll() is None:process.wait(8)
    finally:
        result['host_input_observation']=monitor.report()
        if process:
            if process.poll() is None:process.terminate_helper()
            process.close()
        if desktop and api.windows(desktop) and api.input_name()!=name:
            cleanup=PrivateProcess([sys.executable,'-X','utf8','-m',MODULE,'--cleanup',directory],name)
            try:
                if not cleanup.wait(10):cleanup.terminate_helper()
                result['cleanup_exit_code']=cleanup.poll()
            finally:cleanup.close()
        if desktop:api.close(desktop)
        deadline=time.monotonic()+5
        while name in api.names() and time.monotonic()<deadline:time.sleep(.05)
        result['desktop_released']=name not in api.names()
        if (directory/'code-family.json').exists():
            for member in json.loads((directory/'code-family.json').read_text(encoding='utf-8')):owned[member['pid']]=member
        def retained(member):
            try:return psutil.Process(member['pid']).create_time()==member['created']
            except psutil.NoSuchProcess:return False
            except psutil.AccessDenied:return None
        deadline=time.monotonic()+6
        while any(retained(p) is not False for p in owned.values()) and time.monotonic()<deadline:time.sleep(.1)
        result['owned_code_processes']=list(owned.values())
        result['remaining_owned_code_processes']=[p for p in owned.values() if retained(p) is not False]
        try:result['code_processes_released']=not result['remaining_owned_code_processes'] and not owned_code_processes(directory,request)
        except Exception as error:
            result['code_processes_released']=False;result['process_audit_error']=type(error).__name__
        debug=result.get('worker',{}).get('debug_listener')
        if debug:result['owned_debug_process_released']=retained(debug) is False
        result['protected_process_count']=len(protected)
        result['protected_processes_retained']=all(retained(p) is True for p in protected)
        child = result.get('worker', {})
        effect = (child.get('inventory_passed') if method == 'inventory' else
                  child.get('input_passed') is True and child.get('save_passed') is True)
        if method in SEEDED_METHODS:
            if method=='native-edit':
                verified = effect and child.get('in_document_edit_verified') is True
                expected = EDIT_EXPECTED
            else:
                verified = child.get(VIEW_PROBE_RESULTS[method]) is True
                expected = EDIT_ORIGINAL
            result['exact_file_bytes_verified']=False
            if verified:
                try:
                    result['exact_file_bytes_verified']=(checked_synthetic_document(directory,document).read_bytes()
                                                         == expected.encode('utf-8'))
                except (Conflict,OSError):pass
            effect=result['exact_file_bytes_verified']
        cleanup = (result['code_processes_released'] and child.get('target_closed') is True
                   and not child.get('family_audit_error') and result.get('owned_debug_process_released', True))
        result.update(assess(result, effect=effect, cleanup=cleanup))
        result['passed'] &= result['protected_processes_retained']
        durable_json(directory/'report.json',result)
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--method',choices=METHODS,default='inventory')
    parser.add_argument('--no-pointer-motion', action='store_true', help='Skip mouse device timing correlation; still check cursor, focus and foreground changes')
    parser.add_argument('--software-rendering',action='store_true');parser.add_argument('--worker',type=Path,help=argparse.SUPPRESS)
    parser.add_argument('--cleanup',type=Path,help=argparse.SUPPRESS);args=parser.parse_args(argv);enable_physical_dpi()
    if args.cleanup:return 0 if worker(args.cleanup,cleanup=True) else 1
    if args.worker:worker(args.worker);return 0
    with executor_lock(PROJECT_ROOT/'.runtime/workflows'):
        result=run(args.method,software=args.software_rendering,correlate_pointer_motion=not args.no_pointer_motion)
    child=result.get('worker',{})
    if args.method in VIEW_PROBE_RESULTS:
        key=VIEW_PROBE_RESULTS[args.method]
        effects={key:child.get(key,False),'document_unchanged':result.get('exact_file_bytes_verified',False)}
    else:
        effects={key:child.get(key,False) for key in ('input_passed','save_passed')}
    print(json.dumps({'report':str(Path(result['directory'])/'report.json'),'result':child.get('error_type','completed'),
                      **effects,
                      'desktop_released':result['desktop_released'],
                      **{key:result[key] for key in ('task_verified','cleanup_confirmed','isolation_observed',
                                                     'protected_processes_retained','passed')}},ensure_ascii=False))
    return 0 if result['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
