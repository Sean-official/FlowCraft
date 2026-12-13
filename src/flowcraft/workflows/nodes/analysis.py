"""Dispatch verified source files to the native analysis and region tools."""
from pathlib import Path
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile

from flowcraft.artifacts.analysis_formats import ANALYSIS_SUFFIXES, OFFICE_REGION_EDITS
from flowcraft.artifacts.content import OutputFormatError
from flowcraft.artifacts.data_reconciliation import join_tables, query_snapshot
from flowcraft.artifacts.document_vision import document_vision
from flowcraft.artifacts.office_regions import edit_document, spreadsheet_region
from flowcraft.artifacts.store import describe_file, read_verified_artifact
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked
from flowcraft.workflows.definition import goal_file_path


def _read(tools, args, key, digest):
    value = describe_file(tools.policy, args[key])
    path = Path(value['path'])
    if value['sha256'] != args[digest]:
        raise tagged(Conflict('The selected input changed before execution'), 'RESOURCE_CHANGED', field=key)
    return path, read_verified_artifact(tools.policy, value)


def run_analysis_node(tools, node, tool, args):
    formats = ANALYSIS_SUFFIXES[tool]
    suffix, = formats['target']
    target = goal_file_path(tools.policy, args['target']) if args['target'] is not None else None
    source_path = tools.policy.scoped(args['source'])
    if source_path.suffix.lower() not in formats['source'] or (target and target.suffix.lower() != suffix):
        raise tagged(Denied('Choose an input and output matching the registered formats'), 'INPUT_FORMAT')
    if target == source_path:
        if tool not in OFFICE_REGION_EDITS:
            raise Conflict('Select an output separate from its input')
        saved = tools.ledger.get_proposal(tools.run_id, node)
        if saved:
            state = tools.ledger.state(saved)['state']
            if state in ('IN_FLIGHT','UNKNOWN'):
                raise ReplayBlocked('An earlier in-place update needs reconciliation')
            if state == 'VERIFIED':
                if saved.target_hash != args['expected_sha256']:
                    raise Conflict('The original editable source differs from the committed proposal')
                staged = tools.policy.root / '.flowcraft-artifacts' / tools.run_id / (node + suffix)
                return tools.publish(node, tool, staged, target, generated_hash=saved.source_hash)
    path, raw = _read(tools, args, 'source', 'expected_sha256')
    options = {'limit':tools.policy.max_bytes, 'check':tools.control.check}
    try:
        if tool == 'data.join':
            second, other = _read(tools, args, 'second_source', 'second_sha256')
            if second.suffix.lower() not in formats['second_source'] or second == target:
                raise Denied('Select a second source table separate from the output')
            result = join_tables(path.suffix.lower(), raw, second.suffix.lower(), other, args, **options)
        elif tool == 'data.chart':
            from flowcraft.artifacts.chart import bar_chart, pie_chart
            if args.get('chart_type') == 'pie':
                result = pie_chart(path.suffix.lower(), raw, args, directory=tools.control.directory, **options)
            else:
                result = bar_chart(path.suffix.lower(), raw, args, **options)
        elif tool == 'pdf.assemble':
            from flowcraft.artifacts.pdf_pages import select_pages
            selected = [(raw, args['pages'])]
            if args.get('second_source') is not None:
                second, other = _read(tools, args, 'second_source', 'second_sha256')
                if second.suffix.lower() != '.pdf' or second == target:
                    raise Denied('Choose a second PDF separate from the publication target')
                selected.append((other, args['second_pages']))
            result = select_pages(selected, **options)
        elif tool == 'data.query':
            if any(Path(str(path) + suffix).exists() for suffix in ('-wal', '-journal')):
                raise Denied('Export a complete SQLite snapshot before querying a live database')
            result = query_snapshot(raw, args['query'], args['parameters'], **options)
        elif tool in ('pdf.render_page', 'ocr.read'):
            result = document_vision(tool, raw, args, directory=tools.control.directory, **options)
        elif tool.startswith('xlsx.'):
            result = spreadsheet_region(tool, raw, args, **options)
        else:
            result = edit_document(raw, args, **options)
    except Denied as error:
        if getattr(error, 'user_failure_code', None) is None:
            tagged(error, 'DOCUMENT_INPUT_INVALID' if tool.startswith(('docx.', 'pdf.', 'ocr.')) else 'DATA_INPUT_INVALID',
                   field='source')
        raise
    except (ValueError, KeyError, IndexError, BadZipFile, ExpatError, OutputFormatError, OverflowError) as error:
        raise tagged(Denied('The selected document, range or operation parameters are not valid'),
                     'DATA_INPUT_INVALID', field='source') from error
    tools.control.check()
    generated = tools.prepared_bytes(node, result, suffix)
    if target is None:
        return generated
    def verify_destination():
        if goal_file_path(tools.policy, args['target']) != target:
            raise Conflict('The selected destination changed before publication')
    return tools.publish(node, tool, generated['path'], target, args, generated_hash=generated['sha256'],
                         verify=verify_destination)
