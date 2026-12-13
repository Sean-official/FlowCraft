"""Durable application transforms, independent verification, then common publication.

The application worker creates only an owned intermediate artifact. Its hash is
fixed before the normal publication ledger/overwrite approval is prepared.
Unknown producer effects are never automatically regenerated within a run.
"""
import hashlib
import json
import os
from pathlib import Path

from flowcraft.execution.file_policy import Conflict,Denied,ReplayBlocked,fingerprint
from flowcraft.applications.office.order_verification import read_csv, read_workbook, totals
from flowcraft.artifacts.word_document import read_word_text
from flowcraft.applications.office.verification import verify_office_output
from flowcraft.artifacts.preview_frames import publish_frame
from flowcraft.records import durable_json
from flowcraft.execution.failures import tagged
from flowcraft.execution.routing import RouteContext,PreferredCapability,TrustedResult,execute_capability
from flowcraft.records import json_digest as digest
from flowcraft.applications.office.capabilities import EXCEL_TABLE_TOOLS, STAGED_OFFICE_TOOLS, WORD_COMPOSE, WORD_MATERIALS

TOOLS={'excel.summarize':('.csv','.xlsx','Microsoft Excel'),
       'excel.orders_summary':('.csv','.xlsx','Microsoft Excel'),
       'excel.export_csv':('.xlsx','.csv','Microsoft Excel'),
       'word.report':('.xlsx','.docx','Microsoft Word'),
       'word.export_pdf':('.docx','.pdf','Microsoft Word'),
       WORD_COMPOSE:('.json','.docx','Microsoft Word'),
       **dict.fromkeys(EXCEL_TABLE_TOOLS, ('.json', '.xlsx', 'Microsoft Excel'))}


def render_artifact(tool,source,output,destination):
    """Explicit artifact summary, never a fabricated Office-window screenshot."""
    from PIL import Image,ImageDraw,ImageFont
    if tool in {'excel.summarize','excel.orders_summary','excel.export_csv'}:
        if tool=='excel.export_csv':
            from flowcraft.applications.office.order_operations import read_summary_csv
            values=dict(read_summary_csv(output))
        elif tool=='excel.orders_summary':
            from flowcraft.applications.office.order_verification import read_workbook_summary
            values=dict(read_workbook_summary(output))
        else:values=totals(read_workbook(output))
        title=('CSV 分类汇总' if tool=='excel.export_csv' else 'Excel 工作簿')+' · 产物预览'
        lines=['category                         total',*[(k+'    '+format(v,'.2f')) for k,v in values.items()],
               'TOTAL    '+format(sum(values.values()),'.2f')]
    elif tool in EXCEL_TABLE_TOOLS:
        from flowcraft.artifacts.tables import read_table
        title='Excel 工作簿 · 产物预览'
        table=read_table(output.read_bytes(), 'xlsx')
        lines=['  '.join(table.columns), *['  '.join('' if value is None else str(value) for value in row)
                                            for row in table.rows[:16]]]
    elif tool in {'word.report', WORD_COMPOSE}:
        title='Word 文档 · 产物预览';lines=read_word_text(output).splitlines()
    elif tool=='word.export_pdf':
        title='PDF 导出来源 · 内容摘要（非 PDF 页面截图）';lines=read_word_text(source).splitlines()
    else:return False
    image=Image.new('RGB',(1000,680),'#ffffff');draw=ImageDraw.Draw(image)
    font_path=Path('C:/Windows/Fonts/msyh.ttc')
    font=ImageFont.truetype(str(font_path),23) if font_path.is_file() else ImageFont.load_default()
    heading=ImageFont.truetype(str(font_path),28) if font_path.is_file() else font
    draw.rectangle((0,0,1000,82),fill='#eff4ff');draw.text((30,22),title,font=heading,fill='#175cd3')
    y=110
    for line in lines[:18]:
        draw.text((32,y),str(line)[:66],font=font,fill='#182230');y+=29
    draw.text((30,625),'从已保存产物读取；应用调用与文件内容均已独立核验。',font=font,fill='#667085')
    image.save(destination)
    return True


class OfficeNodeExecutor:
    def __init__(self,policy,control,run_id,*,event=None,workflow_version=None):
        self.policy,self.control,self.run_id,self.event=policy,control,run_id,event
        self.workflow_version=workflow_version

    def checked_source(self, requested, expected_sha256, field):
        source = self.policy.scoped(requested)
        if not source.is_file():
            raise tagged(Denied('Application source must be a file'),
                         'INPUT_FORMAT' if source.exists() else 'INPUT_MISSING', field=field)
        limit = self.policy.max_bytes
        with source.open('rb') as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise tagged(Denied('Application source exceeds the file bound'), 'INPUT_TOO_LARGE', field=field)
        source_hash = hashlib.sha256(raw).hexdigest()
        if source_hash != expected_sha256:
            raise tagged(Conflict('Application source changed'), 'RESOURCE_CHANGED', field=field)
        return source, raw, source_hash

    def produce(self,node,tool,arguments):
        if tool not in TOOLS:raise Denied('Application capability is not registered')
        source = raw = source_hash = None
        if arguments.get('source') is not None:
            source,raw,source_hash=self.checked_source(arguments['source'],arguments['expected_sha256'],'source')
        elif tool != WORD_COMPOSE:
            raise Denied('Application source is required')
        input_suffix,output_suffix,application=TOOLS[tool]
        directory=self.policy.root/'.flowcraft-artifacts'/self.run_id/node
        output=directory/('output'+output_suffix)
        destination=arguments['target']
        target=self.policy.bound(output) if destination is None else self.policy.scoped(destination)
        secondary = None
        if arguments.get('second_source') is not None:
            secondary = self.checked_source(arguments['second_source'], arguments['second_sha256'], 'second_source')
        sources = {'source': (source, raw, source_hash)} if source is not None else {}
        if secondary is not None:
            sources['second_source'] = secondary
        materials = {}
        if tool == WORD_COMPOSE:
            materials = {name: self.checked_source(arguments[name], arguments[digest], name)
                         for name, digest in WORD_MATERIALS.items() if arguments.get(name) is not None}
            sources.update(materials)
        def check():
            self.control.check()
            for field, (path, _, expected) in sources.items():
                self.checked_source(self.policy.bound(path), expected, field)
        check()
        # Preflight literal/format checks occur before any application is opened.
        if tool=='excel.summarize':read_csv(source)
        elif tool=='excel.orders_summary':
            from flowcraft.applications.office.order_operations import read_orders_csv
            read_orders_csv(source)
        elif tool=='excel.export_csv':read_workbook(source)
        elif tool=='word.report':read_workbook(source)
        elif tool=='word.export_pdf':
            from flowcraft.applications.office.document_operations import validate_pdf_source
            validate_pdf_source(source)
            if target.suffix.casefold() != '.pdf':
                raise tagged(Denied('PDF output must have a .pdf extension'), 'INPUT_FORMAT', field='target')
        elif tool in STAGED_OFFICE_TOOLS:
            if target in {path for path, _, _ in sources.values()} or target.suffix.casefold() != TOOLS[tool][1]:
                raise tagged(Denied('Office output requires a separate file of the declared type'),
                             'INPUT_FORMAT', field='target')
            if tool == WORD_COMPOSE:
                from flowcraft.applications.office.document_operations import prepare_document_request
                raw = prepare_document_request(source, raw, arguments,
                                               materials={name: value[:2] for name, value in materials.items()})
            else:
                from flowcraft.applications.office.table_operations import prepare_table_request
                raw = prepare_table_request(tool, [(path, data) for path, data, _ in sources.values()], arguments)
            if len(raw) > self.policy.max_bytes:
                raise tagged(Denied('Selected content exceeds the private Office input bound'),
                             'INPUT_TOO_LARGE', field='source')
        scoped=self.policy.scoped(directory)
        if scoped!=directory or any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() for p in (directory,*directory.parents)):
            raise Denied('Application artifact directory cannot be redirected')
        state_dir=self.control.directory/'application-actions';state_dir.mkdir(exist_ok=True)
        journal=state_dir/(node+'.json')
        snapshot=directory/('input'+input_suffix)
        binding={'tool':tool,'source':str(source),'source_sha256':source_hash,'target':str(target),'node':node}
        if tool in STAGED_OFFICE_TOOLS:
            material_keys = {*WORD_MATERIALS, *WORD_MATERIALS.values()} if tool == WORD_COMPOSE else set()
            binding['parameters'] = {key: value for key, value in arguments.items()
                                     if key not in {'source', 'expected_sha256', 'target', 'second_source', 'second_sha256'}
                                     and key not in material_keys}
            if materials:
                binding['materials'] = {name: {'path': str(path), 'sha256': sha256}
                                        for name, (path, _, sha256) in materials.items()}
            if secondary is not None:
                binding['second_source'] = str(secondary[0])
                binding['second_source_sha256'] = secondary[2]
        context=RouteContext(self.run_id,node,os.path.normcase(str(target.resolve())),digest(binding),
                             self.control,check=check,event=self.event,workflow_version=self.workflow_version)
        def verify_cache(details):
            if not snapshot.is_file() or snapshot.stat().st_size != len(raw) or snapshot.read_bytes() != raw:
                raise Conflict('Verified application input snapshot was changed')
            if not output.is_file() or fingerprint(output)!=details['sha256']:
                raise Conflict('Verified application artifact was changed')
            verify_office_output(tool,snapshot,output)
            return True
        def routed(producer):
            def execute(_context):
                details=producer()
                return TrustedResult('VERIFIED',details,{'sha256':details['sha256'],'artifact_verified':True})
            # No Excel-write CU host is registered until its input/save path
            # has real compatibility evidence. Trusted hosts can use the same
            # router with ComputerFallback through the public CU API.
            result=execute_capability(context,preferred=PreferredCapability('office_com',True,True,execute),
                                      cu=None,revalidate=verify_cache)
            if result.reused and self.event:
                self.event('execution_route',backend=result.backend,previous_backend=None,reason='verified_cache')
            return result.output
        if journal.exists():
            saved=json.loads(journal.read_text(encoding='utf-8'))
            if saved.get('binding')!=binding:raise Conflict('Application producer differs from its saved intent')
            if saved['state']!='VERIFIED':raise ReplayBlocked('Unconfirmed application producer needs review; no automatic replay')
            def migrate_cache():
                # Older verified producers have no route journal. Recheck their
                # snapshot and semantics before recording a new verified route.
                verify_cache(saved)
                return {**saved['details'],'sha256':saved['sha256'],'size':saved['size']}
            routed(migrate_cache)
            return {'path':str(output),'sha256':saved['sha256'],'size':saved['size']}
        if output.exists() or snapshot.exists():raise ReplayBlocked('Application cache exists without a verified intent')
        directory.mkdir(parents=True,exist_ok=True)
        durable_json(journal,{'state':'IN_FLIGHT','binding':binding})
        try:
            snapshot.write_bytes(raw)
            def progress(step,action):
                check()
                if self.event:self.event('desktop_progress',step=step,total=8,action=action,
                                         application=application,execution='office')
            progress(1,'后台调用 '+application)
            screenshot=directory/'preview.png'
            def produce_application():
                from flowcraft.applications.office.private_worker import run_office_task
                def office_event(kind,**data):
                    if self.event:
                        if kind=='desktop_progress':data={**data,'step':data['step']+1,'total':8}
                        self.event(kind,**data)
                details=run_office_task(tool,snapshot,output,check=check,control=self.control,event=office_event,timeout_s=45)
                progress(7,'核验程序生成的实际文件')
                verify_office_output(tool,snapshot,output)
                return details
            details=routed(produce_application)
            check()
            result={'state':'VERIFIED','binding':binding,'sha256':details['sha256'],'size':details['size'],
                    'application':application,'details':details}
            durable_json(journal,result)
            try:
                if render_artifact(tool,snapshot,output,screenshot):
                    publish_frame(self.control.directory,screenshot,node=node,stage='verified',application=application,
                                  execution='office',kind='artifact')
            except (OSError,ValueError):
                if self.event:self.event('preview_unavailable',application=application)
            progress(8,'运行产物已核验' if destination is None else '产物已核验，等待受控发布')
            if fingerprint(output)!=result['sha256']:raise Conflict('Application output changed before publication')
            return {'path':str(output),'sha256':result['sha256'],'size':result['size']}
        except Exception as error:
            # Preserve a verified cache on a later cancellation/preview issue;
            # otherwise never restart an unknown app-side effect automatically.
            saved=json.loads(journal.read_text(encoding='utf-8'))
            if saved['state']!='VERIFIED':
                durable_json(journal,{'state':'UNKNOWN','binding':binding,'error_type':type(error).__name__})
            raise
