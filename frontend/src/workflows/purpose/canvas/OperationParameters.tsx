import {ChevronRight, FolderOpen, Settings2} from 'lucide-react';
import {visibleFilename} from '../nodeFacts';
import {resolveTableColumnSource, parseTableProjection} from '../extractionRules';
import {TableExtractionFields} from '../settings/ExtractionFieldSettings';
import {type OperationEditorProps, isExportTool, hasInputBinding, OperationModePicker} from '../settings/OperationModePicker';

export function OperationParameters(props:OperationEditorProps & {onConfigure:()=>void; onPickFile?:()=>void}) {
  const {node,readOnly,onConfigure,onPickFile} = props;
  const {tool,inputs} = node;
  if(readOnly)return null;
  if(isExportTool(tool))return <OperationModePicker {...props} compact/>;
  if(tool==='file.inspect'||tool==='text.read'){
    if(hasInputBinding(props,'path'))return null;
    const name=visibleFilename(inputs.path)||'选择文件';
    return <div className="operation-param">
      <button type="button" aria-label={'来源文件 · '+name} title={name} onClick={onPickFile||onConfigure}>
        <FolderOpen size={14} aria-hidden="true"/><span>{name}</span><ChevronRight size={14} aria-hidden="true"/>
      </button>
    </div>;
  }
  if(tool!=='data.transform'&&tool!=='json.select')return null;
  const projection=tool==='data.transform'&&parseTableProjection(inputs.rules);
  const source=projection&&resolveTableColumnSource(node,props.graph,props.parent,props.subflow,props.outerGraph);
  const canPick=projection&&Object.keys(projection.rules).every(key=>key==='select')&&
    !hasInputBinding(props,'rules')&&!hasInputBinding(props,'record_mapping')&&!inputs.record_mapping&&
    (projection.fields||source);
  const configure=<button type="button" className="purpose-text-button" onClick={onConfigure}>
    <Settings2 size={13} aria-hidden="true"/>{tool==='data.transform'?'配置表格':'选择字段'}
  </button>;
  if(!canPick)return <div className="operation-configure">{configure}</div>;
  return <div className="operation-fields">
    <div><span>保留字段</span>{configure}</div>
    <TableExtractionFields compact value={inputs.rules} source={source||undefined} readOnly={false}
      onChange={rules=>props.onChange({...node,inputs:{...inputs,rules}})}/>
  </div>;
}
