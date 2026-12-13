import {artifactFilename, isManagedArtifactPath, resolveRunStep} from '../runLabels';
import {nodeArtifact, type Run} from '../types';

export function PlanEvidence({run, step, digest}: {run:Run;step:string;digest?:string}) {
  if(!digest)return null;
  const revision=run.plan_revisions?.find(change=>change.node_id===step&&change.evidence_sha256===digest);
  let material:string|undefined;
  for(const id of [step,...(revision?.added_steps??[])]){
    const inputs=run.workflow?.nodes.find(node=>node.id===id)?.inputs;
    const source=inputs?.source;
    if(typeof source==='string'&&inputs?.expected_sha256===digest&&!isManagedArtifactPath(source))material=source;
    else if(source&&typeof source==='object'){
      const artifact=run.outputs[source.node];
      if(nodeArtifact(artifact)&&artifact.sha256===digest)material=isManagedArtifactPath(artifact.path)
        ? resolveRunStep(run,source.node)?.label : artifactFilename(artifact.path);
    }
    if(material)break;
  }
  return <>
    {material&&<p>依据材料 · {material}</p>}
    <details><summary>技术详情</summary><p>依据材料指纹 <code>SHA-256 {digest}</code></p></details>
  </>;
}
