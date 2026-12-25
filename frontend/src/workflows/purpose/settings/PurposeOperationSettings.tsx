import {useId} from 'react';
import {Plus, Trash2} from 'lucide-react';
import {CONTENT_TYPES} from '../../content';
import {TOOLS} from '../../tools';
import {nextName} from '../../names';
import {
  invalidControl, invalidSection, ValidationFieldMessage, type ValidationFieldProblem,
} from '../../ValidationField';
import WorkspaceFileField from '../../../workspace/WorkspaceFileField';
import AgentToolSettings from './AgentToolSettings';
import GoalCheckSettings from './GoalCheckSettings';
import {JsonExtractionFields, MatchColumnField, TableExtractionFields} from './ExtractionFieldSettings';
import {resolveTableColumnSource} from '../extractionRules';
import {OperationModePicker} from './OperationModePicker';
import {
  arePortKindsCompatible, purposeInputs, purposeOutputs, portAcceptsKind, requiresWorkspaceFile,
  extensionParameter,
} from '../operationCatalog';
import {listInputSources} from '../graph';
import {formatInputValue, defaultOperationTitle} from '../nodeLabels';
import type {
  MaterialKind, PurposeContentNode, PurposeGraph, PurposeInputChoice, PurposeNode, PurposeOperation,
  PurposePortOptions, PurposeSubflow, PurposeValue,
} from '../types';
import {InputSourcePicker} from './InputSourcePicker';
import {getNodeProblemPath, omitEntry} from './fieldHelpers';

const analysisModes = {
  group_sum: '按组汇总',
  difference: '对比两列差值',
  above_threshold: '筛选高于阈值的行',
};
const pageCounts = {'0': '不翻页', '1': '1 页', '2': '2 页', '3': '3 页'};
const imageFormats = {png:'PNG',jpeg:'JPEG'};
const partialArchive = {no:'停止并显示遗漏',yes:'仅归档已收集文件'};
const joinFieldOrder = ['source','left_key','second_source','right_key','record_mapping','second_mapping','target'];

type OperationSettingsProps = {
  node: PurposeOperation;
  graph: PurposeGraph;
  outerGraph?: PurposeGraph;
  parent?: PurposeNode;
  subflow?: PurposeSubflow;
  readOnly?: boolean;
  portOptions?: PurposePortOptions;
  problem?: ValidationFieldProblem;
  onChange: (node: PurposeOperation) => void;
  onInputSource: (input: string, choice: PurposeInputChoice) => void;
};

function ContentSettings({node, graph, parent, subflow, readOnly, portOptions, problem, onChange, onInputSource}:
  Omit<OperationSettingsProps, 'node'> & {node: PurposeContentNode}) {
  const problemId = useId();
  const [section, entry] = getNodeProblemPath(problem);
  const field = problem?.field || (section === 'inputs' ? entry : section);
  const instructionProblem = field === 'instruction' ? problem?.message : undefined;
  const inputsProblem = (section === 'inputs' && !Object.hasOwn(node.inputs, String(field))) ? problem?.message : undefined;
  const resultProblem = section === 'output' ? problem?.message : undefined;
  const otherProblem = !instructionProblem && !inputsProblem && !resultProblem &&
    !Object.hasOwn(node.inputs, String(field)) ? problem?.message : undefined;
  const fields = node.output.required_fields?.join('\n') || '';
  const [onlyInput] = Object.keys(node.inputs);
  const adaptEmpty = Object.keys(node.inputs).length===1 && !node.inputs[onlyInput].value
    && !graph.bindings.some(link=>link.target.node===node.id)
    && !subflow?.input_map.some(link=>link.node===node.id);
  return <div className="purpose-settings" {...invalidSection(otherProblem, problemId)}>
    <ValidationFieldMessage id={problemId} message={otherProblem} />
    <label className="parameter">处理要求
      <textarea rows={4} maxLength={4000} value={node.instruction} disabled={readOnly}
        {...invalidControl(instructionProblem, problemId)} onChange={event=>onChange({...node,instruction:event.target.value})}/>
    </label>
    <ValidationFieldMessage id={problemId} message={instructionProblem} />
    <AgentToolSettings key={node.id+JSON.stringify(node.agent?.dispatch??null)} value={node.agent} materials={Object.values(node.inputs).map(material=>material.kind)}
      adaptEmpty={adaptEmpty} disabled={readOnly} onChange={agent=>{
        const inputs={...node.inputs};
        if(agent?.dispatch&&adaptEmpty){
          const material=inputs[onlyInput];
          const kind=agent.dispatch.kind==='selection'||material.kind==='json'?'json':'table';
          inputs[onlyInput]={...material,kind};
        }
        onChange({...node,agent,inputs,output:agent?{...node.output,kind:'json' as const}:node.output});
      }}/>
    <fieldset {...invalidSection(inputsProblem, problemId)}><legend>材料</legend>
      <ValidationFieldMessage id={problemId} message={inputsProblem} />
      {Object.entries(node.inputs).map(([id,material],index)=>{
        const label=material.label?.trim()||`材料 ${index+1}`;
        const target={node:node.id,input:id};
        const options=listInputSources(graph,target,portOptions);
        const mapped=subflow?.input_map.find(item=>item.node===node.id&&item.input===id)?.port;
        const bound=graph.bindings.some(item=>item.target.node===node.id&&item.target.input===id);
        const available=Object.entries(parent?.inputs||{}).filter(([,input])=>arePortKindsCompatible(input.kind,material.kind,true));
        const message=field===id?problem?.message:undefined;
        const selectSource=!!mapped||bound||(!material.value&&!!(options.length||available.length));
        const update=(next:typeof material)=>onChange({...node,inputs:{...node.inputs,[id]:next}});
        return <div key={id} className="purpose-setting-entry">
          <div className="purpose-setting-line">
            <input aria-label={`材料 ${index+1} 名称`} placeholder={`材料 ${index+1}`} maxLength={120}
              value={material.label||''} disabled={readOnly} onChange={event=>update({...material,label:event.target.value})}/>
            <select aria-label={`${label} 类型`} value={material.kind} disabled={readOnly}
              onChange={event=>update({...material,kind:event.target.value as MaterialKind})}>
              <option value="text" disabled={!!node.agent?.dispatch}>文本</option><option value="json">JSON 或网页内容</option><option value="table" disabled={node.agent?.dispatch?.kind==='selection'}>表格</option>
              <option value="image" disabled={!!node.agent?.dispatch}>图片（PNG 或 JPEG）</option>
            </select>
            {!readOnly&&<button type="button" className="button secondary" aria-label={`移除${label}`} disabled={!!node.agent?.dispatch}
              onClick={()=>onChange({...node,inputs:omitEntry(node.inputs,id)})}><Trash2 size={13}/></button>}
          </div>
          <InputSourcePicker graph={graph} target={target} label={label} portOptions={portOptions} options={options}
            mapped={mapped} parentInputs={available} readOnly={readOnly} problem={selectSource?message:undefined}
            onChange={choice=>onInputSource(id,choice)}/>
          {!bound&&!mapped&&<WorkspaceFileField label={`${label} 文件`} value={material.value} readOnly={readOnly}
            kind={material.kind==='image'?'image':undefined}
            problem={!selectSource?message:undefined} onChange={value=>update({...material,value})}/>}
        </div>;
      })}
      {!readOnly&&<button type="button" className="button secondary" disabled={!!node.agent?.dispatch||Object.keys(node.inputs).length>=12} onClick={()=>{
        const keys=Object.keys(node.inputs);
        const id=nextName('material',keys);
        onChange({...node,inputs:{...node.inputs,[id]:{kind:'text' as const,label:`材料 ${id.split('_').at(-1)}`}}});
      }}><Plus size={14}/>添加材料</button>}
    </fieldset>
    <label className="parameter">输出格式
      <select value={node.output.kind} disabled={readOnly||!!node.agent} {...invalidControl(resultProblem,problemId)} onChange={event=>{
        const kind=event.target.value as PurposeContentNode['output']['kind'];
        onChange({...node,output:{kind}});
      }}><option value="text">文本</option><option value="json">JSON</option></select>
    </label>
    <ValidationFieldMessage id={problemId} message={resultProblem}/>
    {node.output.kind==='json'&&<details open={fields?true:undefined}>
      <summary>必需字段</summary>
      <label className="parameter">结果必须包含的字段
        <textarea key={fields} defaultValue={fields} placeholder="每行一个字段名" rows={3} maxLength={4127} disabled={readOnly}
          onBlur={event=>{if(event.target.value!==fields)onChange({...node,output:{kind:'json' as const,
            required_fields:[...new Set(event.target.value.split(/\r?\n/).map(field=>field.trim()).filter(Boolean))]}});}}/>
      </label>
    </details>}
  </div>;
}

export function PurposeOperationSettings({node, graph, outerGraph, parent, subflow, readOnly, portOptions, problem, onChange, onInputSource}: OperationSettingsProps) {
  const problemId = useId();
  if (node.kind === 'content') return <ContentSettings {...{node,graph,parent,subflow,readOnly,portOptions,problem,onChange,onInputSource}}/>;
  const tool = node.kind === 'computer' ? 'app.background_artifact' : node.tool;
  const {capabilities, historical, chooseApplication} = portOptions || {};
  const capability = node.kind === 'computer' ? capabilities?.find(item => item.id === node.capability) : undefined;
  const terminal = !historical && capability?.terminal_only;
  const [section, inputName] = getNodeProblemPath(problem);
  const problemField = problem?.field ?? (section === 'inputs' ? inputName : section);
  const jsonSource = tool === 'excel.combine' && ['source','second_source'].some(name => {
    const binding = graph.bindings.find(item => item.target.node === node.id && item.target.input === name);
    const producer = binding && graph.nodes.find(item => item.id === binding.source.node);
    if (producer && purposeOutputs(producer,portOptions).some(port => port.name === binding.source.output && port.kind === 'json')) return true;
    const mapping = subflow?.input_map.find(item => item.node === node.id && item.input === name);
    if (mapping && parent?.inputs[mapping.port]?.kind === 'json') return true;
    return formatInputValue(node.inputs[name]).toLowerCase().endsWith('.json');
  });
  const inputs = purposeInputs(node, historical).filter(input => input.name !== 'target' || !terminal ||
    node.inputs.target !== undefined || problemField === 'target').filter(input => input.name !== 'record_mapping' ||
    tool.startsWith('data.') || jsonSource || node.inputs.record_mapping !== undefined || problemField === 'record_mapping');
  const capabilityProblem = node.kind === 'computer' && problemField === 'capability' ? problem?.message : undefined;
  const taskProblem = node.kind === 'computer' && problemField === 'task' ? problem?.message : undefined;
  const sectionProblem = !capabilityProblem && !taskProblem && !inputs.some(input => input.name === problemField) ? problem?.message : undefined;
  const joining = String(tool) === 'data.join';
  if (joining && !historical) inputs.sort((a,b) => joinFieldOrder.indexOf(a.name) - joinFieldOrder.indexOf(b.name));
  const recordMapping = (name:string) => {
    const mapping = subflow?.input_map.find(entry => entry.node === node.id && entry.input === name);
    if (!mapping) return node.inputs[name];
    const external = outerGraph?.bindings.some(({target}) => target.node === parent?.id && target.input === mapping.port);
    return external ? null : parent?.inputs[mapping.port]?.value ?? null;
  };
  return <div className="purpose-settings" role={sectionProblem ? 'group' : undefined} {...invalidSection(sectionProblem, problemId)}>
    <ValidationFieldMessage id={problemId} message={sectionProblem} />
    {!node.kind && !historical && <p className="section-hint">{TOOLS[tool].description}</p>}
    {!node.kind&&!historical&&<details><summary>步骤名称和预期结果</summary>
      <label>步骤名称<input value={node.name||''} placeholder={defaultOperationTitle(node)} maxLength={120} disabled={readOnly}
        onChange={event=>onChange({...node,name:event.target.value||undefined})}/></label>
      <label>预期结果<textarea value={node.goal||''} placeholder={TOOLS[tool].description} rows={3} maxLength={4000}
        disabled={readOnly} onChange={event=>onChange({...node,goal:event.target.value||undefined})}/></label>
    </details>}
    {!node.kind&&!historical&&<OperationModePicker node={node} graph={graph} subflow={subflow} parent={parent}
      outerGraph={outerGraph} readOnly={readOnly} onChange={onChange}/>}
    {!node.kind&&!historical&&<GoalCheckSettings key={node.id+':'+tool} node={node} readOnly={readOnly} onChange={onChange}/>}
    {node.kind === 'computer' && <>
      <label className="parameter">要操作的应用
        <select value={node.capability} disabled={readOnly} {...invalidControl(capabilityProblem, problemId)} onChange={event => {
          const capability = capabilities?.find(item => item.id === event.target.value);
          onChange({...node, capability: event.target.value, output: capability ? {kind: capability.output_kind, format: capability.format} : node.output});
        }}>
          <option value="">选择已授权应用</option>
          {node.capability && !capabilities?.some(item => item.id === node.capability) && <option value={node.capability}>此应用当前不可用</option>}
          {capabilities?.map((item,index) => <option key={item.id} value={item.id}>
            {item.choiceLabel || (item.name||`应用 ${index+1}`)+ ' · '+(item.terminal_only?'核对界面状态':item.format.toUpperCase())}</option>)}
        </select>
      </label>
      <ValidationFieldMessage id={problemId} message={capabilityProblem} />
      {!readOnly&&chooseApplication&&<button type="button" className="button secondary" onClick={()=>{
        const bound=graph.bindings.some(item=>item.target.node===node.id&&item.target.input==='source')||
          subflow?.input_map.some(item=>item.node===node.id&&item.input==='source');
        chooseApplication((capability,source,replaceFile)=>onChange({...node,capability:capability.id,
          inputs:!bound&&(replaceFile||!node.inputs.source)&&source?{...node.inputs,source}:node.inputs,
          output:{kind:capability.output_kind,format:capability.format}}));
      }}>选择应用</button>}
      <label className="parameter">操作任务
        <textarea rows={3} maxLength={4000} value={node.task} disabled={readOnly} {...invalidControl(taskProblem, problemId)}
          onChange={event => onChange({...node, task: event.target.value})} />
      </label>
      <ValidationFieldMessage id={problemId} message={taskProblem} />
      {terminal && <p>按授权时指定的界面状态核验。任务完成后会留下核验记录，无需另存文件。</p>}
      {((!historical && capability?.video_content_check) || node.verify_observation) && <label className="parameter">
        <span><input type="checkbox" checked={node.verify_observation === 'video_content'} disabled={readOnly || historical}
          onChange={event => onChange({...node, verify_observation: event.target.checked ? 'video_content' as const : undefined})} />
          要求独立核验窗口中的视频画面</span>
        <small>{historical ? '此步骤要求在提交前独立核验窗口中的视频画面。'
          : capability?.video_content_check && typeof capability.video_reference_ms === 'number'
          ? `用本次素材在 ${capability.video_reference_ms / 1000} 秒的解码画面比对已登记的窗口区域，通过后才提交本步骤。`
          : '当前应用尚未登记视频画面比对条件，此步骤无法通过这项核验。'}</small>
      </label>}
      {historical && <p>{CONTENT_TYPES[node.output.kind]}{node.output.format && ` · ${node.output.format.toUpperCase()}`}</p>}
    </>}
    {inputs.map(input => {
      const field = TOOLS[tool].fields[input.name];
      const managedTarget = !historical && !terminal && input.name === 'target';
      const placeholder = managedTarget ? '留空则保存在本次运行' : field.placeholder;
      const binding = graph.bindings.find(({target}) => target.node === node.id && target.input === input.name);
      const mapped = subflow?.input_map.find(entry => entry.node === node.id && entry.input === input.name)?.port || '';
      const textEditing = tool === 'text.edit' || String(tool) === 'text.edit_preview';
      if (textEditing && node.inputs.mode === 'append' && ['find','before','after'].includes(input.name) && !binding && !mapped) return null;
      const requiredFile = !historical && requiresWorkspaceFile(node, input.name);
      const available = Object.entries(parent?.inputs || {}).filter(([, port]) =>
        portAcceptsKind(port.kind, input) && (input.connectable !== false || port.value !== undefined));
      const target = {node: node.id, input: input.name};
      const options = input.connectable !== false ? listInputSources(graph, target, portOptions) : [];
      const setValue = (value: PurposeValue | undefined) => {
        const inputs = {...node.inputs};
        if (value !== undefined && (value || input.kind === 'directory' || (textEditing && input.name === 'body'))) inputs[input.name] = value;
        else delete inputs[input.name];
        if (textEditing && input.name === 'mode' && value === 'append') {
          delete inputs.find; delete inputs.before; delete inputs.after;
        }
        if (tool === 'excel.analyze' && input.name === 'operation') {
          if (value !== 'difference') delete inputs.baseline;
          if (value !== 'above_threshold') delete inputs.threshold;
        }
        onChange({...node, inputs});
      };
      const analysis = tool === 'excel.analyze' && input.name === 'operation';
      const pageCount = tool === 'browser.interact' && input.name === 'next_pages';
      const imageFormat = tool.startsWith('image.') && input.name === 'format';
      const partialPack = tool === 'archive.pack' && input.name === 'allow_partial';
      const editMode = textEditing && input.name === 'mode';
      const parameter = extensionParameter(tool,input.name);
      const declaredChoices = parameter?.choices && Object.fromEntries(parameter.choices.map(value=>[value,value]));
      const chart = tool === 'data.chart' && input.name === 'chart_type';
      const choices = editMode ? {replace:'替换唯一匹配',append:'追加到末尾'} : analysis ? analysisModes : pageCount ? pageCounts :
        imageFormat ? imageFormats : partialPack ? partialArchive : chart ? {bar:'条形图',pie:'饼图'} : declaredChoices;
      const stored = node.inputs[input.name];
      const value = formatInputValue(stored) || parameter?.default || (pageCount ? '0' : imageFormat ? 'png' : partialPack ? 'no' : chart ? 'bar' : '');
      const outdated = !!choices && !!value && !Object.hasOwn(choices, value);
      const multiline = field.type === 'textarea' || (tool === 'text.write' && input.name === 'body');
      const message = problemField === input.name ? problem?.message : undefined;
      const focusSource = !!mapped || !!binding || (stored === undefined && !!(available.length || options.length));
      const literalProblem = focusSource ? undefined : message;
      const columnMapping = input.name === 'record_mapping' || input.name === 'second_mapping';
      const matchColumn = joining && (input.name === 'left_key' || input.name === 'right_key');
      const second = input.name === 'right_key';
      const extraction = !historical && matchColumn ?
        <MatchColumnField label={input.label} value={stored} recordMapping={recordMapping(second ? 'second_mapping' : 'record_mapping')}
          source={resolveTableColumnSource(node, graph, parent, subflow, outerGraph, second ? 'second_source' : 'source')}
          readOnly={readOnly} problem={literalProblem} onChange={setValue}/> :
        !historical && tool === 'data.transform' && input.name === 'rules' ?
        <TableExtractionFields value={stored} recordMapping={recordMapping('record_mapping')}
          source={resolveTableColumnSource(node, graph, parent, subflow, outerGraph)}
          readOnly={readOnly} problem={literalProblem} onChange={setValue}/> :
        !historical && tool === 'json.select' && input.name === 'selection' ?
          <JsonExtractionFields value={stored} readOnly={readOnly} problem={literalProblem} onChange={setValue}/> : null;
      const literal = choices ? <select value={value} disabled={readOnly} {...invalidControl(literalProblem, problemId, outdated)} onChange={event => setValue(event.target.value)}>
        {analysis && <option value="">选择分析方式</option>}
        {outdated && <option value={value}>{value}（需核对）</option>}
        {Object.entries(choices).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
      </select> : multiline ? <textarea rows={4} value={value} placeholder={field.placeholder} disabled={readOnly} {...invalidControl(literalProblem, problemId)}
        maxLength={parameter?.maxLength ?? (tool === 'text.write' || tool === 'text.edit' || columnMapping || input.name === 'rules' ? 8192 : tool === 'browser.collect' ? 2400 : undefined)}
        onChange={event => setValue(event.target.value)} /> :
        <input value={value} placeholder={placeholder} disabled={readOnly} {...invalidControl(literalProblem, problemId)}
          onChange={event => setValue(event.target.value)} />;
      const control = <div className="parameter" key={input.name}>
        {(options.length > 0 || available.length > 0 || !!mapped || !!binding) && <InputSourcePicker graph={graph} label={input.label} portOptions={portOptions}
          target={target} options={options} mapped={mapped} parentInputs={available} readOnly={readOnly} problem={focusSource ? message : undefined}
          onChange={choice => onInputSource(input.name, choice)} />}
        {!mapped && !binding && (extraction || (requiredFile || typeof stored === 'object'
          ? <WorkspaceFileField label={input.label} value={stored} readOnly={readOnly} problem={literalProblem}
            placeholder={field.placeholder}
            kind={tool === 'word.compose' && input.name === 'image' ? 'image' : undefined} onChange={setValue} />
          : <><label>{input.label}{literal}</label>
            {columnMapping && <small>{tool.startsWith('data.')
              ? '任意 JSON 记录需要设置列映射。CSV、XLSX 或处理后记录可留空。'
              : '指定记录数组的位置和每列对应的字段。若来源本身是记录数组，可省略 records_path。'}</small>}
            <ValidationFieldMessage id={problemId} message={literalProblem} /></>))}
      </div>;
      if (!historical && columnMapping && !binding && !mapped && !stored && !message) {
        return <details key={input.name}><summary>{joining ? input.label + '（高级）' : '高级列映射'}</summary>{control}</details>;
      }
      if (!historical && tool==='word.compose' && input.name==='source' && !binding && !mapped && !stored && !message) {
        return <details key={input.name}><summary>兼容已有来源</summary>{control}</details>;
      }
      return control;
    })}
  </div>;
}
