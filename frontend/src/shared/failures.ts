export type Failure = {code:string;title:string;message:string;next_step:string;technical_details?:string|Record<string,unknown>;
  node_id?:string;step_id?:string;field?:string;input_id?:string;purpose_code?:string;location?:Array<string|number>};

const LEGACY:Record<string,[string,string,string]>={
  ForegroundRequired:['历史前台执行已停用','此运行使用旧版前台配置。','查看历史记录；先核对旧产物，再创建新的后台运行。'],
  FileNotFoundError:['找不到所需文件','这个步骤需要的输入文件不存在。','打开工作空间检查文件相对路径，修正参数后重新校验。'],
  Unsupported:['当前环境暂不支持这个操作','所需应用或应用能力不可用。','确认本机已安装对应程序，再检查该工具支持的输入格式。'],
  WorkflowInvalid:['工作流未通过校验','节点参数、文件路径或依赖关系不完整。','检查相关节点的文件路径和输入来源，修改后重新查看计划。'],
  Denied:['操作已被阻止','输入资源或操作超出当前能力允许的范围。','确认文件位于当前工作目录，并使用该工具支持的格式和参数。'],
  Conflict:['文件或运行状态已改变','当前资源与执行时记录的状态不一致。','刷新工作空间并核对输入和产物；重新校验后再决定下一步。'],
  ReplayBlocked:['需要先核对上次操作','上次动作的结果尚未确认，系统已停止继续执行。','先核对现有产物与执行记录；确认结果前不要重复运行。'],
  TimeoutError:['步骤等待超时','应用没有在规定时间内完成并确认操作。','先检查应用与已有产物；有可用检查点时再从检查点恢复。'],
  ModelError:['模型请求未完成','模型服务或网络请求出现问题。','检查模型服务连接和配置；先核对请求记录，再决定是否重新规划。'],
  BudgetExceeded:['本次运行预算已用尽','工作流达到时间、动作或模型调用上限。','查看已完成步骤和产物，调整任务范围后再开始新运行。'],
  RunCancelled:['运行已取消','取消请求已停止后续动作。','已完成的产物会保留，可在执行结果中查看。'],
};

export function legacyFailure(type='UnknownError',message?:string):Failure{
  const mapped=LEGACY[type]||['操作未完成','这次操作没有成功完成。','检查相关节点的参数与输入文件；保留运行记录以便核对。'];
  return {code:type,title:mapped[0],message:message||mapped[1],next_step:mapped[2],technical_details:{type}};
}

// Translate common recovery instructions at the presentation boundary. Keep codes and
// locations intact so the editor can still lead the user to the right field.
const guidance:Record<string,Pick<Failure,'message'|'next_step'>>={
  WORKFLOW_DOCUMENT_FORMAT:{
    message:'这个文件缺少工作流内容、画布布局或文件名。',
    next_step:'在「更多操作」中选择「导入工作流」，或打开另一份由 FlowCraft 保存的工作流。'},
  WORKFLOW_FILE_CHANGED:{
    message:'这个文件已在其他位置修改，当前编辑无法直接保存。',
    next_step:'先用「另存为」保留当前编辑，再从左侧目录打开最新文件。'},
  DATA_INPUT_INVALID:{
    message:'表格的格式或列名无法识别。',
    next_step:'检查表头和列名。使用 Excel 时检查第一张工作表，使用 JSON 时检查字段与列名的对应关系。'},
  TABLE_COLUMN_MISSING:{
    message:'表格中找不到指定的列。',
    next_step:'核对来源表头和这一步使用的列名。'},
  DATA_RULES_INVALID:{
    message:'当前筛选、排序或汇总设置与表格中的数据不匹配。',
    next_step:'在「节点配置」中核对列名和数据类型。按金额或数量比较时，检查这一列能否转成数字。'},
  INVALID_REFERENCE:{
    message:'这一步找不到所需的输入，或上一步提供的文件类型不匹配。',
    next_step:'在「节点配置」中重新选择文件或前面步骤的结果。'},
  WORKSPACE_ENTRY_MISSING:{
    message:'文件或文件夹可能已被移动。',
    next_step:'点击左侧的「刷新目录」，再选择需要的文件或文件夹。'},
  INVALID_DELIVERABLES:{
    message:'交付结果重名，或其中一项的来源已经不可用。',
    next_step:'在「工作流配置」中为每项结果填写不同的名称，并检查它来自哪一步。'},
};

export function structuredFailure(value:unknown):Failure|null{
  if(!value||typeof value!=='object')return null;
  const candidate=value as Partial<Failure>;
  if(typeof candidate.code!=='string'||typeof candidate.message!=='string'||typeof candidate.next_step!=='string')return null;
  if(candidate.code==='FOREGROUND_REQUIRED')return {...legacyFailure('ForegroundRequired'),code:'FOREGROUND_RETIRED',node_id:candidate.node_id};
  const copy=Object.hasOwn(guidance,candidate.code)?guidance[candidate.code]:undefined;
  return {...candidate,...copy,title:typeof candidate.title==='string'?candidate.title:'操作未完成'} as Failure;
}

export function errorFailure(error:unknown):Failure{
  const attached=error&&typeof error==='object'&&'failure' in error?structuredFailure(error.failure):null;
  if(attached)return attached;
  const message=typeof error==='string'?error:error instanceof Error?error.message:'';
  if(/Failed to fetch|NetworkError|fetch failed/i.test(message))return {code:'LOCAL_SERVICE_UNAVAILABLE',title:'无法连接本地服务',message:'工作空间服务暂时无法连接。',next_step:'确认本地服务正在运行，然后刷新页面。'};
  if(/not found|missing|不存在|找不到/i.test(message))return legacyFailure('FileNotFoundError',/[\u3400-\u9fff]/.test(message)?message:undefined);
  if(/directory.*exist|parent.*directory|目标目录/i.test(message))return {code:'TARGET_DIRECTORY_MISSING',title:'目标目录不可用',message:'输出文件的父目录需要先存在。',next_step:'在工作空间确认目录位置，改用已有目录后重新校验。'};
  if(/unsupported|unavailable/i.test(message))return legacyFailure('Unsupported');
  if(/outside|not permitted|denied|credential|secret/i.test(message))return legacyFailure('Denied');
  if(/cycle|upstream|reference|unknown tool|workflow|字段|依赖/i.test(message))return legacyFailure('WorkflowInvalid',/[\u3400-\u9fff]/.test(message)?message:undefined);
  return legacyFailure('OperationError',/[\u3400-\u9fff]/.test(message)?message:undefined);
}
