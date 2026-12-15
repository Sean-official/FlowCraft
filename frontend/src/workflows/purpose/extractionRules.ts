import type {PurposeGraph, PurposeGraphNode, PurposeNode, PurposeSubflow, PurposeValue} from './types';

const tableRuleNames = new Set(['types', 'date_order', 'distinct_by', 'where', 'group', 'ratios', 'sort', 'limit', 'select']);
export const maxProjectionColumns = 64;
export const maxRulesLength = 8192;
export const maxSelectionLength = 4096;
const maxSelectionParts = 16;
const maxArrayIndex = 2 ** 31 - 1;
const pathKey = /[_\p{L}][_\p{L}\p{N}-]*/u;

export type JsonSelectionPart = string | number;
type JsonObject = Record<string, unknown>;

function jsonObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function validProjectionColumn(value: unknown): value is string {
  return typeof value === 'string' && /\S/.test(value) && Array.from(value).length <= 120;
}

export function parseTableRuleObject(value?: PurposeValue) {
  if (value !== undefined && typeof value !== 'string') return null;
  const raw = value ?? '{}';
  let rules: unknown;
  try { rules = JSON.parse(raw); } catch { return null; }
  if (!jsonObject(rules)) return null;
  // Keep the original tokens of every member outside the edited rule.
  const tokens = raw.matchAll(/"(?:[^"\\]|\\[\s\S])*"|[{},\[\]]/g);
  const members = new Map<string, {end: number; keyEnd: number}>();
  let depth = 0;
  let keyToken: RegExpMatchArray | undefined;
  let closing = 0;
  for (const token of tokens) {
    const offset = token.index!;
    if (depth === 1 && token[0][0] === '"' && !keyToken) keyToken = token;
    if (depth === 1 && [',', '}'].includes(token[0])) {
      if (keyToken) {
        const key = JSON.parse(keyToken[0]) as string;
        if (members.has(key)) return null;
        members.set(key, {end: offset, keyEnd: keyToken.index! + keyToken[0].length});
      }
      keyToken = undefined;
      closing = offset;
    }
    if (token[0] === '{' || token[0] === '[') depth++;
    if (token[0] === '}' || token[0] === ']') depth--;
  }
  function readRule(key: string) {
    const member = members.get(key);
    return member && raw.slice(member.keyEnd, member.end).replace(/^\s*:\s*/, '').trim();
  }
  function writeRule(key: string, encoded: string) {
    const member = members.get(key);
    if (!member) {
      const separator = members.size ? ',' : '';
      return raw.slice(0, closing) + separator + JSON.stringify(key) + ':' + encoded + raw.slice(closing);
    }
    const original = raw.slice(member.keyEnd, member.end);
    const beforeValue = original.match(/^\s*:\s*/)?.[0] ?? ':';
    const afterValue = original.match(/\s*$/)?.[0] ?? '';
    return raw.slice(0, member.keyEnd) + beforeValue + encoded + afterValue + raw.slice(member.end);
  }
  return {rules, keys: [...members.keys()], readRule, writeRule, raw};
}

export function parseTableProjection(value?: PurposeValue) {
  const object = parseTableRuleObject(value);
  if (!object) return null;
  const select = Object.hasOwn(object.rules, 'select') ? object.rules.select : null;
  if (select !== null && (!Array.isArray(select) || !select.length || select.length > maxProjectionColumns ||
    !select.every(validProjectionColumn) || new Set(select).size !== select.length)) return null;
  return {
    ...object,
    fields: select as string[] | null,
    unknownRules: object.keys.filter(key => !tableRuleNames.has(key)),
    write: (fields: string[] | null) => fields || Object.hasOwn(object.rules, 'select')
      ? object.writeRule('select', JSON.stringify(fields)) : object.raw,
  };
}

export function parseJsonSelection(value?: PurposeValue): JsonSelectionPart[] | null {
  if (typeof value !== 'string' || Array.from(value).length > maxSelectionLength) return null;
  let selection: unknown;
  try { selection = JSON.parse(value); } catch { return null; }
  if (!Array.isArray(selection) || selection.length > maxSelectionParts) return null;
  // Strict array indices reject exponent and decimal tokens even if JavaScript parses them as integers.
  const bare = value.replace(/"(?:[^"\\]|\\[\s\S])*"/g, '""');
  if (/[eE.]/.test(bare)) return null;
  return selection.every(part => typeof part === 'string' ? Array.from(part).length <= 128 :
    typeof part === 'number' && Number.isInteger(part) && part >= 0 && part <= maxArrayIndex) ? selection : null;
}

export function formatJsonPath(parts: JsonSelectionPart[]) {
  return '$' + parts.map(part => typeof part === 'number' ? `[${part}]` :
    part.match(pathKey)?.[0] === part ? `.${part}` : `[${JSON.stringify(part)}]`).join('');
}

export function parseJsonPath(value: string): JsonSelectionPart[] | null {
  const input = value.trim();
  if (!input) return null;
  const firstKey = new RegExp(`^${pathKey.source}`, 'u');
  const nextKey = new RegExp(`^\\.(${pathKey.source})`, 'u');
  const bracket = /^\[\s*("(?:[^"\\]|\\[\s\S])*"|0|[1-9][0-9]*)\s*\]/;
  const first = input.startsWith('$') ? '$' : input.match(firstKey)?.[0];
  const parts: JsonSelectionPart[] = first && first !== '$' ? [first] : [];
  let position = first?.length ?? 0;
  while (position < input.length) {
    const remaining = input.slice(position);
    const match = remaining.match(nextKey) ?? remaining.match(bracket);
    if (!match || (!position && remaining.startsWith('.'))) return null;
    const token = match[1];
    if (remaining.startsWith('.')) parts.push(token);
    else {
      try { parts.push(JSON.parse(token)); } catch { return null; }
    }
    position += match[0].length;
  }
  return parseJsonSelection(JSON.stringify(parts));
}

type Boundary = {parent: PurposeNode; subflow: PurposeSubflow; outerGraph?: PurposeGraph};
type ColumnSource = {path: string; sha256?: string};

function columnSource(value: PurposeValue | undefined): ColumnSource | undefined {
  const path = typeof value === 'string' ? value : value?.path;
  if (!path || !/\.(csv|xlsx|json)$/i.test(path)) return undefined;
  return typeof value === 'object' ? {path, sha256: value.sha256} : {path};
}

export function resolveTableColumnSource(node: PurposeGraphNode, graph: PurposeGraph,
  parent?: PurposeNode, subflow?: PurposeSubflow, outerGraph?: PurposeGraph, input:'source'|'second_source'='source') {
  const seen = new Set<PurposeGraphNode>();
  function resolveInput(current: PurposeGraphNode, input: string, scope?: PurposeGraph, boundary?: Boundary): ColumnSource | undefined {
    if (seen.has(current)) return undefined;
    seen.add(current);
    const binding = scope?.bindings.find(item => item.target.node === current.id && item.target.input === input);
    const mapped = boundary?.subflow.input_map.find(item => item.node === current.id && item.input === input);
    if (binding) {
      if (mapped) return undefined;
      return resolveOutput(binding.source.node, binding.source.output, scope!, boundary);
    }
    if (mapped && boundary) return resolveInput(boundary.parent, mapped.port, boundary.outerGraph);
    return columnSource(current.kind === 'purpose' || current.kind === 'content' ?
      current.inputs[input]?.value : current.inputs[input]);
  }
  function resolveOutput(id: string, output: string, scope: PurposeGraph, boundary?: Boundary): ColumnSource | undefined {
    const producer = scope.nodes.find(item => item.id === id);
    if (!producer) return undefined;
    if (producer.kind === 'purpose' && producer.subflow) {
      if (seen.has(producer)) return undefined;
      const child = producer.subflow.output_map[output];
      if (child) return resolveOutput(child.node, child.output, producer.subflow,
        {parent: producer, subflow: producer.subflow, outerGraph: scope});
    }
    if (!producer.kind && output === 'path' && ['file.inspect', 'text.read'].includes(producer.tool)) {
      return resolveInput(producer, 'path', scope, boundary);
    }
    return undefined;
  }
  return resolveInput(node, input, graph, parent && subflow ? {parent, subflow, outerGraph} : undefined);
}

export type TableColumnSource = ReturnType<typeof resolveTableColumnSource>;
