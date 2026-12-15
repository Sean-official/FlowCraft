import {useEffect, useId, useRef, useState} from 'react';
import {Check} from 'lucide-react';
import {api, projectIdFromLocation} from '../../../shared/api';
import {errorFailure} from '../../../shared/failures';
import {invalidControl, invalidSection, ValidationFieldMessage} from '../../ValidationField';
import {
  formatJsonPath, parseJsonSelection, maxProjectionColumns, maxRulesLength, maxSelectionLength,
  parseJsonPath, parseTableProjection, validProjectionColumn, type TableColumnSource,
} from '../extractionRules';
import type {PurposeValue} from '../types';
import {TableRowSettings} from './TableRowSettings';
import './extraction-fields.css';

type ExtractionProps = {
  value?: PurposeValue;
  readOnly?: boolean;
  problem?: string;
  onChange: (value: string) => void;
};

function AdvancedExtraction({value, readOnly, problem, onChange, label, placeholder, maximum, inspect}:
  ExtractionProps & {label: string; placeholder: string; maximum: number; inspect: boolean}) {
  const details = useRef<HTMLDetailsElement>(null);
  const initiallyOpen = useRef(inspect || !!problem);
  useEffect(() => {
    if (problem && details.current) details.current.open = true;
  }, [problem]);
  const raw = typeof value === 'string' ? value : value === undefined ? '' : JSON.stringify(value);
  return <details className="extraction-advanced" ref={details} open={initiallyOpen.current || undefined}>
    <summary>高级 JSON 设置</summary>
    <label>{label}
      <textarea value={raw} placeholder={placeholder} rows={5} disabled={readOnly} maxLength={maximum}
        onChange={event => onChange(event.target.value)}/>
    </label>
  </details>;
}

function fieldNames(value: unknown): string[] {
  return Array.isArray(value) ? value.filter(validProjectionColumn) : [];
}

function derivedNames(value: unknown): string[] {
  return Array.isArray(value) ? value.flatMap(item => validProjectionColumn(item?.name) ? [item.name] : []) : [];
}

function mappedNames(value?: PurposeValue | null): string[] | undefined {
  if (value === undefined || typeof value === 'string' && !value.trim()) return undefined;
  try {
    const columns: unknown = typeof value === 'string' ? JSON.parse(value)?.columns : null;
    return columns && typeof columns === 'object' && !Array.isArray(columns) ?
      Object.keys(columns).filter(validProjectionColumn) : [];
  } catch { return []; }
}

type Projection = NonNullable<ReturnType<typeof parseTableProjection>>;
type FieldLookup = {state: 'idle' | 'loading'} | {state: 'ready'; columns: string[]} | {state: 'failed'; message: string};

function useTableColumns(source: TableColumnSource) {
  const [lookup, setLookup] = useState<FieldLookup>({state: 'idle'});
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function readFields() {
    if (!source || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setLookup({state: 'loading'});
    try {
      const {columns} = await api<{columns: string[]}>('workspace/table-columns', source, controller.signal);
      if (controller.signal.aborted) return;
      if (!Array.isArray(columns) || !columns.length || !columns.every(validProjectionColumn)) {
        setLookup({state: 'failed', message: '来源没有可供选择的表格字段。'});
        return;
      }
      setLookup({state: 'ready', columns});
    } catch (error) {
      if (!controller.signal.aborted) setLookup({state: 'failed', message: errorFailure(error).message});
    } finally {
      if (request.current === controller) request.current = null;
    }
  }

  return {lookup,readFields};
}

function MatchColumnOptions({source, mapped, value, onChange}: ExtractionProps & {
  source: TableColumnSource;
  mapped?: string[];
}) {
  const {lookup,readFields} = useTableColumns(source);
  const columns = mapped ?? (lookup.state === 'ready' ? lookup.columns : []);
  if (!source && !columns.length) return null;
  return <div className="extraction-fields-options">
    {columns.map(name => <button type="button" key={name} aria-pressed={value === name}
      disabled={name.length>120} title={name.length>120?'匹配列名最多 120 个字符':undefined}
      onClick={() => onChange(name)}>{value === name && <Check size={13} aria-hidden="true"/>}<span>{name}</span></button>)}
    {source && !mapped && <button type="button" disabled={lookup.state === 'loading'}
      onClick={readFields}>{lookup.state === 'loading' ? '正在读取字段…' : lookup.state === 'ready' ? '重新读取字段' : '读取字段'}</button>}
    {lookup.state === 'failed' && <small role="alert">{lookup.message}</small>}
  </div>;
}

export function MatchColumnField({label, source, recordMapping, value, readOnly, problem, onChange}: ExtractionProps & {
  label: string;
  source: TableColumnSource;
  recordMapping?: PurposeValue | null;
}) {
  const id = useId();
  const context = JSON.stringify([projectIdFromLocation(),source,recordMapping]);
  return <div className="match-column" role="group" aria-label={label}>
    <label>{label}<input value={typeof value === 'string' ? value : ''} maxLength={120} placeholder="填写列名，例如订单号"
      disabled={readOnly} {...invalidControl(problem,id)} onChange={event => onChange(event.target.value)}/></label>
    <ValidationFieldMessage id={id} message={problem}/>
    {!readOnly && <MatchColumnOptions key={context} mapped={mappedNames(recordMapping)} {...{source,value,onChange}}/>}
  </div>;
}

function TableProjectionEditor({projection, source, mapped, readOnly, onChange, compact}: {
  projection: Projection;
  source: TableColumnSource;
  mapped?: string[];
  compact?: boolean;
  readOnly?: boolean;
  onChange: (value: string) => void;
}) {
  const [manual, setManual] = useState('');
  const [issue, setIssue] = useState('');
  const selected = projection.fields;
  const grouping = projection.rules.group;
  const ratios = derivedNames(projection.rules.ratios);
  const grouped = grouping !== null && typeof grouping === 'object' && !Array.isArray(grouping) ?
    grouping as Record<string, unknown> : undefined;
  const canRead = !!source && mapped === undefined;
  const {lookup,readFields} = useTableColumns(canRead && !readOnly ? source : undefined);
  const reported = lookup.state === 'ready' ? lookup.columns : undefined;
  const known = grouped ? [...fieldNames(grouped.by), ...derivedNames(grouped.measures)] : mapped ?? reported;
  const candidates = [...new Set([...(known ?? []), ...ratios, ...(selected ?? [])])];
  const knownSelection = !!known?.length && candidates.length <= maxProjectionColumns;
  const kept = selected ?? (knownSelection ? candidates : []);

  function apply(fields: string[] | null) {
    if (readOnly) return false;
    const configured = projection.write(fields);
    if (Array.from(configured).length > maxRulesLength) {
      setIssue('字段和高级规则合计超出长度限制。');
      return false;
    }
    setIssue('');
    onChange(configured);
    return true;
  }

  function toggle(name: string) {
    if (kept.includes(name)) {
      if (kept.length > 1) apply(kept.filter(field => field !== name));
    } else if (kept.length < maxProjectionColumns) apply([...kept, name]);
  }

  function addManual() {
    if (validProjectionColumn(manual) && kept.length < maxProjectionColumns && !kept.includes(manual) &&
      apply([...kept, manual])) setManual('');
  }

  return <>
    {!compact && (selected ? <p><strong>输出顺序</strong> {selected.join(' → ')}</p> : <p>保留全部字段</p>)}
    {!!candidates.length && <div className="extraction-fields-options" role="group" aria-label="可选字段">
      {candidates.map(name => {
        const checked = kept.includes(name);
        const cannotToggle = readOnly || (checked ? kept.length === 1 : kept.length >= maxProjectionColumns);
        return <button key={name} type="button" aria-pressed={checked} disabled={cannotToggle}
          onClick={() => toggle(name)}>{checked && <Check size={13} aria-hidden="true"/>}<span>{name}</span></button>;
      })}
    </div>}
    {!readOnly && <>
      <div className="extraction-fields-actions">
        {canRead && <button type="button" className="button secondary" disabled={lookup.state === 'loading'}
          onClick={() => {void readFields();}}>
          {lookup.state === 'loading' ? '正在读取字段…' : lookup.state === 'ready' ? '重新读取字段' : '读取字段'}
        </button>}
        {selected && <button type="button" className="button secondary" onClick={() => apply(null)}>保留全部字段</button>}
      </div>
      {!compact && lookup.state === 'ready' && <p role="status">已从来源读取 {lookup.columns.length} 个字段。</p>}
      {lookup.state === 'failed' && <p className="extraction-field-warning" role="alert">{lookup.message}</p>}
      {kept.length === 1 && <small>至少保留一个字段，或选择保留全部字段。</small>}
      {kept.length >= maxProjectionColumns && <small>最多保留 {maxProjectionColumns} 个字段。</small>}
      {!canRead && !candidates.length && <small>可填写列名。运行时将按实际表格核对。</small>}
      {!compact && <div className="extraction-fields-edit">
        <label>手动填写字段名
          <input value={manual} onChange={event => setManual(event.target.value)} maxLength={240}
            onKeyDown={event => {if (event.key === 'Enter') {event.preventDefault(); addManual();}}}/>
        </label>
        <button type="button" className="button secondary"
          disabled={!validProjectionColumn(manual) || kept.includes(manual) || kept.length >= maxProjectionColumns}
          onClick={addManual}>{!selected && !knownSelection ? '只保留此字段' : '添加字段'}</button>
      </div>}
      {issue && <p className="extraction-field-warning" role="alert">{issue}</p>}
    </>}
    {!compact && <TableRowSettings {...{projection, readOnly, onChange}}
      sourceColumns={mapped ?? reported ?? []} resultColumns={candidates}/>}
  </>;
}

export function TableExtractionFields({value, source, recordMapping, readOnly, problem, onChange, compact}: ExtractionProps & {
  source: TableColumnSource;
  recordMapping?: PurposeValue | null;
  compact?: boolean;
}) {
  const id = useId();
  const projection = parseTableProjection(value);
  const message = problem || (!projection ? '无法读取现有保留字段。请在高级 JSON 设置中检查规则。' : undefined);
  const mapped = mappedNames(recordMapping);
  // A different source or mapping immediately drops the previous suggestions and cancels outstanding reads.
  const context = JSON.stringify([projectIdFromLocation(), source, recordMapping, projection?.rules.group != null, !!readOnly]);
  if (compact) return projection && <TableProjectionEditor key={context} {...{projection, source, mapped, readOnly, onChange, compact}}/>;
  return <fieldset className="extraction-fields" data-purpose-config="extraction-fields" tabIndex={-1} {...invalidSection(message, id)}>
    <legend>表格处理</legend>
    <ValidationFieldMessage id={id} message={message}/>
    {!!projection?.unknownRules.length &&
      <small className="extraction-field-warning">还有 {projection.unknownRules.length} 项规则需要在「高级 JSON 设置」中核对。</small>}
    {projection && <TableProjectionEditor key={context} {...{projection, source, mapped, readOnly, onChange}}/>}
    <AdvancedExtraction {...{value, readOnly, problem, onChange}} label="数据规则（JSON）"
      placeholder='{"select":["客户","金额"]}' maximum={maxRulesLength} inspect={!projection}/>
  </fieldset>;
}

function JsonPathEditor({saved, readOnly, onChange}: {saved: string; readOnly?: boolean; onChange: (value: string) => void}) {
  const [draft, setDraft] = useState(saved);
  const id = useId();
  const parts = parseJsonPath(draft);
  const encoded = parts ? JSON.stringify(parts) : '';
  const message = draft && !parts ? '请填写有效的字段路径，例如 records[0]。' : undefined;
  function apply() {
    if (!readOnly && parts && !message && draft !== saved) onChange(encoded);
  }
  return <>
    <div className="extraction-fields-edit">
      <label>字段路径
        <input value={draft} placeholder="例如 records[0]" disabled={readOnly} {...invalidControl(message, id)}
          spellCheck={false} onChange={event => setDraft(event.target.value)}
          onKeyDown={event => {if (event.key === 'Enter') {event.preventDefault(); apply();}}}/>
      </label>
      {!readOnly && <button type="button" className="button secondary" disabled={!parts || !!message || draft === saved}
        onClick={apply}>应用路径</button>}
    </div>
    <ValidationFieldMessage id={id} message={message}/>
    {!readOnly && <small>路径需要指向对象或数组。填写 $ 可保留整个 JSON。</small>}
  </>;
}

export function JsonExtractionFields({value, readOnly, problem, onChange}: ExtractionProps) {
  const id = useId();
  const parts = parseJsonSelection(value);
  const invalid = value !== undefined && !parts;
  const message = problem || (invalid ? '现有字段路径有待核对。请在高级 JSON 设置中检查路径。' : undefined);
  const saved = parts ? formatJsonPath(parts) : '';
  return <fieldset className="extraction-fields" data-purpose-config="extraction-fields" tabIndex={-1}
    {...invalidSection(message, id)}>
    <legend>选择 JSON 内容</legend>
    <ValidationFieldMessage id={id} message={message}/>
    {!invalid && <JsonPathEditor key={saved} {...{saved, readOnly, onChange}}/>}
    <AdvancedExtraction {...{value, readOnly, problem, onChange}} label="字段路径（JSON 数组）"
      placeholder='["records",0]' maximum={maxSelectionLength} inspect={invalid}/>
  </fieldset>;
}
