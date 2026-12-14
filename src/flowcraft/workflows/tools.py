"""Bounded task capabilities; every publication uses the common write ledger."""
import hashlib
from io import BytesIO
import json
import os
import re
import time
from pathlib import Path
import zipfile

from flowcraft.artifacts.store import describe_file
from flowcraft.artifacts.documents import DOCUMENT_FORMATS
from flowcraft.artifacts.analysis_formats import ANALYSIS_SUFFIXES
from flowcraft.artifacts.data_transform import DATA_TOOLS
from flowcraft.artifacts.json_selection import JSON_SELECT, parse_selection, select_json
from flowcraft.applications.office.capabilities import WORD_COMPOSE, WORD_MATERIALS
from flowcraft.execution.file_policy import Conflict, Denied, fingerprint
from flowcraft.execution.file_publication import GuardedCopyExecutor
from flowcraft.workflows.definition import BACKGROUND_ARTIFACT, BROWSER_CU_TOOLS, CONTENT_PROCESS, IMAGE_TOOLS, PUBLIC_WEB_TOOLS, TOOLS
from flowcraft.execution.failures import tagged
from flowcraft.workspace.listing import find_workspace_file


# Bump the version when a producer's input interpretation or managed output changes.
_REUSABLE_TRANSFORMS = {'data.transform', 'data.export_csv', 'data.export_xlsx', JSON_SELECT, *DOCUMENT_FORMATS}
MANAGED_RESULT_VERSIONS = {'file.copy': 1, 'text.write': 1, 'text.index': 1, 'archive.create': 1,
                           **dict.fromkeys(IMAGE_TOOLS | _REUSABLE_TRANSFORMS, 1)}


class TaskTools:
    def __init__(self, policy, ledger, control, run_id, *, gateway=None, event=None, background_factory=None,
                 workflow_version=None, browser_authorized=False, content_authorized=False, content_gateway=None,
                 register_cache=None, browser_collection=None, material_cache=None, browser_site=None,
                 artifact_revision=None):
        self.policy,self.ledger,self.control,self.run_id = policy,ledger,control,run_id
        self.gateway,self.event,self.background_factory = gateway,event,background_factory
        self.workflow_version=workflow_version
        self.browser_authorized=browser_authorized
        self.browser_collection=browser_collection
        self.browser_site=browser_site
        self.content_authorized=content_authorized
        self.content_gateway=content_gateway
        self.material_cache = material_cache
        self.register_cache=register_cache
        self.artifact_revision = artifact_revision

    def prepared_bytes(self, node, content, suffix='.bin'):
        if len(content)>self.policy.max_bytes:
            raise Denied('Generated artifact exceeds the file limit')
        intended = self.policy.root/'.flowcraft-artifacts'/self.run_id
        directory=self.policy.scoped(intended)
        if directory!=intended or any(p.is_symlink() or getattr(p,'is_junction',lambda:False)()
                                      for p in (intended,intended.parent)):
            raise Denied('Internal artifact directory cannot be a symbolic link')
        directory.mkdir(parents=True,exist_ok=True)
        # A recomputation must never overwrite the evidence of an older checkpoint.
        revision = f'-r{self.artifact_revision}' if self.artifact_revision else ''
        path = self.policy.bound(directory/(node+revision+suffix))
        if path.exists():
            if path.read_bytes()!=content:
                raise Conflict('Prepared artifact differs from the saved node result')
        else:
            with path.open('xb') as file:
                file.write(content);file.flush();os.fsync(file.fileno())
        value = describe_file(self.policy,path,bound=True)
        if self.register_cache:
            self.register_cache(value)
        return value

    def source(self, arguments):
        value = describe_file(self.policy,arguments['source'])
        if value['sha256']!=arguments['expected_sha256']:
            raise Conflict('Input changed since its upstream inspection')
        return Path(value['path'])

    def reusable_result_key(self, tool, arguments):
        version = MANAGED_RESULT_VERSIONS.get(tool)
        if version is None or arguments['target'] is not None:
            return None, None
        source = None
        if tool == 'text.write':
            inputs = {'body': arguments['body']}
        else:
            source = self.source(arguments)
            inputs = {'sha256': arguments['expected_sha256']}
            if tool == 'file.copy':
                inputs['suffix'] = source.suffix.casefold()
            elif tool == 'archive.create':
                inputs['member'] = source.name
            elif tool in IMAGE_TOOLS or tool in _REUSABLE_TRANSFORMS:
                if tool in _REUSABLE_TRANSFORMS:
                    inputs['source_suffix'] = source.suffix.casefold()
                    if tool in DOCUMENT_FORMATS and source.suffix.casefold() == '.pdf':
                        from pypdf import __version__ as pdf_reader_version
                        inputs['pdf_reader'] = pdf_reader_version
                inputs.update({name: value for name, value in arguments.items()
                               if name not in {'source', 'target', 'expected_sha256'}})
        identity = json.dumps([tool, version, inputs], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(identity.encode('utf-8')).hexdigest(), source

    def publish(self, node, tool, source, target,inputs=None,generated_hash=None, *, verify=None):
        def check():
            self.control.check()
            if verify is not None:
                verify()
            if inputs is not None:
                if inputs.get('source') is not None:
                    self.source(inputs)
                if inputs.get('second_source') is not None:
                    self.source({'source': inputs['second_source'], 'expected_sha256': inputs['second_sha256']})
                if tool == WORD_COMPOSE:
                    for field, digest in WORD_MATERIALS.items():
                        if inputs.get(field) is not None:
                            self.source({'source': inputs[field], 'expected_sha256': inputs[digest]})
            if tool == BACKGROUND_ARTIFACT and self.policy.scoped(inputs['target']) != self.policy.bound(target):
                raise Conflict('Artifact publication target changed during execution')
        check()
        p = self.ledger.get_proposal(self.run_id,node)
        if p is None:
            p = self.policy.prepare(self.run_id,node,source,target,capability=tool)
        if (p.capability!=tool or p.source!=str(self.policy.scoped(source))
                or p.target!=str(self.policy.scoped(target))):
            raise Conflict('Saved action differs from the immutable node parameters')
        if generated_hash is not None and p.source_hash!=generated_hash:
            raise Conflict('Generated application artifact differs from the verified producer result')
        self.ledger.prepare(p)
        self.control.register_publication(p)
        decision = self.ledger.latest_decision(p)
        if decision is not None and not decision['allowed']:
            raise Denied('Operator rejected this action')
        approval = decision['id'] if decision is not None and decision['allowed'] and decision['expires']>time.time() else None
        backend = None
        if tool=='app.save_text':
            self.control.require_background()
            from flowcraft.applications.notepad.private_worker import IsolatedNotepadSaveBackend
            factory = self.background_factory or IsolatedNotepadSaveBackend
            backend = factory(self.policy.root,check=check,event=self.event)
            backend.runtime = self.control
        result = GuardedCopyExecutor(self.policy,self.ledger,backend=backend,check=check).execute(
            p,approval_id=approval,timeout_s=60 if tool=='app.save_text' else 20)
        value = describe_file(self.policy,p.target)
        if self.event:
            self.event('artifact_published',backend=result['backend'],capability=tool,
                       desktop_progress_session=result.get('desktop_progress_session'))
        return value

    def execute(self, node, tool, arguments, *, artifact_task=None, verified_source=None):
        self.control.action(node)
        if tool == CONTENT_PROCESS:
            if arguments.get('agent') is not None:
                from flowcraft.workflows.nodes.material_agent import run_material_agent_node
                return run_material_agent_node(self, node, arguments)
            from flowcraft.workflows.nodes.content import run_content_node
            return run_content_node(self, node, arguments)
        if tool == BACKGROUND_ARTIFACT and artifact_task is not None:
            from flowcraft.workflows.nodes.computer_artifact import run_computer_artifact_node
            target = self.policy.scoped(arguments['target']) if arguments['target'] is not None else None
            generated = run_computer_artifact_node(self, node, arguments, target, artifact_task)
            if target is None:
                return generated
            return self.publish(node, tool, generated['path'], target, arguments,
                                generated_hash=generated['sha256'])
        if tool not in TOOLS:
            raise Denied('Unknown capability')
        if tool in {'media.clip_audio','media.clip_video','media.extract_frame','media.transcribe','code.diff','code.check'}:
            from flowcraft.workflows.nodes.media_and_code import run_media_code_node
            return run_media_code_node(self,node,tool,arguments)
        if tool == 'sandbox.compute':
            from flowcraft.artifacts.store import read_verified_artifact
            from flowcraft.execution.isolated_compute import compute
            from flowcraft.workflows.definition import goal_file_path
            source = self.source(arguments)
            reference = {'path':str(source), 'size':source.stat().st_size, 'sha256':arguments['expected_sha256']}
            raw = read_verified_artifact(self.policy, reference)
            data = compute(raw, arguments['program'], limit=self.policy.max_bytes, check=self.control.check)
            output = self.prepared_bytes(node, data, '.json')
            if self.event:
                self.event('isolated_calculation', backend='bubblewrap', program_sha256=hashlib.sha256(
                    arguments['program'].encode()).hexdigest(), output_sha256=output['sha256'])
            if arguments['target'] is None:
                return output
            target = goal_file_path(self.policy, arguments['target'])
            return self.publish(node, tool, output['path'], target, arguments, generated_hash=output['sha256'])
        from flowcraft.execution.inspection_commands import INSPECTION_COMMANDS
        if tool in INSPECTION_COMMANDS or tool in {'text.search', 'artifact.read_slice', 'file.move'}:
            from flowcraft.workflows.nodes.native_file import run_native_file_node
            return run_native_file_node(self, node, tool, arguments)
        if tool in PUBLIC_WEB_TOOLS:
            if self.browser_authorized is not True:
                raise tagged(Denied('This run has no public webpage authorization'), 'PUBLIC_WEB_AUTHORIZATION')
            if tool in BROWSER_CU_TOOLS:
                from flowcraft.workflows.web_collection import collect_web
                return collect_web(self, node, tool, arguments)
            from flowcraft.workflows.nodes.browser import run_browser_node
            return run_browser_node(self, node, arguments, tool=tool)
        if tool == 'file.find':
            selected = find_workspace_file(self.policy, arguments['directory'], arguments['pattern'],
                                           check=self.control.check)
            return describe_file(self.policy, selected, bound=True)
        if tool == 'file.collect':
            from flowcraft.artifacts.collections import collect_files
            group = collect_files(self.policy, arguments['directory'], arguments['pattern'], arguments['limit'],
                                  check=self.control.check)
            generated = self.prepared_bytes(node, group.model_dump_json().encode('utf-8'), '.json')
            return (generated if arguments['target'] is None else self.publish(
                node, tool, generated['path'], arguments['target'], generated_hash=generated['sha256']))
        if tool == 'archive.pack':
            from flowcraft.artifacts.collections import collection_members, pack_files
            source = self.source(arguments)
            with source.open('rb') as stream:
                raw = stream.read(self.policy.max_bytes + 1)
            if len(raw) > self.policy.max_bytes or hashlib.sha256(raw).hexdigest() != arguments['expected_sha256']:
                raise Conflict('The collection manifest changed')
            options = {'allow_partial': arguments['allow_partial'] == 'yes', 'check': self.control.check}
            generated = self.prepared_bytes(node, pack_files(self.policy, raw, **options), '.zip')
            if arguments['target'] is None:
                return generated

            def verify_members():
                for _ in collection_members(self.policy, raw, **options):
                    pass

            return self.publish(node, tool, generated['path'], arguments['target'], arguments,
                                generated_hash=generated['sha256'], verify=verify_members)
        if tool in {'archive.inspect', 'archive.list', 'archive.extract'}:
            from flowcraft.workflows.nodes.archive import run_archive_node
            return run_archive_node(self, node, tool, arguments)
        if tool in {'file.inspect','file.verify','text.read'}:
            value = describe_file(self.policy,arguments['path'])
            if (expected := arguments.get('expected_sha256')) is not None and value['sha256'] != expected:
                raise tagged(Conflict('Input changed since it was selected'), 'RESOURCE_CHANGED', field='path')
            if tool=='text.read':
                text = Path(value['path']).read_bytes().decode('utf-8')
                if '\0' in text:
                    raise Denied('Text contains a NUL')
            return value
        if tool=='file.copy':
            source = verified_source if verified_source is not None else self.source(arguments)
            if arguments['target'] is None:
                with source.open('rb') as stream:
                    raw = stream.read(self.policy.max_bytes + 1)
                if len(raw) > self.policy.max_bytes or hashlib.sha256(raw).hexdigest() != arguments['expected_sha256']:
                    raise Conflict('Input changed while it was being copied')
                self.control.check()
                suffix = source.suffix.casefold()
                return self.prepared_bytes(node, raw, suffix if re.fullmatch(r'\.[a-z0-9]{1,12}', suffix) else '.bin')
            return self.publish(node,tool,source,arguments['target'],arguments)
        if tool == 'text.write':
            generated = self.prepared_bytes(node, arguments['body'].encode('utf-8'), '.txt')
            if arguments['target'] is None:
                return generated
            return self.publish(node, tool, generated['path'], arguments['target'],
                                generated_hash=generated['sha256'])
        if tool in {'text.edit', 'text.edit_preview'}:
            from flowcraft.workflows.nodes.text import run_text_node
            return run_text_node(self, node, arguments, preview=tool == 'text.edit_preview')
        if tool in {'calendar.query','calendar.draft','calendar.submit'}:
            from flowcraft.workflows.nodes.calendar import run_calendar_node
            return run_calendar_node(self, node, tool, arguments)
        if tool in ANALYSIS_SUFFIXES:
            from flowcraft.workflows.nodes.analysis import run_analysis_node
            return run_analysis_node(self, node, tool, arguments)
        if tool in DATA_TOOLS:
            from flowcraft.workflows.nodes.data import run_data_node
            return run_data_node(self, node, tool, arguments, verified_source=verified_source)
        if tool == JSON_SELECT:
            source = verified_source if verified_source is not None else self.source(arguments)
            with source.open('rb') as stream:
                raw = stream.read(self.policy.max_bytes + 1)
            if len(raw) > self.policy.max_bytes or hashlib.sha256(raw).hexdigest() != arguments['expected_sha256']:
                raise Conflict('JSON material changed before selection')
            generated = self.prepared_bytes(node, select_json(raw, parse_selection(arguments['selection']),
                max_bytes=self.policy.max_bytes, check=self.control.check), '.json')
            target = arguments['target']
            return generated if target is None else self.publish(
                node, tool, generated['path'], target, arguments, generated_hash=generated['sha256'])
        if tool in DOCUMENT_FORMATS:
            from flowcraft.artifacts.documents import extract_document
            source = verified_source if verified_source is not None else self.source(arguments)
            with source.open('rb') as stream:
                raw = stream.read(self.policy.max_bytes + 1)
            if len(raw) > self.policy.max_bytes:
                raise tagged(Denied('Document exceeds the workspace file bound'), 'INPUT_TOO_LARGE', field='source')
            if hashlib.sha256(raw).hexdigest() != arguments['expected_sha256']:
                raise tagged(Conflict('Document changed while it was being read'), 'RESOURCE_CHANGED', field='source')
            suffix = DOCUMENT_FORMATS[tool]
            target = arguments['target']
            if target is not None:
                target = self.policy.scoped(target)
                if target == source or target.suffix.casefold() != suffix:
                    raise tagged(Denied('Document extraction needs a separate output of the declared type'),
                                 'DOCUMENT_INPUT_INVALID', field='target')
            content = extract_document(source.suffix.casefold(), raw, structured=suffix == '.json',
                                       check=self.control.check)
            self.control.check()
            generated = self.prepared_bytes(node, content, suffix)
            if target is None:
                return generated
            return self.publish(node, tool, generated['path'], target, arguments, generated_hash=generated['sha256'])
        if tool in IMAGE_TOOLS:
            from flowcraft.artifacts.image_operations import transform_image
            from flowcraft.artifacts.content import OutputFormatError
            source = verified_source if verified_source is not None else self.source(arguments)
            with source.open('rb') as stream:
                raw = stream.read(self.policy.max_bytes + 1)
            if len(raw) > self.policy.max_bytes or hashlib.sha256(raw).hexdigest() != arguments['expected_sha256']:
                raise Conflict('The image changed while it was being read')
            try:
                output = transform_image(raw, tool.removeprefix('image.'), arguments)
            except OutputFormatError as error:
                raise tagged(Denied(str(error)), 'IMAGE_INPUT_INVALID', field='source') from None
            generated = self.prepared_bytes(node, output, '.' + arguments['format'])
            return (generated if arguments['target'] is None else self.publish(
                node, tool, generated['path'], arguments['target'], arguments, generated_hash=generated['sha256']))
        if TOOLS[tool].effect == 'office':
            from flowcraft.workflows.nodes.office import OfficeNodeExecutor
            generated=OfficeNodeExecutor(self.policy,self.control,self.run_id,event=self.event,
                                       workflow_version=self.workflow_version).produce(node,tool,arguments)
            if self.register_cache:
                self.register_cache(generated)
            if arguments['target'] is None:
                return generated
            return self.publish(node,tool,generated['path'],arguments['target'],arguments,generated_hash=generated['sha256'])
        if tool=='fs.list':
            directory = self.policy.scoped(arguments['path'])
            if not directory.is_dir() or directory.is_symlink():
                raise Denied('Directory is missing or not a regular task directory')
            entries = sorted((p for p in directory.iterdir() if not p.name.startswith('.')),key=lambda p:p.name)
            if len(entries)>32:
                raise Denied('Directory exceeds 32 entries')
            rows,total = [],0
            for entry in entries:
                if entry.is_symlink() or not entry.is_file() or len(entry.name)>120:
                    raise Denied('Only bounded regular files are accepted')
                info = describe_file(self.policy,entry);total += info['size']
                if total>self.policy.max_bytes:
                    raise Denied('Directory total exceeds the byte limit')
                rows.append({'name':entry.name,'bytes':info['size'],'sha256':info['sha256']})
            value = self.prepared_bytes(node,json.dumps(rows,ensure_ascii=False,sort_keys=True).encode(),
                                        '.json' if arguments['target'] is None else '.bin')
        elif tool=='archive.verify':
            source = self.source(arguments)
            value = describe_file(self.policy,arguments['path'])
            if (expected := arguments.get('archive_sha256')) is not None and value['sha256'] != expected:
                raise tagged(Conflict('Archive changed since it was selected'), 'RESOURCE_CHANGED', field='path')
            with zipfile.ZipFile(value['path']) as archive:
                names = archive.namelist()
                if names!=[source.name] or archive.getinfo(source.name).file_size>self.policy.max_bytes:
                    raise Conflict('Archive members differ from the expected bounded source')
                if hashlib.sha256(archive.read(source.name)).hexdigest()!=arguments['expected_sha256']:
                    raise Conflict('Archive member content differs from the inspected source')
            return value
        else:
            source = verified_source if verified_source is not None else self.source(arguments)
            raw=source.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=arguments['expected_sha256']:
                raise Conflict('Input changed while it was being read')
            if tool=='app.save_text':
                text=raw.decode('utf-8-sig').replace('\r\n','\n').replace('\r','\n')
                if any(ord(c)<32 and c not in '\n\t' for c in text) or len(text.encode('utf-8'))>8192:
                    raise Denied('Application text exceeds the canonical UTF-8 limit')
                normalized=self.prepared_bytes(node+'-text',text.encode('utf-8'))
                return self.publish(node,tool,normalized['path'],arguments['target'],arguments)
            if tool=='text.index':
                rows = json.loads(raw.decode('utf-8'))
                if not isinstance(rows,list) or len(rows)>32:
                    raise Denied('Index input must be a bounded manifest')
                lines = ['name\tbytes\tsha256']
                for row in rows:
                    if (set(row)!={'name','bytes','sha256'} or type(row['bytes']) is not int
                            or not 0<=row['bytes']<=self.policy.max_bytes or not isinstance(row['name'],str)
                            or any(c in row['name'] for c in '\t\r\n/\\')
                            or len(row['sha256'])!=64 or any(c not in '0123456789abcdef' for c in row['sha256'])):
                        raise Denied('Index manifest contains invalid fields')
                    lines.append(f"{row['name']}\t{row['bytes']}\t{row['sha256']}")
                value = self.prepared_bytes(node,('\n'.join(lines)+'\n').encode('utf-8'),
                                            '.txt' if arguments['target'] is None else '.bin')
            elif tool=='archive.create':
                if source.name.startswith('.') or source.name in {'..','.'}:
                    raise Denied('Archive member name is not accepted')
                buffer = BytesIO()
                with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED) as archive:
                    info = zipfile.ZipInfo(source.name,date_time=(1980,1,1,0,0,0))
                    info.compress_type=zipfile.ZIP_DEFLATED
                    archive.writestr(info,raw)
                value = self.prepared_bytes(node,buffer.getvalue(), '.zip' if arguments['target'] is None else '.bin')
            elif tool == 'text.summarize':
                raise Denied('Legacy summaries are unavailable. Use an authorized content step.')
            else:
                raise Denied('Capability has no registered implementation')
        if arguments['target'] is None:
            return value
        return self.publish(node,tool,value['path'],arguments['target'],arguments)
