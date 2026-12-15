import {useId, useState} from 'react';
import {maxRulesLength, parseTableProjection, parseTableRuleObject, validProjectionColumn} from '../extractionRules';
import {
  describeTableFilter, encodeTableFilter, filterOperators, hasComparisonValue, readTableFilters, readTableLimit,
  readTableSorts, sortDirections, tableRuleLimits, type FilterOperator, type FilterValueType, type SortDirection,
  type TableFilter, type TableProjection, type TableSort,
} from '../tableRowRules';

const newFilter: TableFilter = {column: '', op: 'eq', type: 'text', value: ''};
const newSort: TableSort = {column: '', direction: 'asc'};

function RuleEditor<T>({title, prompt, rules, empty, max, readOnly, describe, render, encode, onChange}: {
  title: string;
  prompt?: string;
  rules: {raw: string; draft: T}[] | null;
  empty: T;
  max: number;
  readOnly?: boolean;
  describe: (draft: T) => string;
  render: (draft: T, update: (draft: T) => void) => React.ReactNode;
  encode: (draft: T, editing: number) => string | null;
  onChange: (items: string[], edited?: T) => boolean;
}) {
  const [active, setActive] = useState<{index: number; draft: T}>();
  const apply = () => {
    if (!active || !rules) return;
    const value = encode(active.draft, active.index);
    if (value === null) return;
    const items = rules.map(rule => rule.raw);
    items[active.index] = value;
    if (onChange(items, active.draft)) setActive(undefined);
  };
  const count = rules?.length ?? 0;
  return <details className="table-rule-section" open={!rules || count > 0 || !!active}>
    <summary>{title}{count > 0 ? `（${count}）` : ''}</summary>
    {!rules ? <p>现有规则需要在高级 JSON 设置中查看。</p> : <>
      {prompt && (count > 0 || !readOnly) && <small>{prompt}</small>}
      {count > 0 && <ol className="table-rule-list">{rules.map((rule, index) => <li key={index}>
        <div>
          <span>{describe(rule.draft)}</span>
          {!readOnly && !active && <>
            <button type="button" className="button secondary" aria-label={`修改${title}第 ${index + 1} 项`}
              onClick={() => setActive({index, draft: rule.draft})}>修改</button>
            <button type="button" className="button secondary" aria-label={`移除${title}第 ${index + 1} 项`}
              onClick={() => onChange(rules.filter((_, item) => item !== index).map(({raw}) => raw))}>移除</button>
          </>}
        </div>
      </li>)}</ol>}
      {!readOnly && (active ? <div className="table-rule-editor" role="group" aria-label={`编辑${title}`}
        onKeyDown={event => {
          if (event.key === 'Enter' && event.target instanceof HTMLInputElement) {
            event.preventDefault();
            apply();
          }
        }}>
        {render(active.draft, draft => setActive({...active, draft}))}
        <div className="extraction-fields-actions">
          <button type="button" className="button secondary" disabled={encode(active.draft, active.index) === null}
            onClick={apply}>应用{title}</button>
          <button type="button" className="button secondary" onClick={() => setActive(undefined)}>取消</button>
        </div>
      </div> : <button type="button" className="button secondary" disabled={count >= max}
        onClick={() => setActive({index: count, draft: empty})}>添加{title}</button>)}
      {readOnly && count === 0 && <p>未设置{title}</p>}
    </>}
  </details>;
}

function RowLimit({saved, readOnly, onChange}: {
  saved: string | null; readOnly?: boolean; onChange: (draft: string) => boolean;
}) {
  const [draft, setDraft] = useState(saved ?? '');
  const valid = draft === '' || /^\d+$/.test(draft) && Number(draft) <= tableRuleLimits.rows;
  const save = () => {
    if (valid && draft !== saved) onChange(draft);
  };
  return <details className="table-rule-section" open={saved !== '' || undefined}>
    <summary>行数上限{saved ? `（${saved} 行）` : ''}</summary>
    {saved === null ? <p>现有上限需要在高级 JSON 设置中查看。</p> :
      readOnly ? <p>{saved ? `最多保留 ${saved} 行` : '不限行数'}</p> : <div className="extraction-fields-edit">
        <label>最多保留多少行
          <input value={draft} inputMode="numeric" placeholder="留空则保留所有行"
            aria-invalid={!valid || undefined} onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {if (event.key === 'Enter') {event.preventDefault(); save();}}}/>
        </label>
        <button type="button" className="button secondary" disabled={!valid || draft === saved} onClick={save}>应用行数上限</button>
        {!valid && <small role="alert">请输入 0 至 {tableRuleLimits.rows} 之间的整数。</small>}
      </div>}
  </details>;
}

export function TableRowSettings({projection, sourceColumns, resultColumns, readOnly, onChange}: {
  projection: TableProjection;
  sourceColumns: string[];
  resultColumns: string[];
  readOnly?: boolean;
  onChange: (value: string) => void;
}) {
  const sourceList = useId();
  const resultList = useId();
  const [issue, setIssue] = useState('');
  const filters = readTableFilters(projection);
  const sorts = readTableSorts(projection);
  const limit = readTableLimit(projection);
  function save(value: string) {
    if (Array.from(value).length > maxRulesLength) {
      setIssue('处理规则超过长度上限，请精简条件后再试。');
      return false;
    }
    setIssue('');
    onChange(value);
    return true;
  }
  const types = parseTableRuleObject(projection.readRule('types'));
  const canConvert = (column: string) => validProjectionColumn(column) && types && !Object.hasOwn(types.rules, column);
  const numericColumn = (column: string) => Object.hasOwn(types?.rules ?? {}, column) && types?.rules[column] === 'number';
  function applyList(name: 'where' | 'sort', items: string[], convert?: string) {
    const next = projection.writeRule(name, '[' + items.join(',') + ']');
    if (convert && types && canConvert(convert)) {
      return save(parseTableProjection(next)!.writeRule('types', types.writeRule(convert, '"number"')));
    }
    return save(next);
  }
  const numericOption = (draft: TableFilter | TableSort, update: (convert: boolean) => void) =>
    canConvert(draft.column) ? <label className="table-rule-convert">
      <input type="checkbox" checked={!!draft.convert} onChange={event => update(event.target.checked)}/>
      将整列转为数字
    </label> : numericColumn(draft.column) ? <small>此列已设置为数字。</small> : null;
  return <div className="table-row-settings">
    <datalist id={sourceList}>{sourceColumns.map(name => <option key={name} value={name}/>)}</datalist>
    <datalist id={resultList}>{resultColumns.map(name => <option key={name} value={name}/>)}</datalist>
    <RuleEditor key={'where:' + projection.readRule('where')} title="筛选条件" prompt="只保留同时满足所有条件的行。"
      rules={filters} empty={newFilter} max={tableRuleLimits.where} readOnly={readOnly}
      describe={describeTableFilter} encode={encodeTableFilter}
      onChange={(items, edited) => applyList('where', items,
        edited?.convert && edited.type === 'number' && hasComparisonValue(edited.op) ? edited.column : undefined)}
      render={(draft, update) => <>
        <label>筛选列<input list={sourceList} placeholder="选择或填写列名" value={draft.column}
          onChange={event => update({...draft, column: event.target.value, convert: false})}/></label>
        <label>比较方式<select value={draft.op} onChange={event => {
          const op = event.target.value as FilterOperator;
          update({...draft, op, ...(draft.type === 'boolean' && op !== 'eq' && op !== 'ne' ? {type:'text', value:''} : {})});
        }}>
          {Object.entries(filterOperators).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select></label>
        {hasComparisonValue(draft.op) && <>
          <label>比较值的类型<select value={draft.type} onChange={event => {
            const type = event.target.value as FilterValueType;
            update({...draft, type, value: type === 'boolean' ? 'true' : '', convert: false});
          }}>
            <option value="text">文字</option>
            <option value="number">数字</option>
            {(draft.op === 'eq' || draft.op === 'ne') && <option value="boolean">是或否</option>}
          </select></label>
          <label>比较值{draft.type === 'boolean' ? <select value={draft.value} onChange={event => update({...draft, value: event.target.value})}>
            <option value="true">是</option><option value="false">否</option>
          </select> : <input value={draft.value} placeholder={draft.type === 'number' ? '例如 100' : '例如 已付款'}
            onChange={event => update({...draft, value: event.target.value})}/>}</label>
          {draft.type === 'number' && <small>比较值的类型需与表格中的数据一致。CSV 列默认按文字读取。</small>}
          {draft.type === 'number' && numericOption(draft, convert => update({...draft, convert}))}
        </>}
      </>}/>
    <RuleEditor key={'sort:' + projection.readRule('sort')} title="排序列" prompt="从上到下依次排序。空值排在最后。"
      rules={sorts} empty={newSort} max={tableRuleLimits.sort} readOnly={readOnly}
      describe={draft => `${draft.column} · ${sortDirections[draft.direction]}`}
      encode={(draft, index) => validProjectionColumn(draft.column) &&
        !sorts?.some((item, current) => current !== index && item.draft.column === draft.column)
        ? JSON.stringify({column: draft.column, direction: draft.direction}) : null}
      onChange={(items, edited) => applyList('sort', items, edited?.convert ? edited.column : undefined)}
      render={(draft, update) => <>
        <label>排序列<input list={resultList} placeholder="选择或填写列名" value={draft.column}
          onChange={event => update({...draft, column: event.target.value, convert: false})}/></label>
        <label>排序方向<select value={draft.direction} onChange={event => update({...draft, direction: event.target.value as SortDirection})}>
          {Object.entries(sortDirections).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select></label>
        {projection.rules.group == null && numericOption(draft, convert => update({...draft, convert}))}
      </>}/>
    <RowLimit key={projection.readRule('limit')} saved={limit} readOnly={readOnly} onChange={value =>
      save(projection.writeRule('limit', value === '' ? 'null' : String(Number(value))))}/>
    {issue && <p className="extraction-field-warning" role="alert">{issue}</p>}
  </div>;
}
