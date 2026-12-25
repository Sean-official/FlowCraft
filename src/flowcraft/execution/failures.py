"""Locally authored, actionable failures; never echo raw exceptions or secrets."""
import re

from flowcraft.execution.file_policy import Unsupported


CATALOG={
 'VIDEO_FRAME_UNAVAILABLE':('这个时间点没有可提取的视频帧','解码器在指定时间点起未输出视频帧。','核对视频时长及以毫秒表示的时间点。'),
 'CU_PRIVATE_SHELL_DIALOG':('系统文件对话框需要本机操作','窗口可能显示个人目录，本帧和控件文字留在本机，当前操作未能绑定到本次暂存输出。','核对文件操作类型和已登记的交付位置。'),
 'COMPUTER_INVALID_MODEL_ACTION':('视觉模型返回的动作无效','模型已经返回结果，动作格式、帧或目标未通过当前观察校验，本步未发出输入。','核对最后一帧、可用操作与决策记录。'),
 'CU_CLICK_TARGET_UNAVAILABLE':('所选位置缺少可点击目标','模型提供了当前窗口内的坐标。宿主在该位置没有观察到可核验的点击目标，已在派发前停止。','查看本帧控件提供的操作，或重新观察目标窗口。'),
 'CU_VIDEO_CONTENT_UNVERIFIED':('视频画面尚未通过独立核验','本步骤未取得与源素材独立解码结果相符的窗口帧，已停止本节点交付。','核对该能力是否登记了视频观察条件，再查看采样时间、显示区域和保存的窗口帧。'),
 'CU_WINDOW_FRAME_UNAVAILABLE':('后台窗口暂时无法提供有效画面','已核对窗口归属，但窗口绘制未返回可用像素。','查看后台观察记录并核对应用是否已完成加载。'),
 'CU_WINDOW_CONTROLS_INCOMPLETE':('后台窗口的控件信息不完整','已保留本地观测。无法核实敏感控件时，画面不会发送给视觉模型。','查看本次窗口及控件读取记录，核对应用加载状态。'),
 'PUBLIC_SEARCH_FEED':('搜索入口未返回公开结果清单','搜索服务返回的内容无法作为 RSS 或 Atom 读取。','检查所选入口或选用另一个公开搜索源。'),
 'PUBLIC_ATTACHMENT_EVIDENCE':('缺少可读取的链接清单','绑定材料中没有可用的 links 列表。','连接网页快照或公开搜索结果。'),
 'PUBLIC_ATTACHMENT_AMBIGUOUS':('多个附件与描述相符','当前清单中的多个地址匹配所选文字。','查看来源清单并选用更完整的名称或网址片段。'),
 'PUBLIC_ATTACHMENT_MISSING':('来源清单里没有这个附件','当前清单中的链接均未匹配所选文字。','检查已取得的清单、范围和附件名称。'),
 'PUBLIC_ATTACHMENT_FORMAT':('附件内容与格式不符','站点返回的字节无法按所选格式核验。','核对最终链接和实际文件格式，检查是否返回了登录或错误页面。'),
 'FOREGROUND_RETIRED':('历史运行仅供查看','此运行缺少当前工作流要求的后台运行设置。','先核对旧运行是否存在未知效果，再从当前工作流创建新的后台运行。'),
 'APPLICATION_NOT_READY':('应用未形成可操作会话','私有桌面上的应用未能提供可唯一确认的任务材料窗口。','查看本次运行的窗口核验和资源回收记录。使用能够直接打开本次材料且提供可核验窗口的应用。'),
 'APPLICATION_STARTUP_DIALOG_VISIBLE':('应用停在启动对话框','等待任务文档期间，宿主看到了应用的对话框。到等待结束时仍未确认任务文档，业务输入尚未开始。','查看窗口核验和资源回收记录。核对该应用能否直接打开这份材料。'),
 'APPLICATION_APPROVAL_REQUIRED':('需要确认应用启动授权','当前应用或计划版本尚未取得操作者明确授权。','核对启动文件和本次新文档范围，在当前计划下勾选授权后执行。'),
 'APPLICATION_UNSUPPORTED':('该应用入口暂不支持','无法唯一解析为无预设参数的本机 Win32 图形 EXE。','请选择直接打开文本文件的桌面应用；商店、Shell 激活及含预设参数的快捷方式暂不接入。'),
 'APPLICATION_IN_USE':('应用已有运行实例','通用入口为保护既有会话，拒绝启动同一 EXE。','请先自行保存并关闭该应用，或使用已有专用隔离入口；系统不会关闭个人窗口。'),
 'APPLICATION_SOURCE_CHANGED':('需要重新核对应用材料','当前文件的位置或内容与这项应用授权不一致，尚未向应用派发本次任务。','在「选择应用」中打开「管理已授权的应用」，检查文件。需要换用新材料时，请重新选择并授权。'),
 'APPLICATION_BINDING_CHANGED':('应用启动文件已变化','当前所选程序和检查时的启动文件不一致，本次没有保存授权。','重新检查应用并核对启动位置，确认无误后再保存授权。'),
 'APPLICATION_GRANT_LIMIT':('项目应用授权已达上限','本次授权记录无法保存，已有授权仍保留。','减少所选文件数量，或在「管理已授权的应用」中撤销不再使用的授权。'),
 'DESKTOP_PLAN_INVALID':('业务计划未通过校验','节点、依赖或完成条件不符合桌面工作流要求。','检查依赖无环、每个节点有完成条件，文件产物使用获准的 document.txt。'),
 'DESKTOP_PLAN_CONFLICT':('桌面任务当前无法继续','计划版本、展示状态或应用能力不符合当前执行条件。','检查计划与画布版本；能力不支持时修改目标。未知效果请先核对执行记录。'),
 'DESKTOP_NO_PROGRESS':('当前节点没有进展','执行 Agent 已停止选择操作，节点的完成条件仍未满足。','查看最后一帧、目标控件和操作记录，核对可用方法及完成条件。'),
 'APP_DISCOVERY_UNAVAILABLE':('无法刷新系统应用','当前未能读取 Windows 开始菜单中的应用。','请确认当前 Windows 用户可以访问开始菜单，再点击刷新。'),
 'PROJECT_PICKER_BUSY':('文件夹选择器已打开','已有一次新建项目正在等待文件夹选择。','完成或取消当前选择后，再打开新建项目。'),
 'PROJECT_PICKER_TIMEOUT':('文件夹选择超时','文件夹选择器在规定时间内没有收到确认。','重新点击新建项目，选择或新建文件夹。'),
 'PROJECT_PICKER_UNAVAILABLE':('无法打开文件夹选择器','当前未能打开 Windows 本机文件夹选择器。','确认 FlowCraft 在当前 Windows 桌面会话运行，再点击新建项目。'),
 'PROJECT_FOLDER_UNAVAILABLE':('无法访问所选文件夹','所选文件夹已移动、删除或当前不可访问。','重新打开选择器，选择可访问的文件夹。'),
 'PROJECT_FOLDER_PROTECTED':('所选文件夹属于受保护路径','系统保护的工作目录、凭据或运行控制文件夹无法登记为项目。','重新打开选择器，选择用于存放项目资料的文件夹。'),
 'PROJECT_REGISTRY_UNAVAILABLE':('本地项目登记不可用','当前未能完成项目登记。','检查 FlowCraft 本地运行目录的访问权限，然后刷新项目列表。'),
 'INPUT_MISSING':('找不到输入文件','当前节点需要的文件不存在，或已被移动。','打开工作空间确认文件位置，修改节点中的相对路径。'),
 'FILE_MATCH_MISSING':('未找到匹配文件','授权目录内没有符合目录和文件名条件的可见文件。','在工作空间中确认目录和文件名，再修改查找条件。'),
 'FILE_MATCH_AMBIGUOUS':('匹配到多个文件','当前查找条件无法唯一确定下游要处理的文件。','缩小目录范围或填写更具体的文件名后重新运行。'),
 'WORKFLOW_FILE_EXISTS':('工作流文件已存在','指定位置已有同名条目。','改用其他文件名，或在工作空间打开现有文件。'),
 'WORKFLOW_FILE_CHANGED':('工作流文件已变更','当前文件身份或已保存版本与引用不一致。','重新打开文件查看最新版本，或另存当前编辑。'),
 'WORKFLOW_SUGGESTION_STALE':('建议已过期','生成建议后，工作流内容已修改','重新打开工作流，核对最新内容后按需生成。'),
 'WORKFLOW_FILE_BUSY':('此工作流有待处理的运行','工作流正在执行、等待审批或等待恢复。','在「运行」中处理对应记录，再继续编辑或执行。'),
 'WORKSPACE_ENTRY_EXISTS':('同名条目已存在','该目录中已有同名文件或文件夹。','换一个名称后重新提交。'),
 'WORKSPACE_ENTRY_MISSING':('找不到工作空间条目','所选文件或文件夹已移动或不存在。','刷新工作空间后重新选择。'),
 'WORKSPACE_TRASH_UNAVAILABLE':('工作空间回收目录不可用','回收目录无法安全使用，未能移动所选条目。','检查工作空间根目录下的 .flowcraft-trash 和访问权限，再重新操作。'),
 'INPUT_FORMAT':('输入格式不符合要求','输入内容与这项能力支持的格式不一致。','检查节点的输入格式；表格提取需单个 category、amount 表格，Office 能力需对应 CSV、XLSX 或 DOCX。'),
 'INPUT_TOO_LARGE':('文件超出处理上限','输入文件或目录超过了这项能力的大小／数量限制。','使用较小的文件或拆分资料，再创建新运行。'),
 'TEXT_EDIT_NOT_FOUND':('没有找到待替换原文','文件中没有匹配的文字。','核对绑定文件及查找文字。'),
 'TEXT_EDIT_AMBIGUOUS':('待替换原文不唯一','文件中存在多个匹配位置。','将相邻文字一并填入查找和替换内容，以指定一处。'),
 'DOCUMENT_INPUT_INVALID':('无法读取文档','文件结构、保护方式或正文超出文档读取能力。','选择普通 DOCX 或未加密、带文本层的 PDF。'),
 'PDF_PAGE_SELECTION':('PDF 页码范围不适用','一个或多个所选页码不在文档范围内，或选页表达式无法识别。','核对这份文件的页数，按从 1 开始的页码或范围填写，例如 3,1-2。'),
 'DOCUMENT_NO_TEXT':('PDF 缺少可读文本','所有页面均未提取到文本。','使用带文本层的 PDF，或准备页面图片并按需使用图像理解。'),
 'DATA_INPUT_INVALID':('无法读取表格材料','数据与 CSV、XLSX 或结构化记录契约不一致。','检查列名及数据，使用工作簿首个工作表，或为 JSON 记录填写列映射。'),
 'ARCHIVE_MEMBER_AMBIGUOUS':('归档成员名称不唯一','ZIP 中存在重复名称或仅大小写不同的名称。','核对归档成员清单，选择成员名称唯一的归档。'),
 'ARCHIVE_MEMBER_NOT_FOUND':('没有找到指定归档成员','成员名称与归档中的完整相对路径不匹配。','核对成员清单，保留目录、大小写及完整文件名。'),
 'DATA_RULES_INVALID':('数据处理规则不适用','规则内容、涉及的列或字段类型未通过检查。','核对配置中的实际列名，明确数字和布尔列，再应用筛选、排序或聚合。'),
 'JSON_SELECTION_INVALID':('JSON 路径不适用','所选字段或数组位置未指向可读的对象或数组。','检查原材料和选择路径。'),
 'AGENT_CAPABILITY_MISSING':('节点缺少所需能力','本次运行无法通过可发现的工具完成所需转换。','查看节点运行记录并调整节点配置。'),
 'AGENT_TOOL_AUTHORIZATION':('节点需要额外授权','节点要求的工具或材料超出本次已确认的范围。','在工作流中核对并调整节点允许的工具或材料，再开始运行。'),
 'AGENT_TOOL_NOT_LOADED':('节点尚未载入工具','节点请求的工具不在当前已载入的目录中。','先检索已授权的工具，再调用。'),
 'MATERIAL_DISPATCH_CHOICE':('需要确认处理依据','实际材料与原规则不一致。','在候选项中选择正确的列或路径，再从当前步骤继续。'),
 'MATERIAL_DISPATCH_UNAVAILABLE':('无法确定处理依据','材料中没有可安全核对的候选项，或候选范围过大。','请核对材料、列名和提取路径，缩小范围后再运行。'),
 'TARGET_DIRECTORY_MISSING':('输出目录不存在','指定输出位置的父目录尚不存在。','从工作空间复制一个现有目录的相对路径。'),
 'RESOURCE_CHANGED':('文件或版本已发生变化','输入、产物或工作流与已确认的版本不一致，已停止后续动作。','在运行详情中核对变化。输入文件有意更新时，请重新选择文件或核对上游产物，再运行当前版本。'),
 'INVALID_REFERENCE':('节点引用未连接正确','输入来源不存在，或其结果类型与当前节点不匹配。','为此输入选择一个类型匹配的上游结果。'),
 'INVALID_WORKFLOW':('工作流尚未配置完整','节点参数、依赖或能力不符合工作流规则。','检查缺失的参数、节点连线和输入类型，修正后再次校验。'),
 'WORKFLOW_DOCUMENT_FORMAT':('工作流文件格式不匹配','工作流文件需要 workflow、layout 和 filename 三个字段。','导入可执行的工作流定义，然后保存到当前工作空间。'),
 'INVALID_DELIVERABLES':('交付清单需要调整','交付物名称重复，或所选节点输出已不可用。','打开「管理交付物」，为每项填写不同的名称并确认输出来源。'),
 'DELIVERY_UNAVAILABLE':('交付快照不可用','本次运行的交付快照未经核验或已不可读取。','查看原运行和交付记录。已成功的运行可在提供归档重试时重试。'),
 'DELIVERY_CLEANED':('交付快照已清理','这次运行的受管文件已进入清理，历史交付清单仍可查看。','选择最近成功交付或已保留的版本。'),
 'WORKFLOW_VERSION_RETIRED':('工作流格式已更新','此工作流缺少当前版本或使用了已退役版本。','请用当前版本重新创建工作流。'),
 'DELIVERY_ARCHIVE_FAILED':('交付快照保存未完成','本次运行的交付快照尚未完整保存。','可重试归档已经核验的原运行结果。'),
 'INVALID_REQUEST':('请求参数不正确','提交的字段、类型或内容长度不符合要求。','检查当前表单；若导入 JSON，请使用导出的工作流格式，不要附带额外字段。'),
 'SESSION_EXPIRED':('本地会话已失效','服务重启或页面会话变化后，原会话不能继续提交操作。','先导出尚未同步的工作流，再刷新页面获取新会话；不会自动重试执行。'),
 'ACCESS_DENIED':('超出允许的操作范围','目标不在当前授权工作目录内，或属于隐藏、凭据、运行控制资源。','只选择工作空间内可见的文件和目录；本页面不能切换到任意磁盘位置。'),
 'HOLDOUT_SCOPE':('超出本次留出范围','此项目使用本地合成材料、原生操作和文本模型。','使用项目内的合成文件和原生操作，模型材料请选择文本、表格或结构化数据。'),
 'WORKSPACE_UNAVAILABLE':('工作空间暂不可用','服务绑定的工作目录已被移动、删除，或无法访问。','恢复该目录后刷新；如需更换工作根目录，请停止服务后以 --workspace 指定现有目录启动。'),
 'DIRECTORY_MISSING':('找不到这个目录','目录不存在或已被移动。','返回工作空间根目录，刷新后重新选择。'),
 'NOT_DIRECTORY':('这里是文件，不是目录','当前路径不能作为目录浏览。','返回上一级目录，再选择文件夹。'),
 'PERMISSION_DENIED':('文件或目录无法访问','当前程序没有访问权限，或文件正被其他程序占用。','检查文件是否被占用以及目录访问权限；不会自动修改系统权限。'),
 'MODEL_NOT_CONFIGURED':('模型尚未配置','后端未找到可用的模型凭据。','在本机后端配置模型后重启服务，或在画布中手动添加固定操作。'),
 'MODEL_AUTH':('模型服务认证失败','当前模型凭据或模型访问权限不可用。','检查本机模型配置和账户权限，不要在聊天或前端输入密钥。'),
 'MODEL_QUOTA':('模型服务额度不足','模型服务拒绝了本次请求，未自动重试。','检查账户可用额度后再发起生成。'),
 'MODEL_RATE_LIMIT':('模型服务请求受限','模型服务暂时限制请求频率，未自动重试。','稍后再明确发起规划，避免连续点击生成。'),
 'MODEL_CONNECTION':('无法连接模型服务','本次请求的网络连接失败。','检查网络连接并核对本次请求状态。'),
 'MODEL_TIMEOUT':('模型请求超时','在等待时限内未收到可用的模型回复。','核对本次请求状态后再处理。'),
 'MODEL_SERVICE_UNAVAILABLE':('模型服务暂时不可用','模型服务未能处理本次请求。','确认模型服务恢复后再处理。'),
 'MODEL_FAILED':('模型未返回可用结果','本次模型请求未完成或结果不符合要求。','可重新生成，或继续手工编排步骤。'),
 'MODEL_RESPONSE_UNUSABLE':('模型未返回可用结果','本次回复没有提供可处理的结果。','可重新生成，或继续手工编排步骤。'),
 'MODEL_CONTINUATION_UNAVAILABLE':('本次运行无法继续','当前无法从停止的步骤继续。','查看当前运行状态和已完成的结果。'),
 'MODEL_CONTENT_AUTHORIZATION':('需要本次 AI 内容处理授权','本次运行尚未确认将所选材料及处理要求发送给指定的 OpenAI 模型。','核对材料和模型，再确认本次运行。'),
 'CONTENT_IMAGE_FORMAT':('图片材料无法读取','内容处理需要单帧 PNG 或 JPEG，且图片须通过格式和尺寸核验。','选择可正常打开的 PNG 或 JPEG 图片。'),
 'GOAL_MODEL_AUTHORIZATION':('目标节点需要模型授权','本次运行未授权把目标、输入和操作结果发送给模型。','在运行前核对数据范围并授权模型。'),
 'GOAL_WORKSPACE_AUTHORIZATION':('文件超出本次授权范围','本次运行只允许读取已确认的工作空间条目。','在运行前选择可以交给模型处理的文件或目录。'),
 'GOAL_TABLE_FORMAT':('无法读取项目表格','文件类型、实际内容或表格大小超出读取能力。','使用带唯一列名的 UTF-8 CSV 或受支持的 XLSX。XLSX 读取首个工作表中的标量和已缓存的值。'),
 'GOAL_TABLE_COLUMNS':('表格列名不匹配','选列包含重复名称或文件中不存在的名称。','先读取表头，再使用实际且互不重复的列名。'),
 'TABLE_COLUMN_AMBIGUOUS':('表格列名有歧义','多个表头在统一大小写、全半角和空白后匹配同一名称。','查看来源表头，按原样填写要使用的列名。'),
 'TABLE_COLUMN_MISSING':('找不到指定的列','表格中没有与当前设置匹配的列。','核对来源表头和这一步使用的列名。'),
 'PIE_RENDERER_UNAVAILABLE':('饼图绘制工具不可用','本机未能完成饼图绘制。','可以确认改用条形图，或停止后检查绘图环境。'),
 'PIE_DATA_LIMIT':('这组数据不适合绘制饼图','饼图需要非负数、正的合计和有限的分类数量。','核对数据，或确认是否改用条形图展示原始数值。'),
 'EXCEL_RECORD_MAPPING':('记录列映射需要调整','整合 JSON 记录需要唯一的 Excel 列名及其对应的记录字段。','填写含 columns 的 JSON 对象。数组位于对象内时，使用 records_path 指向数组。'),
 'EXCEL_RECORD_INPUT':('无法读取 JSON 记录','记录路径必须指向对象数组，映射列须提供文本、布尔值、Excel 可表示的数字或空值。','检查记录路径和字段类型。超过 Excel 数字精度的值可在来源中写成文本。'),
 'GOAL_EXTERNAL_REQUEST_BLOCKED':('当前只能读取已登记的公开来源','节点已接触本地输入或产物，新的搜索词或链接可能把本地内容带给外部站点。','在节点输入中填写已知的公开链接，或在读取本地资料前完成搜索。'),
 'GOAL_OPERATION_DENIED':('操作未获准使用','模型请求的操作未登记为本次运行可用的能力。','检查本次运行的环境授权和可用能力。'),
 'GOAL_RESOURCE_UNAVAILABLE':('目标所需资源不可用','获准的输入或后端当前不能提供所需资料。','查看节点证据中的失败操作，核对文件位置、格式或环境状态。'),
 'PUBLIC_WEB_AUTHORIZATION':('需要本次公开网页读取授权','浏览网页节点只在操作者确认本次读取范围后执行。','核对工作流中的 HTTPS 地址，再授权执行。'),
 'PUBLIC_WEB_URL_INVALID':('网页地址无效','浏览网页节点需要一条完整的公网 HTTPS 地址。','将地址直接填入节点的网页地址栏。'),
 'PUBLIC_PAGE_UNAVAILABLE':('公开网页暂时无法读取','后台浏览器未取得可交付的页面快照。','检查地址、页面访问条件和格式，再确认是否重新执行。'),
 'PUBLIC_WEB_SCOPE':('网页目标超出本次授权','读取在进入该目标前停止。已核实的页面资料仍保留在本次运行中。','核对入口和已授权的站点范围。'),
 'PUBLIC_WEB_NETWORK':('本机客户端无法读取网页','本机 HTTP 客户端报告联网错误。','查看技术详情中的失败阶段，核对本机网络后再处理。'),
 'PUBLIC_WEB_ENCODING':('网页响应编码不受支持','当前网页使用本机公开网页读取器暂不支持的 HTTP 内容编码。','查看失败位置与此前已核实的页面资料。'),
 'PUBLIC_WEB_PAGE_RESTRICTED':('当前页面限制只读采集','已观察到登录、交互表面或无法取得静态结果的条件。','查看采集停止位置和已核实来源。'),
 'PUBLIC_WEB_SEARCH':('未能到达可核验的站内搜索结果','本次没有取得与任务关键词关联的可核验结果页，排名与发布已停止。','查看明确观察到的搜索入口及最后读取的页面。'),
 'PUBLIC_WEB_SEARCH_DETAIL':('搜索详情尚待核实','本次已观察到相关结果。详情需要匹配所选结果的链接和可见内容。','查看搜索结果、所选链接及详情的前后帧。'),
 'PUBLIC_WEB_NO_PROGRESS':('网页连续三次操作未取得进展','已保留最后确认的搜索阶段和相关页面。','从界面操作历史核对目标控件及每次结果。'),
 'PUBLIC_WEB_COVERAGE':('网页来源覆盖范围未核实','已保留可核实资料。依赖完整结果的分析与发布尚未执行。','核对最后读取的来源及缺少的末页或记录。'),
 'PUBLIC_WEB_DECISION':('模型的网页采集操作无法核验','模型给出的操作、记录或完成依据未通过观察核对。','查看已核实来源及停止位置。'),
 'BROWSER_COLLECTION_AUTHORIZATION':('需要网页采集授权','本次运行需要使用所列的公开来源与执行模型来采集记录。','请确认来源及模型后执行。'),
 'IMAGE_INPUT_INVALID':('无法加工这张图片','图片未通过解码、尺寸或区域核验。','核对 PNG／JPEG 文件和填写的区域尺寸。'),
 'FILE_COLLECTION_INVALID':('无法读取文件集合','清单的文件路径、数量或成员无效。','连接「收集文件」的输出，再校验工作流。'),
 'FILE_COLLECTION_PARTIAL':('文件集合不完整','有匹配文件未收集或无法读取。','检查收集范围，或在归档步骤确认只归档已收集文件。'),
 'BROWSER_COLLECTION_INCOMPLETE':('网页记录尚未采集完成','后台浏览器未能核实剩余记录或结束条件，已核实的记录保留在本次运行中。','页面可访问后，可继续原运行。'),
 'GOAL_INCOMPLETE':('目标尚未达到完成条件','现有观察和可用操作无法核对全部交付要求。','查看实际操作和来源，补充材料或缩小完成条件。'),
 'GOAL_MODEL_RESPONSE':('模型未返回可用的目标操作或交付物','模型结果未匹配已声明的操作、输出或来源。','检查目标的交付格式与完成条件后创建新运行。'),
 'PLANNING_FAILED':('生成的工作流未通过校验','模型生成的图仍存在参数或依赖问题。','可重新生成，或继续手工编排步骤。'),
 'BUSY':('当前已有任务在执行','单执行器正在处理其他工作流或规划。','等待当前任务结束，或查看执行记录并取消后再操作。'),
 'NEEDS_REVIEW':('操作结果需要人工核对','上次操作可能已经产生效果，已阻止自动重放。','核对实际文件和执行记录后再处理；不要反复重试同一动作。'),
 'COMPUTER_LIST_FOCUS_UNCONFIRMED':('已选中，尚未打开','后台执行器未能确认列表项或所属列表可以接收打开动作。原运行保留已核验的选择记录。','在运行证据中查看已选中的目标。'),
 'COMPUTER_TARGET_UNRESOLVED':('未定位到可操作的目标','本步输入尚未发出，私有窗口已关闭。已核验的导航动作保留在原记录中。','核对最后一次窗口观察与目标描述，修订任务后重新运行。'),
 'TIMEOUT':('操作等待超时','目标程序或文件操作未在时限内确认完成。','先核对实际产物和执行记录，确认状态后处理；不要直接重复输入或保存。'),
 'CANCELLED':('运行已停止','取消或桌面条件变化已阻止后续操作，已完成的效果会保留。','查看已有产物；如需继续，请确认状态后创建新运行。'),
 'BUDGET_EXCEEDED':('运行预算已用尽','时间、动作次数或模型用量达到本次运行上限。','查看已完成步骤与产物，调整任务范围后创建新运行。'),
 'APPLICATION_UNAVAILABLE':('目标应用不可用','所需程序、已验证版本或后台接口尚未就绪。','确认本机已安装并初始化所需应用；隔离失败不会自动切换前台。'),
 'FOREGROUND_REQUIRED':('历史前台执行已停用','这是旧版前台运行留下的错误记录。','查看历史记录；如需执行，请创建新的后台运行并先核对旧产物。'),
 'OPERATOR_REJECTED':('已拒绝覆盖操作','你已拒绝这次覆盖，目标文件保持原样。','已拒绝的运行不能恢复；如需更改，请核对后创建新运行。'),
 'NOT_FOUND':('记录不存在或不属于当前空间','未找到可用的工作流、运行或产物。','刷新列表，选择当前工作空间的记录。'),
 'INTERNAL_ERROR':('本次操作未完成','服务未能确认这次操作的结果，后续步骤已停止。','展开技术详情记录错误类型，刷新执行记录核对状态；不要盲目重复执行。'),
}


def tagged(error,code,*,field=None,node_id=None):
    if not isinstance(code,str) or code not in CATALOG:raise ValueError('Unknown locally authored failure code')
    error.user_failure_code=code
    error.user_failure_field=field;error.user_failure_node=node_id
    return error


def failure_for(error=None,*,code=None,node_id=None,field=None):
    kind=type(error).__name__ if error is not None else 'RequestError'
    text=str(error) if error is not None else ''  # Used only for classification, never returned.
    node_id=node_id or getattr(error,'user_failure_node',None)
    field=field or getattr(error,'user_failure_field',None)
    if node_id is None and kind=='WorkflowInvalid':
        match=re.fullmatch(r'(?:Unknown tool|Input fields or types are invalid|Reference must name an upstream dependency|Reference output is missing or has the wrong type|Expected SHA-256 must be lowercase hexadecimal) on node ([A-Za-z][A-Za-z0-9_]{0,47})',text)
        if match:node_id=match.group(1)
    code=code or getattr(error,'user_failure_code',None)
    if not isinstance(code,str) or code not in CATALOG:
        if kind=='ModelError':
            code=('MODEL_NOT_CONFIGURED' if 'not configured' in text else 'MODEL_QUOTA' if 'insufficient_quota' in text
                  else 'MODEL_RATE_LIMIT' if '429' in text or 'rate_limit_exceeded' in text
                  else 'MODEL_AUTH' if any(s in text for s in ('invalid_api_key','permission_denied','model_not_found','HTTP 401','HTTP 403'))
                  else 'MODEL_CONNECTION' if 'network request failed' in text
                  else 'MODEL_TIMEOUT' if 'timed out' in text else 'MODEL_FAILED')
        elif kind=='ReplayBlocked':code='NEEDS_REVIEW'
        elif any(s in text for s in ('resources did not close','cleanup could not be confirmed')):code='NEEDS_REVIEW'
        elif kind=='PlanningFailed':code='PLANNING_FAILED'
        elif kind in {'RunCancelled','DesktopStopped'}:code='CANCELLED'
        elif kind=='BudgetExceeded':code='BUDGET_EXCEEDED'
        elif isinstance(error,FileNotFoundError):code='INPUT_MISSING'
        elif isinstance(error,NotADirectoryError):code='NOT_DIRECTORY'
        elif isinstance(error,PermissionError):code='PERMISSION_DENIED'
        elif isinstance(error,TimeoutError):code='TIMEOUT'
        elif isinstance(error,UnicodeError) or kind in {'BadZipFile','ParseError','InvalidOperation','JSONDecodeError'}:code='INPUT_FORMAT'
        elif 'directory must already exist' in text:code='TARGET_DIRECTORY_MISSING'
        elif any(s in text for s in ('Reference must','Reference output','reference','upstream dependency')):code='INVALID_REFERENCE'
        elif any(s in text for s in ('Another FlowCraft workflow','already being continued','already started')):code='BUSY'
        elif kind=='WorkflowInvalid':code='INVALID_WORKFLOW'
        elif kind=='ForegroundRequired':code='FOREGROUND_RETIRED'
        elif kind=='Unsupported':code='APPLICATION_UNAVAILABLE'
        elif kind=='Conflict':code='APPLICATION_UNAVAILABLE' if 'Office task failed without foreground fallback' in text else 'RESOURCE_CHANGED'
        elif kind=='Denied':
            code=('OPERATOR_REJECTED' if text=='Operator rejected this action' else
                  'ACCESS_DENIED' if any(s in text for s in ('outside','Secret','credential','symbolic','redirect','registered','not permitted','reparse'))
                  else 'INPUT_TOO_LARGE' if any(s in text for s in ('limit','exceeds','bound')) else 'INPUT_FORMAT')
        else:code='INTERNAL_ERROR'
    title,message,next_step=CATALOG[code]
    value={'code':code,'title':title,'message':message,'next_step':next_step,
           'technical_details':f'{kind} · {code}'}
    if code in _PUBLIC_WEB_FAILURES.values() and (web_reason := getattr(error, 'public_web_reason', None)) in _PUBLIC_WEB_FAILURES:
        value['technical_details'] += f' · {web_reason}'
    if isinstance(node_id,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}',node_id):value['node_id']=node_id
    if isinstance(field,str) and (field in {'source','path','target','url','expected_sha256','nodes','edges','goal','inputs','name'}
            or code=='TABLE_COLUMN_AMBIGUOUS' and field in {'rules','columns','second_source','group_by','baseline','value'}
            or code=='PDF_PAGE_SELECTION' and field in {'pages','second_pages'}):
        value['field']=field
    return value


_PUBLIC_WEB_FAILURES = {
    'search_feed':'PUBLIC_SEARCH_FEED', 'link_evidence':'PUBLIC_ATTACHMENT_EVIDENCE',
    'link_ambiguous':'PUBLIC_ATTACHMENT_AMBIGUOUS', 'link_missing':'PUBLIC_ATTACHMENT_MISSING',
    'attachment_format':'PUBLIC_ATTACHMENT_FORMAT',
    **dict.fromkeys(('network_timeout', 'network_dns', 'network_tls', 'network_connect', 'network_auth',
                     'network_proxy_auth', 'network_response', 'network_response_limit', 'network_client',
                     'network_destination'), 'PUBLIC_WEB_NETWORK'),
    'network_encoding': 'PUBLIC_WEB_ENCODING',
    'scope': 'PUBLIC_WEB_SCOPE', 'popup_scope': 'PUBLIC_WEB_SCOPE',
    **dict.fromkeys(('authentication', 'browser_dialog', 'file_picker', 'download', 'read_only',
                     'snapshot_unavailable', 'navigation_failed'), 'PUBLIC_WEB_PAGE_RESTRICTED'),
    'coverage': 'PUBLIC_WEB_COVERAGE', 'resource_limit': 'PUBLIC_WEB_COVERAGE',
    'search_unavailable': 'PUBLIC_WEB_SEARCH',
    'search_detail_unverified': 'PUBLIC_WEB_SEARCH_DETAIL', 'no_progress': 'PUBLIC_WEB_NO_PROGRESS',
    'invalid_action': 'PUBLIC_WEB_DECISION', 'model_decision': 'PUBLIC_WEB_DECISION',
}


def public_web_failure(error, *, collection=False):
    reason = getattr(error, 'code', None)
    code = _PUBLIC_WEB_FAILURES.get(reason, 'BROWSER_COLLECTION_INCOMPLETE' if collection else 'PUBLIC_PAGE_UNAVAILABLE')
    result = tagged(Unsupported('The authorized public page read did not produce a verified result'), code)
    result.public_web_reason = reason
    return result


def http_failure(status,detail):
    text=detail if isinstance(detail,str) else ''
    if status==403:code='SESSION_EXPIRED' if any(s in text for s in ('会话','确认','操作者')) else 'ACCESS_DENIED'
    elif status==404:code='NOT_FOUND'
    elif status in {400,413,422}:code='INVALID_REQUEST'
    elif status==409:code='BUSY' if any(s in text for s in ('正在','在执行','未完成运行')) else 'RESOURCE_CHANGED'
    elif status==502:code='MODEL_FAILED'
    else:code='INTERNAL_ERROR'
    return failure_for(code=code)
