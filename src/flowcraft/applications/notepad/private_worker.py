"""Production closed Notepad backend on a private Win32 Desktop.

Only staging bytes reach Notepad. Approval, publication and unknown-effect
handling remain in GuardedCopyExecutor. A private failure never falls back to
the user's input desktop. Workers use UIA/messages, never global keyboard input.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from flowcraft.execution.file_policy import Conflict, DesktopStopped, FilePolicy, Unsupported, fingerprint
from flowcraft.desktop.background_progress import WebDesktopReporter, BackgroundSession
from flowcraft.records import atomic_json
from flowcraft.artifacts.preview_frames import publish_frame
from flowcraft.applications.notepad.text import normalized_text
from flowcraft.paths import PROJECT_ROOT
from flowcraft.computer.private_desktop import DesktopAPI, enable_physical_dpi, validate_desktop_name

MODULE='flowcraft.isolated_notepad'
STEPS=('准备后台应用','打开任务文档','后台填写文本','保存与核验','关闭任务窗口')


def _session(value):
    identity=str(uuid.UUID(value))
    if identity!=value:raise ValueError('Invalid private session')
    path=PROJECT_ROOT/'.runtime/desktop'/identity
    if path.resolve()!=path or path.is_symlink() or not path.is_dir():
        raise Conflict('Private session is not owned by FlowCraft')
    return path


def _executable():
    profile=json.loads((PROJECT_ROOT/'config/capabilities/notepad.json').read_text(encoding='utf-8'))
    executable=Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'WindowsApps'/('Microsoft.WindowsNotepad_'+profile['tested_version']+'_x64__8wekyb3d8bbwe')/'Notepad/Notepad.exe'
    if not executable.is_file():raise Unsupported('The verified packaged Notepad version is not installed')
    return executable,profile['tested_version']


class PrivateProcess:
    def __init__(self,args,desktop):
        import psutil,win32process
        startup=win32process.STARTUPINFO();startup.lpDesktop='WinSta0\\'+validate_desktop_name(desktop)
        self.handle,thread,self.pid,_=win32process.CreateProcess(None,subprocess.list2cmdline([str(a) for a in args]),
            None,None,False,subprocess.CREATE_NO_WINDOW,None,str(PROJECT_ROOT),startup)
        thread.Close();self.created=psutil.Process(self.pid).create_time()
    def poll(self):
        import win32event,win32process
        return win32process.GetExitCodeProcess(self.handle) if win32event.WaitForSingleObject(self.handle,0)==win32event.WAIT_OBJECT_0 else None
    def wait(self,seconds):
        import win32event
        return win32event.WaitForSingleObject(self.handle,int(seconds*1000))==win32event.WAIT_OBJECT_0
    def terminate_worker(self):
        import psutil,win32process
        if self.poll() is not None:return
        try:
            child=psutil.Process(self.pid);args=child.cmdline()
            if child.create_time()!=self.created or '-m' not in args or args[args.index('-m')+1]!=MODULE:
                raise Conflict('Private worker identity changed')
            win32process.TerminateProcess(self.handle,124);self.wait(3)
        except psutil.NoSuchProcess:pass
    def close(self):self.handle.Close()


def _request(directory):
    from flowcraft.execution.action_ledger import Ledger
    from flowcraft.execution.file_policy import CopyProposal
    request=json.loads((directory/'private-request.json').read_text(encoding='utf-8'))
    validate_desktop_name(request['desktop'])
    run_dir=Path(request['run_directory'])
    if (run_dir.resolve()!=run_dir or not run_dir.is_relative_to(PROJECT_ROOT/'.runtime')
            or str(uuid.UUID(run_dir.name))!=run_dir.name):
        raise Conflict('Private run directory is outside FlowCraft')
    manifest=json.loads((run_dir/'manifest.json').read_text(encoding='utf-8'))
    if manifest['run_id']!=run_dir.name or Path(manifest['workspace']).resolve()!=Path(request['root']).resolve():
        raise Conflict('Private request differs from the saved run')
    proposal=CopyProposal.model_validate(request['proposal'])
    ledger=Ledger(run_dir/'actions.sqlite3')
    if (proposal.run_id!=run_dir.name or proposal.capability!='app.save_text'
            or ledger.get_proposal(proposal.run_id,proposal.action_id)!=proposal):
        raise Conflict('Private action differs from the saved intent')
    policy=FilePolicy(Path(request['root']))
    source,staged=policy.scoped(proposal.source),policy.scoped(request['staged'])
    if not staged.name.startswith('.flowcraft-') or staged.suffix!='.tmp' or staged.parent!=Path(proposal.target).parent:
        raise Conflict('Private task does not name a new staging document')
    request.update(source=source,staged=staged,run_directory=run_dir,proposal=proposal)
    return request,ledger


def _identity_window(directory,request):
    import psutil,win32process
    from pywinauto import Desktop
    from flowcraft.applications.notepad.controls import check_window
    path=directory/'private-window.json'
    if not path.exists():return None,None
    identity=json.loads(path.read_text(encoding='utf-8'))
    if identity['desktop']!=request['desktop']:raise Conflict('Cleanup desktop identity differs')
    api=DesktopAPI()
    if identity['hwnd'] not in api.windows(api.thread_handle()):return None,identity
    window=Desktop(backend='uia').window(handle=identity['hwnd']).wrapper_object()
    check_window(window,identity,request['staged'],check_tabs=False)
    return window,identity


def cleanup_session(session_id):
    from flowcraft.applications.notepad.controls import close_owned
    directory=_session(session_id);request,_=_request(directory)
    api=DesktopAPI()
    if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:
        raise Conflict('Cleanup is not on the private desktop')
    window,identity=_identity_window(directory,request)
    closed=window is None or close_owned(window,identity,request['staged'])
    atomic_json(directory/'private-cleanup.json',{'closed':closed})
    return closed


def worker(session_id):
    from flowcraft.execution.control import RuntimeControl
    directory=_session(session_id);request,ledger=_request(directory)
    control=RuntimeControl.for_execution(request['run_directory'])
    import psutil,win32api,win32gui,win32process
    from pywinauto import Desktop
    from flowcraft.applications.notepad.controls import check_window,replace_text,save_pattern,capture_window
    api=DesktopAPI();reporter=WebDesktopReporter(directory)
    source,staged=request['source'],request['staged']
    proposal=request['proposal'];window=editor=None;launcher=None
    result={'ok':False,'cleanup':False,'execution':'isolated'}
    atomic_json(directory/'private-result.json',result)
    deadline=time.monotonic()+request['timeout_s']
    def check():
        control.check();reporter.check()
        owner=psutil.Process(request['owner']['pid'])
        if owner.create_time()!=request['owner']['created']:raise DesktopStopped('Task owner changed')
        if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:
            raise DesktopStopped('Private desktop became interactive or changed')
        if time.monotonic()>=deadline:raise TimeoutError('Private task exceeded its deadline')
        if fingerprint(source)!=proposal.source_hash:raise Conflict('Private source changed')
    def update(step,detail):
        check();reporter.update(step,5,detail,application='后台 Windows 记事本',steps=STEPS)
    def preview(stage):
        check();check_window(window,identity,staged,control=editor)
        path=directory/('private-'+stage+'.png')
        if capture_window(window,editor,path):
            publish_frame(request['run_directory'],path,node=proposal.action_id,stage=stage)
        else:result['preview_unavailable']=True
    try:
        check()
        if ledger.state(proposal)['state']!='IN_FLIGHT':raise Conflict('Private task has no active write intent')
        raw=source.read_bytes()
        if len(raw)>8192 or b'\r' in raw or raw.startswith(b'\xef\xbb\xbf'):
            raise Conflict('Private input is not bounded canonical UTF-8/LF')
        text=raw.decode('utf-8')
        if any(ord(c)<32 and c not in '\n\t' for c in text):raise Conflict('Private text contains unsupported controls')
        if staged.exists():raise Conflict('Private staging file already exists')
        staged.write_bytes(b'\n')
        executable,version=_executable()
        update(2,'在后台打开本次任务文档')
        launcher=PrivateProcess([executable,staged],request['desktop'])
        while time.monotonic()<deadline:
            check()
            candidates=[h for h in api.windows(api.thread_handle()) if staged.name in win32gui.GetWindowText(h)]
            if len(candidates)>1:raise Conflict('Private task window is ambiguous')
            if candidates:
                thread,pid=win32process.GetWindowThreadProcessId(candidates[0]);process=psutil.Process(pid)
                if api.thread_name(thread)!=request['desktop'] or process.name().lower()!='notepad.exe':
                    raise Conflict('Private task window escaped its desktop')
                identity={'hwnd':candidates[0],'pid':pid,'created':process.create_time(),'desktop':request['desktop']}
                window=Desktop(backend='uia').window(handle=candidates[0]).wrapper_object()
                atomic_json(directory/'private-window.json',identity)
                if any(pid==p['pid'] and identity['created']==p['created'] for p in request['protected_processes']):
                    raise Conflict('Private task reused an existing Notepad process')
                check_window(window,identity,staged)
                editors=window.descendants(control_type='Document')
                if len(editors)!=1 or editors[0].element_info.class_name!='RichEditD2DPT':
                    raise Conflict('Private document control differs from the verified profile')
                editor=editors[0]
                info=win32api.GetFileVersionInfo(process.exe(),'\\');ms,ls=info['FileVersionMS'],info['FileVersionLS']
                if '.'.join(str(v) for v in (ms>>16,ms&65535,ls>>16,ls&65535))!=version:
                    raise Conflict('Private Notepad version changed')
                break
            time.sleep(.08)
        if window is None:raise TimeoutError('Private task window did not appear')
        check_window(window,identity,staged,control=editor)
        if normalized_text(editor.iface_text.DocumentRange.GetText(8193)):
            raise Conflict('Private staging document was not empty')
        preview('opened')
        update(3,'后台填写文本；你的鼠标和键盘继续可用')
        check_window(window,identity,staged,control=editor)
        atomic_json(directory/'private-intent.json',{'state':'INPUT_IN_FLIGHT','source_hash':proposal.source_hash})
        replace_text(editor,text)
        observed='';end=min(deadline,time.monotonic()+2)
        while time.monotonic()<end:
            check();observed=editor.iface_text.DocumentRange.GetText(8193)
            if normalized_text(observed)==normalized_text(text):break
            time.sleep(.04)
        if normalized_text(observed)!=normalized_text(text):raise Conflict('Private text did not match the prepared source')
        preview('edited')
        update(4,'后台保存并核验文件内容')
        def owned_check():check();check_window(window,identity,staged,control=editor,check_tabs=False)
        atomic_json(directory/'private-intent.json',{'state':'SAVE_IN_FLIGHT','source_hash':proposal.source_hash})
        def trace(phase):atomic_json(directory/'private-phase.json',{'phase':phase})
        pattern=save_pattern(window,owned_check,trace);owned_check();trace('invoke_save');pattern.Invoke();trace('save_returned')
        while time.monotonic()<deadline and fingerprint(staged)!=proposal.source_hash:
            check();time.sleep(.05)
        if fingerprint(staged)!=proposal.source_hash:raise Conflict('Private save bytes did not match the prepared input')
        preview('saved')
        result.update(ok=True,saved_sha256=proposal.source_hash,application_version=version,
                      worker_desktop=api.thread_name(),window_pid=identity['pid'])
        atomic_json(directory/'private-intent.json',{'state':'SAVED_EXACT_BYTES','source_hash':proposal.source_hash})
        update(5,'已核验，正在关闭本次后台应用')
    except Exception as error:
        result.update(ok=False,error_type=type(error).__name__)
    finally:
        try:result['cleanup']=cleanup_session(session_id)
        except Exception as error:result['cleanup_error']=type(error).__name__
        if launcher:launcher.close()
        atomic_json(directory/'private-result.json',result)
    return result


class IsolatedNotepadSaveBackend:
    name='isolated-notepad'
    def __init__(self,root,*,check=None,event=None,title='后台记事本'):
        self.root=Path(root);self.check_run=check;self.event=event;self.title=title
        self.session=None;self.proposal=None
    def preflight(self):
        if sys.platform!='win32':raise Unsupported('Private Notepad requires Windows')
        _executable()
    def bind_proposal(self,proposal):
        if proposal.capability!='app.save_text':raise Conflict('Private Notepad accepts only text-save actions')
        self.proposal=proposal
    def check_desktop(self):
        if self.check_run:self.check_run()
        if self.session:
            try:self.session.check()
            except DesktopStopped:
                if hasattr(self,'runtime'):self.runtime.cancel()
                raise
    def stage_copy(self,source,staged,timeout_s):
        import psutil,win32event,win32gui,win32process
        api=DesktopAPI();host=api.thread_name()
        if host!=api.input_name():raise DesktopStopped('Start private execution from the input desktop')
        if self.proposal is None or not hasattr(self,'runtime'):raise Conflict('Private task is not bound to a durable run')
        mutex=win32event.CreateMutex(None,False,'Local\\FlowCraft.Stage0.Desktop')
        acquired=win32event.WaitForSingleObject(mutex,0) in (win32event.WAIT_OBJECT_0,win32event.WAIT_ABANDONED)
        if not acquired:mutex.Close();raise Conflict('Another FlowCraft desktop action is active')
        process=desktop=None;name='FlowCraft-'+uuid.uuid4().hex;completed=False
        try:
            self.check_desktop()
            protected=[{'pid':p.pid,'created':p.create_time()} for p in psutil.process_iter(['name'])
                       if (p.info['name'] or '').lower()=='notepad.exe']
            if name in api.names():raise Conflict('Private desktop identity collision')
            desktop=api.create(name)
            self.session=BackgroundSession(PROJECT_ROOT,self.title,steps=STEPS)
            self.runtime.register_desktop(self.session.directory)
            request={'root':str(self.root.resolve()),'run_directory':str(self.runtime.directory.resolve()),
                'proposal':self.proposal.model_dump(),'staged':str(staged),'desktop':name,
                'timeout_s':timeout_s,'protected_processes':protected,
                'owner':{'pid':os.getpid(),'created':psutil.Process().create_time()}}
            atomic_json(self.session.directory/'private-request.json',request)
            self.session.update(1,5,'准备后台应用；保持当前桌面和焦点',steps=STEPS)
            process=PrivateProcess([sys.executable,'-X','utf8','-m',MODULE,'--session',self.session.directory.name],name)
            self.runtime.register_worker(process,MODULE,session_id=self.session.directory.name)
            deadline=time.monotonic()+timeout_s;last=-1
            while process.poll() is None:
                self.check_desktop()
                if api.input_name()!=host:raise DesktopStopped('Input desktop changed; private execution stopped')
                if any(Path(staged).name in win32gui.GetWindowText(h) for h in api.windows(api.thread_handle())):
                    raise DesktopStopped('Private task appeared on the user desktop; no foreground fallback')
                if time.monotonic()>=deadline:raise TimeoutError('Private worker exceeded its deadline')
                state=json.loads(self.session.state_path.read_text(encoding='utf-8'))
                if self.event and state['seq']!=last:
                    self.event('desktop_progress',action=state.get('action'),application='后台 Windows 记事本',
                               step=state['step'],total=state['total'],execution='isolated')
                    last=state['seq']
                time.sleep(.04)
            self.check_desktop()
            result=json.loads((self.session.directory/'private-result.json').read_text(encoding='utf-8'))
            if process.poll()!=0 or not result.get('ok'):
                if result.get('error_type') in ('DesktopStopped','RunCancelled'):
                    raise DesktopStopped('Private task stopped before publication')
                raise Conflict('Private task failed; no foreground fallback')
            if not result.get('cleanup') or fingerprint(staged)!=self.proposal.source_hash:
                raise Conflict('Private task cleanup or staging verification failed')
            completed=True
            return {**result,'execution':'isolated','desktop_progress_session':self.session.directory.name}
        finally:
            lifecycle=self._cleanup(api,desktop,process,name,mutex)
            if completed and (not lifecycle['window_closed'] or not lifecycle['desktop_released'] or lifecycle['errors']):
                raise Conflict('Private task resources were not released; publication stopped')
    def _cleanup(self,api,desktop,process,name,mutex):
        import win32event
        lifecycle={'window_closed':False,'desktop_released':False,'errors':[]}
        def record(label,error):lifecycle['errors'].append({'step':label,'error_type':type(error).__name__})
        try:
            if process is not None:
                try:
                    if self.session and process.poll() is None:(self.session.directory/'stop.flag').touch()
                    if not process.wait(2):process.terminate_worker()
                except Exception as error:record('stop_worker',error)
                finally:
                    try:process.close()
                    except Exception as error:record('worker_handle',error)
            if desktop is not None and self.session:
                cleanup=None
                try:
                    cleanup=PrivateProcess([sys.executable,'-X','utf8','-m',MODULE,'--session',self.session.directory.name,'--cleanup'],name)
                    self.runtime.register_worker(cleanup,MODULE,session_id=self.session.directory.name)
                    if not cleanup.wait(6):cleanup.terminate_worker()
                    lifecycle['window_closed']=cleanup.poll()==0
                except Exception as error:record('close_window',error)
                finally:
                    if cleanup:
                        try:cleanup.close()
                        except Exception as error:record('cleanup_handle',error)
        finally:
            try:
                if desktop is not None:
                    try:api.close(desktop)
                    except Exception as error:record('desktop_handle',error)
                    try:
                        deadline=time.monotonic()+3
                        while name in api.names() and time.monotonic()<deadline:time.sleep(.04)
                        lifecycle['desktop_released']=name not in api.names()
                    except Exception as error:record('desktop_object',error)
            finally:
                try:win32event.ReleaseMutex(mutex)
                except Exception as error:record('mutex_release',error)
                finally:
                    try:mutex.Close()
                    except Exception as error:record('mutex_handle',error)
        if self.session:atomic_json(self.session.directory/'private-lifecycle.json',lifecycle)
        return lifecycle
    def finish_desktop(self,outcome):
        if self.session:self.session.finish(outcome)


def recover_orphan_session(session_id):
    if not session_id:return
    directory=_session(session_id);request,_=_request(directory)
    api=DesktopAPI()
    if request['desktop'] not in api.names():return
    handle=api.open(request['desktop']);process=None
    try:
        process=PrivateProcess([sys.executable,'-X','utf8','-m',MODULE,'--session',session_id,'--cleanup'],request['desktop'])
        if not process.wait(6):process.terminate_worker()
    finally:
        if process:process.close()
        api.close(handle)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--session',required=True);parser.add_argument('--cleanup',action='store_true')
    args=parser.parse_args();enable_physical_dpi()
    try:
        result=cleanup_session(args.session) if args.cleanup else worker(args.session)['ok']
    except Exception:result=False
    return 0 if result else 1
