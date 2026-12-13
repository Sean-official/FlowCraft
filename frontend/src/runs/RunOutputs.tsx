import {isGoalNode} from '../workflows/legacy/types';
import {nodeArtifact} from './types';
import type {NodeArtifact,Run,RunSummary} from './types';
import type {Source,V3WorkflowSpec} from '../workflows/legacy/types';
import {isFileBacked,outputContent} from '../workflows/legacy/outputs';
import {purposeOutputs} from '../workflows/purpose/operationCatalog';
import {CONTENT_TYPES} from '../workflows/content';
import type {ContentKind} from '../workflows/content';
import {artifactFilename,isManagedArtifactPath,artifactDownloadName,resolveExecutionStep,purposeSourceLabel,runDateTime,resolveRunStep,runToolLabel} from './runLabels';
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

function fileDetails(value:NodeArtifact,label:string,publishPath?:string){
  const {path,...artifact}=value;
  const filename=artifactFilename(publishPath||path);
  return {...artifact,name:!publishPath&&isManagedArtifactPath(path)?artifactDownloadName(filename,label):filename};
}

export function hasCompletedRunOutputs(run:Run,workflow:V3WorkflowSpec) {
  return workflow.nodes.some(node=>run.nodes[node.id]==='SUCCEEDED'&&(isGoalNode(node)
    ? !!(run.outputs[node.id]||run.goal_evidence?.[node.id]) : nodeArtifact(run.outputs[node.id])));
}

export default function RunOutputs({run,workflow,history,completedOnly=false,onOpenRun}: {
  run:Run;workflow:V3WorkflowSpec;history:RunSummary[];completedOnly?:boolean;onOpenRun:(id:string)=>void;
}) {
  const evidence=run.goal_evidence;
  const steps=completedOnly?workflow.nodes.filter(node=>run.nodes[node.id]==='SUCCEEDED'):workflow.nodes;
  const goals=steps.filter(isGoalNode).filter(node=>run.outputs[node.id]||evidence?.[node.id]);
  const fixed=steps.filter(node=>!isGoalNode(node)).flatMap(node=>{
    const value=run.outputs[node.id];
    return nodeArtifact(value)?[{node,value}]:[];
  });
  if(!fixed.length&&!goals.length)return null;
  const upstream=new Set(workflow.edges.map(edge=>edge.source));
  const finalFiles=fixed.filter(({node})=>!upstream.has(node.id));
  const otherFiles=fixed.filter(({node})=>upstream.has(node.id));
  const runPath=`artifacts/${encodeURIComponent(run.run_id)}`;
  function fixedFile({node,value}:typeof fixed[number]){
    const {operation:authored}=resolveExecutionStep(run.purpose_document,run.purpose_trace,node.id);
    const output=authored&&purposeOutputs(authored).find(port=>port.name==='path');
    const kind=output&&Object.hasOwn(CONTENT_TYPES,output.kind)?output.kind as ContentKind:outputContent(node,'path')||'file';
    const label=resolveRunStep(run,node.id)?.label||runToolLabel(node.tool);
    const sources=authored?.kind==='content'?Object.entries(value.provenance?.inputs||{}):[];
    const reused=run.nodes[node.id]==='SUCCEEDED'?run.reused_outputs?.[node.id]:undefined;
    const previous=reused&&history.find(item=>item.run_id===reused.source_run_id);
    const started=runDateTime(previous?.started_utc);
    const filename=output?.label||'步骤结果';
    const ordinal=fixed.length>1?` 第 ${fixed.findIndex(item=>item.node.id===node.id)+1} 项`:'';
    return <div key={node.id} className="run-output-item">
      <RunOutputValue kind={kind} file={fileDetails(value,filename+ordinal)} path={`${runPath}/${encodeURIComponent(node.id)}`} label={label}/>
      {reused&&<details key={run.run_id} className="intermediate-files">
        <summary>复用来源</summary>
        <p>{started||'先前运行'} · {label}</p>
        <button type="button" className="button secondary" onClick={()=>onOpenRun(reused.source_run_id)}>查看来源运行</button>
      </details>}
      {!!sources.length&&<details className="intermediate-files"><summary>材料来源</summary>
        <ul>{sources.map(([name,source],index)=>{
          const upstream=source.upstream&&purposeSourceLabel(run.purpose_document,run.purpose_trace,source.upstream);
          const locator=source.url||(!isManagedArtifactPath(source.path)?source.path:undefined);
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
      return <article className="legacy-goal-outputs" key={node.id} aria-label={node.goal}>
        <h3>{node.goal}</h3>
        {Object.entries(node.outputs).filter(([name])=>values&&Object.hasOwn(values,name)).map(([name,declaration])=>{
          const value=values[name];
          const result=details?.outputs[name];
          const file=isFileBacked(declaration)&&nodeArtifact(value)?fileDetails(value,name,declaration.publish_path):undefined;
          return <div className="run-output-item" key={name}>
            <h4>{name}</h4>
            <RunOutputValue kind={declaration.kind} file={file} value={file?undefined:value}
              path={file?`${runPath}/${encodeURIComponent(node.id)}/${encodeURIComponent(name)}`:undefined} label={name}/>
            {result?.verification==='sha256'&&<small>文件内容已读回校验</small>}
            {!!result?.sources?.length&&<ul aria-label="来源">{result.sources.map(id=>{
              const source=details?.sources[id];
              return source&&<li key={id}><SourceReference source={source}/></li>;
            })}</ul>}
            {result?.limitations?.map((limitation,index)=><p key={index}>{limitation}</p>)}
          </div>;
        })}
        {!!details?.observations?.length&&<details className="intermediate-files">
          <summary>实际操作（{details.observations.length}）</summary>
          <ul>{details.observations.map(observation=><li key={observation.id}>
            {observation.operation}{observation.backend?` · ${observation.backend}`:''}
            {observation.route_reason&&routeReasons[observation.route_reason]?` · ${routeReasons[observation.route_reason]}`:''}
          </li>)}</ul>
        </details>}
      </article>;
    })}
    {!!fixed.length&&<>
      {!completedOnly&&<h3>{finalFiles.length?'结果文件':'已完成步骤的文件'}</h3>}
      {(completedOnly?fixed:finalFiles.length?finalFiles:otherFiles).map(fixedFile)}
      {!completedOnly&&!!finalFiles.length&&!!otherFiles.length&&<details className="intermediate-files">
        <summary>过程文件（{otherFiles.length}）</summary>{otherFiles.map(fixedFile)}
      </details>}
    </>}
  </>;
  return <section className="studio-run-outputs" aria-label={completedOnly?'本次已有结果':'本次运行输出'}>
    {completedOnly&&<h3>本次已有结果</h3>}
    {!completedOnly&&workflow.deliverables?.length?<details className="intermediate-files"><summary>本次运行输出</summary>{contents}</details>:contents}
  </section>;
}
