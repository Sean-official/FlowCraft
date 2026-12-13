import {Archive,Download,File,FileSpreadsheet,FileText,FolderOpen,Globe,Image as ImageIcon,List,ScanLine,ShieldCheck,Sparkles} from 'lucide-react';

type ImageTool = 'image.crop' | 'image.resize' | 'image.convert';
type FileCollectionTool = 'file.collect' | 'archive.pack' | 'archive.inspect' | 'archive.list' | 'archive.extract';
type DocumentTool = 'document.extract_text' | 'document.extract_structure';
type DataTool = 'data.transform' | 'data.export_csv' | 'data.export_xlsx' | 'data.chart' | 'json.select';
export type ToolName = ImageTool | FileCollectionTool | DocumentTool | DataTool | 'file.inspect' | 'file.find' | 'file.copy' | 'file.verify' | 'fs.list' | 'text.read' | 'text.index' | 'text.edit' | 'text.write' | 'text.summarize' | 'app.save_text' | 'app.background_artifact' | 'archive.create' | 'archive.verify' | 'artifact.reuse' | 'browser.browse' | 'browser.interact' | 'browser.collect' | 'browser.collect_pages' | 'excel.summarize' | 'excel.orders_summary' | 'excel.export_csv' | 'excel.combine' | 'excel.analyze' | 'word.report' | 'word.compose' | 'word.export_pdf';
const imageFields = {
  source:{label:'输入图片',type:'path',placeholder:'选择 PNG 或 JPEG'},
  expected_sha256:{label:'输入图片指纹',type:'sha256',placeholder:'引用图片来源'},
  format:{label:'输出格式',type:'text',placeholder:'PNG'},
  target:{label:'图片保存路径',type:'path',placeholder:'result.png'},
};
const imageSize = {width:{label:'宽度（像素）',type:'integer',placeholder:'宽度'},height:{label:'高度（像素）',type:'integer',placeholder:'高度'}};
export const TOOLS: Record<ToolName,{title:string;description:string;kind:string;fields:Record<string,{label:string;type:string;placeholder:string}>}> = {
  'data.chart': {title:'绘制图表',description:'用已核验的表格数据生成图表',kind:'ACTION',fields:{
    source:{label:'数据表',type:'path',placeholder:'引用上游表格'},expected_sha256:{label:'源表指纹',type:'sha256',placeholder:''},
    label_column:{label:'分类列',type:'text',placeholder:'类别'},value_column:{label:'数值列',type:'text',placeholder:'活动数'},
    chart_type:{label:'图表类型',type:'text',placeholder:'bar（条形图）或 pie（饼图）'},title:{label:'图表标题',type:'text',placeholder:''},
    record_mapping:{label:'JSON 记录列映射（可选）',type:'textarea',placeholder:''},target:{label:'图片保存路径',type:'path',placeholder:'chart.png'}}},
  'json.select': {title:'提取 JSON 字段',description:'按键名和数组下标从绑定材料提取结构化数据',kind:'ACTION',fields:{
    source:{label:'JSON 材料',type:'path',placeholder:'选择 JSON 文件'},expected_sha256:{label:'材料指纹',type:'sha256',placeholder:''},
    selection:{label:'字段路径（JSON 数组）',type:'textarea',placeholder:'["records",0]'},
    target:{label:'结果保存路径',type:'path',placeholder:'result.json'}}},
  'image.crop': {title:'裁剪图片',description:'保留指定像素区域并核验图片',kind:'IMAGE',fields:{...imageFields,
    left:{label:'左侧起点（像素）',type:'integer',placeholder:'0'},top:{label:'顶部起点（像素）',type:'integer',placeholder:'0'},...imageSize}},
  'image.resize': {title:'缩放图片',description:'缩放到指定像素尺寸并核验图片',kind:'IMAGE',fields:{...imageFields,...imageSize}},
  'image.convert': {title:'转换图片格式',description:'转换为 PNG 或 JPEG',kind:'IMAGE',fields:imageFields},
  'file.inspect': {title:'检查文件',description:'读取文件路径与内容指纹',kind:'INPUT',fields:{path:{label:'文件路径',type:'path',placeholder:'source.txt'}}},
  'file.find': {title:'查找文件',description:'在指定目录及子目录中按文件名查找。只有恰好匹配一个文件时才能继续。',kind:'INPUT',fields:{directory:{label:'搜索目录',type:'directory',placeholder:'留空使用工作区根'},pattern:{label:'文件名或通配模式',type:'filename_pattern',placeholder:'report-*.csv'}}},
  'file.collect': {title:'收集文件',description:'在项目目录和子目录核验匹配文件并生成清单',kind:'INPUT',fields:{
    directory:{label:'搜索目录',type:'directory',placeholder:'留空使用项目根'},pattern:{label:'文件名或通配模式',type:'filename_pattern',placeholder:'例如 *.pdf'},
    limit:{label:'最多收集文件数',type:'integer',placeholder:'64'},target:{label:'清单保存路径',type:'path',placeholder:'collected.json'}}},
  'archive.pack': {title:'压缩文件',description:'将文件集合打包为 ZIP，逐项核验文件并保留目录结构。',kind:'ACTION',fields:{
    source:{label:'文件集合',type:'path',placeholder:'连接「收集文件」输出'},expected_sha256:{label:'清单指纹',type:'sha256',placeholder:'引用上游清单'},
    allow_partial:{label:'收集不完整时',type:'text',placeholder:'停止'},target:{label:'归档保存路径',type:'path',placeholder:'bundle.zip'}}},
  'archive.list': {title:'查看压缩包目录',description:'列出 ZIP 中每个文件的路径、大小和内容指纹。',kind:'INPUT',fields:{
    source:{label:'ZIP 归档',type:'path',placeholder:'inputs/bundle.zip'},expected_sha256:{label:'归档指纹',type:'sha256',placeholder:''},
    target:{label:'文件清单保存路径',type:'path',placeholder:'members.json'}}},
  'archive.extract': {title:'解压文件',description:'按压缩包内的完整路径，从 ZIP 中提取一个文件并核对内容。',kind:'ACTION',fields:{
    source:{label:'ZIP 归档',type:'path',placeholder:'inputs/bundle.zip'},expected_sha256:{label:'归档指纹',type:'sha256',placeholder:''},
    member:{label:'压缩包内的文件路径',type:'text',placeholder:'records/report.csv'},
    target:{label:'解压后的保存路径',type:'path',placeholder:'report.csv'}}},
  'archive.inspect': {title:'检查压缩包',description:'使用本机工具独立检查 ZIP 压缩包并生成文件清单。',kind:'CHECK',fields:{
    source:{label:'ZIP 归档',type:'path',placeholder:'选择 ZIP 文件'},expected_sha256:{label:'ZIP 指纹',type:'sha256',placeholder:'引用归档来源'},
    target:{label:'文件清单保存路径',type:'path',placeholder:'archive-members.json'}}},
  'file.copy': {title:'复制文件',description:'受控复制，覆盖前等待审批',kind:'ACTION',fields:{source:{label:'源文件',type:'path',placeholder:'source.txt'},target:{label:'目标路径',type:'path',placeholder:'archive.txt'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'使用上游检查结果'}}},
  'file.verify': {title:'校验产物',description:'比对产物与预期内容指纹',kind:'CHECK',fields:{path:{label:'产物路径',type:'path',placeholder:'archive.txt'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'使用上游检查结果'}}},
  'fs.list': {title:'列出资料',description:'有上限地枚举目录并生成文件清单',kind:'INPUT',fields:{path:{label:'资料目录',type:'directory',placeholder:'inputs'},target:{label:'清单路径',type:'path',placeholder:'outputs/list.json'}}},
  'text.read': {title:'读取文本',description:'验证 UTF-8 文本和内容指纹',kind:'INPUT',fields:{path:{label:'文本路径',type:'path',placeholder:'inputs/weekly.txt'}}},
  'text.edit': {title:'编辑文本',description:'替换唯一一处原文或追加文字，覆盖已存在的文件前等待审批。',kind:'ACTION',fields:{
    source:{label:'源文本文件',type:'path',placeholder:'选择 TXT 或 Markdown 文件'},expected_sha256:{label:'已核验文件指纹',type:'sha256',placeholder:''},
    mode:{label:'编辑方式',type:'text',placeholder:'选择替换或追加'},find:{label:'查找原文',type:'textarea',placeholder:'填写文件中唯一匹配的一段原文'},
    heading:{label:'限定章节标题',type:'text',placeholder:'可省略'},first_line:{label:'起始行',type:'integer',placeholder:'1'},
    before:{label:'匹配处的前文',type:'textarea',placeholder:'可省略'},after:{label:'匹配处的后文',type:'textarea',placeholder:'可省略'},
    last_line:{label:'结束行',type:'integer',placeholder:'包含该行'},
    body:{label:'写入内容',type:'textarea',placeholder:'填写替换或追加的文字'},target:{label:'保存路径',type:'path',placeholder:'notes.md'}}},
  'text.write': {title:'发布文本',description:'将指定内容保存为 UTF-8 文本，覆盖前等待审批',kind:'ACTION',fields:{
    body:{label:'文本内容',type:'text',placeholder:'填写要保存的文本'},target:{label:'保存路径',type:'path',placeholder:'result.txt'}}},
  'text.index': {title:'生成索引',description:'按清单生成文件名、大小及指纹索引',kind:'ACTION',fields:{source:{label:'清单文件',type:'path',placeholder:'outputs/list.json'},target:{label:'索引路径',type:'path',placeholder:'outputs/index-draft.txt'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用清单节点'}}},
  'text.summarize': {title:'生成摘要',description:'调用模型整理授权的合成周报',kind:'MODEL',fields:{source:{label:'周报文件',type:'path',placeholder:'inputs/weekly.txt'},target:{label:'摘要路径',type:'path',placeholder:'outputs/summary-draft.txt'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用读取节点'}}},
  'app.save_text': {title:'应用保存文本',description:'通过独立后台记事本保存并核验文本',kind:'DESKTOP',fields:{source:{label:'文本文件',type:'path',placeholder:'outputs/summary-draft.txt'},target:{label:'目标路径',type:'path',placeholder:'outputs/summary.txt'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用上游文本'}}},
  'app.background_artifact': {title:'后台应用生成产物',description:'由获准后台子任务生成，核验后发布到工作空间',kind:'DESKTOP',fields:{source:{label:'源文件',type:'path',placeholder:'引用上游文件'},target:{label:'发布路径',type:'path',placeholder:'outputs/result.txt'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用上游文件指纹'}}},
  'archive.create': {title:'压缩文件',description:'将单个文件打包为 ZIP，覆盖已有文件前等待审批。',kind:'ACTION',fields:{source:{label:'成员文件',type:'path',placeholder:'outputs/summary.txt'},target:{label:'归档路径',type:'path',placeholder:'outputs/bundle.zip'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用保存节点'}}},
  'archive.verify': {title:'核验归档',description:'检查成员名称、大小与内容指纹',kind:'CHECK',fields:{path:{label:'归档路径',type:'path',placeholder:'outputs/bundle.zip'},source:{label:'预期成员',type:'path',placeholder:'outputs/summary.txt'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用保存节点'}}},
  'browser.browse': {title:'浏览网页',description:'后台只读打开公开 HTTPS 网页，将页面内容保存为 JSON',kind:'BROWSER',fields:{url:{label:'网页地址',type:'url',placeholder:'https://'},target:{label:'输出路径',type:'path',placeholder:'web-page.json'}}},
  'artifact.reuse': {title:'复用历史文件',description:'使用之前运行中已交付且可核验的文件。',kind:'INPUT',fields:{
    run_id:{label:'原运行编号',type:'text',placeholder:'完整运行 ID'},node:{label:'原执行节点 ID',type:'text',placeholder:'交付记录中的生产节点'},
    output:{label:'原输出名',type:'text',placeholder:'交付记录中的输出名'}}},
  'browser.interact': {title:'操作网页',description:'应用公开页面上可读取的筛选并翻页，保存状态和来源',kind:'BROWSER',fields:{
    url:{label:'起始网页地址',type:'url',placeholder:'https://'},filter_name:{label:'筛选字段（可选）',type:'text',placeholder:'页面实际筛选字段'},
    filter_value:{label:'筛选值（可选）',type:'text',placeholder:'页面实际选项'},next_pages:{label:'向后翻页（0–3）',type:'integer',placeholder:'0'},
    target:{label:'结果保存路径',type:'path',placeholder:'web-result.json'}}},
  'browser.collect': {title:'采集网页记录',description:'从获准网页追踪条目和详情，核对后交出表格',kind:'BROWSER',fields:{
    url:{label:'起始网页地址',type:'url',placeholder:'https://'},task:{label:'采集要求',type:'textarea',placeholder:'说明选哪些条目、排序、查哪些字段，以及缺失时怎么填'},
    query:{label:'站内搜索关键词（可选）',type:'text',placeholder:'通过页面上可见的只读搜索框提交'},
    coverage:{label:'结束条件',type:'text',placeholder:'bounded（达到数量）或 exhausted（核实末页）'},
    archive_link_label:{label:'备用归档链接名称（可选）',type:'text',placeholder:'使用网页上可见的链接名称'},
    archive_scope_text:{label:'归档范围文字（可选）',type:'text',placeholder:'原目录和归档页共有的统计范围说明'},
    rank_by:{label:'前 N 名指标列（可选）',type:'text',placeholder:'页面上的确切列名'},
    rank_direction:{label:'排名方向',type:'text',placeholder:'desc（降序）或 asc（升序）'},
    columns:{label:'表格列名',type:'text',placeholder:'名称, 日期, 来源链接'},key_column:{label:'用哪一列去重',type:'text',placeholder:'例如 来源链接'},
    max_records:{label:'最多采集多少条',type:'integer',placeholder:'10'},missing_value:{label:'字段未公开时填写（可选）',type:'text',placeholder:'留空则保持空白'},
    target:{label:'表格保存路径',type:'path',placeholder:'records.csv'}}},
  'browser.collect_pages': {title:'采集网页详情',description:'沿授权页面发现并保存原始资料，供后续步骤筛选或分析',kind:'BROWSER',fields:{
    url:{label:'起始网页地址',type:'url',placeholder:'https://'},task:{label:'采集要求',type:'textarea',placeholder:'说明要采集哪些页面和何时结束'},
    query:{label:'站内搜索关键词（可选）',type:'text',placeholder:'通过页面上可见的只读搜索框提交'},
    search_goal:{label:'核实一条搜索详情（可选）',type:'text',placeholder:'detail'},
    coverage:{label:'结束条件',type:'text',placeholder:'bounded（达到数量）或 exhausted（核实末页）'},
    max_records:{label:'最多采集多少页',type:'integer',placeholder:'10'},target:{label:'资料保存路径',type:'path',placeholder:'pages.json'}}},
  'excel.summarize': {title:'Excel 汇总',description:'后台按 category 汇总 amount，生成工作簿',kind:'OFFICE',fields:{source:{label:'CSV 文件',type:'path',placeholder:'outputs/table.csv'},target:{label:'工作簿路径',type:'path',placeholder:'outputs/summary.xlsx'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用表格提取节点'}}},
  'excel.orders_summary': {title:'Excel 订单汇总',description:'后台筛选 completed，按分类汇总金额并降序排列',kind:'OFFICE',fields:{source:{label:'订单 CSV',type:'path',placeholder:'inputs/orders.csv'},target:{label:'工作簿路径',type:'path',placeholder:'outputs/summary.xlsx'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用订单检查节点'}}},
  'excel.export_csv': {title:'Excel 导出 CSV',description:'后台导出已核验的分类汇总，保留 category,total 两列',kind:'OFFICE',fields:{source:{label:'汇总工作簿',type:'path',placeholder:'outputs/summary.xlsx'},target:{label:'CSV 路径',type:'path',placeholder:'outputs/result.csv'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用 Excel 汇总节点'}}},
  'excel.combine': {title:'合并表格',description:'将表格或 JSON 记录按列对齐，合并为一个 Excel 工作簿。',kind:'OFFICE',fields:{
    source:{label:'第一份数据',type:'path',placeholder:'inputs/source.csv'},expected_sha256:{label:'第一份数据指纹',type:'sha256',placeholder:'引用源表指纹'},
    second_source:{label:'第二份数据（可选）',type:'path',placeholder:'inputs/other.xlsx'},second_sha256:{label:'第二份数据指纹',type:'sha256',placeholder:'引用源表指纹'},
    record_mapping:{label:'JSON 记录列映射',type:'textarea',placeholder:'{"records_path":"/records","columns":{"名称":"name"}}'},
    columns:{label:'保留的列（可选）',type:'text',placeholder:'用逗号分隔实际列名'},target:{label:'结果工作簿',type:'path',placeholder:'combined.xlsx'}}},
  'excel.analyze': {title:'分析数据',description:'在 Excel 中计算分组合计、数值差异或阈值异常',kind:'OFFICE',fields:{
    source:{label:'源表',type:'path',placeholder:'inputs/source.xlsx'},expected_sha256:{label:'源表指纹',type:'sha256',placeholder:'引用源表指纹'},
    operation:{label:'分析方式',type:'text',placeholder:'group_sum / difference / above_threshold'},value:{label:'数值列',type:'text',placeholder:'表中实际列名'},
    group_by:{label:'分组或标识列',type:'text',placeholder:'表中实际列名'},baseline:{label:'基准列',type:'text',placeholder:'比较差异时填写'},
    threshold:{label:'阈值',type:'text',placeholder:'查找异常时填写'},target:{label:'分析结果工作簿',type:'path',placeholder:'analysis.xlsx'}}},
  'word.report': {title:'Word 生成报告',description:'后台将已验证的汇总工作簿整理为固定报告',kind:'OFFICE',fields:{source:{label:'工作簿文件',type:'path',placeholder:'outputs/summary.xlsx'},target:{label:'报告路径',type:'path',placeholder:'outputs/report.docx'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用 Excel 汇总节点'}}},
  'data.transform': {title:'处理表格记录',description:'选列、筛选、排序或分组汇总 CSV、XLSX 与 JSON 记录',kind:'ACTION',fields:{
    source:{label:'源表或 JSON 记录',type:'path',placeholder:'inputs/data.csv'},
    expected_sha256:{label:'源数据指纹',type:'sha256',placeholder:''},
    rules:{label:'数据规则（JSON）',type:'textarea',placeholder:'{"types":{"分数":"number"},"sort":[{"column":"分数","direction":"desc"}]}'},
    record_mapping:{label:'JSON 记录列映射（可选）',type:'textarea',placeholder:'{"records_path":"/records","columns":{"名称":"name"}}'},
    target:{label:'结果记录',type:'path',placeholder:'result.json'}}},
  'data.export_xlsx': {title:'导出纯值 XLSX',description:'由表格或记录直接生成单工作表，并读回单元格的值和类型',kind:'ACTION',fields:{
    source:{label:'源表或 JSON 记录',type:'path',placeholder:'inputs/data.csv'},
    expected_sha256:{label:'源数据指纹',type:'sha256',placeholder:''},
    record_mapping:{label:'JSON 记录列映射（可选）',type:'textarea',placeholder:'{"records_path":"/records","columns":{"名称":"name"}}'},
    target:{label:'工作簿路径',type:'path',placeholder:'result.xlsx'}}},
  'data.export_csv': {title:'导出 CSV',description:'读取工作表或记录，并保存为 UTF-8 CSV',kind:'ACTION',fields:{
    source:{label:'源表或 JSON 记录',type:'path',placeholder:'inputs/data.xlsx'},
    expected_sha256:{label:'源数据指纹',type:'sha256',placeholder:''},
    record_mapping:{label:'JSON 记录列映射（可选）',type:'textarea',placeholder:'{"records_path":"/records","columns":{"名称":"name"}}'},
    target:{label:'CSV 路径',type:'path',placeholder:'result.csv'}}},
  'document.extract_text': {title:'提取文档正文',description:'把 DOCX 正文或 PDF 文本层保存为 UTF-8 文本',kind:'INPUT',fields:{
    source:{label:'DOCX 或 PDF 文件',type:'path',placeholder:'inputs/report.docx'},
    expected_sha256:{label:'源文档指纹',type:'sha256',placeholder:'引用源文档指纹'},target:{label:'正文文本',type:'path',placeholder:'report.txt'}}},
  'document.extract_structure': {title:'提取文档结构',description:'把 DOCX 段落和表格或 PDF 分页文本保存为 JSON',kind:'INPUT',fields:{
    source:{label:'DOCX 或 PDF 文件',type:'path',placeholder:'inputs/report.pdf'},
    expected_sha256:{label:'源文档指纹',type:'sha256',placeholder:'引用源文档指纹'},target:{label:'结构化结果',type:'path',placeholder:'report.json'}}},
  'word.compose': {title:'生成文档',description:'在 Word 中组合正文、表格和内嵌图片',kind:'OFFICE',fields:{
    title:{label:'文档标题',type:'text',placeholder:'填写文档标题'},intro:{label:'导语（可选）',type:'textarea',placeholder:'说明文档用途或材料背景'},
    text:{label:'正文文件',type:'path',placeholder:'inputs/notes.txt'},text_sha256:{label:'正文指纹',type:'sha256',placeholder:''},
    table:{label:'表格文件',type:'path',placeholder:'inputs/data.xlsx'},table_sha256:{label:'表格指纹',type:'sha256',placeholder:''},
    image:{label:'内嵌图片',type:'path',placeholder:'inputs/figure.png'},image_sha256:{label:'图片指纹',type:'sha256',placeholder:''},
    source:{label:'旧版文本或表格来源',type:'path',placeholder:'inputs/source.txt'},expected_sha256:{label:'源文件指纹',type:'sha256',placeholder:'引用源文件指纹'},
    target:{label:'结果文档',type:'path',placeholder:'report.docx'}}},
  'word.export_pdf': {title:'Word 导出 PDF',description:'后台导出报告并校验 PDF 产物',kind:'OFFICE',fields:{source:{label:'Word 报告',type:'path',placeholder:'outputs/report.docx'},target:{label:'PDF 路径',type:'path',placeholder:'outputs/report.pdf'},expected_sha256:{label:'预期内容指纹',type:'sha256',placeholder:'引用 Word 报告节点'}}}
};

export const TOOL_ICONS:Record<ToolName,typeof File>={'json.select':FileText,'data.transform':FileSpreadsheet,'data.export_csv':Download,'data.export_xlsx':FileSpreadsheet,'data.chart':ImageIcon,'archive.extract':Archive,'archive.list':List,'file.collect':FolderOpen,'archive.pack':FolderOpen,'archive.inspect':ShieldCheck,'document.extract_text':FileText,'document.extract_structure':FileText,'image.crop':ImageIcon,'image.resize':ImageIcon,'image.convert':ImageIcon,'file.inspect':ScanLine,'file.find':ScanLine,'file.copy':File,'file.verify':ShieldCheck,'fs.list':FolderOpen,'text.read':File,'text.index':File,'text.write':FileText,'text.edit':FileText,'text.summarize':Sparkles,'app.save_text':File,'app.background_artifact':FileText,'archive.create':FolderOpen,'archive.verify':ShieldCheck,'artifact.reuse':Download,'browser.browse':Globe,'browser.interact':Globe,'browser.collect':Globe,'browser.collect_pages':Globe,'excel.summarize':FileSpreadsheet,'excel.orders_summary':FileSpreadsheet,'excel.export_csv':Download,'excel.combine':FileSpreadsheet,'excel.analyze':FileSpreadsheet,'word.report':FileText,'word.compose':FileText,'word.export_pdf':Download};
