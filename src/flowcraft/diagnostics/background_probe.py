"""Closed background computer-use matrix. No host input, models or arbitrary programs."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
from dataclasses import asdict
import subprocess
import sys
import time
import uuid

from flowcraft.execution.file_policy import Conflict,DesktopStopped
from flowcraft.computer.records import read_record
from flowcraft.execution.control import RunCancelled
from flowcraft.computer.window_messages import BackgroundWindow, NativeWindow, WindowBinding
from flowcraft.records import durable_json
from flowcraft.computer.input_observation import InputIsolationMonitor
from flowcraft.diagnostics.archive_probe import ARCHIVES, probe_archive
from flowcraft.diagnostics.charmap_probe import CASE as CHARMAP
from flowcraft.diagnostics.linguist_probe import CASES as LINGUIST, probe_linguist
from flowcraft.diagnostics.acceptance import assess
from flowcraft.paths import PROJECT_ROOT
from flowcraft.computer.private_desktop import DesktopAPI,enable_physical_dpi,validate_desktop_name

BASE=PROJECT_ROOT/'.runtime/background-cu'
MODULE='flowcraft.diagnostics.background_probe'
APPLICATION_CASES = {
    **dict.fromkeys(ARCHIVES, 'archive'), **dict.fromkeys(LINGUIST, 'linguist'), CHARMAP: 'charmap',
}
PICKERS = {'picker_open': 'open', 'picker_save': 'save', 'picker_controls': 'controls', 'picker_relayout': 'controls'}


def _worker_seconds(case):
    # File dialogs can require several complete UIA observations. Qt's print
    # helper can remain in the owned Job for two minutes after GUI shutdown.
    if case in LINGUIST:
        return 210
    # Multi-step archive scenarios need several independent full UIA readbacks.
    # This is the outer diagnostic budget, never the freshness limit of a frame.
    if case in ARCHIVES and not case.endswith('_read'):
        return 120
    return 75 if case in PICKERS else 35


CASES=('native_messages','native_post_keys','native_button','native_uia','native_replace','native_private_focus','native_cancel',
       'notepad_messages','notepad_post_keys','notepad_private_focus','notepad_replace','notepad_uia','browser','browser_cancel')


def owned_directory(directory):
    directory=Path(directory).absolute()
    if directory.parent!=BASE or str(uuid.UUID(directory.name))!=directory.name:
        raise ValueError('Only a fresh FlowCraft background experiment directory is accepted')
    if any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() or p.resolve()!=p for p in (directory,*directory.parents)):
        raise ValueError('Background experiment paths cannot be redirected')
    return directory


class Process:
    def __init__(self,args,desktop):
        import psutil,win32process
        startup=win32process.STARTUPINFO();startup.lpDesktop='WinSta0\\'+validate_desktop_name(desktop)
        self.args=[str(a) for a in args]
        self.handle,thread,self.pid,_=win32process.CreateProcess(None,subprocess.list2cmdline(self.args),None,None,False,
                    subprocess.CREATE_NO_WINDOW,None,str(PROJECT_ROOT),startup)
        thread.Close();self.created=psutil.Process(self.pid).create_time()
    def poll(self):
        import win32event,win32process
        return win32process.GetExitCodeProcess(self.handle) if win32event.WaitForSingleObject(self.handle,0)==0 else None
    def wait(self,seconds):
        import win32event
        return win32event.WaitForSingleObject(self.handle,int(seconds*1000))==0
    def terminate_python(self):
        import psutil,win32process
        if self.poll() is not None:return
        child=psutil.Process(self.pid);args=child.cmdline()
        if (child.create_time()!=self.created or '-m' not in args
                or args[args.index('-m')+1] not in {MODULE,'flowcraft.diagnostics.winforms_fixture'}):
            raise Conflict('Only this exact experiment Python process can be stopped')
        win32process.TerminateProcess(self.handle,124);self.wait(3)
    def close(self):self.handle.Close()


def _center(frame,hwnd):
    control=next(c for c in frame['controls'] if c['hwnd']==hwnd)
    left,top,right,bottom=control['rect'];x,y,_,_=frame['geometry']
    return (left+right)//2-x,(top+bottom)//2-y


def visual_delta(directory,before,after,hwnd):
    """Compare the actual edited surface, excluding unrelated title-bar changes."""
    from PIL import Image,ImageChops
    control=next(c for c in before['controls'] if c['hwnd']==hwnd)
    x,y,_,_=before['geometry'];l,t,r,b=control['rect']
    bounds=(max(0,l-x+3),max(0,t-y+3),min(before['width'],r-x-3),min(before['height'],b-y-3))
    with Image.open(directory/(before['frame_id']+'.png')) as first,Image.open(directory/(after['frame_id']+'.png')) as second:
        a,b=first.convert('RGB').crop(bounds),second.convert('RGB').crop(bounds)
        pixels=list(b.getdata());sentinel=sum(p==(255,0,255) for p in pixels)
        difference=ImageChops.difference(a,b);changed=sum(any(p) for p in difference.getdata())
        return {'bounds':bounds,'changed_pixels':changed,'sentinel_pixels':sentinel,
                'content_updated':changed>=60 and sentinel==0}


def _native(directory,request,check,result):
    import psutil,win32gui
    fixture=directory/'fixture';fixture.mkdir()
    process=Process([sys.executable,'-X','utf8','-m','flowcraft.diagnostics.winforms_fixture','--directory',fixture,
                     '--desktop',request['desktop']],request['desktop'])
    ready=None;window=None
    state=lambda:read_record(fixture/'state.json')
    try:
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            check()
            if (fixture/'ready.json').exists():ready=json.loads((fixture/'ready.json').read_text(encoding='utf-8'));break
            if process.poll() is not None:raise Conflict('Native fixture exited before becoming ready')
            time.sleep(.03)
        if not ready:raise Conflict('Native fixture did not identify itself')
        owner=psutil.Process(ready['pid']);args=owner.cmdline()
        ancestry=[owner,*owner.parents()]
        if (ready['created']!=owner.create_time() or not any(p.pid==process.pid and p.create_time()==process.created for p in ancestry)
                or '-m' not in args or args[args.index('-m')+1]!='flowcraft.diagnostics.winforms_fixture' or str(fixture) not in args):
            raise Conflict('Native fixture identity mismatch')
        # Windows venv python.exe may be a redirector whose child owns the HWND.
        # Bind only the verified descendant, not the launcher's PID.
        binding=WindowBinding(ready['hwnd'],ready['pid'],ready['created'],request['desktop'])
        durable_json(directory/'target.json',asdict(binding))
        def action_check():
            check()
            if request['case']=='native_cancel' and state()['event_counts'].get('edit.WM_CHAR',0)>=3:
                raise RunCancelled('Synthetic cancellation after three received character messages')
        window=BackgroundWindow(binding,directory/'actions',check=action_check)
        result['target']=ready
        edit,button,canvas=(ready[k+'_hwnd'] for k in ('edit','button','canvas'))
        capture_results=[]
        for method in ('printwindow','printwindow_full','wm_print','bitblt'):
            try:
                frame=window.observe(method);capture_results.append({'method':method,'captured':True,'frame':frame})
            except Exception as error:capture_results.append({'method':method,'captured':False,'error_type':type(error).__name__})
        result['captures']=capture_results
        before=window.observe();mode=request['case'];focus=mode=='native_private_focus'
        def observe():return window.observe()['frame_id']
        def text(expected):return state()['text']==expected
        def canvas_text(expected):return state()['canvas_text']==expected
        if mode=='native_cancel':
            frame=window.observe();window.click(frame['frame_id'],*_center(frame,edit),verify=lambda:window.native.focused(edit))
            window.type_text(observe(),edit,'abcdefghijk',verify=lambda:text('abcdefghijk'))
        elif mode in {'native_messages','native_private_focus','native_post_keys'}:
            frame=window.observe();point=_center(frame,edit)
            window.click(frame['frame_id'],*point,verify=lambda:window.native.focused(edit),private_focus=focus)
            window.type_text(observe(),edit,'abcd',method='post_ascii' if mode=='native_post_keys' else 'wm_char',
                             verify=lambda:text('abcd'),private_focus=focus)
            window.press_key(observe(),edit,'ArrowLeft',verify=lambda:state()['event_counts'].get('edit.WM_KEYDOWN',0)>0)
            window.press_key(observe(),edit,'Delete',verify=lambda:text('abc'))
            window.type_text(observe(),edit,' 中文🙂',verify=lambda:text('abc 中文🙂'))
            frame=window.observe();window.click(frame['frame_id'],*_center(frame,button),verify=lambda:state()['button_clicks']==1)
            frame=window.observe();window.click(frame['frame_id'],*_center(frame,canvas),verify=lambda:state()['canvas_clicks']==1)
            window.type_text(observe(),canvas,'abc',verify=lambda:canvas_text('abc'))
            window.press_key(observe(),canvas,'ArrowLeft',method='post',verify=lambda:state()['canvas_cursor']==2)
            window.press_key(observe(),canvas,'Delete',method='send',verify=lambda:canvas_text('ab'))
            window.type_text(observe(),canvas,'中文🙂',verify=lambda:canvas_text('ab中文🙂'))
        elif mode in {'native_button','native_uia'}:
            frame=window.observe();method='button' if mode=='native_button' else 'uia_invoke'
            window.click(frame['frame_id'],*_center(frame,button),method=method,verify=lambda:state()['button_clicks']==1)
            method='edit_replace' if mode=='native_button' else 'uia_value'
            window.type_text(observe(),edit,'后台语义接口🙂',method=method,verify=lambda:text('后台语义接口🙂'))
        else:
            window.type_text(observe(),edit,'后台替代输入🙂',method='edit_replace',verify=lambda:text('后台替代输入🙂'))
        after=window.observe();result['final_state']=state()
        result['after_frame']=after;result['before_frame']=before
        # Semantic and pixel oracles remain separate from an API return value.
        result['surface_delta']=visual_delta(directory/'actions',before,after,edit)
        result['pixels_changed']=before['sha256']!=after['sha256']
        for captured in capture_results:
            if captured['captured']:
                try:
                    latest=window.observe(captured['method'])
                    captured['after_frame']=latest
                    captured['surface_delta']=visual_delta(directory/'actions',captured['frame'],latest,edit)
                except Exception as error:captured['after_error_type']=type(error).__name__
        result['capability_passed']=result['surface_delta']['content_updated']
    finally:
        if (fixture/'state.json').exists():result['final_state']=state()
        if ready and win32gui.IsWindow(ready['hwnd']):
            if window:NativeWindow(window.binding).check()
            win32gui.PostMessage(ready['hwnd'],0x10,0,0)
        if not process.wait(4):process.terminate_python()
        result['target_closed']=process.poll() is not None
        process.close()


def _notepad(directory,request,check,result):
    import psutil,win32gui,win32process
    from pywinauto import Desktop
    from flowcraft.applications.notepad.private_worker import _executable
    from flowcraft.applications.notepad.controls import check_window,close_owned
    from flowcraft.applications.notepad.text import normalized_text
    source=directory/('FlowCraft-CU-'+directory.name+'.txt');source.write_bytes(b'')
    executable,version=_executable();start=time.time()
    protected={p.pid for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower()=='notepad.exe'}
    launcher=Process([executable,source],request['desktop']);window=identity=None
    try:
        api=DesktopAPI();deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            check();matches=[h for h in api.windows(api.thread_handle()) if source.name in win32gui.GetWindowText(h)]
            if len(matches)>1:raise Conflict('Notepad test title is ambiguous')
            if matches:
                thread,pid=win32process.GetWindowThreadProcessId(matches[0]);p=psutil.Process(pid)
                if pid in protected or p.create_time()<start-1 or p.name().lower()!='notepad.exe':
                    raise Conflict('Notepad reused a protected session')
                identity={'hwnd':matches[0],'pid':pid,'created':p.create_time(),'desktop':request['desktop']}
                window=Desktop(backend='uia').window(handle=matches[0]).wrapper_object()
                check_window(window,identity,source)
                editors=window.descendants(control_type='Document')
                if len(editors)!=1:raise Conflict('Notepad document control is ambiguous')
                editor=editors[0];break
            time.sleep(.04)
        if window is None:raise TimeoutError('Private Notepad did not appear')
        result['target']=identity;result['application_version']=version
        durable_json(directory/'target.json',identity)
        target=BackgroundWindow(WindowBinding(**identity),directory/'actions',check=check)
        before=target.observe();captures=[]
        for method in ('printwindow','printwindow_full','wm_print','bitblt'):
            try:captures.append({'method':method,'captured':True,'frame':target.observe(method)})
            except Exception as error:captures.append({'method':method,'captured':False,'error_type':type(error).__name__})
        result['captures']=captures
        mode=request['case'];focus=mode=='notepad_private_focus'
        value=lambda:normalized_text(editor.iface_text.DocumentRange.GetText(513))
        def caret_prefix():
            selection=editor.iface_text.GetSelection().GetElement(0)
            prefix=editor.iface_text.DocumentRange.Clone()
            prefix.MoveEndpointByRange(1,selection,0)
            return normalized_text(prefix.GetText(513))
        if value()!='':raise Conflict('Synthetic Notepad initial document was not empty')
        if mode in {'notepad_messages','notepad_private_focus','notepad_post_keys'}:
            frame=target.observe();target.click(frame['frame_id'],*_center(frame,editor.handle),
                                verify=lambda:target.native.focused(editor.handle),private_focus=focus)
            frame=target.observe();target.type_text(frame['frame_id'],editor.handle,'abcd',
                    method='post_ascii' if mode=='notepad_post_keys' else 'wm_char',verify=lambda:value()=='abcd',private_focus=focus)
            frame=target.observe();target.press_key(frame['frame_id'],editor.handle,'ArrowLeft',verify=lambda:caret_prefix()=='abc')
            frame=target.observe();target.press_key(frame['frame_id'],editor.handle,'Delete',verify=lambda:value()=='abc')
            frame=target.observe();target.type_text(frame['frame_id'],editor.handle,' 中文🙂',verify=lambda:value()=='abc 中文🙂')
        else:
            frame=target.observe();method='edit_replace' if mode=='notepad_replace' else 'uia_value'
            target.type_text(frame['frame_id'],editor.handle,'后台输入 中文🙂',method=method,verify=lambda:value()=='后台输入 中文🙂')
        after=target.observe();delta=visual_delta(directory/'actions',before,after,editor.handle)
        for captured in captures:
            if captured['captured']:
                try:
                    latest=target.observe(captured['method']);captured['after_frame']=latest
                    captured['surface_delta']=visual_delta(directory/'actions',captured['frame'],latest,editor.handle)
                except Exception as error:captured['after_error_type']=type(error).__name__
        result.update(before_frame=before,after_frame=after,final_text=value(),surface_delta=delta,
                      pixels_changed=before['sha256']!=after['sha256'],capability_passed=delta['content_updated'])
    finally:
        if window and identity:
            try:result['final_text']=normalized_text(editor.iface_text.DocumentRange.GetText(513))
            except Exception:pass
            result['target_closed']=close_owned(window,identity,source,timeout=4)
            deadline=time.monotonic()+4
            while psutil.pid_exists(identity['pid']) and time.monotonic()<deadline:time.sleep(.03)
            try:result['target_process_exited']=psutil.Process(identity['pid']).create_time()!=identity['created']
            except psutil.NoSuchProcess:result['target_process_exited']=True
        launcher.close()


def worker(directory):
    import psutil
    directory=owned_directory(directory);request=json.loads((directory/'request.json').read_text(encoding='utf-8'))
    if request['case'] not in (*CASES, *APPLICATION_CASES, *PICKERS) or request['case']=='browser':raise ValueError('Unknown native experiment case')
    api=DesktopAPI();result={'case':request['case'],'capability_passed':False,'target_closed':False}
    deadline=time.monotonic()+_worker_seconds(request['case'])
    def check():
        if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:
            raise DesktopStopped('Private desktop became interactive or changed')
        if (directory/'stop.flag').exists():raise DesktopStopped('Experiment was cancelled')
        p=psutil.Process(request['owner']['pid'])
        if p.create_time()!=request['owner']['created']:raise DesktopStopped('Controller identity changed')
        if time.monotonic()>deadline:raise TimeoutError('Experiment deadline exceeded')
    try:
        check()
        if request['case'] in PICKERS:
            from flowcraft.diagnostics.picker_probe import probe_picker
            probe_picker(directory, request['desktop'], PICKERS[request['case']], check, result)
        elif request['case'] in LINGUIST:
            probe_linguist(directory, request, check, result)
        elif request['case'] in ARCHIVES:
            probe_archive(directory, request, check, result)
        elif request['case'] == CHARMAP:
            from flowcraft.diagnostics.charmap_probe import probe_charmap
            probe_charmap(directory, request, check, result)
        else:
            (_native if request['case'].startswith('native') else _notepad)(directory,request,check,result)
    except Exception as error:
        import traceback
        result['error_type']=type(error).__name__
        result['error_trace']=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name}
                               for f in traceback.extract_tb(error.__traceback__)]
    finally:durable_json(directory/'worker-report.json',result)
    return result


def cleanup(directory):
    """Recovery helper: close only a recorded synthetic target on its private Desktop."""
    import psutil,win32gui
    directory=owned_directory(directory);request=json.loads((directory/'request.json').read_text(encoding='utf-8'))
    if request['case'] == CHARMAP:
        raise Conflict('Character Map cleanup is owned by its original private worker and Job')
    path=directory/'target.json'
    fixture = directory / 'fixture'
    if request['case'] in PICKERS:
        from flowcraft.diagnostics.winforms_fixture import checked_directory
        evidence = read_record(directory / 'fixture-evidence.json')
        fixture = checked_directory(BASE / evidence['case_id'] / 'fixture')
    if not path.exists():
        ready=fixture/'ready.json'
        if not ready.exists():return not DesktopAPI().windows(DesktopAPI().thread_handle())
        value=json.loads(ready.read_text(encoding='utf-8'))
        identity={k:value[k] for k in ('hwnd','pid','created','desktop')}
    else:identity=json.loads(path.read_text(encoding='utf-8'))
    if identity['desktop']!=request['desktop']:raise Conflict('Cleanup desktop identity changed')
    if not win32gui.IsWindow(identity['hwnd']):return True
    NativeWindow(WindowBinding(**identity)).check()
    if request['case'].startswith('notepad'):
        from pywinauto import Desktop
        from flowcraft.applications.notepad.controls import close_owned
        window=Desktop(backend='uia').window(handle=identity['hwnd']).wrapper_object()
        return close_owned(window,identity,directory/('FlowCraft-CU-'+directory.name+'.txt'),timeout=4)
    process=psutil.Process(identity['pid']);args=process.cmdline()
    if ('-m' not in args or args[args.index('-m')+1]!='flowcraft.diagnostics.winforms_fixture'
            or str(fixture) not in args):raise Conflict('Cleanup target is not the owned fixture')
    if request['case'] in PICKERS:
        from flowcraft.diagnostics.winforms_host import close_picker_fixture
        if (identity['pid'] != evidence['target_pid'] or identity['created'] != evidence['target_created']
                or '--file-dialog' not in args or args[args.index('--file-dialog')+1] != PICKERS[request['case']]
                or win32gui.GetClassName(identity['hwnd']) != 'FlowCraftBackgroundFixture-' + evidence['case_id']):
            raise Conflict('Cleanup file dialog fixture changed')
        close_picker_fixture(WindowBinding(**identity), directory, mode=PICKERS[request['case']])
    else:
        win32gui.PostMessage(identity['hwnd'],0x10,0,0)
    deadline=time.monotonic()+3
    while win32gui.IsWindow(identity['hwnd']) and time.monotonic()<deadline:time.sleep(.03)
    return not win32gui.IsWindow(identity['hwnd'])


def browser_cancel(directory):
    from flowcraft.diagnostics.browser_fixture import BrowserComputerUse
    cancelled=False;blocked=False
    def check():
        if cancelled:raise RunCancelled('Synthetic browser cancellation before the next action')
    with BrowserComputerUse(directory/'browser',check=check,timeout_s=20) as session:
        frame=session.observe();box=frame['boxes']['input']
        session.click(box['x']+box['width']/2,box['y']+box['height']/2,
                      frame_id=frame['frame_id'],action_id=str(uuid.uuid4()))
        frame=session.observe();before=session.action_count;cancelled=True
        try:session.type_text('must_not_arrive',frame_id=frame['frame_id'],action_id=str(uuid.uuid4()))
        except RunCancelled:blocked=True
    return {'capability_passed':False,'cancellation_passed':blocked and session.action_count==before,
            'actions_before_cancel':before,'actions_after_cancel':session.action_count,'cleanup_confirmed':session.cleanup_confirmed}


def verdict(result):
    case = result['case']
    child = result.get('worker', {})
    if case in APPLICATION_CASES or case in PICKERS or case.startswith('browser'):
        cleanup = child.get('cleanup_confirmed')
    else:
        cleanup = child.get('target_closed') is True
        if case.startswith('notepad'):
            cleanup &= child.get('target_process_exited') is True
    key = 'cancellation_passed' if case.endswith('_cancel') else 'capability_passed'
    return assess(result, effect=result.get(key), cleanup=cleanup)


def controller(case, *, correlate_pointer_motion=False):
    import psutil
    directory=BASE/str(uuid.uuid4());directory.mkdir(parents=True)
    api=DesktopAPI();desktop_name='FlowCraft-'+uuid.uuid4().hex
    request={'case':case,'desktop':desktop_name,'owner':{'pid':os.getpid(),'created':psutil.Process().create_time()}}
    durable_json(directory/'request.json',request)
    result={'case':case,'directory':str(directory),'model_calls':0,'input_api':'no_global_input',
            'input_desktop_changed':False,'target_escaped_to_host':False,'worker_timeout':False}
    monitor=InputIsolationMonitor(correlate_pointer_motion=correlate_pointer_motion)
    desktop=process=None;host=api.input_name()
    try:
        with monitor:
            if case=='browser_cancel':
                result['worker']=browser_cancel(directory)
            elif case=='browser':
                from flowcraft.diagnostics.browser_fixture import run_browser_cu
                result['worker']=run_browser_cu(directory/'browser',timeout_s=30)
            else:
                desktop=api.create(desktop_name)
                process=Process([sys.executable,'-X','utf8','-m',MODULE,'--worker',directory],desktop_name)
                deadline=time.monotonic()+_worker_seconds(case)+15
                while process.poll() is None:
                    if api.input_name()!=host:
                        result['input_desktop_changed']=True;(directory/'stop.flag').touch()
                    import win32process
                    owned={process.pid}
                    if (directory/'target.json').exists():
                        owned.add(read_record(directory/'target.json')['pid'])
                    if case in PICKERS and (directory/'fixture-evidence.json').exists():
                        fixture = read_record(directory/'fixture-evidence.json')
                        owned.update((fixture.get('target_pid'), fixture.get('launcher_pid')))
                    if case in APPLICATION_CASES:
                        identity = directory / APPLICATION_CASES[case] / 'application-process.json'
                        if identity.exists():
                            owned.add(read_record(identity)['pid'])
                    for hwnd in api.windows(api.thread_handle()):
                        if win32process.GetWindowThreadProcessId(hwnd)[1] in owned:
                            result['target_escaped_to_host']=True;(directory/'stop.flag').touch()
                    if time.monotonic()>deadline:
                        result['worker_timeout']=True;(directory/'stop.flag').touch()
                        if not process.wait(5):process.terminate_python()
                        break
                    time.sleep(.03)
                result['worker_exit_code']=process.poll()
                path=directory/'worker-report.json'
                if path.exists():result['worker']=json.loads(path.read_text(encoding='utf-8'))
    except Exception as error:result['error_type']=type(error).__name__
    finally:
        result['host_input_observation']=monitor.report()
        if process:
            if process.poll() is None:
                (directory/'stop.flag').touch()
                if not process.wait(4):process.terminate_python()
            process.close()
        if case not in APPLICATION_CASES and desktop and api.windows(desktop) and api.input_name()!=desktop_name:
            recovery=Process([sys.executable,'-X','utf8','-m',MODULE,'--cleanup',directory],desktop_name)
            try:
                if not recovery.wait(7):recovery.terminate_python()
                result['recovery_exit_code']=recovery.poll()
            finally:recovery.close()
        if desktop:api.close(desktop)
        deadline=time.monotonic()+4
        while desktop_name in api.names() and time.monotonic()<deadline:time.sleep(.03)
        result['desktop_released']=desktop_name not in api.names()
        child=result.get('worker',{})
        if case in PICKERS and (directory/'fixture-evidence.json').exists():
            evidence = read_record(directory/'fixture-evidence.json')
            child['cleanup_confirmed'] = evidence.get('cleanup_confirmed') is True
            if not child['cleanup_confirmed'] and result.get('recovery_exit_code') == 0 and result['desktop_released']:
                def exited(key):
                    try:
                        return psutil.Process(evidence[key + '_pid']).create_time() != evidence[key + '_created']
                    except psutil.NoSuchProcess:
                        return True
                if all(key in evidence for key in ('target_pid','target_created','launcher_pid','launcher_created')):
                    child['cleanup_confirmed'] = exited('target') and exited('launcher')
                    child['target_closed'] = child['cleanup_confirmed']
        result['capability_passed']=child.get('capability_passed',child.get('passed',False))
        if case=='native_cancel':
            result['cancellation_passed']=(child.get('error_type')=='RunCancelled' and child.get('final_state',{}).get('text')=='abc'
                                          and child.get('target_closed') is True and result['desktop_released'])
        elif case=='browser_cancel':result['cancellation_passed']=child.get('cancellation_passed',False) and child.get('cleanup_confirmed',False)
        result.update(verdict(result))
        durable_json(directory/'report.json',result)
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--case',choices=('all',*CASES,*APPLICATION_CASES,*PICKERS),default='all',
        help='The application probes are opt-in and excluded from all.')
    parser.add_argument('--no-pointer-motion', action='store_true', help='Skip mouse device timing correlation; still check cursor, focus and foreground changes')
    parser.add_argument('--worker',type=Path,help=argparse.SUPPRESS)
    parser.add_argument('--cleanup',type=Path,help=argparse.SUPPRESS);args=parser.parse_args(argv)
    enable_physical_dpi()
    if args.cleanup:
        try:return 0 if cleanup(args.cleanup) else 1
        except Exception as error:
            import traceback
            durable_json(args.cleanup/'cleanup-error.json',{'error_type':type(error).__name__,
                'trace':[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name}
                         for f in traceback.extract_tb(error.__traceback__)]})
            return 1
    if args.worker:worker(args.worker);return 0
    selected=CASES if args.case=='all' else (args.case,);results=[]
    # Use the existing executor lock, so probes cannot overlap real workflows.
    from flowcraft.execution.control import executor_lock
    with executor_lock(PROJECT_ROOT/'.runtime/workflows'):
        for case in selected:
            result=controller(case,correlate_pointer_motion=not args.no_pointer_motion);results.append(result)
            print(json.dumps({'case':case,'capability_passed':result['capability_passed'],**verdict(result),
                              'report':str(Path(result['directory'])/'report.json')}),flush=True)
            if not result['passed']:
                break
    index=BASE/('matrix-'+str(uuid.uuid4())+'.json')
    passed = len(results) == len(selected) and all(r['passed'] for r in results)
    durable_json(index,{'scope':'experimental_no_production_tools','cases':results,'model_calls':0,
                        'passed':passed,'not_run':list(selected[len(results):])})
    print(json.dumps({'matrix':str(index)}),flush=True)
    return 0 if passed else 1


if __name__=='__main__':raise SystemExit(main())
