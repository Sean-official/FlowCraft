import {isGoalNode} from '../workflows/legacy/types';
import {isCompletedNodeStatus,nodeArtifact} from './types';
import type {NodeArtifact,Run,RunSummary} from './types';
import type {Source,V3WorkflowSpec} from '../workflows/legacy/types';
import {isFileBacked,outputContent} from '../workflows/legacy/outputs';
import {purposeOutputs} from '../workflows/purpose/operationCatalog';
import {CONTENT_TYPES} from '../workflows/content';
import type {ContentKind} from '../workflows/content';
import {artifactFilename,isManagedArtifactPath,artifactDownloadName,resolveExecutionStep,purposeExecutionLabel,purposeSourceLabel,runDateTime,runToolLabel,resultLocation} from './runLabels';
import {purposeNodeTitle} from '../workflows/purpose/nodeLabels';
import RunOutputValue from './RunOutputValue';

const routeReasons:Record<string,string>={preferred:'使用专用能力',not_covered:'专用能力不覆盖此操作',
  unavailable_before_dispatch:'派发前确认专用能力不可用',no_side_effect:'专用能力确认无副作用后切换'};
function SourceReference({source}:{source:Source}){
  const label=source.title||source.locator;
  return <>{source.kind==='web'&&source.locator.startsWith('https://')
    ?<a href={source.locator} target="_blank" rel="noreferrer" title={source.locator}>{label}</a>
    :<span title={source.locator}>{label}</span>}
    {source.anchor&&<small> · {source.anchor}</small>}</>;
}

function fileDetails(value:NodeArtifact,label:string,workspace?:string,publishPath?:string){
  const {path,...artifact}=value;
  const display=resultLocation(publishPath||path,workspace);
  const filename=artifactFilename(display);
  const managed=isManagedArtifactPath(display);
  return {
    file:{...artifact,name:managed?artifactDownloadName(filename,label):filename},
    location:managed?'本次运行的结果':display,
  };
}

export function hasCompletedRunOutputs(run:Run,workflow:V3WorkflowSpec) {
  return workflow.nodes.some(node=>isCompletedNodeStatus(run.nodes[node.id])&&(isGoalNode(node)
    ? !!(run.outputs[node.id]||run.goal_evidence?.[node.id]) : nodeArtifact(run.outputs[node.id])));
}

export default function RunOutputs({run,workflow,history,workspace,completedOnly=false,onOpenRun}: {
  workspace?:string;
  run:Run;workflow:V3WorkflowSpec;history:RunSummary[];completedOnly?:boolean;onOpenRun:(id:string)=>void;
}) {
  const evidence=run.goal_evidence;
  const steps=completedOnly?workflow.nodes.filter(node=>isCompletedNodeStatus(run.nodes[node.id])):workflow.nodes;
  const goals=steps.filter(isGoalNode).filter(node=>run.outputs[node.id]||evidence?.[node.id]);
  const fixed=steps.filter(node=>!isGoalNode(node)).flatMap(node=>{
    const value=run.outputs[node.id];
    return nodeArtifact(value)?[{node,value}]:[];
  });
  if(!fixed.length&&!goals.length)return !completedOnly&&run.status==='SUCCEEDED'&&!workflow.deliverables?.length
    ?<section className="studio-run-outputs" aria-label="本次运行的成果"><h3>本次运行的成果</h3><p>这次运行没有可查看的成果。</p></section>
    :null;
  const declaredFiles=new Set(workflow.deliverables?.filter(item=>item.source.output==='path').map(item=>item.source.node));
  const upstream=new Set(workflow.edges.map(edge=>edge.source));
  // A requested file may also feed another step. Only infer terminal outputs
  // for workflows with no delivery declarations.
  const isFinal=(id:string)=>workflow.deliverables?.length?declaredFiles.has(id):!upstream.has(id);
  const finalFiles=fixed.filter(({node})=>isFinal(node.id));
  const otherFiles=fixed.filter(({node})=>!isFinal(node.id));
  const previousSteps=new Set(completedOnly&&run.status==='PAUSED'&&run.paused_before
    ?workflow.edges.filter(edge=>edge.target===run.paused_before).map(edge=>edge.source):[]);
  const previousFiles=fixed.filter(({node})=>previousSteps.has(node.id));
  const primary=completedOnly?(previousFiles.length?previousFiles:fixed):finalFiles.length?finalFiles:otherFiles;
  const secondary=completedOnly?fixed.filter(item=>!primary.includes(item)):finalFiles.length?otherFiles:[];
  const runPath=`artifacts/${encodeURIComponent(run.run_id)}`;
  function fixedFile({node,value}:typeof fixed[number]){
    const {operation:authored}=resolveExecutionStep(run.purpose_document,run.purpose_trace,node.id);
    const output=authored&&purposeOutputs(authored).find(port=>port.name==='path');
    const kind=output&&Object.hasOwn(CONTENT_TYPES,output.kind)?output.kind as ContentKind:outputContent(node,'path')||'file';
    const declared=workflow.deliverables?.find(item=>item.source.node===node.id&&item.source.output==='path');
    const task=authored?.kind==='content'&&purposeExecutionLabel(run.purpose_document,run.purpose_trace,node.id);
    const step=task||(authored?purposeNodeTitle(authored):runToolLabel(node.tool));
    const label=declared?.name||step;
    const sources=authored?.kind==='content'?Object.entries(value.provenance?.inputs||{}):[];
    const reused=run.nodes[node.id]==='SUCCEEDED'?run.reused_outputs?.[node.id]:undefined;
    const previous=reused&&history.find(item=>item.run_id===reused.source_run_id);
    const started=runDateTime(previous?.started_utc);
    const name=authored?.kind===undefined?authored?.name?.trim():undefined;
    const filename=declared?.name||name||output?.label||(kind==='file'?'步骤结果':`步骤${CONTENT_TYPES[kind]}`);
    return <div key={node.id} className="run-output-item">
      <h4>{label}</h4>
      <RunOutputValue kind={kind} {...fileDetails(value,filename,workspace)} path={`${runPath}/${encodeURIComponent(node.id)}`} label={label}/>
      {reused&&<details key={run.run_id} className="intermediate-files">
        <summary>查看上次生成的结果</summary>
        <p>{started||'先前运行'} · {label}</p>
        <button type="button" className="button secondary" onClick={()=>onOpenRun(reused.source_run_id)}>查看来源运行</button>
      </details>}
      {isManagedArtifactPath(value.path)&&<details className="intermediate-files"><summary>技术详情</summary>
        <p>文件路径 <code>{value.path}</code></p>
      </details>}
      {!!sources.length&&<details className="intermediate-files"><summary>材料来源</summary>
        <ul>{sources.map(([name,source],index)=>{
          const upstream=source.upstream&&purposeSourceLabel(run.purpose_document,run.purpose_trace,source.upstream);
          const locator=source.url||(!isManagedArtifactPath(source.path)?resultLocation(source.path,workspace):undefined);
          const label=source.label||`材料 ${index+1}`;
          return <li key={name}>{label}{locator&&<> · <SourceReference source={{kind:source.url?'web':'file',locator}}/></>}
            {upstream?` · 来自${upstream}`:!locator&&' · 来自前序步骤'}</li>;
        })}</ul>
      </details>}
    </div>;
  }
  const contents=<>
    {goals.map(node=>{
      const details=evidence?.[node.id];
      const values=run.outputs[node.id];
      const outputs=Object.entries(node.outputs).filter(([name])=>values&&Object.hasOwn(values,name));
      return <article className="legacy-goal-outputs" key={node.id} aria-label={node.goal}>
        <h3>{node.goal}</h3>
        {!outputs.length&&<p>此目标没有可查看的成果。</p>}
        {outputs.map(([name,declaration])=>{
          const value=values[name];
          const result=details?.outputs[name];
          const declared=workflow.deliverables?.find(item=>item.source.node===node.id&&item.source.output===name);
          const label=declared?.name||`${CONTENT_TYPES[declaration.kind]}结果`;
          const resultFile=isFileBacked(declaration)&&nodeArtifact(value)?fileDetails(value,label,workspace,declaration.publish_path):undefined;
          return <div className="run-output-item" key={name}>
            <h4>{label}</h4>
            <RunOutputValue kind={declaration.kind} {...resultFile} value={isFileBacked(declaration)?undefined:value}
              path={resultFile?`${runPath}/${encodeURIComponent(node.id)}/${encodeURIComponent(name)}`:undefined} label={label}/>
            <details className="intermediate-files"><summary>技术详情</summary>
              <p>输出字段 <code>{name}</code></p>
              {nodeArtifact(value)&&isManagedArtifactPath(value.path)&&<p>文件路径 <code>{value.path}</code></p>}
              {result?.verification==='sha256'&&<p>文件内容已核对</p>}
            </details>
            {!!result?.sources?.length&&<ul aria-label="来源">{result.sources.map(id=>{
              const source=details?.sources[id];
              return source&&<li key={id}><SourceReference source={source}/></li>;
            })}</ul>}
            {result?.limitations?.map((limitation,index)=><p key={index}>{limitation}</p>)}
          </div>;
        })}
        {!!details?.observations?.length&&<details className="intermediate-files">
          <summary>执行记录（{details.observations.length}）</summary>
          <ul>{details.observations.map(observation=><li key={observation.id}>
            {observation.operation}{observation.backend?` · ${observation.backend}`:''}
            {observation.route_reason&&routeReasons[observation.route_reason]?` · ${routeReasons[observation.route_reason]}`:''}
          </li>)}</ul>
        </details>}
      </article>;
    })}
    {!!fixed.length&&<>
      {!completedOnly&&<h3>{finalFiles.length&&workflow.deliverables?.length?'已列入交付的文件':'已完成步骤的文件'}</h3>}
      {primary.map(fixedFile)}
      {!!secondary.length&&<details className="intermediate-files">
        <summary>{completedOnly?'其他已完成步骤':'过程文件'}（{secondary.length}）</summary>{secondary.map(fixedFile)}
      </details>}
    </>}
  </>;
  return <section className="studio-run-outputs" aria-label={completedOnly?'本次已有结果':'本次运行的成果'}>
    {completedOnly&&<h3>本次已有结果</h3>}
    {!completedOnly&&workflow.deliverables?.length?<details className="intermediate-files"><summary>查看步骤结果</summary>{contents}</details>:contents}
  </section>;
}
