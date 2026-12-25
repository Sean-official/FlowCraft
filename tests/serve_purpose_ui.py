"""Serve the v5 workbench with temporary files and simulated planning and desktop I/O."""
import json
import uuid
from pathlib import Path
from time import monotonic, sleep
from zipfile import ZipFile
from shutil import copytree
from unittest.mock import patch

import httpx
import uvicorn

from flowcraft.computer import task_service
from flowcraft.computer.application_binding import ApplicationBinding
from flowcraft.computer.artifact_handoff import ArtifactApplication, artifact_exchange, parent_runtime
from flowcraft.computer.task import BackgroundTask
from flowcraft.models.gateway import ModelSettings, OpenAIGateway
from flowcraft.web.server import create_app
from flowcraft.workflows.purpose.computer_steps import ComputerCapability
from flowcraft.workflows.purpose.definition import PurposeWorkflowSpec
from flowcraft.workflows.tools import TaskTools
from openai_fixtures import completed_content
from page_fixture import catalog_fixture


CAPABILITY = 'simulated_roster_console'
TASK = '将轮值安排导入排班台并保存交接回执'
RECEIPT_HEADER = '已导入排班台\n'.encode()
MINIMAL_PURPOSE = '写一份道具交接说明'
WEB_RESEARCH_PURPOSE = '浏览 https://example.org/ 和 https://example.org/products 并留下产品页快照'
MATERIAL_AGENT_TASK = '保留待检修的记录，输出列和记录。'

execute_tool = TaskTools.execute


def hold_pause_test_step(self, node, tool, arguments, **kwargs):
    if node == 'pause_gate' and tool == 'text.read':
        source = self.policy.scoped(arguments['path'])
        if source.name.startswith('pause-gate-') and source.suffix == '.txt':
            release = source.with_suffix('.release')
            deadline = monotonic() + 20
            while not release.is_file():
                if monotonic() >= deadline:
                    raise TimeoutError('The pause test did not release the local step in time')
                sleep(0.025)
    return execute_tool(self, node, tool, arguments, **kwargs)


def output(node, name='path'):
    return {'node': node, 'output': name}


def binding(node, target, name):
    return {'source': output(node), 'target': {'node': target, 'input': name}}


def publish_schedule(node, path, body):
    return {'id': node, 'tool': 'text.write', 'inputs': {'body': body, 'target': path}}


def load_schedule(node, path):
    return {'id': node, 'kind': 'computer', 'capability': CAPABILITY, 'task': TASK,
            'inputs': {'target': path}, 'output': {'kind': 'text', 'format': 'txt'}}


def roster_task(task):
    if task == TASK:
        return BackgroundTask.model_validate({
            'steps': [{'action': 'click', 'target': {'role': 'button', 'label': '导入轮值'}}],
            'expect': [{'target': {'role': 'text', 'label': '已导入'}, 'present': True}],
        })


def simulate_roster_supervisor(path, sha, provider, *, run_id, parent_control, handoff):
    request = {'artifact_handoff': handoff, 'parent_directory': str(parent_control.directory),
               'task_sha256': sha, 'provider': provider}
    (path.parent / 'request.json').write_text(json.dumps(request), encoding='utf-8')
    parent_runtime(request, path.parent).action('test:simulated-roster-import')
    assert BackgroundTask.model_validate_json(path.read_bytes()) == roster_task(TASK)
    exchange = artifact_exchange(path.parent)
    exchange.output.write_bytes(RECEIPT_HEADER + exchange.source.read_bytes())
    report = {'run_id': run_id, 'passed': True, 'cleanup': {'confirmed': True}, 'desktop_released': True,
              'worker_released': True, 'state': 'SUCCEEDED', 'session_ledger': {'state': 'CLEAR'},
              'task': {'state': 'SUCCEEDED', 'fixture': 'simulated-roster-console'}}
    (path.parent / 'report.json').write_text(json.dumps(report), encoding='utf-8')
    return report


def read_subflow(node):
    return {'nodes': [{'id': 'materials', 'tool': 'text.read', 'inputs': {}},
                      {'id': node, 'tool': 'text.read', 'inputs': {'path': 'source.txt'}}], 'bindings': [],
            'order': [{'source': 'materials', 'target': node}],
            'input_map': [{'port': 'document', 'node': 'materials', 'input': 'path'}],
            'output_map': {'report': output(node)}, 'evidence': {'complete': output(node)}}


class SimulatedPurposeGateway:
    def complete_json(self, prompt, **kwargs):
        request = json.loads(prompt)
        if request.get('operation') == 'data.transform' and request['instruction'] == '只统计已发货的订单':
            condition = {'column': '发货状态', 'op': 'eq', 'value': '已发货'}
            return {'changes': [{'field': 'add_filter', 'value': json.dumps(condition, ensure_ascii=False)}]}, {
                'provider': 'test-simulation',
            }
        if 'purpose' not in request:
            if request['instruction'].startswith('提取学期目录.json 的本期记录'):
                save = '单独保存为' in request['instruction']
                target = '核对后课表.csv' if not save else '保留明细课表.csv'
                intermediate = '本期记录.json' if save else '本期记录（供核对）'
                selection = {'selection': '["本期"]', **({'target': intermediate} if save else {})}
                return {'workflow': {
                    'schema_version': 5, 'name': '课程安排', 'nodes': [
                        {'id': 'find', 'tool': 'file.find', 'inputs': {'directory': '', 'pattern': '学期目录.json'}},
                        {'id': 'extract', 'tool': 'json.select', 'inputs': selection},
                        {'id': 'publish', 'tool': 'data.export_csv', 'inputs': {'target': target}},
                    ], 'bindings': [binding('find', 'extract', 'source'), binding('extract', 'publish', 'source')],
                    'deliverables': [{'name': intermediate, 'source': output('extract')},
                                     {'name': target, 'source': output('publish')}],
                }}, {'provider': 'test-simulation'}
            if request['instruction'] == '从测验.csv 筛选状态为有效的测验，按班级统计平均分和最高分，先让我核对汇总结果，再导出成绩汇总.csv':
                def transform(step, rules):
                    return {'id': step, 'tool': 'data.transform', 'inputs': {'rules': json.dumps(rules, ensure_ascii=False)}}

                return {'workflow': {
                    'schema_version': 5, 'name': '班级成绩统计', 'nodes': [
                        {'id': 'read', 'tool': 'file.find', 'inputs': {'directory': '', 'pattern': '测验.csv'}},
                        transform('filter', {'where': [{'column': '状态', 'op': 'eq', 'value': '有效'}]}),
                        transform('group', {'types': {'分数': 'number'}, 'group': {'by': ['班级'], 'measures': [
                            {'operation': 'avg', 'column': '分数', 'name': '平均分'},
                            {'operation': 'max', 'column': '分数', 'name': '最高分'},
                        ]}}),
                        {'id': 'export', 'tool': 'data.export_csv', 'inputs': {'target': '成绩汇总.csv'}},
                    ],
                    'bindings': [binding('read', 'filter', 'source'), binding('filter', 'group', 'source'),
                                 binding('group', 'export', 'source')],
                    'deliverables': [{'name': '班级成绩汇总', 'source': output('export')}],
                }}, {'provider': 'test-simulation'}
            if request['instruction'] == '只把已收到写入 receipt.txt':
                return {'workflow': {'schema_version': 5, 'name': '收据', 'nodes': [
                    {'id': 'write', 'tool': 'text.write', 'inputs': {'body': '已收到', 'target': 'receipt.txt'}},
                    {'id': 'extra', 'kind': 'content', 'instruction': '总结收据', 'inputs': {'source': {'kind': 'text'}},
                     'output': {'kind': 'text'}}],
                    'bindings': [{'source': {'node': 'write', 'output': 'path'}, 'target': {'node': 'extra', 'input': 'source'}}],
                    'deliverables': [{'name': '收据', 'source': {'node': 'write', 'output': 'path'}}]}}, {'provider': 'test-simulation'}
            if request['instruction'] == '读取网页并交付 Excel':
                return {'workflow': {'schema_version': 5, 'name': '网页资料', 'nodes': [
                    {'id': 'export', 'kind': 'purpose', 'name': '交付网页资料', 'purpose': '读取网页并交付 Excel'},
                ]}}, {'provider': 'test-simulation'}
            assert request['instruction'] == MINIMAL_PURPOSE
            return {'workflow': {'schema_version': 5, 'name': '道具交接', 'nodes': [
                {'id': 'compose', 'tool': 'text.write', 'inputs': {'body': '交接道具由接班人逐项清点。\n'}},
            ], 'deliverables': [{'name': '交接说明', 'source': output('compose')}]}}, {'provider': 'test-simulation'}
        if request['purpose'] == MINIMAL_PURPOSE:
            assert request['inputs'] == request['outputs'] == request['completion'] == {}
            return {'outputs': {'notice': {'kind': 'text', 'label': '交接说明'}},
                    'subflow': {'nodes': [{'id': 'compose', 'tool': 'text.write',
                                          'inputs': {'body': '交接道具由接班人逐项清点。\n'}}],
                                'output_map': {'notice': output('compose')}}}, {'provider': 'test-simulation'}
        if request['purpose'] == WEB_RESEARCH_PURPOSE:
            return {'subflow': {
                'nodes': [
                    {'id': 'home', 'tool': 'browser.browse', 'inputs': {'url': 'https://example.org/'}},
                    {'id': 'products', 'tool': 'browser.browse', 'inputs': {'url': 'https://example.org/products'}},
                ],
                'order': [{'source': 'home', 'target': 'products'}],
                'output_map': {'snapshot': output('products')},
            }}, {'provider': 'test-simulation'}
        if set(request['outputs']) == {'receipt'}:
            assert request['name'] == '交接调度岗轮值'
            assert request['available']['tools']['text.write']['outputs'] == {'path': 'path'}
            console, = request['availability']['computer']
            assert console['id'] == CAPABILITY
            assert console['inputs'] == {'source': 'path', 'target': 'path'}
            assert console['outputs'] == {'path': 'path'}
            receipt = output('load')
            return {'subflow': {
                'nodes': [{'id': 'export', 'tool': 'text.write', 'inputs': {'body': '调度岗 11:00–19:00 · 阿辰\n'}},
                          load_schedule('load', 'dispatch-receipt.txt')],
                'bindings': [binding('export', 'load', 'source')], 'order': [], 'input_map': [],
                'output_map': {'receipt': receipt}, 'evidence': {'complete': receipt},
            }}, {'provider': 'test-simulation'}
        assert set(request['inputs']) == {'document'} and set(request['outputs']) == {'report'}
        subflow = read_subflow('candidate_read')
        subflow['nodes'][1]['inputs'] = {}
        subflow['order'] = []
        subflow['bindings'] = [binding('materials', 'candidate_read', 'path')]
        return {'subflow': subflow}, {'provider': 'test-simulation'}


def simulated_content_request(request):
    payload = json.loads(request.content)
    materials, task = [json.loads(item['text']) for item in payload['input'][1]['content']]
    if 'candidates' in materials:
        if task['kind'] == 'selection':
            assert '排除已归档的课程' in task['instruction']
            assert materials == {'candidates': {'1': '归档课程', '2': '在读课程'}}
        else:
            assert task['instruction'] == '筛选待提交的作业'
            assert materials == {'candidates': {'1': '交付进度', '2': '审核意见'}}
        return completed_content({'choice': '2'}, tokens={'total_tokens': 120}, model='simulated-purpose-content')
    assert task['instruction'] == MATERIAL_AGENT_TASK
    assert list(task['tools']) == ['data.transform']
    name, = materials['materials']
    assert materials['materials'][name]['content']['columns'] == ['item', 'status']
    return completed_content({'decision': {'action': 'call', 'tool': 'data.transform', 'material': name,
        'parameters': {'rules': json.dumps({'where': [{'column': 'status', 'op': 'eq', 'value': 'open'}]}),
                       'selection': None, 'record_mapping': None}, 'finish': True}},
        tokens={'total_tokens': 180}, model='simulated-purpose-content')


def write_workflow(workspace, name, nodes, *, positions, bindings=(), order=(), deliverables=()):
    workflow = PurposeWorkflowSpec.model_validate({'schema_version': 5, 'name': name, 'nodes': nodes,
                                                    'bindings': bindings, 'order': order, 'deliverables': deliverables})
    filename = f'{name}.workflow.json'
    document = {'filename': filename, 'workflow': workflow.model_dump(mode='json'),
                'layout': {'positions': positions, 'viewport': None}}
    (workspace / filename).write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    repo = Path(__file__).resolve().parents[1]
    root = repo / '.runtime/purpose-ui-e2e' / str(uuid.uuid4())
    workspace = root / 'workspace'
    workspace.mkdir(parents=True)
    with ZipFile(workspace / 'member-source.zip', 'w') as package:
        package.writestr('archive/metrics.csv', 'ID,Count\nwrong,0\n')
        package.writestr('current/metrics.csv', 'ID,Count\n007,2\n')
    copytree(repo / 'frontend/dist', root / 'frontend/dist')
    (workspace / 'source.txt').write_text('初始资料\n', encoding='utf-8', newline='\n')
    (workspace / 'replacement.txt').write_text('更新资料\n', encoding='utf-8', newline='\n')

    positions = {'read': {'x': 85, 'y': 65}, 'copy': {'x': 450, 'y': 85}}
    write_workflow(workspace, '端口连线', [
        {'id': 'read', 'tool': 'text.read', 'inputs': {'path': 'source.txt'}},
        {'id': 'copy', 'tool': 'file.copy', 'inputs': {'target': 'handoff.txt'}},
    ], positions=positions, deliverables=[{'name': '副本', 'source': output('copy')}])

    write_workflow(workspace, '工作区文件', [
        {'id': 'copy', 'tool': 'file.copy', 'inputs': {'target': 'workspace-handoff.txt'}},
    ], positions={'copy': {'x': 85, 'y': 65}})

    research_card = {'id': 'website', 'kind': 'purpose', 'name': '收集网页资料', 'purpose': WEB_RESEARCH_PURPOSE,
                     'outputs': {'snapshot': {'kind': 'json'}}}
    handoff_card = {'id': 'handoff', 'kind': 'purpose', 'name': '准备交接说明', 'purpose': MINIMAL_PURPOSE}
    research_positions = {'website': {'x': 45, 'y': 45}, 'handoff': {'x': 365, 'y': 45}}
    write_workflow(workspace, '保留网页建议', [research_card, handoff_card], positions=research_positions)
    archived_card = {**research_card, 'subflow': {
        'nodes': [{'id': 'archive', 'tool': 'browser.browse', 'inputs': {'url': 'https://example.org/archive'}}],
        'output_map': {'snapshot': output('archive')},
    }}
    write_workflow(workspace, '延迟网页建议', [archived_card, handoff_card], positions=research_positions)

    purpose = '整理可交接的资料正文'
    completion = {'complete': '正文文件可以独立打开'}
    position = {'card': {'x': 35, 'y': 28}, 'consume': {'x': 735, 'y': 80}}
    write_workflow(workspace, '目的步骤', [
        {'id': 'card', 'kind': 'purpose', 'name': '整理资料', 'purpose': purpose,
         'inputs': {'document': {'kind': 'text', 'value': 'source.txt'}},
         'outputs': {'report': {'kind': 'text', 'label': '正文'}}, 'completion': completion,
         'subflow': read_subflow('original_read'),
         'review': {'purpose': purpose, 'inputs': {'document': 'text'}, 'outputs': {'report': 'text'}, 'completion': completion}},
        {'id': 'consume', 'tool': 'text.read', 'inputs': {}},
    ], positions=position, bindings=[{'source': output('card', 'report'), 'target': {'node': 'consume', 'input': 'path'}}],
        deliverables=[{'name': '整理后的正文', 'source': output('card', 'report')}])

    ready_purpose = '读取并核对初始材料'
    write_workflow(workspace, '首次运行展开', [
        {'id': 'ready', 'kind': 'purpose', 'name': '核对材料', 'purpose': ready_purpose,
         'inputs': {'document': {'kind': 'text', 'value': 'source.txt'}},
         'outputs': {'report': {'kind': 'text'}}, 'completion': completion,
         'subflow': read_subflow('ready_read'),
         'review': {'purpose': ready_purpose, 'inputs': {'document': 'text'}, 'outputs': {'report': 'text'},
                    'completion': completion}},
        {'id': 'pending', 'kind': 'purpose', 'name': '准备交接材料', 'purpose': '核对上游资料并接出可追溯的正文',
         'inputs': {'document': {'kind': 'text'}}, 'outputs': {'report': {'kind': 'text'}}, 'completion': completion},
        {'id': 'consume', 'tool': 'text.read', 'inputs': {}},
    ], positions={'ready': {'x': 20, 'y': 30}, 'pending': {'x': 335, 'y': 30}, 'consume': {'x': 935, 'y': 60}},
        bindings=[{'source': output('ready', 'report'), 'target': {'node': 'pending', 'input': 'document'}},
                  {'source': output('pending', 'report'), 'target': {'node': 'consume', 'input': 'path'}}],
        deliverables=[{'name': '已核对正文', 'source': output('pending', 'report')}])

    write_workflow(workspace, '操作参数', [
        {'id': 'analyze', 'tool': 'excel.analyze', 'inputs': {'operation': 'difference', 'baseline': '上期'}},
        {'id': 'navigate', 'tool': 'browser.interact', 'inputs': {}},
        {'id': 'publish', 'tool': 'text.write', 'inputs': {'target': 'notes.txt'}},
    ], positions={'analyze': {'x': 22, 'y': 20}, 'navigate': {'x': 300, 'y': 20}, 'publish': {'x': 22, 'y': 250}})

    write_workflow(workspace, '手工轮值交接', [
        publish_schedule('morning', 'morning-shifts.txt', '仓库 07:00–15:00 · 早班组\n'),
        publish_schedule('evening', 'evening-shifts.txt', '仓库 15:00–23:00 · 晚班组\n'),
        load_schedule('load', 'warehouse-receipt.txt'),
    ], positions={'morning': {'x': 60, 'y': 50}, 'evening': {'x': 60, 'y': 250}, 'load': {'x': 490, 'y': 90}},
        order=[{'source': 'morning', 'target': 'load'}],
        deliverables=[{'name': '轮值交接回执', 'source': output('load')}])
    write_workflow(workspace, '规划轮值交接', [
        {'id': 'prepare', 'kind': 'purpose', 'name': '交接调度岗轮值',
         'purpose': '将调度岗 11:00–19:00 的轮值导入排班台（Simulated roster console），并将回执保存到 dispatch-receipt.txt',
         'inputs': {}, 'outputs': {'receipt': {'kind': 'text', 'label': '交接回执'}},
         'completion': {'complete': '交接回执可以独立核对'}},
    ], positions={'prepare': {'x': 70, 'y': 45}},
        deliverables=[{'name': '轮值交接回执', 'source': output('prepare', 'receipt')}])

    console = ArtifactApplication(binding=ApplicationBinding(
        id='d' * 64, name='Simulated roster console', executable=str(root / 'roster-console.exe'), sha256='a' * 64))
    capability = ComputerCapability(console, '.txt', '.txt', 'text',
                                    lambda source, result: result == RECEIPT_HEADER + source, script=roster_task)
    content_gateway = OpenAIGateway(ModelSettings('synthetic', model='simulated-purpose-content', role='content'),
                                    transport=httpx.MockTransport(simulated_content_request))
    with patch.object(task_service, 'BASE', root / '.runtime/simulated-computer-use'), \
         patch.object(task_service, '_run', simulate_roster_supervisor), \
         patch.object(TaskTools, 'execute', hold_pause_test_step), \
         patch('flowcraft.web.server.discover_system_apps', return_value={'apps': [{'id': 'd' * 64, 'name': console.binding.name}]}):
        uvicorn.run(create_app(root, workspace, port=8774, purpose_mode=True, gateway=SimulatedPurposeGateway(),
                               content_gateway=content_gateway, computer_capabilities={CAPABILITY: capability},
                               browser_collection=catalog_fixture()),
                    host='127.0.0.1', port=8774, access_log=False)


if __name__ == '__main__':
    main()
