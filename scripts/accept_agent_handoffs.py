"""Offline handoff study. All model decisions are scripted, all files and tool calls are real."""

from __future__ import annotations

import csv
import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

from flowcraft.paths import PROJECT_ROOT
from flowcraft.workflows import runner
from flowcraft.workflows.purpose.definition import validate_purpose_editor

COURSE_TABLE = {
    'columns': ['编号', '课程'],
    'records': [{'编号': 'OS', '课程': '操作系统'}, {'编号': 'DB', '课程': '数据库'}],
}
ASSIGNMENTS = '课号,任务,状态,预计分钟\nOS,调度实验,待提交,35\nDB,查询练习,已提交,60\nOS,读论文,待提交,15\nDB,索引作业,待提交,25\n'
RULES = {'where': [{'column': '状态', 'op': 'eq', 'value': '待提交'}]}
EXPECTED = [['课程', '总分钟'], ['操作系统', '50'], ['数据库', '25']]


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


class OfflineReader:
    settings = SimpleNamespace(api_key='offline', model='scripted-handoff')

    def __init__(self):
        self.requests = []

    def complete_json(self, prompt, *, trailing_prompt, **kwargs):
        # Check that each specialist sees only its assigned material and permitted tools.
        sources = json.loads(prompt)['materials']
        tools = json.loads(trailing_prompt)['tools']
        (name,) = sources
        (tool,) = tools
        self.requests.append(name)
        if name == 'assignments' and tool == 'data.transform' and '操作系统' not in prompt:
            parameters = {'rules': encode(RULES)}
        elif name == 'courses' and tool == 'json.select' and '调度实验' not in prompt:
            parameters = {'selection': ['本学期']}
        else:
            raise ValueError('Unexpected handoff')
        return {
            'decision': {
                'action': 'call',
                'material': name,
                'tool': tool,
                'parameters': parameters,
                'finish': True,
            }
        }, {}


def document(work, *, minutes, delegated=True):
    def write(path, text):
        raw = text.encode('utf8')
        (work / path).write_bytes(raw)
        return {'path': path, 'sha256': sha256(raw).hexdigest()}

    def specialist(name, source, kind, task, tool, parameters):
        if not delegated:
            return {'id': name, 'tool': tool, 'inputs': {'source': source, **parameters}}
        return {
            'id': name,
            'kind': 'content',
            'instruction': task,
            'inputs': {name: {'kind': kind, 'label': source['path'].split('.')[0], 'value': source}},
            'output': {'kind': 'json'},
            'agent': {'tools': [tool], 'initial_tools': [tool], 'max_tool_calls': 1, 'max_model_calls': 1},
        }

    first = write('作业.csv', ASSIGNMENTS)
    second = write('课程.json', encode({'本学期': COURSE_TABLE}))
    rules = {
        'types': {minutes: 'number'},
        'group': {'by': ['课程'], 'measures': [{'operation': 'sum', 'name': '总分钟', 'column': minutes}]},
    }
    nodes = [
        specialist(
            'assignments', first, 'table', '只保留待提交的作业。', 'data.transform', {'rules': encode(RULES)}
        ),
        specialist(
            'courses', second, 'json', '提取本学期的课程目录。', 'json.select', {'selection': encode(['本学期'])}
        ),
        {
            'id': 'combine',
            'tool': 'data.join',
            'name': '关联课程与作业',
            'inputs': {'left_key': '课号', 'right_key': '编号'},
        },
        {
            'id': 'matched',
            'tool': 'json.select',
            'name': '提取已匹配的作业',
            'inputs': {'selection': encode(['joined'])},
        },
        {'id': 'sum', 'tool': 'data.transform', 'name': '按课程汇总用时', 'inputs': {'rules': encode(rules)}},
        {'id': 'export', 'tool': 'data.export_csv', 'name': '导出用时表', 'inputs': {'target': '用时.csv'}},
    ]
    edges = [
        ('assignments', 'combine', 'source'),
        ('courses', 'combine', 'second_source'),
        ('combine', 'matched', 'source'),
        ('matched', 'sum', 'source'),
        ('sum', 'export', 'source'),
    ]
    return validate_purpose_editor(
        {
            'schema_version': 5,
            'name': '待提交作业用时',
            'nodes': nodes,
            'bindings': [
                {'source': {'node': a, 'output': 'path'}, 'target': {'node': b, 'input': port}}
                for a, b, port in edges
            ],
            'deliverables': [{'name': '作业用时', 'source': {'node': 'export', 'output': 'path'}}],
        }
    )


def begin(root, *, minutes, delegated=True):
    work = root / 'project'
    work.mkdir(parents=True)
    doc = document(work, minutes=minutes, delegated=delegated)
    reader = OfflineReader()
    report, folder = runner.run_workflow(
        doc, work, root / 'runs', content_authorized=delegated, content_gateway=reader
    )
    return work, reader, report, folder


def started(folder):
    return [
        event['node']
        for event in map(json.loads, (folder / 'events.jsonl').read_bytes().splitlines())
        if event['kind'] == 'node_started'
    ]


def verify(work, report):
    if report['status'] != 'SUCCEEDED':
        raise RuntimeError('The expected delivery is not available')
    raw = (work / '用时.csv').read_bytes()
    if list(csv.reader(raw.decode('utf-8-sig').splitlines())) != EXPECTED:
        raise ValueError('The delivery contains incorrect courses or minutes')
    digest = sha256(raw).hexdigest()
    if report['outputs']['export']['sha256'] != digest:
        raise ValueError('The delivery differs from the checkpoint')
    return digest


def study(root):
    # Both recovery arms start with this same observed prefix. Only the local
    # branch continues this run. Every reference run uses a new synthetic project.
    work, reader, stopped, folder = begin(root / 'local', minutes='时长')
    decision = stopped.get('plan_decision') or {}
    prefix = started(folder)
    workers = ('assignments', 'courses')
    if (
        stopped['status'] != 'NEEDS_REVIEW'
        or decision.get('options') != ['预计分钟']
        or decision['repair_scope']['retained'] != 4
        or (work / '用时.csv').exists()
        or sorted(reader.requests) != sorted(workers)
        or stopped['runtime']['model_calls'] != 2
    ):
        raise ValueError('Expected a single local decision after two independent material handoffs')
    frozen = {
        step: stopped['outputs'][step]['sha256'] for step in ('assignments', 'courses', 'combine', 'matched')
    }
    resume_reader = OfflineReader()
    done, _ = runner.resume_workflow(
        folder,
        expected_version=stopped['version'],
        expected_checkpoint=stopped['checkpoint_id'],
        expected_plan_revision=decision['revision'],
        plan_choice='预计分钟',
        content_gateway=resume_reader,
    )
    suffix = started(folder)[len(prefix) :]
    expected_hash = verify(work, done)
    if (
        suffix != ['sum', 'export']
        or resume_reader.requests
        or stopped['run_id'] != done['run_id']
        or done['runtime']['model_calls'] != stopped['runtime']['model_calls']
        or any(frozen[step] != done['outputs'][step]['sha256'] for step in frozen)
    ):
        raise ValueError('Completed work was repeated or modified')
    results = {
        'decisions': 'scripted',
        'paid_requests': 0,
        'before_review': {'steps': prefix, 'requests': reader.requests, 'retained': len(frozen)},
        'after_review': {'local': {'steps': suffix, 'requests': resume_reader.requests}},
    }
    for group, delegated in [('fresh_workflow', True), ('fixed_tools', False)]:
        # Give the reference both the correct binding and the tool decisions.
        other, replacement, report, reference = begin(root / group, minutes='预计分钟', delegated=delegated)
        if (
            verify(other, report) != expected_hash
            or report['run_id'] == done['run_id']
            or sorted(replacement.requests) != (sorted(workers) if delegated else [])
        ):
            raise ValueError('The independent reference did not match the repaired result')
        results['after_review'][group] = {'steps': started(reference), 'requests': replacement.requests}
    return {**results, 'identical_csv': True, 'output_sha256': expected_hash}


def main():
    root = PROJECT_ROOT / '.runtime' / 'agent-handoffs' / str(uuid4())
    results = study(root)
    target = root / 'results.json'
    target.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    for name, data in results['after_review'].items():
        print(name, 'steps', len(data['steps']), 'scripted requests', len(data['requests']))
    print(target)


if __name__ == '__main__':
    main()
