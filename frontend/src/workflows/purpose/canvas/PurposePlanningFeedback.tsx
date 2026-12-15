import {TOOLS} from '../../tools';
import type {PurposePlanningIssue} from '../types';

const stages = {
  response: {title: 'AI 暂未给出可执行步骤', next: '可以重新生成，或自行添加步骤。'},
  parameters: {title: '建议中的步骤设置需要检查', next: '补充各项操作需要的设置，再重新生成。'},
  ports: {title: '建议中的材料或结果需要检查', next: '说明相关步骤需要的材料和应交出的结果，再重新生成。'},
  dependencies: {title: '建议中的连线或执行顺序有误', next: '说明相关步骤的先后顺序和结果去向，再重新生成。'},
};

const graphSections = {
  bindings: '材料连接', order: '运行顺序', input_map: '材料来源', output_map: '结果来源',
  evidence: '完成依据', deliverables: '交付物',
};
const stepFields = {
  tool: '操作', capability: '应用', inputs: '材料与设置', output: '结果', outputs: '结果',
  task: '操作要求', instruction: '处理要求', completion: '完成条件',
};

function inputParameterLabel(name: string | number | undefined) {
  if (typeof name !== 'string') return;
  const labels = new Set(Object.values(TOOLS).flatMap(tool => Object.hasOwn(tool.fields, name) ? [tool.fields[name].label] : []));
  if (labels.size === 1) return labels.values().next().value;
}

function graphPosition(path: (string | number)[], nested = false): string | undefined {
  const [section, index, field, property] = path;
  const number = typeof index === 'number' && Number.isInteger(index) && index >= 0 ? index + 1 : null;
  const scope = nested ? '内部' : '';
  if (section === 'nodes' && number !== null) {
    const step = `${scope}第 ${number} 步`;
    if (!nested && field === 'subflow') return `${step} · ${graphPosition(path.slice(3), true) || '内部步骤'}`;
    const label = typeof field === 'string' && Object.hasOwn(stepFields, field) ? stepFields[field as keyof typeof stepFields] : '';
    const parameter = nested && field === 'inputs' ? inputParameterLabel(property) : undefined;
    return parameter || label ? `${step} · ${parameter || label}` : step;
  }
  if (typeof section !== 'string' || !Object.hasOwn(graphSections, section)) return;
  const label = graphSections[section as keyof typeof graphSections];
  const unit = section === 'bindings' || section === 'order' ? '条' : '项';
  const endpoint = section === 'bindings' && field === 'source' && property === 'output' ? ' · 使用哪个结果'
    : section === 'bindings' && field === 'target' && property === 'input' ? ' · 哪一步接收' : '';
  return `${scope}${number === null ? '' : `第 ${number} ${unit}`}${label}${endpoint}`;
}

function candidatePosition(location: PurposePlanningIssue['location']) {
  if (!Array.isArray(location)) return;
  const path = location[0] === 'workflow' || location[0] === 'subflow' ? location.slice(1) : location;
  const position = graphPosition(path);
  return position ? `建议中的${position}` : undefined;
}

function issueText(issue: PurposePlanningIssue) {
  switch (issue.code) {
    case 'invalid_candidate': {
      const stage = issue.stage && issue.stage !== 'planning' && Object.hasOwn(stages, issue.stage) ? stages[issue.stage] : undefined;
      const legacyPlaceholder = !stage && issue.location?.[0] === 'nodes' && typeof issue.location[1] === 'number'
        && issue.location.length === 2 && !issue.message;
      return {title: stage ? stage.title : legacyPlaceholder ? '整图建议需要具体执行步骤' : 'AI 未能生成有效方案',
        position: candidatePosition(issue.location), detail: issue.message || (stage ? stage.next : undefined)};
    }
    case 'unsupported_capability':
      if (issue.action === 'configure_application') return {title: '建议的本机应用待配置', detail: issue.message};
      if (issue.message) return {title: '当前工作台有能力限制', detail: issue.message};
      return {title: '当前能力暂不支持这一步', detail: issue.label ? `缺少所需操作「${issue.label}」。` : undefined};
    case 'missing_material':
      return {title: '缺少所需材料', detail: issue.message || (issue.label ? `请选择「${issue.label}」。` : '请选择这次任务要使用的材料。')};
    case 'planning_gap':
      return {title: '规划遗漏了已有条件', detail: issue.message};
    case 'no_plan':
      return {title: '规划模型已回复，未给出方案', detail: issue.message || '本次回复未明确说明原因。'};
  }
}

export default function PurposePlanningFeedback({issue, materialReady, onAddSource, onConfigureApplication}: {
  issue: PurposePlanningIssue;
  materialReady?: boolean;
  onAddSource?: () => void;
  onConfigureApplication?: (id:string) => void;
}) {
  const text = issueText(issue);
  if (!text) return null;
  const {title, position, detail} = text;
  return <div className="purpose-issues">
    <div role="status">
      <strong>{materialReady ? '已补充所需材料' : title}</strong>
      {!materialReady && position && <p>{position}</p>}
      {!materialReady && issue.step && <p><strong>受阻步骤</strong> · {issue.step}</p>}
      {!materialReady && issue.needed && <p><strong>所需输入或结果</strong> · {issue.needed}</p>}
      {!materialReady && detail && <p>{detail}</p>}
    </div>
    {issue.action === 'add_source' && onAddSource && <button type="button" className="button secondary" onClick={onAddSource}>补充来源</button>}
    {issue.action === 'configure_application' && issue.application_id && onConfigureApplication &&
      <button type="button" className="button secondary" onClick={()=>onConfigureApplication(issue.application_id!)}>配置建议的应用</button>}
    {!!issue.downstream?.length && <details className="purpose-planning-downstream">
      <summary>后续工作（尚未运行）</summary>
      <ul>{issue.downstream.map((item, index) => <li key={index}>{item}</li>)}</ul>
    </details>}
  </div>;
}
