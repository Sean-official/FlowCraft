"""Closed Excel/Word operations in fresh, hidden private-desktop COM instances.

This module only produces new internal cache artifacts. It never publishes a
user target, attaches to a running application or sends keys. Force cleanup is
a separate trusted runtime policy for identity-bound owned instances.
"""
from __future__ import annotations
import argparse
import gc
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid
from flowcraft.paths import PROJECT_ROOT
from flowcraft.execution.file_policy import Conflict,Denied,ReplayBlocked,DesktopStopped
from flowcraft.applications.office.order_verification import read_csv, read_workbook, totals
from flowcraft.applications.office.verification import verify_office_output
from flowcraft.records import atomic_json
from flowcraft.computer.private_desktop import DesktopAPI,enable_physical_dpi,validate_desktop_name
from flowcraft.applications.office.capabilities import EXCEL_TABLE_TOOLS, MAX_OFFICE_SOURCE_BYTES, WORD_COMPOSE

MODULE='flowcraft.office_adapter'
VERIFIED_OUTPUT = 'office-output-verified.json'
POST_QUIT_GRACE_SECONDS = 6
TOOLS={'excel.summarize':('.csv','.xlsx','excel','Microsoft Excel'),
       'excel.orders_summary':('.csv','.xlsx','excel','Microsoft Excel'),
       'excel.export_csv':('.xlsx','.csv','excel','Microsoft Excel'),
       'word.report':('.xlsx','.docx','word','Microsoft Word'),
       'word.export_pdf':('.docx','.pdf','word','Microsoft Word'),
       WORD_COMPOSE:('.json','.docx','word','Microsoft Word'),
       **dict.fromkeys(EXCEL_TABLE_TOOLS, ('.json', '.xlsx', 'excel', 'Microsoft Excel'))}


def _hash(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def _paths(tool,source,output,*,require_new=True):
    if tool not in TOOLS:raise Denied('Unknown Office operation')
    source,output=Path(source).absolute(),Path(output).absolute()
    if any(':' in part for path in (source,output) for part in path.parts[1:]):
        raise Denied('Alternate data streams are not supported')
    if source==output or source.parent!=output.parent:raise Denied('Office cache files must be distinct siblings')
    directory=source.parent
    if (directory.parent.parent.name!='.flowcraft-artifacts'
            or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}',directory.name)):
        raise Denied('Office accepts only a node-owned artifact cache')
    try:run_id=str(uuid.UUID(directory.parent.name))
    except ValueError:raise Denied('Office cache run identity is invalid') from None
    if run_id!=directory.parent.name:raise Denied('Office cache run identity is not canonical')
    for path in (source,output,*directory.parents,directory):
        if path.is_symlink() or getattr(path,'is_junction',lambda:False)() or path.resolve()!=path:
            raise Denied('Office cache paths cannot be links')
    if (source.suffix.lower(),output.suffix.lower())!=TOOLS[tool][:2]:
        raise Denied('Office input/output types differ from the fixed operation')
    if not source.is_file() or source.stat().st_size>MAX_OFFICE_SOURCE_BYTES:
        raise Denied('Office source is missing or oversized')
    if require_new and output.exists():raise ReplayBlocked('An existing Office artifact must be reconciled, not overwritten')
    return source,output


def _prevalidate(tool,source):
    if tool in EXCEL_TABLE_TOOLS:
        from flowcraft.applications.office.table_operations import read_table_request
        read_table_request(tool,source)
    elif tool=='excel.orders_summary':
        from flowcraft.applications.office.order_operations import read_orders_csv
        read_orders_csv(source)
    elif tool=='excel.export_csv':read_workbook(source)
    elif tool=='excel.summarize':
        categories=list(totals(read_csv(source)))
        if len({category.casefold() for category in categories})!=len(categories):
            raise Denied('SUMIF categories must also be distinct without case')
    elif tool==WORD_COMPOSE:
        from flowcraft.applications.office.document_operations import read_document_request
        read_document_request(source)
    elif tool=='word.report':read_workbook(source)
    elif tool=='word.export_pdf':
        from flowcraft.applications.office.document_operations import validate_pdf_source
        validate_pdf_source(source)


class _Process:
    def __init__(self,directory,desktop,*,cleanup=False,force_cleanup=False):
        import psutil,win32process
        from flowcraft.computer.private_desktop import NativeProcessHandle
        directory=Path(directory).absolute();self.key=uuid.uuid4().hex;self.directory=directory;self.launcher=self.process=None
        startup=win32process.STARTUPINFO();startup.lpDesktop='WinSta0\\'+validate_desktop_name(desktop)
        args=[sys.executable,'-X','utf8','-m',MODULE,'--cache',str(directory),'--worker-key',self.key]
        if cleanup:args.append('--cleanup')
        if force_cleanup:args.append('--force-owned-cleanup')
        handle,thread,pid,_=win32process.CreateProcess(None,subprocess.list2cmdline(args),None,None,False,
            subprocess.CREATE_NO_WINDOW,None,str(PROJECT_ROOT),startup)
        thread.Close();self.launcher=NativeProcessHandle(handle,pid,psutil.Process(pid).create_time())
        handshake=directory/('office-worker-'+self.key+'.json');deadline=time.monotonic()+5
        try:
            while time.monotonic()<deadline:
                if handshake.exists():
                    saved=json.loads(handshake.read_text(encoding='utf-8'));child=psutil.Process(saved['pid']);actual=child.cmdline()
                    if (child.create_time()!=saved['created'] or saved['desktop']!=desktop or saved['cleanup']!=cleanup
                            or saved.get('force_cleanup',False)!=force_cleanup
                            or Path(child.exe()) not in {Path(sys.executable),Path(sys._base_executable)}
                            or '-m' not in actual or actual[actual.index('-m')+1]!=MODULE
                            or '--cache' not in actual or actual[actual.index('--cache')+1]!=str(directory)
                            or '--worker-key' not in actual or actual[actual.index('--worker-key')+1]!=self.key
                            or (child.pid!=pid and child.ppid()!=pid)):
                        raise Conflict('Office actual worker identity differs from its launch')
                    if child.pid==pid:self.process=self.launcher;self.launcher=None
                    else:self.process=NativeProcessHandle.open(child.pid,saved['created'])
                    self.pid=self.process.pid;self.created=self.process.created;self.handle=self.process.handle
                    handshake.with_suffix('.ack').touch()
                    return
                if self.launcher.poll() is not None:raise Conflict('Office worker exited before its identity handshake')
                time.sleep(.02)
            raise TimeoutError('Office actual worker did not register before startup')
        except Exception:
            if self.process:self.process.close()
            if self.launcher:self.launcher.close()
            raise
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
            process=psutil.Process(self.pid);args=process.cmdline()
            if (process.create_time()!=self.created or '-m' not in args or args[args.index('-m')+1]!=MODULE
                    or '--cache' not in args or args[args.index('--cache')+1]!=str(self.directory)
                    or '--worker-key' not in args or args[args.index('--worker-key')+1]!=self.key):
                raise Conflict('Office worker identity changed')
            win32process.TerminateProcess(self.handle,124);self.wait(3)
        except psutil.NoSuchProcess:pass
    def close(self):
        self.process.close()
        if self.launcher:
            self.launcher.wait(1);self.launcher.close()


def _worker_handshake(directory,key,cleanup,force_cleanup=False):
    """No Office activation until the parent has bound the real Python process."""
    import os,psutil
    if not re.fullmatch(r'[0-9a-f]{32}',key):raise Conflict('Office worker handshake key is invalid')
    directory=Path(directory).absolute();request=_request(directory);api=DesktopAPI()
    if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:
        raise Conflict('Office worker handshake is not on its private desktop')
    path=directory/('office-worker-'+key+'.json')
    atomic_json(path,{'pid':os.getpid(),'created':psutil.Process().create_time(),'desktop':request['desktop'],
        'cleanup':cleanup,'force_cleanup':force_cleanup})
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        if path.with_suffix('.ack').exists():return
        time.sleep(.02)
    raise DesktopStopped('Office worker did not receive its ownership acknowledgement')


def _request(directory):
    directory=Path(directory).absolute()
    path=directory/'office-request.json'
    if path.is_symlink() or path.resolve()!=path or not path.is_file() or path.stat().st_size>8192:
        raise Denied('Office request is not a bounded owned file')
    request=json.loads(path.read_text(encoding='utf-8'))
    source,output=_paths(request['tool'],Path(request['source']),Path(request['output']),require_new=False)
    if source.parent!=directory or _hash(source)!=request['source_sha256']:
        raise Conflict('Office request source identity changed')
    validate_desktop_name(request['desktop'])
    request.update(source=source,output=output)
    return request


def _owned_identity(identity,api,*,check_window=True):
    import psutil,win32gui,win32process
    process=psutil.Process(identity['pid'])
    expected='excel.exe' if identity['kind']=='excel' else 'winword.exe'
    if (process.create_time()!=identity['created'] or process.name().lower()!=expected
            or api.thread_name()!=identity['desktop'] or api.input_name()==identity['desktop']):
        raise Conflict('Office ownership or desktop changed')
    if identity.get('module') and Path(process.exe())!=Path(identity['module']):
        raise Conflict('Office executable module changed')
    hwnd=identity.get('hwnd') if check_window else None
    if hwnd:
        if not win32gui.IsWindow(hwnd):raise Conflict('Office window identity changed')
        thread,pid=win32process.GetWindowThreadProcessId(hwnd)
        if pid!=identity['pid'] or api.thread_name(thread)!=identity['desktop']:
            raise Conflict('Office window identity changed')


def _close_document(app,identity,request,document):
    collection=app.Workbooks if identity['kind']=='excel' else app.Documents
    # A new user document appearing in this application must never be closed.
    allowed={str(request['source']),str(request['output']),identity.get('document_name','')}
    owned=[]
    if document is not None:owned=[document]
    else:
        for i in range(1,int(collection.Count)+1):
            candidate=collection.Item(i)
            if str(candidate.FullName) in allowed or str(candidate.Name)==identity.get('document_name'):
                owned.append(candidate)
    if len(owned)>1:raise Conflict('Owned Office document is ambiguous')
    closed_document=len(owned)==1
    for candidate in owned:
        name=str(candidate.FullName)
        if name not in allowed and str(candidate.Name)!=identity.get('document_name'):
            raise Conflict('Office document identity changed')
        candidate.Close(False) if identity['kind']=='excel' else candidate.Close(0)
    return closed_document


def _close_application(app,identity,request,*,take_document=None,release_reference=None,receipt=None):
    api=DesktopAPI();_owned_identity(identity,api)
    # Close in a separate scope so no document or collection proxies survive
    # into Quit, including the last candidate examined by the recovery scan.
    closed_document=_close_document(app,identity,request,take_document() if take_document else None)
    gc.collect()
    remaining=int(app.Workbooks.Count) if identity['kind']=='excel' else int(app.Documents.Count)
    if remaining:raise Conflict('Other documents appeared; Office instance was not quit')
    # Closing the last Word document may destroy its HWND. The same verified
    # COM application and exact process identity remain sufficient for Quit.
    _owned_identity(identity,api,check_window=False)
    try:
        if release_reference:release_reference()
    finally:
        # Resolve Quit before discarding pywin32's lazy type metadata. Drop
        # those COM references while the Office server can still service Release.
        quit_application = app.Quit
        dispatch_state = vars(app)
        if '_lazydata_' in dispatch_state:
            dispatch_state['_lazydata_'] = None
        quit_application()
    if receipt is not None:
        receipt.update(document_closed=closed_document,remaining_documents=remaining,quit_returned=True)
    return True


def _complete_normal_close(receipt,identity):
    return (receipt.get('identity')==identity and receipt.get('document_closed') is True
        and receipt.get('remaining_documents')==0 and receipt.get('quit_returned') is True)


def _normal_close_recorded(directory,identity):
    try:receipt=json.loads((directory/'office-normal-close.json').read_text(encoding='utf-8'))
    except FileNotFoundError:return False
    return _complete_normal_close(receipt,identity)


def _normal_close(directory,app,identity,request,*,take_document=None,release_reference=None):
    if _normal_close_recorded(directory,identity):return True
    receipt={'identity':dict(identity),'document_closed':False,'quit_returned':False}
    try:return _close_application(app,identity,request,take_document=take_document,
                                  release_reference=release_reference,receipt=receipt)
    finally:
        atomic_json(directory/'office-normal-close.json',receipt)


def cleanup_cache(directory):
    import psutil
    directory=Path(directory).absolute();request=_request(directory);api=DesktopAPI()
    if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:
        raise Conflict('Office cleanup is not on the private desktop')
    path=directory/'office-owned.json'
    if not path.exists():return True
    identity=json.loads(path.read_text(encoding='utf-8'))
    if identity['desktop']!=request['desktop'] or identity['pid'] in request['protected_pids']:
        raise Conflict('Office cleanup identity is protected')
    attempt={'close_quit_returned':False,'phase':'ownership','pid':identity['pid'],'created':identity['created']}
    app=None
    def stage(phase,**details):
        attempt.update(phase=phase,**details)
    try:
        if _normal_close_recorded(directory,identity):
            # Close/Quit is already recorded. Check the process separately
            # without reconnecting to COM or requiring the dismissed HWND.
            stage('normal_close_recorded',close_quit_returned=True)
            attempt['application_already_exited']=_office_gone(directory,request)
            return attempt['application_already_exited']
        try:_owned_identity(identity,api)
        except psutil.NoSuchProcess:attempt.update(application_already_exited=True,phase='already_exited');return True
        from flowcraft.applications.office.com_marshal import restore_application
        stage('unmarshal_saved_application')
        app=restore_application(directory,identity,request)
        collection=app.Workbooks if identity['kind']=='excel' else app.Documents
        if int(collection.Count):
            import win32process
            hwnd=int(app.Hwnd) if identity['kind']=='excel' else int(app.Windows(1).Hwnd)
            thread,pid=win32process.GetWindowThreadProcessId(hwnd)
            if hwnd!=identity['hwnd'] or pid!=identity['pid'] or api.thread_name(thread)!=identity['desktop']:
                raise Conflict('Restored Office application window does not match its registration')
        collection=None;stage('close_registered_document')
        attempt['close_quit_returned']=_normal_close(directory,app,identity,request)
        stage('close_quit_returned')
        return attempt['close_quit_returned']
    except Exception as error:
        attempt['error_type']=type(error).__name__
        for field in ('hresult','winerror'):
            code=getattr(error,field,None)
            if isinstance(code,int):attempt[field]=code
        raise
    finally:
        app=None;gc.collect()
        atomic_json(directory/('office-cleanup-result-'+uuid.uuid4().hex+'.json'),attempt)


def _office_gone(directory,request):
    """Confirm exit by exact process birth identity, never by HWND alone."""
    import psutil
    owned=directory/'office-owned.json'
    if not owned.exists():
        # DispatchEx may have been interrupted before its identity was bound.
        # A new unbound Office process makes cleanup explicitly unknown.
        current={p.pid for p in psutil.process_iter(['name'])
                 if (p.info['name'] or '').lower() in ('excel.exe','winword.exe')}
        return not (current-set(request['protected_pids']))
    identity=json.loads(owned.read_text(encoding='utf-8'))
    if identity['desktop']!=request['desktop'] or identity['pid'] in request['protected_pids']:
        raise Conflict('Office recovery identity is protected')
    try:return psutil.Process(identity['pid']).create_time()!=identity['created']
    except psutil.NoSuchProcess:return True


def _record_lifecycle(directory,office_exited,desktop_released,errors=()):
    atomic_json(directory/'office-lifecycle.json',{
        # Retained for existing readers; this has always meant process exit.
        'window_closed':office_exited,'office_process_exited':office_exited,
        'desktop_released':desktop_released,'errors':list(errors),
        'resource_state':'released' if office_exited and desktop_released and not errors else 'pending_review'})


def _force_cleanup_enabled(directory,request):
    run=request.get('run_directory')
    if not run:return False
    run=Path(run)
    if run.name!=directory.parent.name or not (run/'runtime.sqlite3').is_file():
        raise Conflict('Office cleanup policy is not bound to its runtime')
    from flowcraft.execution.control import RuntimeControl
    return RuntimeControl(run, create=False).options.force_owned_office_cleanup


def _force_owned_cleanup(directory):
    """Trusted resource disposal; never changes business or publication state."""
    import psutil,win32process
    from flowcraft.computer.private_desktop import NativeProcessHandle
    directory=Path(directory).absolute();request=_request(directory)
    if not _force_cleanup_enabled(directory,request):raise Denied('Owned Office force cleanup is disabled')
    identity=json.loads((directory/'office-owned.json').read_text(encoding='utf-8'))
    receipt=json.loads((directory/'office-normal-close.json').read_text(encoding='utf-8'))
    if (identity.get('fresh_empty') is not True or identity.get('unique_document') is not True
            or not identity.get('module') or not identity.get('document_name')
            or not identity.get('window_thread')
            or identity['desktop']!=request['desktop'] or identity['pid'] in request['protected_pids']
            or not _complete_normal_close(receipt,identity)):
        raise Conflict('Office instance has no complete owned normal-close receipt')
    if _office_gone(directory,request):return True
    api=DesktopAPI()
    def check_identity():
        _owned_identity(identity,api,check_window=False)
        thread=identity['window_thread']
        if (thread not in {item.id for item in psutil.Process(identity['pid']).threads()}
                or api.thread_name(thread)!=identity['desktop']):
            raise Conflict('Owned Office GUI thread left its registered private desktop')
    check_identity()
    process=NativeProcessHandle.open(identity['pid'],identity['created'])
    try:
        # Independently wait after normal Close/Quit. Its HWND may already be
        # destroyed, so bind the surviving GUI thread to this exact process.
        if process.wait(3):return True
        check_identity();process.check_identity()
        intent={'operation':'force_owned_office_cleanup','identity':identity,
            'run_directory':str(request['run_directory']),'normal_close':receipt,
            'business_state':'UNCHANGED'}
        with (directory/'office-force-intent.json').open('x',encoding='utf-8') as stream:
            json.dump(intent,stream,ensure_ascii=False);stream.flush()
            import os
            os.fsync(stream.fileno())
        result={'completed':False,'business_state':'UNCHANGED'}
        try:
            win32process.TerminateProcess(process.handle,125)
            result['completed']=process.wait(3)
            return result['completed']
        except Exception as error:
            result['error_type']=type(error).__name__
            raise
        finally:atomic_json(directory/'office-force-result.json',result)
    finally:process.close()


def _dispatch_force_cleanup(directory,request,control=None):
    if not _force_cleanup_enabled(directory,request):return False
    if not (directory/'office-normal-close.json').exists() or (directory/'office-force-intent.json').exists():return False
    process=None
    try:
        process=_Process(directory,request['desktop'],force_cleanup=True)
        if control is not None:control.register_worker(process,MODULE)
        if not process.wait(8):process.terminate_worker()
    finally:
        if process:process.close()
    return True


def _worker(directory, worker_key):
    import psutil,win32api,win32com.client,win32process
    directory=Path(directory).absolute();request=_request(directory);api=DesktopAPI()
    if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:
        raise Conflict('Office worker is not on its private desktop')
    result={'ok':False,'cleanup':False,'execution':'office','backend':'office_com'};app=doc=None;identity=None;seq=0
    deadline=time.monotonic()+request['timeout_s']
    def check():
        if (directory/'office-stop.flag').exists():raise DesktopStopped('Office operation stopped')
        owner=psutil.Process(request['owner']['pid'])
        if owner.create_time()!=request['owner']['created']:raise DesktopStopped('Office owner changed')
        if request.get('run_directory'):
            from flowcraft.execution.control import RuntimeControl
            RuntimeControl.for_execution(Path(request['run_directory'])).check()
        if time.monotonic()>deadline:raise TimeoutError('Office operation exceeded its deadline')
        if api.thread_name()!=request['desktop'] or api.input_name()==request['desktop']:
            raise DesktopStopped('Office private desktop changed')
        if _hash(request['source'])!=request['source_sha256']:raise Conflict('Office source changed')
        if identity:
            _owned_identity(identity,api)
            if app is not None and bool(app.Visible):raise DesktopStopped('Office requested a visible window')
            import win32gui
            # Do not dismiss licensing, login, conversion or security prompts.
            # Office may keep its document HWND visible within the non-input
            # desktop even when Application.Visible is false. Any host window
            # or other private top-level window still ends this attempt.
            handles=[api.thread_handle()]
            input_handle=api.user.OpenInputDesktop(0,False,0x0041)
            if not input_handle:raise DesktopStopped('Input desktop could not be observed')
            handles.append(input_handle)
            try:
                for handle in handles:
                    for hwnd in api.windows(handle):
                        if win32process.GetWindowThreadProcessId(hwnd)[1]==identity['pid'] and win32gui.IsWindowVisible(hwnd):
                            class_name=win32gui.GetClassName(hwnd)
                            expected='XLMAIN' if identity['kind']=='excel' else 'OpusApp'
                            # Windows creates this input-language indicator in
                            # the Office process, including on private desktops.
                            allowed_private={expected,'UAC_InputIndicatorOverlayWnd','UAC Input Indicator',
                                             'MSCTFIME UI','IME','CiceroUIWndFrame'}
                            if handle==input_handle or class_name not in allowed_private:
                                atomic_json(directory/'office-window-stop.json',{'desktop':'host' if handle==input_handle else 'private',
                                    'class':class_name,'pid':identity['pid']})
                                raise DesktopStopped('Office displayed a window or prompt')
            finally:api.close(input_handle)
    def progress(step,action):
        nonlocal seq
        seq+=1
        update={'seq':seq,'step':step,'total':5,'action':action,
                'application':TOOLS[request['tool']][3],'execution':'office'}
        for attempt in range(4):
            check()
            try:
                atomic_json(directory/'office-state.json',update)
                break
            except PermissionError:
                if attempt==3:raise
                time.sleep(.02)
    def bind_document(value):
        nonlocal doc
        doc=value
        count=int(app.Workbooks.Count) if identity['kind']=='excel' else int(app.Documents.Count)
        if count!=1:raise Conflict('Office task document is not unique in its fresh instance')
        hwnd=int(app.Hwnd) if identity['kind']=='excel' else int(doc.Windows(1).Hwnd)
        thread,pid=win32process.GetWindowThreadProcessId(hwnd)
        if pid!=identity['pid'] or api.thread_name(thread)!=request['desktop']:
            raise Conflict('Office document was bound to another process or desktop')
        identity.update(hwnd=hwnd,window_thread=thread,document_name=str(doc.Name),unique_document=True)
        from flowcraft.applications.office.com_marshal import capture_application
        capture_application(directory,app,identity,request)
        atomic_json(directory/'office-owned.json',identity)
        check()
        return doc
    def take_document():
        nonlocal doc
        document,doc=doc,None
        return document
    try:
        _prevalidate(request['tool'],request['source']);check()
        if request['output'].exists():raise ReplayBlocked('Office output already exists')
        progress(1,'准备独立后台应用')
        kind=TOOLS[request['tool']][2];start=time.time()
        before={p.pid for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower() in ('excel.exe','winword.exe')}
        app=win32com.client.DispatchEx('Excel.Application' if kind=='excel' else 'Word.Application')
        if kind=='excel':pid=win32process.GetWindowThreadProcessId(int(app.Hwnd))[1]
        else:
            matches=[p for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower()=='winword.exe' and p.pid not in before and p.create_time()>=start-1]
            if len(matches)!=1:raise Conflict('Fresh Word instance could not be identified')
            pid=matches[0].pid
        if pid in before or pid in request['protected_pids']:raise Conflict('Office reused an existing application process')
        process=psutil.Process(pid)
        identity={'kind':kind,'pid':pid,'created':process.create_time(),'module':process.exe(),'desktop':request['desktop']}
        if kind=='excel':identity['hwnd']=int(app.Hwnd)
        identity['fresh_empty']=(int(app.Workbooks.Count) if kind=='excel' else int(app.Documents.Count))==0
        atomic_json(directory/'office-owned.json',identity)
        _owned_identity(identity,api)
        if not identity['fresh_empty']:raise Conflict('Fresh Office instance already contained documents')
        if bool(app.Visible):raise DesktopStopped('Office instance was visible')
        app.Visible=False;app.AutomationSecurity=3
        info=win32api.GetFileVersionInfo(process.exe(),'\\');ms,ls=info['FileVersionMS'],info['FileVersionLS']
        version='.'.join(str(v) for v in (ms>>16,ms&65535,ls>>16,ls&65535))
        result.update(application=TOOLS[request['tool']][3],version=version,pid=pid,created=identity['created'],desktop=request['desktop'])
        progress(2,'创建本次任务文档')
        if request['tool']=='excel.summarize':
            rows=read_csv(request['source']);groups=totals(rows)
            bind_document(app.Workbooks.Add(-4167))
            data=doc.Worksheets(1);data.Name='Data';last=len(rows)+1
            data.Range('A1:A'+str(last)).NumberFormat='@'
            data.Range('A1:B'+str(last)).Value2=(('category','amount'),*((category,float(amount)) for category,amount in rows))
            summary=doc.Worksheets.Add();summary.Name='Summary'
            summary.Range('A1:A'+str(len(groups)+2)).NumberFormat='@'
            summary.Range('A1:B'+str(len(groups)+2)).Value2=(('category','total'),*((category,None) for category in groups),('TOTAL',None))
            progress(3,'在 Excel 中计算分类汇总')
            for i in range(2,len(groups)+2):summary.Cells(i,2).Formula=f'=SUMIF(Data!A2:A{last},A{i},Data!B2:B{last})'
            summary.Cells(len(groups)+2,2).Formula=f'=SUM(Data!B2:B{last})'
            app.CalculateFull();check();progress(4,'保存并核验工作簿')
            doc.SaveAs(str(request['output']),FileFormat=51)
            data=summary=None
        elif request['tool']=='excel.orders_summary':
            from flowcraft.applications.office.order_operations import summarize_orders
            summarize_orders(app,bind_document,request['source'],request['output'],check,progress)
        elif request['tool']=='excel.export_csv':
            from flowcraft.applications.office.order_operations import export_summary_csv
            export_summary_csv(app,bind_document,request['source'],request['output'],check,progress)
        elif request['tool'] in EXCEL_TABLE_TOOLS:
            from flowcraft.applications.office.table_operations import run_excel_table
            run_excel_table(request['tool'],app,bind_document,request['source'],request['output'],check,progress)
        elif request['tool']==WORD_COMPOSE:
            from flowcraft.applications.office.document_operations import compose_word
            compose_word(app,bind_document,request['source'],request['output'],check,progress)
        elif request['tool']=='word.report':
            rows=read_workbook(request['source']);groups=totals(rows)
            bind_document(app.Documents.Add())
            doc.Content.Text='资料汇总报告\r分类金额汇总（单位：元）\r'
            table=doc.Tables.Add(doc.Range(doc.Content.End-1,doc.Content.End-1),len(groups)+2,2)
            data=[('分类','金额'),*((category,format(amount,'.2f')) for category,amount in groups.items()),('TOTAL',format(sum(groups.values()),'.2f'))]
            progress(3,'填写分类与金额报告')
            for i,row in enumerate(data,1):
                for j,value in enumerate(row,1):table.Cell(i,j).Range.Text=value
            check();progress(4,'保存并核验报告')
            doc.SaveAs2(str(request['output']),FileFormat=16);table=data=None
        else:
            bind_document(app.Documents.Open(str(request['source']),False,True))
            progress(3,'由 Word 导出 PDF')
            doc.ExportAsFixedFormat(str(request['output']),17,OpenAfterExport=False)
            check();progress(4,'核验 PDF 结构')
        check();verify_office_output(request['tool'],request['source'],request['output'])
        result.update(ok=True,sha256=_hash(request['output']),size=request['output'].stat().st_size)
        progress(5,'关闭本次后台应用')
        atomic_json(directory / VERIFIED_OUTPUT, {'worker_key': worker_key, 'output': result})
    except Exception as error:
        import traceback
        origin = next((frame for frame in reversed(traceback.extract_tb(error.__traceback__))
                       if Path(frame.filename).parent == Path(__file__).parent), None)
        result.update(ok=False,error_type=type(error).__name__)
        if origin is not None:
            result['error_site'] = {'module': Path(origin.filename).stem, 'function': origin.name, 'line': origin.lineno}
    finally:
        # The main operations may fail before clearing the worksheet or table.
        data=summary=table=None
        if identity and app is not None:
            try:
                from flowcraft.applications.office.com_marshal import MANIFEST,release_application
                release=(lambda:release_application(directory,identity,request)) if (directory/MANIFEST).exists() else None
                result['cleanup']=_normal_close(directory,app,identity,request,take_document=take_document,
                                                release_reference=release)
            except Exception as error:result['cleanup_error']=type(error).__name__
        doc=app=None;gc.collect()
        atomic_json(directory/'office-result.json',result)
    return result


def _verified_closed_output(directory, request, worker_key):
    """Accept an early producer receipt only from this worker and owned close."""
    verified = directory / VERIFIED_OUTPUT
    normal_close = directory / 'office-normal-close.json'
    if not verified.is_file() or not normal_close.is_file():
        return None
    identity = json.loads((directory / 'office-owned.json').read_bytes())
    if not _complete_normal_close(json.loads(normal_close.read_bytes()), identity):
        return None
    receipt = json.loads(verified.read_bytes())
    output = receipt['output']
    if (receipt['worker_key'] != worker_key or output['ok'] is not True
            or identity['desktop'] != request['desktop'] or identity['pid'] in request['protected_pids']
            or (output['pid'], output['created'], output['desktop']) !=
               (identity['pid'], identity['created'], identity['desktop'])):
        raise Conflict('Verified Office output does not match the active worker and owned application')
    return output


def run_office_task(tool,source,output,*,check=lambda:None,control=None,event=None,timeout_s=45):
    import os,psutil
    if not 1<=timeout_s<=120:raise ValueError('Office timeout must be bounded')
    source,output=_paths(tool,source,output);_prevalidate(tool,source);check()
    directory=source.parent
    if (directory/'office-request.json').exists():raise ReplayBlocked('Office attempt already exists; reconcile its journal')
    api=DesktopAPI();desktop_name='FlowCraft-'+uuid.uuid4().hex
    protected=[p.pid for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower() in ('excel.exe','winword.exe')]
    request={'tool':tool,'source':str(source),'output':str(output),'source_sha256':_hash(source),
             'desktop':desktop_name,'protected_pids':protected,'timeout_s':timeout_s,
             'owner':{'pid':os.getpid(),'created':psutil.Process().create_time()},
             'run_directory':str(control.directory.resolve()) if control is not None else None}
    atomic_json(directory/'office-request.json',request)
    desktop=process=None;result=None;released=False;cleanup_ok=False
    verified_after_close = None
    post_quit_deadline = None
    try:
        desktop=api.create(desktop_name)
        process=_Process(directory,desktop_name)
        if control is not None:control.register_worker(process,MODULE)
        deadline=time.monotonic()+timeout_s;last=-1
        while process.poll() is None:
            check()
            if api.input_name()==desktop_name:raise DesktopStopped('Office private desktop became interactive')
            now = time.monotonic()
            if verified_after_close is None:
                try:
                    verified_after_close = _verified_closed_output(directory, request, process.key)
                except (FileNotFoundError, PermissionError):
                    # Only defer observation of the worker's atomic receipt.
                    pass
                if verified_after_close is not None:
                    post_quit_deadline = deadline
                    if control is not None and control.options.force_owned_office_cleanup:
                        post_quit_deadline = min(deadline, now + POST_QUIT_GRACE_SECONDS)
            if post_quit_deadline is not None and now >= post_quit_deadline:
                # COM Release can stall after an owned Close/Quit has returned.
                # The producer already finished. Still require confirmed resource reclamation.
                result = {**verified_after_close, 'worker_shutdown': 'recovered_after_quit'}
                break
            if now>deadline:raise TimeoutError('Office worker exceeded its deadline')
            if event:
                try:
                    value=json.loads((directory/'office-state.json').read_text(encoding='utf-8'))
                except (FileNotFoundError, PermissionError):
                    # Status is replaced by the worker; poll again within the original deadline.
                    pass
                else:
                    if value['seq']!=last:
                        event('desktop_progress',**{k:value[k] for k in ('step','total','action','application','execution')});last=value['seq']
            time.sleep(.04)
        check()
        if result is None:
            result_path=directory/'office-result.json'
            result=json.loads(result_path.read_text(encoding='utf-8')) if result_path.exists() else {'ok':False}
            if process.poll()!=0 or not result.get('ok'):
                if result.get('error_type') in ('DesktopStopped','RunCancelled'):raise DesktopStopped('Office task stopped')
                raise Conflict('Office task failed without foreground fallback')
    finally:
        errors=[]
        try:
            if process is not None:
                try:
                    if process.poll() is None:(directory/'office-stop.flag').touch()
                    if not process.wait(5):process.terminate_worker()
                    if process.poll() is None:raise Conflict('Office worker did not exit')
                except Exception as error:errors.append(type(error).__name__)
                finally:
                    try:process.close()
                    except Exception as error:errors.append(type(error).__name__)
            if desktop is not None:
                cleanup=None
                try:
                    cleanup=_Process(directory,desktop_name,cleanup=True)
                    if control is not None:control.register_worker(cleanup,MODULE)
                    if not cleanup.wait(8):cleanup.terminate_worker()
                    cleanup_ok=cleanup.poll()==0
                except Exception as error:errors.append(type(error).__name__)
                finally:
                    if cleanup:
                        try:cleanup.close()
                        except Exception as error:errors.append(type(error).__name__)
        finally:
            if desktop is not None:
                try:api.close(desktop)
                except Exception as error:errors.append(type(error).__name__)
                try:
                    deadline=time.monotonic()+3
                    while (desktop_name in api.names() or not _office_gone(directory,request)) and time.monotonic()<deadline:
                        time.sleep(.04)
                    released=desktop_name not in api.names()
                    # A helper can encounter the short gap between HWND
                    # destruction and process exit during Office shutdown.
                    # Actual process exit is the authoritative cleanup check.
                    cleanup_ok=_office_gone(directory,request)
                    if not cleanup_ok and _dispatch_force_cleanup(directory,request,control):
                        deadline=time.monotonic()+3
                        while (desktop_name in api.names() or not _office_gone(directory,request)) and time.monotonic()<deadline:
                            time.sleep(.04)
                        released=desktop_name not in api.names();cleanup_ok=_office_gone(directory,request)
                except Exception as error:errors.append(type(error).__name__)
            _record_lifecycle(directory,cleanup_ok,released,errors)
        if result and result.get('ok') and (not cleanup_ok or not released or errors):
            raise Conflict('Office resources did not close; output is not published')
    check()
    verify_office_output(tool,source,output)
    if (_hash(source) != request['source_sha256'] or _hash(output) != result['sha256']
            or output.stat().st_size != result['size']):
        raise Conflict('Office input or verified output changed during shutdown')
    return {**result,'cleanup':cleanup_ok,'desktop_released':released}


def recover_orphan_office(directory):
    import psutil
    directory=Path(directory).absolute();request=_request(directory)
    try:
        owner=psutil.Process(request['owner']['pid'])
        if owner.create_time()==request['owner']['created'] and owner.is_running():return False
    except psutil.NoSuchProcess:pass
    api=DesktopAPI();released=request['desktop'] not in api.names()
    if released:
        exited=_office_gone(directory,request)
        _record_lifecycle(directory,exited,released)
        return exited
    from flowcraft.applications.office.com_marshal import MANIFEST
    manifest=directory/MANIFEST
    try:consumed=manifest.exists() and json.loads(manifest.read_text(encoding='utf-8')).get('state')=='CONSUMED'
    except (OSError,ValueError):raise Conflict('Office recovery reference state could not be read') from None
    if consumed:
        # NORMAL is a single transfer. A returned Close/Quit does not prove
        # process exit, and spawning another consumer cannot repeat it.
        exited=_office_gone(directory,request)
        if not exited:_dispatch_force_cleanup(directory,request)
        released=request['desktop'] not in api.names();exited=_office_gone(directory,request)
        _record_lifecycle(directory,exited,released)
        return exited and released
    handle=api.open(request['desktop']);process=None
    try:
        process=_Process(directory,request['desktop'],cleanup=True)
        if not process.wait(8):process.terminate_worker()
    finally:
        try:
            if process:process.close()
        finally:api.close(handle)
    deadline=time.monotonic()+3
    while (request['desktop'] in api.names() or not _office_gone(directory,request)) and time.monotonic()<deadline:
        time.sleep(.04)
    released=request['desktop'] not in api.names();exited=_office_gone(directory,request)
    if not exited and _dispatch_force_cleanup(directory,request):
        deadline=time.monotonic()+3
        while (request['desktop'] in api.names() or not _office_gone(directory,request)) and time.monotonic()<deadline:
            time.sleep(.04)
        released=request['desktop'] not in api.names();exited=_office_gone(directory,request)
    _record_lifecycle(directory,exited,released)
    return released and exited


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--cache',type=Path,required=True);parser.add_argument('--worker-key',required=True)
    mode=parser.add_mutually_exclusive_group();mode.add_argument('--cleanup',action='store_true');mode.add_argument('--force-owned-cleanup',action='store_true')
    args=parser.parse_args();_worker_handshake(args.cache,args.worker_key,args.cleanup,args.force_owned_cleanup);enable_physical_dpi()
    if args.force_owned_cleanup:
        try:ok=_force_owned_cleanup(args.cache)
        except Exception:ok=False
    else:
        import pythoncom
        pythoncom.CoInitialize()
        try:ok=cleanup_cache(args.cache) if args.cleanup else _worker(args.cache,args.worker_key)['ok']
        except Exception:ok=False
        finally:pythoncom.CoUninitialize();gc.collect()
    return 0 if ok else 1
