"""Project the v5 authoring contract into the planner's closed response format."""
from typing import get_args

from flowcraft.artifacts.json_selection import parse_selection
from flowcraft.workflows.definition import ContentKind
from flowcraft.workflows.purpose.definition import AUTHORED_WORKFLOW_VERSION, PurposeWorkflowSpec


def _object(properties):
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def _array(items):
    return {'type': 'array', 'items': items}


def _nullable(schema):
    return {'anyOf': [schema, {'type': 'null'}]}


def _ref(name):
    return {'$ref': f'#/$defs/{name}'}


def _fields(schema):
    return {name: {key: value for key, value in field.items() if key not in {'title', 'default'}}
            for name, field in schema['properties'].items()}


def _named_values(name, value):
    # Strict structured outputs cannot emit open dictionaries. Keep names as
    # values on the wire and restore the authoring mapping before validation.
    return _array(_object({'name': name, 'value': value}))


BLOCKER_CONDITIONS = ('source_url', 'input', 'tool', 'restriction', 'page_script', 'cross_origin', 'coverage', 'unknown')


def _blocker_schema():
    excerpt = {'type': 'string', 'minLength': 1, 'maxLength': 120}
    key = {'type': 'string', 'minLength': 1, 'maxLength': 80}
    return _nullable(_object({
        'step': excerpt, 'needed': excerpt, 'condition': {'type': 'string', 'enum': list(BLOCKER_CONDITIONS)},
        'reference': _nullable(key), 'downstream': {'type': 'array', 'maxItems': 3, 'items': key},
    }))


def planning_response_schema(available, *, expansion):
    authored = PurposeWorkflowSpec.model_json_schema()
    definitions = authored['$defs']
    names = ('DataBinding', 'InputRef', 'PurposeOutputRef', 'SequenceEdge', 'PurposeDeliverable',
             'PurposeInputMap', 'ComputerOutputSpec', 'ContentOutputSpec')
    refs = {name: _object(_fields(definitions[name])) for name in names}
    text = {'type': 'string'}
    identifier = _fields(definitions['InputRef'])['node']
    options = []
    if tools := available['tools']:
        names = sorted({name for tool in tools.values() for name, kind in tool['inputs'].items()
                        if kind != 'path' or name == 'target'})
        fields = _fields(definitions['FixedNodeSpec'])
        # Business requirements are attached by the host from the operator's
        # instructions. The planner must never invent or modify them.
        fields.pop('goal_checks', None)
        fields.pop('suggest_pause_before', None)
        if not expansion:
            # New operations use the same reusable titles as the node library.
            # A later edit or a regenerated card may carry an operator's name.
            fields['name'] = {'type': 'null'}
        fields['tool'] = {'type': 'string', 'enum': sorted(tools)}
        fields['inputs'] = _named_values({**identifier, **({'enum': names} if names else {})}, text)
        options.append(_object(fields))
    if applications := available['computer']:
        fields = _fields(definitions['ComputerNodeSpec'])
        if not any(item.get('video_content_check') is True for item in applications):
            fields.pop('verify_observation', None)
        fields['capability'] = {'type': 'string', 'enum': sorted(item['id'] for item in applications)}
        fields['inputs'] = _named_values({'type': 'string', 'enum': ['target']}, text)
        options.append(_object(fields))
    if available.get('content'):
        fields = _fields(definitions['ContentNodeSpec'])
        inputs = _fields(definitions['ContentInputSpec'])
        inputs.pop('value')
        inputs['kind'] = {'type': 'string', 'enum': list(available['content']['input_kinds'])}
        fields['inputs'] = _named_values(identifier, _object(inputs))
        if available['content'].get('agent'):
            # Only an operator can opt into a fallback rule or change its meaning.
            agent_fields = _fields(definitions['ContentAgentSpec'])
            agent_fields.pop('dispatch', None)
            refs['ContentAgentSpec'] = _object(agent_fields)
        else:
            fields['agent'] = {'type': 'null'}
        options.append(_object(fields))
    nodes = _array({'anyOf': options} if options else _object({}))
    graph = {'nodes': nodes, 'bindings': _array(_ref('DataBinding')), 'order': _array(_ref('SequenceEdge'))}
    outputs = _named_values(identifier, _ref('PurposeOutputRef'))
    subflow = _object({**graph, 'input_map': _array(_ref('PurposeInputMap')),
                       'output_map': outputs, 'evidence': outputs})
    port = _fields(definitions['PurposePort'])
    port['kind'] = {'type': 'string', 'enum': list(get_args(ContentKind))}
    input_port = {**port, 'kind': {'type': 'string', 'enum': [*get_args(ContentKind), 'url']},
                  'value': _nullable(text)}
    if expansion:
        response = {'subflow': _nullable(subflow), 'inputs': _named_values(identifier, _object(input_port)),
                    'outputs': _named_values(identifier, _object(port)), 'missing_input': _nullable(identifier)}
    else:
        refs['PlannerOperation'] = nodes['items']
        subflow['properties']['nodes'] = _array(_ref('PlannerOperation'))
        refs['BusinessAgent'] = _object({
            'id': identifier, 'kind': {'type': 'string', 'const': 'purpose'}, 'name': text, 'purpose': text,
            'inputs': _named_values(identifier, _object(input_port)), 'outputs': _named_values(identifier, _object(port)),
            'completion': _named_values(identifier, text), 'subflow': subflow,
        })
        graph['nodes'] = _array({'anyOf': [_ref('PlannerOperation'), _ref('BusinessAgent')]})
        graph = {'schema_version': {'type': 'integer', 'const': AUTHORED_WORKFLOW_VERSION},
                 'name': _fields(authored)['name'], **graph, 'deliverables': _array(_ref('PurposeDeliverable'))}
        response = {'workflow': _nullable(_object(graph))}
    response['blocker'] = _blocker_schema()
    if restrictions := available.get('restrictions'):
        response['required_capability'] = _nullable({'type': 'string', 'enum': sorted(restrictions)})
    return {**_object(response), '$defs': refs}


class PlanningResponseInvalid(ValueError):
    def __init__(self, location=(), rule='RESPONSE_SCHEMA'):
        super().__init__(rule)
        self.location = location
        self.rule = rule


def _read_mapping(container, field, location):
    entries = container.get(field)
    if not isinstance(entries, list):
        return
    result = {}
    for index, item in enumerate(entries):
        if (not isinstance(item, dict) or item.keys() != {'name', 'value'} or not isinstance(item['name'], str)):
            raise PlanningResponseInvalid((*location, field, index))
        name = item['name']
        if name in result:
            raise PlanningResponseInvalid((*location, field, index), 'DUPLICATE_FIELD')
        result[name] = item['value']
    container[field] = result


def decode_planning_response(answer, *, expansion):
    root = 'subflow' if expansion else 'workflow'
    keys = {root, 'inputs', 'outputs', 'missing_input'} if expansion else {root}
    if not isinstance(answer, dict) or root not in answer or answer.keys() - (keys | {'required_capability', 'blocker'}):
        raise PlanningResponseInvalid()
    result = dict(answer)
    graph = result[root]
    blocker = result.get('blocker')
    if blocker is not None:
        if (graph is not None or not isinstance(blocker, dict)
                or blocker.keys() != {'step', 'needed', 'condition', 'reference', 'downstream'}):
            raise PlanningResponseInvalid(('blocker',))
        for field in ('step', 'needed'):
            value = blocker[field]
            if not isinstance(value, str) or not value.strip() or len(value) > 120:
                raise PlanningResponseInvalid(('blocker', field))
        if blocker['condition'] not in BLOCKER_CONDITIONS:
            raise PlanningResponseInvalid(('blocker', 'condition'))
        def valid_reference(value):
            return isinstance(value, str) and 0 < len(value) <= 80
        if blocker['reference'] is not None and not valid_reference(blocker['reference']):
            raise PlanningResponseInvalid(('blocker', 'reference'))
        if (not isinstance(blocker['downstream'], list) or len(blocker['downstream']) > 3
                or not all(valid_reference(value) for value in blocker['downstream'])):
            raise PlanningResponseInvalid(('blocker', 'downstream'))
    required = result.get('required_capability')
    if required is not None and (not isinstance(required, str) or graph is not None):
        raise PlanningResponseInvalid(('required_capability',))
    if graph is not None and not isinstance(graph, dict):
        raise PlanningResponseInvalid((root,))
    if expansion:
        _read_mapping(result, 'inputs', ())
        _read_mapping(result, 'outputs', ())
    if isinstance(graph, dict):
        graph = dict(graph)
        result[root] = graph
        _decode_graph(graph, (root,), subflow=expansion)
    return result


def _decode_graph(graph, location, *, subflow):
    if subflow:
        # Original row positions come from the actual flat authoring graph.
        # Only the host can attach them when wrapping those operations.
        graph.pop('source_positions', None)
        for field in ('output_map', 'evidence'):
            _read_mapping(graph, field, location)
    if isinstance(nodes := graph.get('nodes'), (tuple, list)):
        graph['nodes'] = [dict(node) if isinstance(node, dict) else node for node in nodes]
        for index, node in enumerate(graph['nodes']):
            if not isinstance(node, dict):
                continue
            path = (*location, 'nodes', index)
            if 'goal_checks' in node:
                raise PlanningResponseInvalid((*path, 'goal_checks'))
            if 'suggest_pause_before' in node:
                raise PlanningResponseInvalid((*path, 'suggest_pause_before'))
            if isinstance(node.get('agent'), dict) and 'dispatch' in node['agent']:
                raise PlanningResponseInvalid((*path, 'agent', 'dispatch'))
            _read_mapping(node, 'inputs', path)
            inputs = node.get('inputs')
            # The shared wire vocabulary also contains the Word tool's "selector".
            # Only normalize an unambiguous literal JSON path. Do not interpret
            # query expressions, object selectors or two conflicting parameters.
            if node.get('tool') == 'json.select' and isinstance(inputs, dict) and 'selector' in inputs:
                path_value = inputs['selector']
                if 'selection' in inputs or not isinstance(path_value, str) or len(path_value) > 4096:
                    raise PlanningResponseInvalid((*path, 'inputs', 'selection'))
                try:
                    parse_selection(path_value)
                except ValueError:
                    raise PlanningResponseInvalid((*path, 'inputs', 'selection')) from None
                node['inputs'] = {**inputs, 'selection': path_value}
                del node['inputs']['selector']
            # An exact "." spelling is equivalent to the empty project-relative directory.
            if (node.get('tool') in ('file.find', 'file.collect') and isinstance(inputs, dict)
                    and inputs.get('directory') in ('.', './', '.\\')):
                node['inputs'] = {**inputs, 'directory': ''}
            if not subflow and node.get('kind') == 'purpose':
                for field in ('outputs', 'completion'):
                    _read_mapping(node, field, path)
                if isinstance(node.get('subflow'), dict):
                    node['subflow'] = dict(node['subflow'])
                    _decode_graph(node['subflow'], (*path, 'subflow'), subflow=True)
