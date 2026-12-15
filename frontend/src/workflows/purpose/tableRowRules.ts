import {parseTableProjection, validProjectionColumn} from './extractionRules';

export const filterOperators = {
  eq: '等于', ne: '不等于', lt: '小于', lte: '小于或等于',
  gt: '大于', gte: '大于或等于', is_null: '为空', is_not_null: '不为空',
};
export const sortDirections = {asc: '升序', desc: '降序'};
export type FilterOperator = keyof typeof filterOperators;
export type SortDirection = keyof typeof sortDirections;
export type FilterValueType = 'text' | 'number' | 'boolean';
export type TableFilter = {column: string; op: FilterOperator; type: FilterValueType; value: string; convert?: boolean};
export type TableSort = {column: string; direction: SortDirection; convert?: boolean};
export type TableProjection = NonNullable<ReturnType<typeof parseTableProjection>>;
type SavedRule<T> = {raw: string; draft: T};

export const tableRuleLimits = {where: 16, sort: 8, rows: 4096};
const jsonInteger = /^-?(?:0|[1-9][0-9]*)$/;
const jsonNumber = /^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$/;

export function hasComparisonValue(op: FilterOperator) {
  return op !== 'is_null' && op !== 'is_not_null';
}

function readList<T>(projection: TableProjection, name: 'where' | 'sort',
  parse: (raw: string) => T | null): SavedRule<T>[] | null {
  const raw = projection.readRule(name);
  if (raw === undefined) return [];
  if (!Array.isArray(projection.rules[name])) return null;
  const items: SavedRule<T>[] = [];
  let depth = 0;
  let start = 1;
  // Read validated JSON as slices so that editing one condition preserves the other conditions.
  for (const token of raw.matchAll(/"(?:[^"\\]|\\[\s\S])*"|[{},\[\]]/g)) {
    const character = token[0];
    if (depth === 1 && (character === ',' || character === ']')) {
      const item = raw.slice(start, token.index!).trim();
      if (item) {
        const draft = parse(item);
        if (!draft) return null;
        items.push({raw: item, draft});
      }
      start = token.index! + 1;
    }
    if (character === '[' || character === '{') depth++;
    if (character === ']' || character === '}') depth--;
  }
  return items.length <= tableRuleLimits[name] ? items : null;
}

export function readTableFilters(projection: TableProjection) {
  return readList<TableFilter>(projection, 'where', raw => {
    const parsed = parseTableProjection(raw);
    if (!parsed) return null;
    const {column, op, value} = parsed.rules;
    if (!validProjectionColumn(column) || typeof op !== 'string' || !Object.hasOwn(filterOperators, op) ||
      Object.keys(parsed.rules).some(key => !['column', 'op', 'value'].includes(key))) return null;
    const operator = op as FilterOperator;
    const draft = {column, op: operator, type: 'text', value: ''} satisfies TableFilter;
    if (!hasComparisonValue(operator)) return value === undefined ? draft : null;
    if (typeof value === 'string') return {...draft, value};
    if (typeof value === 'boolean' && (operator === 'eq' || operator === 'ne')) {
      return {...draft, type: 'boolean', value: String(value)} satisfies TableFilter;
    }
    if (typeof value === 'number') {
      const number = parsed.readRule('value')!;
      if (validNumericFilter(number)) return {...draft, type: 'number', value: number} satisfies TableFilter;
    }
    return null;
  });
}

export function readTableSorts(projection: TableProjection) {
  const entries = readList<TableSort>(projection, 'sort', raw => {
    const parsed = parseTableProjection(raw);
    if (!parsed) return null;
    const {column, direction = 'asc'} = parsed.rules;
    return validProjectionColumn(column) && (direction === 'asc' || direction === 'desc') &&
      Object.keys(parsed.rules).every(key => ['column', 'direction'].includes(key)) ? {column, direction} : null;
  });
  if (entries && new Set(entries.map(({draft}) => draft.column)).size !== entries.length) return null;
  return entries;
}

export function readTableLimit(projection: TableProjection) {
  const value = projection.rules.limit;
  if (value === undefined || value === null) return '';
  return typeof value === 'number' && value >= 0 && value <= tableRuleLimits.rows &&
    jsonInteger.test(projection.readRule('limit')!) ? String(value) : null;
}

function validNumericFilter(value: string) {
  return jsonNumber.test(value) && (jsonInteger.test(value) ? value.length <= 4300 : Number.isFinite(Number(value)));
}

export function encodeTableFilter(filter: TableFilter) {
  const {column, op, type, value} = filter;
  if (!validProjectionColumn(column)) return null;
  const base = JSON.stringify({column, op});
  if (!hasComparisonValue(op)) return base;
  const encoded = type === 'text' ? JSON.stringify(value) : type === 'number' && validNumericFilter(value.trim()) ? value.trim() :
    type === 'boolean' && (op === 'eq' || op === 'ne') && (value === 'true' || value === 'false') ? value : null;
  return encoded === null ? null : base.slice(0, -1) + ',"value":' + encoded + '}';
}

export function describeTableFilter({column, op, type, value}: TableFilter) {
  const text = type === 'boolean' ? (value === 'true' ? '是' : '否') : type === 'text' ? `「${value}」` : value;
  return `${column} ${filterOperators[op]}${hasComparisonValue(op) ? ' ' + text : ''}`;
}

export function tableGrouping(projection: TableProjection) {
  const group = projection.rules.group;
  if (!group || typeof group !== 'object' || !('by' in group) || !Array.isArray(group.by)) return '';
  const columns = group.by.filter((name): name is string => typeof name === 'string');
  return columns.length ? `按${columns.join('、')}汇总` : '';
}

export function tableRuleSummary(projection: TableProjection) {
  const count = (key: string) => Array.isArray(projection.rules[key]) ? projection.rules[key].length : 0;
  const filtered = count('where');
  const sorted = count('sort');
  const limit = readTableLimit(projection);
  return [tableGrouping(projection), filtered ? `${filtered} 个筛选条件` : '', sorted ? `按 ${sorted} 列排序` : '',
    limit ? `最多 ${limit} 行` : ''].filter(Boolean).join(' · ');
}
