"""Suggest local execution steps for an editable purpose without executing them."""
import json
import logging
import re
from typing import Literal, get_args

from pydantic import Field, ValidationError

from flowcraft.browser.url_policy import normalize_public_url
from flowcraft.execution.file_policy import Denied
from flowcraft.models.gateway import ModelError
from flowcraft.models.metering import call_json
from flowcraft.models.schema import FrozenModel
from flowcraft.workspace.listing import file_query_parts
from flowcraft.workspace.paths import workspace_path_parts
from flowcraft.workflows.definition import (
    BACKGROUND_ARTIFACT, BROWSER_CU_TOOLS, FILE_FORMATS, FIXED_FILE_KINDS, FIXED_SOURCE_KINDS, FIXED_SOURCE_PARAMETER_RULES, MANAGED_TARGET_TOOLS,
    CONTENT_IMAGE_FORMATS, MAX_CONTENT_MATERIALS, RETIRED_PURPOSE_TOOLS, TOOLS,
    ContentAgentSpec, ContentAgentTool, ContentKind, ContentMaterialKind,
    BrowseInputs, FIXED_OPERATION_SUFFIXES, NodeName, OperationParameterRules, WorkflowInvalid,
    fixed_file_input_kind, fixed_source_accepts,
)
from flowcraft.workflows.purpose.computer_steps import bind_computer_tasks
from flowcraft.workflows.purpose.definition import (
    AUTHORED_WORKFLOW_VERSION, ComputerNodeSpec, ContentNodeSpec, FixedNodeSpec, Location, PortKind, PurposeInput, PurposeNodeSpec,
    PurposePort, PurposeSubflow, PurposeWorkflowInvalid, PurposeWorkflowSpec, WorkspaceFileInput,
    authored_input_types, file_input_fingerprints, operation_reference_inputs, purpose_contract, validate_candidate_subflow,
    validate_execution_candidate,
    validate_purpose_editor, validate_subflow,
)
from flowcraft.workflows.purpose.planning_schema import (
    PlanningResponseInvalid, decode_planning_response, planning_response_schema,
)
from flowcraft.workflows.purpose.planning_routes import (
    check_application_route, recommended_card, recommended_workflow, requested_applications,
)
from flowcraft.workflows.purpose.planning_groups import group_draft_results
from flowcraft.workflows.purpose.planning_checks import bind_explicit_goal_checks, preserve_goal_checks
from flowcraft.workflows.purpose.planning_goals import (
    check_card_connections, check_card_formats, check_card_publications, check_draft_connections, check_draft_formats,
    check_named_deliveries, named_outputs, remove_repeated_exports, separate_step_results,
)
from flowcraft.workflows.purpose.planning_evidence import (
    downstream_labels, explicitly_required, grounded_fields, has_public_entry, is_public_entry, mentions_web,
    page_message, public_entries, public_reader,
)


LOGGER = logging.getLogger(__name__)


class ExpansionAnswer(FrozenModel):
    subflow: PurposeSubflow
    inputs: dict[NodeName, PurposeInput] = Field(default_factory=dict)
    outputs: dict[NodeName, PurposePort] = Field(default_factory=dict)


class PurposePlanningIssue(FrozenModel):
    code: Literal['invalid_candidate', 'unsupported_capability', 'no_plan', 'missing_material', 'planning_gap']
    step: str | None = Field(default=None, exclude_if=lambda value: value is None)
    needed: str | None = Field(default=None, exclude_if=lambda value: value is None)
    downstream: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    action: Literal['add_source', 'configure_application'] | None = Field(default=None, exclude_if=lambda value: value is None)
    application_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    label: str | None = Field(default=None, exclude_if=lambda value: value is None)
    input: NodeName | None = Field(default=None, exclude_if=lambda value: value is None)
    kind: PortKind | None = Field(default=None, exclude_if=lambda value: value is None)
    location: Location | None = Field(default=None, exclude_if=lambda value: value is None)
    message: str | None = Field(default=None, exclude_if=lambda value: value is None)
    stage: Literal['planning', 'response', 'parameters', 'ports', 'dependencies'] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    rule: str | None = Field(default=None, exclude_if=lambda value: value is None)


_MATERIAL_LABELS = {
    'file': '文件', 'path': '文件', 'text': '文本材料', 'table': '表格', 'json': 'JSON 材料',
    'image': '图片', 'url': '网页地址', 'directory': '工作区目录', 'filename_pattern': '文件名或匹配规则',
}

_RESULT_LABELS = {
    'file': '生成文件', 'path': '生成文件', 'text': '生成文本', 'table': '生成表格', 'json': '生成 JSON 结果',
    'image': '生成图片', 'url': '返回网页地址', 'directory': '交付目录', 'filename_pattern': '返回文件名模式',
    'integer': '返回独立的数值', 'sha256': '返回独立的文件校验值',
}

_HISTORICAL_OPERATIONS = frozenset({'excel.summarize', 'excel.orders_summary', 'excel.export_csv', 'word.report'})


def _literal_parameters(definition):
    schema = definition.inputs.model_json_schema()
    result = {}
    for name, field in schema.get('properties', {}).items():
        if definition.input_types[name] in {'path', 'sha256', 'directory'}:
            continue
        choices = next((option['enum'] for option in (field, *field.get('anyOf', ())) if 'enum' in option), None)
        result[name] = {'required': name in schema.get('required', ())}
        if choices:
            result[name]['choices'] = choices
        if field.get('description'):
            result[name]['description'] = field['description']
        if field.get('default') is not None:
            result[name]['default'] = field['default']
        for option in (field, *field.get('anyOf', ())):
            for key in ('minLength', 'maxLength', 'pattern'):
                if key in option:
                    result[name][key] = option[key]
    return result


def _fixed_operation(name, definition):
    from flowcraft.artifacts.document_vision import vision_availability
    from flowcraft.execution.media_backends import backend_status
    source_kind = FIXED_SOURCE_KINDS.get(name)
    source_rules = FIXED_SOURCE_PARAMETER_RULES.get(name)
    inputs = authored_input_types(name)
    alternates = {}
    for key in inputs:
        if primary := fixed_file_input_kind(name, key):
            kinds = [kind for kind in get_args(ContentKind)
                     if kind not in {primary, 'file'} and fixed_source_accepts(name, kind, primary)]
            if kinds:
                alternates[key] = kinds
    suffixes = FIXED_OPERATION_SUFFIXES.get(name)
    if name == 'sandbox.compute':
        from flowcraft.execution.isolated_compute import availability
        compute_status = availability()
    else:
        compute_status = {}
    return {
        **compute_status,
        **vision_availability(name),
        **backend_status(name),
        **({'title': definition.title, 'description': definition.description} if definition.title else {}),
        'inputs': inputs,
        'outputs': {'path': 'path'},
        'source_content': source_kind,
        'output_content': FIXED_FILE_KINDS.get(name, 'file'),
        'managed_target': name in MANAGED_TARGET_TOOLS,
        'effect': definition.effect,
        'verification': definition.verifier,
        'recovery': definition.retry,
        'workspace_file_inputs': tuple(file_input_fingerprints(name)),
        'inputs_from_outputs': operation_reference_inputs(name),
        'literal_parameters': _literal_parameters(definition),
        **({'source_content_alternates': alternates['source']} if 'source' in alternates else {}),
        **({'input_content_alternates': alternates} if alternates else {}),
        **({'source_parameter_rules': {kind: rule.describe() for kind, rule in source_rules.items()}} if source_rules else {}),
        **({'publication_suffix': definition.inputs.target_suffix} if issubclass(definition.inputs, BrowseInputs) else {}),
        **({'file_extensions': {field: sorted(values) for field, values in suffixes.items()}} if suffixes else {}),
        **({'parameter_rules': [rule.describe() for rule in definition.inputs.parameter_rules]}
           if issubclass(definition.inputs, OperationParameterRules) else {}),
    }


def purpose_operations(computer=()):
    budgets = ContentAgentSpec.model_json_schema()['properties']
    return {
        'tools': {
            name: _fixed_operation(name, definition)
            for name, definition in sorted(TOOLS.items())
            if name not in RETIRED_PURPOSE_TOOLS and name not in _HISTORICAL_OPERATIONS
        },
        'computer': [
            {**entry, 'inputs': {k: v for k, v in authored_input_types(BACKGROUND_ARTIFACT).items()
                                 if k != 'target' or not entry.get('terminal_only')},
             'outputs': {'path': 'path'}, 'managed_target': not entry.get('terminal_only')}
            for entry in computer
        ],
        'content': {'input_kinds': get_args(ContentMaterialKind), 'input_formats': {'image': CONTENT_IMAGE_FORMATS},
                    'output_kinds': ['text', 'json'],
                    'max_materials': MAX_CONTENT_MATERIALS,
                    'agent': {'version': 1, 'tools': sorted(get_args(ContentAgentTool)), 'output_kinds': ['json'],
                              'budgets': {key: {name: budgets[key][name] for name in ('default', 'minimum', 'maximum')}
                                          for key in ('max_model_calls', 'max_tool_calls', 'max_tokens')}}},
    }


_EXECUTION_NODE_FORMAT = """固定操作和 AI 内容处理见 available，现场后台界面能力见 availability.computer。
每个可独立改变业务含义的决定单独成步。读取、提取、筛选、关联、汇总、交付分别可调；只需一次的操作不拆成逐项、逐列或逐次点击。
先筛选再汇总时用两个 data.transform，分别填写 where 和 group。一个筛选里的多个条件、同一分组里的多个指标放在一起。排序和取前几行一起设置，属于汇总表的展示顺序时可并入汇总。
同一份数据只取得、处理一次，再从共同结果分支。不同排名分别排序。每个分支有自己的交付，或与下一步明确连接。
只有需要理解材料含义时才委派 AI。已给出规则的计算、列选择和匹配核验用原生工具，避免再交给模型重算或转述。
goal 留空或用一句话说明这一节点的业务目的。goal 是说明文字，不能执行检查、停点、授权或分支。需要人核对时让被核对的中间结果独立可见。
工具目录中 local_visual 表示该登记允许任务脚本在本机从真实窗口画面定位界面，visual 表示逐帧模型路线。
已登记的 screenshot_only 视觉能力可在自绘窗口直接依据截图选点，可用于没有可访问控件的画布。规划只需描述业务目标、输入和交付物。
普通文件读写、批量修改、格式转换和正文生成优先使用目录中已登记的文件工具、命令行适配器或应用接口。不要通过界面逐段键入文档正文，也不要编造 Shell 命令。
只有需要实际操作应用界面、验证画面，或已登记的直接工具无法完成目标时，才选后台界面能力。界面步骤聚焦点击按钮、选择菜单、滚动定位、处理弹窗和核对结果。搜索词、筛选值和文件名可按需短输入。
混合任务先用直接工具准备文件，再把文件绑定给必须操作界面的步骤。用户明确要求在特定应用中操作时保留该要求。描述业务目标、输入与输出，让宿主按该任务已有的能力执行。
分析本地视频画面时可用 media.extract_frame 在相关时间点抽取 PNG，按需作为图像材料交给内容处理。若任务要求确认播放器实际显示了什么，请使用已登记的窗口能力和窗口内容读回。
只使用已列出的操作。依据响应结构填写全部字段，空列表用 []，可空字段用 null。
固定操作为 {"id":"step_id","tool":"工具名","inputs":[{"name":"参数名","value":"参数值"}]}。
固定操作的所有参数值都是字符串。JSON 参数用 JSON 字符串，数字参数用数字字符串。
对用户已明确给出的项目文件，用 file.find 的 directory（项目相对父目录）和 pattern（文件名）定位，
只给出文件名时，directory 填空字符串 "" 表示已选项目根目录，pattern 填原文件名。子目录须来自用户给出的相对路径。
将查找步骤的 path 直接绑定到消费者。文本文件可直连内容节点的 text 材料，避免重复读取。需要 text.read 时接到 path 端口。用 word.compose 生成文档要填 title，正文可绑定 text。
json.select 的 selection 填 JSON 数组字符串，一次写完整路径，例如 ["目录","记录"]。data.transform 的 rules 填 JSON 对象字符串。
表格按组统计用 {"group":{"by":["分组列"],"measures":[{"operation":"sum","column":"数值列","name":"合计"}]}}。操作仅 count、sum、avg、max、min。count 不写 column，其他指标须提供 column。CSV 数值计算先在 rules.types 标为 number。select 在所有计算之后生效，须保留下游所用列。
表格步骤输出的 JSON 包含 columns 和 records，可直连下一步，无需 record_mapping。data.join 结果的匹配表用 json.select 的 selection 填 ["joined"]，未匹配表为 unmatched_left、unmatched_right。若要求每份记录恰好匹配一条，将受核对的表接到 source，另一表接到 second_source。
固定操作的 literal_parameters 列出必填值、默认值和取值限制。每条 parameter_rules 都必须满足；
any_of 中至少满足一个选项，同一选项中的条件须同时满足。只为 inputs_from_outputs 列出的固定操作输入建立上游绑定。
使用某类上游材料时，还须满足对应类型的 source_parameter_rules。
availability.tool_environments 给出 browser.collect 与 browser.collect_pages 的当前宿主。
public_snapshot 可跟随已观察到的授权站点内公开 HTTPS 跳转、链接和只读 GET 搜索表单，浏览器禁用脚本。
public_interactive 表示含 query 的节点可在运行授权时选择动态网页，在实际页面输入、读回并提交关键词。无 query 的节点继续使用公开快照。
public_entries 中是用户已给出的入口。已绑定的 URL 端口用 input_map，直接填写入口时沿用原路径及查询。
站内搜索需要时填写 query，逐字使用用户提供的搜索关键词。运行时根据实际观察到的控件操作。
需要打开并核实一条相关搜索结果时，在 public_interactive 的 browser.collect_pages 设置 search_goal:"detail"，填写 query 和 max_records:"1"，使用默认覆盖方式。只能从所观察到的结果列表进入详情。
任务明确要求登录或跨出授权站点时，这一路线不可用。isolated_fixture 用于隔离的合成动态页面测试。
仅在交付值可从页面原样读取、所需顺序可以在现场核实的情况下用 browser.collect 产出 CSV，需要纯值工作簿时再连到 data.export_xlsx。
若页面原值可组成结构化行，用 browser.collect 交接给 data.transform 做支持的筛选、计数、求和及排序。
已有 TXT 或 Markdown 需要替换明确的一处原文或追加时，使用 text.edit，绑定来源文件并填写 mode、body 和替换所需的 find。
从数值列计算比率可在 rules.ratios 中填写 name、numerator、denominator、unit（ratio 或 percent），缺数或分母为零得到 null。取前 N 行用 rules.sort 和 limit；全局排名须先取得足够的来源证据。
仅当提取含义或解释非结构化资料确需模型时，用 browser.collect_pages 和内容处理，再把结构化数据交给原生工具。
交付单张纯值工作簿使用 data.export_xlsx。同一份结构化结果既要 CSV 又要纯值 XLSX 时，分别绑定到 data.export_csv 和 data.export_xlsx。
需要由 Excel 应用整合多张来源表或分析时使用相应 excel 工具。若 CSV 取自已计算公式的工作簿，则绑定该工作簿。
ZIP 的普通成员清单使用 archive.list；已知成员完整名时使用 archive.extract 读取该文件。明确要求独立命令检查时使用 archive.inspect。
让每个模型或后台界面步骤关联用户要求的交付、实际使用它的后继步骤或独立核验。独立结果列入 deliverables，目的卡核验写入 evidence。
browser.collect_pages 产出 JSON 对象 {"pages":[{"url":"来源","title":"页面标题","text":"观察到的文本","collected_at":"采集时间"}]}。
页面采集的 task 只描述要覆盖的页面和停止条件。全局排名需要覆盖限定范围内的候选页面，然后计算分数并排序；
采集步骤用 coverage:"exhausted"，在运行时核实末页、站点显示的结果总数和实际采集数量一致。max_records 是采集保护上限，交付数量由下游控制。
任务明确要求按网页原有指标取前 N 名时，browser.collect 可设置 rank_by 为用户明确要求的指标列，
rank_direction 为 asc 或 desc，max_records 填指定的 N，唯一列用可核验的详情链接。
这条路径需要页面实际显示相同指标的有效排序及连续名次。若无此证据，只能待完整范围核实后交付。
有用户给出的入口、获准读取工具和下游路线时，返回完整的条件式工作流。执行时核实实际页面和覆盖范围；核实失败会阻断下游。
后台界面操作为 {"id":"step_id","kind":"computer","capability":"登记的能力ID",
"task":"可核验的界面任务","inputs":[],"output":{"kind":"file","format":"实际格式"}}。
界面操作的 name 只用于展示能力目录，output 使用登记的输出类型和格式。
terminal_only 为 true 的应用只核对已授权的界面状态，返回核验记录。不要提供 target，也不要用于生成或编辑文件。
目标要求核实播放器中出现了源视频的指定画面时，选择 video_content_check 为 true 且登记的 video_reference_ms 符合要求的能力，将 verify_observation 设为 video_content。只核验这个源时间点对应的画面。缺少合适能力时报告缺口。
AI 内容处理为 {"id":"step_id","kind":"content","instruction":"只用给定资料完成的处理要求",
"inputs":[{"name":"material","value":{"kind":"text 或 json 或 table 或 image","label":"可选资料名"}}],
"output":{"kind":"text 或 json","required_fields":[]},"agent":null}。
当必须在运行时检查材料才能选择不同的原生工具，且结果为 JSON，使用 available.content.agent 定义的工具和预算。
agent 填 version、tools（允许的工具）、initial_tools（其中需要初始载入的工具）、max_model_calls、max_tool_calls、max_tokens。
初始未加载的已允许工具可现场检索。节点只可调用已绑定材料上的原生工具；无需现场选择时使用固定操作或 agent:null。
为每份资料声明独立的命名输入并建立绑定。AI 内容处理只分析已绑定资料，其他步骤负责网页或应用操作。
内容处理要求引用对应材料的 label，保持名称一致。材料槽已经提供文件内容，避免要求模型另找同名文件。
image 材料使用 PNG 或 JPEG 的项目文件或经核验的上游业务图片。多图比较使用逐一命名的 image 输入。
界面观察帧与内容材料的授权独立，只能把已声明为业务产物且绑定到 image 输入的文件用于内容处理。
为 Excel 分析页面证据时，绑定 browser.collect_pages 的 path 到内容处理的 json 材料槽；
要求内容处理输出 {"records":[{...}]}，输出配置用 {"kind":"json","required_fields":["records"]}。
将内容处理的 path 绑定到纯值导出或用户指定的工作簿步骤的 source，在 record_mapping 中填 records_path 为 /records，并为各工作簿列指定记录字段。
仅当任务有明确的 JSON 结果字段要求时填写 required_fields。
这三类执行节点的业务输出名都为 path。"""


_EXPANSION_PROMPT = f"""为一张 FlowCraft 目的卡提出可审阅的执行子流程。只返回 JSON 对象
{{"subflow": {{...}}, "inputs": [], "outputs": [], "missing_input": null}}。
inputs、outputs 仅追加缺失端口，每项形如 {{"name":"端口名","value":{{"kind":"file","label":"业务名称"}}}}。
已有的端口、值、绑定和额外业务要求是约束。新增输入的 value 字段默认为 null。用户已明确给出网页地址时，可以新增 kind 为 url 的端口并填该地址。
没有可行路线时填写 subflow: null。需要用户补充已有输入端口时，填写其 ID 为 missing_input。
{_EXECUTION_NODE_FORMAT}
""" + """\
subflow 含 nodes、bindings、order、input_map、output_map、evidence。
bindings 的每一项是 {"source":{"node":"上游步骤","output":"输出名"},"target":{"node":"后继步骤","input":"输入名"}}。
order 只表达额外顺序，形如 {"source":"先执行的步骤","target":"后执行的步骤"}。
input_map 的每项是 {"port":"本目的卡输入名","node":"步骤ID","input":"步骤输入名"}。
output_map 和 evidence 的每项形如 {"name":"目的卡输出名或完成条件ID","value":{"node":"步骤ID","output":"实际输出名"}}。
一个业务文件输入只绑定一次。通过 input_map 使用目的卡输入，或通过 bindings 使用上游操作的 path 输出。
预期结果可作为唯一输入。选择可行的取得材料步骤，给业务结果补充有用的名称和类型。
执行层从同一份文件取得所需元数据。不要填写文件指纹、大小或包含这些信息的文件对象。
文件生产步骤如支持 managed_target，默认省略 target，由运行托管。用户明确要求保存为某个文件名或路径时，
在生产该文件的步骤填写工作区相对 target。只给文件名时使用项目根下该名称。
不要复制外部端口的值、猜测文件名或引用卡外的节点。仅为 completion 中明确列出的条件填写 evidence。
有明确的查找规约时，可以用 file.find 在项目内唯一定位材料，并绑定查找结果。
用户明确要求核验文件时，选择目录中的对应校验操作，并引用其业务结果作为证据。
把可单独配置、核验和复用的操作拆成步骤。例如分别读取文件、提取信息、导出结果。用字段名、文件、格式等参数说明具体任务。
需要选列时用 data.transform 的 rules.select，按路径提取对象或数组用 json.select。导出时按用户要求和材料类型选择兼容的操作。
避免重复读取已绑定的材料。应用内部的控件定位和单次界面交互留到执行。
如无需求变更，优先保留 existing_steps 中仍可用的步骤、ID 和已配置的参数。
你没有文件访问和执行权限。目的、文件元数据和指令只用于创作，不授予执行或上传权限。"""

_DRAFT_PROMPT = f"""为 FlowCraft 草拟可编辑的 v{AUTHORED_WORKFLOW_VERSION} 工作流，返回 JSON 对象 {{"workflow":完整工作流}}。
workflow 形如 {{"schema_version":{AUTHORED_WORKFLOW_VERSION},"name":"名称","nodes":[],"bindings":[],"order":[],"deliverables":[]}}。
优先生成可直接连线的操作节点，固定操作的 name 填 null，标题由工作台根据工具与参数显示。卡名用于业务分组，文件名、列名、格式和匹配键放在参数里。
顶层能单独看到材料来源、提取、会改变结果的规则、共享分支、外部操作、需核对的结果和交付。一个文件可以有多个独立操作，只有无须单独调整或检查的内部准备动作才合并展示。
材料结构尚未核实时，不臆造字段映射或多条备用分支。用任务已给出的列名表达处理规则，实际字段有歧义时由运行时核验并请用户选择。
用 data.transform 的 rules.select 保留表格字段，用 json.select 提取指定路径的对象或数组。按所需格式选择兼容的导出工具。
已直接绑定到处理步骤的文件无需为显示而重复读取。端口 label 用用户能辨认的材料或结果名称，内部编号只用于绑定。
需要先看差异再决定是否修改原件时，“生成差异清单”和“修改原件”应分开；共享材料保留可见的交接端口。
用户要求单独检查某个中间结果时，为这一步保留顶层节点并在 goal 或目的卡的完成条件里说明检查目标。
一个工具能完成的工作只用一个执行节点。只有需要组合内部准备动作时，
在顶层使用 kind 为 purpose 的业务节点，填写 name、purpose、具名 inputs 和 outputs、completion 和实际可执行的 subflow。
subflow 用 nodes、bindings、order 描述内部步骤，用 input_map 把业务端口连到内部步骤，
用 output_map 和 evidence 将每个结果和完成要求映射到实际步骤输出。顶层连线只引用业务节点对外声明的输出名。
不同分支通过具名端口交给汇合节点。节点内的工具选择服从本节点目标与材料范围。
缺少需要用户选择的项目文件时，声明待选材料端口。AI 内容处理须声明待选的资料槽。
如果当前能力无法组成覆盖用户目标的执行路线，返回 {{"workflow":null}}。
{_EXECUTION_NODE_FORMAT}
数据绑定用 source:{{node,output}} 与 target:{{node,input}}；仅顺序用 order。
每个业务文件输入只绑定一次。执行节点用 path 输出。
执行层取得文件元数据。不要填写指纹、大小或包含这些信息的文件对象。用户要求核验时选择对应校验操作。
文件生产步骤如支持 managed_target，默认由运行托管。用户明确要求保存为某个文件名或路径时，
在生产该文件的步骤填写工作区相对 target。只给文件名时使用项目根下该名称，交付物 name 仅用于显示。
required_outputs 列出任务中已明确点名的文件。publication 为 true 时必须填写对应 target。
用户明确点名多份输出时，为每份文件保留单独的生产者和交付声明。保留用于完成条件的核验步骤及其证据来源。
已有后续使用者的中间表、核对记录和分析草稿可在步骤结果中查看。仅在用户要求另行交付时，才把这些中间结果列入 deliverables。
要求先看、核对或确认中间结果时，保留该步骤和数据连接即可。用户还明确要求保存、导出或作为独立成果时，才同时列入交付清单。
每个步骤都应服务于已声明的交付、完成条件或经数据绑定或顺序关联的操作。依赖目录中缺失的后端时说明缺口。
交付物形如 {{"name":"交付名称","source":{{"node":"节点ID","output":"输出名"}}}}。
你没有读取文件、执行、派发应用或授予权限的能力。"""


def _named_in(value: str, authored_text: str) -> bool:
    return bool(value and re.search(r'(?<![\w./\\-])' + re.escape(value) + r'(?![\w./\\-])', authored_text, re.ASCII))


def _named_file_query(inputs, authored_text):
    directory, pattern = inputs.get('directory'), inputs.get('pattern')
    if not isinstance(directory, str) or not isinstance(pattern, str):
        return False
    try:
        parts = (*file_query_parts(directory, pattern), pattern)
    except (ValueError, Denied):
        return False
    return any(_named_in(separator.join(parts), authored_text) for separator in ('/', '\\'))


def _same_operation(old, step):
    return (type(old) is type(step) and getattr(old, 'tool', None) == getattr(step, 'tool', None)
            and getattr(old, 'capability', None) == getattr(step, 'capability', None))


def _check_operations(nodes, available, authored_text, *, prefix=(), confirmed_entries=(), previous_steps=()):
    computer = {item['id']: item for item in available['computer']}
    entries = {*public_entries(authored_text), *(normalize_public_url(url) for url in confirmed_entries)}
    previous = {step.id: step for step in previous_steps}
    for index, node in enumerate(nodes):
        location = (*prefix, 'nodes', index)
        old = previous.get(node.id)
        configured = old.inputs if _same_operation(old, node) else {}
        named_query = (getattr(node, 'tool', None) in {'file.find', 'file.collect'}
                       and _named_file_query(node.inputs, authored_text))
        if isinstance(node, ComputerNodeSpec):
            capability = computer.get(node.capability)
            if not capability:
                raise PurposeWorkflowInvalid('TOOL', 'Desktop capability unavailable', (*location, 'capability'))
            if node.verify_observation and capability.get('video_content_check') is not True:
                raise PurposeWorkflowInvalid('TOOL', 'This application has no registered video frame comparison',
                                             (*location, 'verify_observation'))
            if (node.output.kind != capability['output_kind'] or
                    node.output.format not in (None, capability['format'])):
                raise PurposeWorkflowInvalid('OUTPUT', 'Desktop output mismatch', (*location, 'output'))
            if capability.get('terminal_only') and 'target' in node.inputs:
                raise PurposeWorkflowInvalid('INPUT', 'Readback-only target', (*location, 'inputs', 'target'))
            inputs = capability['inputs']
        elif isinstance(node, ContentNodeSpec):
            if not available.get('content'):
                raise PurposeWorkflowInvalid('TOOL', 'Content operation unavailable', (*location, 'kind'))
            for name, material in node.inputs.items():
                if material.kind not in available['content']['input_kinds']:
                    raise PurposeWorkflowInvalid('TOOL', 'Material kind unavailable', (*location, 'inputs', name, 'kind'))
            inputs = {}
        elif isinstance(node, PurposeNodeSpec):
            inputs = {name: item.kind for name, item in node.inputs.items()}
            if not node.subflow or not node.subflow.nodes:
                raise PurposeWorkflowInvalid('EXECUTION_STEP_REQUIRED', 'Expected concrete execution steps', location)
            for name, port in node.inputs.items():
                if port.kind == 'url' and port.value is not None:
                    _check_web_entry(port.value, entries, (*location, 'inputs', name))
            _check_operations(node.subflow.nodes, available, authored_text, prefix=(*location, 'subflow'),
                              confirmed_entries=confirmed_entries)
        else:
            operation = available['tools'].get(node.tool)
            if not operation:
                raise PurposeWorkflowInvalid('TOOL', 'Operation unavailable', (*location, 'tool'))
            if (operation.get('backend') or {}).get('status') == 'unavailable':
                raise PurposeWorkflowInvalid('TOOL_DEPENDENCY', 'The required local backend is unavailable',
                                             (*location, 'tool'))
            inputs = operation['inputs']
            if node.tool in BROWSER_CU_TOOLS and (query := node.inputs.get('query')) is not None:
                if not isinstance(query, str) or not query.strip() or query.strip() not in authored_text:
                    raise PurposeWorkflowInvalid('PUBLIC_WEB_QUERY', 'Search terms must come from the operator',
                                                 (*location, 'inputs', 'query'))

        for name, entry in node.inputs.items():
            value = entry.value if isinstance(node, (PurposeNodeSpec, ContentNodeSpec)) else entry
            kind = inputs.get(name)
            field = (*location, 'inputs', name)
            if isinstance(value, WorkspaceFileInput) or (isinstance(node, PurposeNodeSpec) and value is not None
                                                        and kind in _MATERIAL_LABELS and kind != 'url'):
                raise PurposeWorkflowInvalid('FILE_SELECTION', 'File reference must come from workspace', field)
            if not isinstance(value, str):
                continue
            explicit = kind in ('filename_pattern', 'path', 'directory') and (
                configured.get(name) == value or _named_in(value, authored_text))
            if kind == 'filename_pattern':
                if not (named_query or any(char in value for char in '*?[') or explicit):
                    raise PurposeWorkflowInvalid('FILE_QUERY', 'Filename must be explicit', field)
                try:
                    file_query_parts('', value)
                except ValueError:
                    raise PurposeWorkflowInvalid('FILE_QUERY', 'Expected a filename or pattern', field) from None
            if kind in ('path', 'directory'):
                if kind == 'directory' and not value:
                    continue
                acknowledged_query = name == 'directory' and named_query
                if not (acknowledged_query or ((name == 'target' or kind == 'directory') and explicit)):
                    raise PurposeWorkflowInvalid('FILE_SELECTION', 'Expected a selected source or explicit path', field)
                try:
                    workspace_path_parts(value)
                except Denied:
                    raise PurposeWorkflowInvalid('FILE_SELECTION', 'Expected a project-relative path', field) from None
            if kind == 'url':
                requires_confirmation = getattr(node, 'tool', None) in BROWSER_CU_TOOLS
                _check_web_entry(value, entries, field, requires_confirmation=requires_confirmation)


def _check_web_entry(value, entries, field, *, requires_confirmation=True):
    if not is_public_entry(value):
        raise PurposeWorkflowInvalid('PUBLIC_URL', 'Expected a public HTTPS URL', field)
    if not entries and requires_confirmation:
        raise PurposeWorkflowInvalid('PUBLIC_WEB_ENTRY_REQUIRED', 'The operator must provide a public starting address', field)
    if entries and normalize_public_url(value) not in entries:
        raise PurposeWorkflowInvalid('PUBLIC_WEB_ENTRY_CHANGED', 'Expected a starting address supplied by the operator', field)


def _with_existing_inputs(card, subflow):
    previous = {step.id: step for step in card.subflow.nodes} if card.subflow else {}
    connected = {(binding.target.node, binding.target.input) for binding in subflow.bindings}
    connected.update((link.node, link.input) for link in subflow.input_map)
    steps = []
    for step in subflow.nodes:
        old = previous.get(step.id)
        if isinstance(old, ContentNodeSpec) and isinstance(step, ContentNodeSpec):
            ports = dict(step.inputs)
            for key, before in old.inputs.items():
                current = ports.get(key)
                if (step.id, key) in connected:
                    continue
                if current and before.kind == current.kind:
                    ports[key] = before.model_copy(update={'label': before.label or current.label})
                elif current is None and before.value is not None:
                    ports[key] = before
            step = ContentNodeSpec.model_validate({**step.model_dump(mode='json'), 'inputs': ports})
        elif _same_operation(old, step):
            kept = {key: value for key, value in old.inputs.items() if (step.id, key) not in connected}
            step = type(step).model_validate({**step.model_dump(mode='json'), 'inputs': {**step.inputs, **kept}})
        steps.append(step)
    retained = {step.id for step in steps}
    positions = {step: index for step, index in card.subflow.source_positions.items()
                 if step in retained} if card.subflow else {}
    return PurposeSubflow.model_validate({**subflow.model_dump(mode='json'), 'nodes': steps,
                                          'source_positions': positions})


def _with_new_ports(card, answer, subflow, authored_text):
    for existing, additions in ((card.inputs, answer.inputs), (card.outputs, answer.outputs)):
        names = {key.casefold() for key in existing}
        if any(key.casefold() in names for key in additions):
            raise WorkflowInvalid('建议只能追加新端口')
    entries = public_entries(authored_text)
    inputs = {}
    for name, item in answer.inputs.items():
        if item.kind not in (*get_args(ContentKind), 'url'):
            raise WorkflowInvalid('新增输入的材料类型不受支持')
        if item.value is not None:
            if item.kind != 'url':
                raise WorkflowInvalid('新增输入只能填写用户已给出的网页地址')
            value = _expand_domain(item.value, entries)
            _check_web_entry(value, entries, ('inputs', name, 'value'))
            item = item.model_copy(update={'value': value})
        inputs[name] = item
    if any(item.kind not in get_args(ContentKind) for item in answer.outputs.values()):
        raise WorkflowInvalid('新增结果类型不受支持')
    proposed = PurposeNodeSpec.model_validate({
        **card.model_dump(mode='json'), 'inputs': {**card.inputs, **inputs},
        'outputs': {**card.outputs, **answer.outputs}, 'subflow': subflow,
    })
    return proposed.model_copy(update={'review': purpose_contract(proposed)})


def _has_input(port, bound: bool) -> bool:
    return bound or port.configured


def _missing_material(port, *, input_id=None, authored_text=''):
    # Existing labels are part of the saved card. A proposed label can only
    # identify a new material if its exact wording occurs in the user's request.
    label = port.label if input_id or (port.label and port.label in authored_text) else None
    return PurposePlanningIssue(code='missing_material', kind=port.kind, label=label or _MATERIAL_LABELS[port.kind], input=input_id)


def _no_candidate(card, answer, available, bound):
    operations = tuple(available['tools'].values())
    produced_kinds = {item['output_content'] for item in operations
                      if item['output_content'] != item.get('source_content')}
    produced_kinds.update(item['output_kind'] for item in available['computer'])
    produced_kinds.update((available.get('content') or {}).get('output_kinds', ()))
    declared_kinds = {port.kind for port in card.inputs.values()}
    transformations = [item for item in operations if item['output_content'] == item.get('source_content')]
    while transformations:
        source_kinds = produced_kinds | declared_kinds
        reachable = {item['output_content'] for item in transformations
                     if item['source_content'] in source_kinds
                     or declared_kinds & {'file', 'path'}
                     or source_kinds.intersection(item.get('source_content_alternates', ()))}
        if reachable <= produced_kinds:
            break
        produced_kinds.update(reachable)
    # Every route has a final producer. The validator requires its actual kind
    # to match a typed saved output, even if generic file operations precede it.
    for port in card.outputs.values():
        if port.kind not in produced_kinds and (port.kind not in {'file', 'path'} or not produced_kinds):
            return PurposePlanningIssue(code='unsupported_capability', label=_RESULT_LABELS[port.kind])
    name = answer.get('missing_input')
    port = card.inputs.get(name) if isinstance(name, str) else None
    if port and port.kind in _MATERIAL_LABELS and not _has_input(port, name in bound):
        return _missing_material(port, input_id=name)
    return PurposePlanningIssue(code='no_plan')


def _explain_empty(answer, available, authored_text, *, card=None, bound=(), discovery=None):
    blocker = answer.get('blocker')
    condition = blocker['condition'] if blocker else None
    reference = blocker['reference'] if blocker else None
    fields = grounded_fields(blocker, authored_text) if blocker else {}
    if blocker:
        fields['downstream'] = downstream_labels(blocker, available)

    def issue(code, rule, message, **extra):
        return PurposePlanningIssue(code=code, stage='planning', rule=rule, message=message, **fields, **extra)

    restrictions = available.get('restrictions', {})
    required = answer.get('required_capability')
    if required is not None and required not in restrictions:
        raise PlanningResponseInvalid(('required_capability',))
    if blocker and required and (condition != 'restriction' or required != reference):
        raise PlanningResponseInvalid(('blocker', 'reference'))
    restriction = required or (reference if condition == 'restriction' else None)
    if restriction in restrictions and explicitly_required(restriction, authored_text):
        return issue('unsupported_capability', 'HOST_RESTRICTION', restrictions[restriction])
    if condition == 'tool' and reference and 'desktop_ui' not in restrictions:
        app = next((item for item in (discovery or {}).get('applications', ())
                    if item.get('local_id') == reference and item['installed'] and not item['registered']), None)
        if app:
            return issue('unsupported_capability', 'APPLICATION_SETUP_REQUIRED',
                         f'本机已发现「{app["name"]}」。请核对它能否完成这一步，并选择本次任务的材料和输出格式。',
                         action='configure_application', application_id=reference, label=app['name'])

    declared = _no_candidate(card, answer, available, bound) if card else None
    if declared and declared.code != 'no_plan':
        if not blocker:
            return declared
        if declared.code == 'unsupported_capability':
            return PurposePlanningIssue(code=declared.code, stage='planning', rule='OUTPUT_UNAVAILABLE',
                                        step=declared.label, needed=declared.label, label=declared.label,
                                        message='已保存的结果类型在当前目录里没有兼容的生产操作。')
        if condition == 'input' and reference != declared.input:
            raise PlanningResponseInvalid(('blocker', 'reference'))
        return issue(declared.code, 'INPUT_UNBOUND', f'输入「{declared.label}」尚未绑定材料。',
                     label=declared.label, input=declared.input, kind=declared.kind)
    if not blocker and not required:
        return PurposePlanningIssue(code='no_plan')
    if restriction or condition == 'restriction':
        return issue('no_plan', 'RESTRICTION_UNCONFIRMED', '当前任务是否必须使用模型指出的受限能力，尚无足够依据。')
    port = card.inputs.get(reference) if card and reference else None
    if condition == 'input' and port and port.kind in _MATERIAL_LABELS:
        if _has_input(port, reference in bound):
            return issue('planning_gap', 'INPUT_ALREADY_BOUND', '模型将已提供的输入列为缺项。工作台已确认该端口有材料，可在重新规划时使用。')
        return issue('missing_material', 'INPUT_UNBOUND', f'输入「{port.label or _MATERIAL_LABELS[port.kind]}」尚未绑定材料。',
                     label=port.label or _MATERIAL_LABELS[port.kind], input=reference, kind=port.kind)
    if condition == 'tool' and (reference in available['tools']
                                or any(item['id'] == reference for item in available['computer'])):
        return issue('planning_gap', 'TOOL_IN_CATALOG', '模型将当前目录已有的操作列为缺项，尚未把它接成完整方案。')
    if condition in ('page_script', 'cross_origin', 'coverage'):
        known_entry = has_public_entry(authored_text) or (card and any(
            item.kind == 'url' and (name in bound or is_public_entry(item.value)) for name, item in card.inputs.items()))
        if known_entry and public_reader(available):
            return issue('planning_gap', 'WEB_EXECUTION_ROUTE_MISSING',
                         '任务已有网页入口和公开读取操作。模型尚未生成从采集到交付的路线，页面条件应在获准执行后核验。')
        return issue('no_plan', 'PAGE_UNVERIFIED', page_message(condition, available))
    if condition == 'source_url' and public_reader(available):
        url_ports = {name: item for name, item in card.inputs.items() if item.kind == 'url'} if card else {}
        ready_ports = {name for name, item in url_ports.items() if name in bound or is_public_entry(item.value)}
        saved_entry = (card and card.subflow and any(
            isinstance(step, FixedNodeSpec) and any(
                kind == 'url' and is_public_entry(step.inputs.get(key))
                for key, kind in available['tools'].get(step.tool, {}).get('inputs', {}).items())
            for step in card.subflow.nodes))
        if port and port.kind == 'url' and reference not in ready_ports:
            return issue('missing_material', 'INPUT_UNBOUND', '请为这一步的网页地址输入填写一个公开 HTTPS 网址。',
                         label=port.label or _MATERIAL_LABELS['url'], input=reference, kind=port.kind)
        if has_public_entry(authored_text) or saved_entry or ready_ports:
            return issue('planning_gap', 'SOURCE_URL_PROVIDED', '任务已经提供网页入口。模型把入口列为缺项，目标数据能否读取仍待执行时核验。')
        if ('web.search' in available['tools'] and not url_ports and
                re.search(r'搜索引擎|全网|搜索公开|查找公开|查找官方|discover sources|search the web', authored_text,re.I)):
            return issue('planning_gap','WEB_DISCOVERY_AVAILABLE',
                         '可以先用公开搜索找到候选来源，再核对原页；本步只需要查询主题。')
        if url_ports or mentions_web(authored_text):
            return issue('no_plan', 'SOURCE_URL_MISSING', '请补充公开域名或 HTTPS 起始地址。页面内容和覆盖范围将在执行时核验。',
                         action='add_source')
    return issue('no_plan', 'BLOCKER_UNVERIFIED', '工作台无法从当前目录和输入确认模型指出的缺项。')


def _route_requires_input(card, name):
    subflow = card.subflow
    targets = {(entry.node, entry.input) for entry in subflow.input_map if entry.port == name}
    # Ask the existing validator whether this route can still run when this
    # declaration and its maps are removed. Optional operation slots cannot
    # establish that material is necessary.
    try:
        validate_subflow(card.model_copy(update={
            'inputs': {key: value for key, value in card.inputs.items() if key != name},
            'subflow': subflow.model_copy(update={'input_map': tuple(entry for entry in subflow.input_map if entry.port != name)}),
        }))
    except PurposeWorkflowInvalid as error:
        path = error.location
        if (error.code == 'INPUT_MISSING' and len(path) == 5 and path[:2] == ('subflow', 'nodes') and path[3] == 'inputs'):
            step = subflow.nodes[path[2]]
            field = path[4]
            if (step.id, field) in targets:
                if isinstance(step, ContentNodeSpec):
                    return True
                tool = BACKGROUND_ARTIFACT if isinstance(step, ComputerNodeSpec) else step.tool
                return field in file_input_fingerprints(tool) or authored_input_types(tool)[field] == 'url'
    return False


_DIAGNOSTIC_FIELDS = {
    'schema_version', 'name', 'nodes', 'id', 'kind', 'tool', 'inputs', 'outputs', 'instruction', 'capability', 'task',
    'value', 'label', 'output', 'format', 'required_fields', 'bindings', 'order', 'deliverables', 'subflow', 'input_map',
    'output_map', 'evidence', 'source', 'target', 'node', 'input', 'port', 'missing_input',
    'blocker', 'condition', 'reference', 'step', 'needed', 'downstream', 'required_capability',
} | {field for tool in TOOLS for field in authored_input_types(tool)}

_ADMISSION_GUIDANCE = {
    'APPLICATION_REQUIRED': '建议没有用上任务明确指定的应用。请核对该应用可用的操作路线。',
    'APPLICATION_EXCLUDED': '建议中的操作会启动任务已排除的应用。请改用可直接处理文件的工具。',
    'APPLICATION_UNAVAILABLE': '任务指定的应用没有已登记的可执行路线。请核对应用登记，或说明允许使用的其他方式。',
    'GOAL_CHECK_CONFLICT': '建议无法完整保留已声明的业务要求。请保留对应操作，或手动核对并修改原要求。',
    'EXECUTION_STEP_REQUIRED': '整图建议需要具体执行步骤。',
    'FILE_SELECTION': '请从工作空间选择文件，或绑定上游产物。指定发布位置时请写出完整的项目相对路径。',
    'FILE_QUERY': '请提供要查找的文件名或匹配规则。',
    'DELIVERY_TARGET_CONFLICT': '有一项保存位置可能把操作说明当成了文件名。请用引号标出每个文件名，再生成计划。',
    'PUBLIC_URL': '请提供要读取的公开 HTTPS 地址。',
    'PUBLIC_WEB_ENTRY_CHANGED': '模型选用的起始地址与用户提供的入口不符。请沿用已给出的地址，并在执行时查找站内入口。',
    'PUBLIC_WEB_QUERY': '站内搜索词须来自本次任务里明确给出的关键词。',
    'PUBLIC_WEB_RANK': '前 N 名快捷路径需要匹配任务中指定的指标、方向和数量。可改用完整采集后排序。',
    'TOOL': '建议使用了当前不可用的操作。可补充可用材料或执行环境，再生成一次。',
    'TOOL_DEPENDENCY': '建议中的操作依赖当前不可用的本机组件。请配置所需组件或改用可用操作。',
    'DEPENDENCY_FORMAT': '已选文件或上游产物的格式与此操作不兼容。请改用支持该格式的操作或转换材料。',
    'STEP_UNLINKED': '该步骤尚未连接到交付或核验。请声明它的独立结果，或连接实际依赖它的步骤。',
    'INPUT_MISSING': '建议缺少必需的材料或参数。请在任务要求中补充这一项。',
}


def _diagnostic_location(raw):
    location = []
    for part in raw:
        if part in {'workflow', 'fixed', 'computer', 'content', 'purpose'} and part not in _DIAGNOSTIC_FIELDS:
            continue
        if isinstance(part, int) or part in _DIAGNOSTIC_FIELDS:
            location.append(part)
        else:
            # Generated names, extra property keys and mapping keys may contain arbitrary text.
            break
    return tuple(location)


def _invalid_candidate(error):
    if isinstance(error, PlanningResponseInvalid):
        rule, path = error.rule, error.location
    elif isinstance(error, PurposeWorkflowInvalid):
        rule, path = error.code, error.location
    elif isinstance(error, ValidationError):
        detail = error.errors(include_input=False, include_context=False, include_url=False)[0]
        rule, path = 'FORMAT', detail['loc']
    else:
        rule, path = 'CANDIDATE_REJECTED', ()

    location = _diagnostic_location(path)
    if rule == 'PUBLIC_WEB_ENTRY_REQUIRED':
        return PurposePlanningIssue(code='no_plan', stage='planning', rule='SOURCE_URL_MISSING', action='add_source',
                                    message='请补充公开域名或 HTTPS 起始地址。')
    graph_fields = {'bindings', 'input_map', 'output_map', 'evidence', 'deliverables'}
    if rule in {'ORDER', 'CYCLE', 'STEP_UNLINKED', 'DEPENDENCY_FORMAT'} or 'order' in location:
        stage, message = 'dependencies', '请说明哪些步骤需要先完成。每条先后关系都应连接两个已有步骤，且不能形成循环。'
    elif (rule in {'REFERENCE', 'PORT_ID', 'PORT_TYPE', 'OUTPUT', 'OUTPUT_MISSING', 'EVIDENCE_MISSING',
                  'DELIVERABLE', 'DELIVERY_GOAL_MISSING'}
          or graph_fields.intersection(location)):
        stage, message = 'ports', '请明确上一步交付的材料和下一步需要的输入，两端的类型需要匹配。'
    elif rule not in {'RESPONSE_SCHEMA', 'PROVIDER_RESPONSE', 'VERSION', 'DUPLICATE_FIELD'} and 'nodes' in location:
        stage, message = 'parameters', '请明确这一步的目标、所需材料和限制，再生成一次。'
    else:
        stage, message = 'response', '这次没有生成可采用的工作流。可以保留当前材料和要求，重新生成一次。'
    if rule in {'PARAMETER_COMBINATION', 'DELIVERY_GOAL_MISSING'}:
        message = str(error)
    elif rule == 'FILE_SELECTION' and location[-2:] == ('inputs', 'directory'):
        message = '建议中的查找目录未通过项目路径校验。只给出文件名时，从已选项目根目录查找。子目录须来自任务中指定的相对路径。'
    else:
        message = _ADMISSION_GUIDANCE.get(rule, message)
    LOGGER.warning('Planning candidate rejected stage=%s rule=%s location=%s', stage, rule, location)
    return PurposePlanningIssue(code='invalid_candidate', stage=stage, rule=rule,
                                location=location or None, message=message)


_CATALOG_PROMPT = (
    '\n若目标是从主题发现来源，可用 web.search，填 query 并省略 url 就会使用登记的公开搜索入口。'
    '检索交付候选来源；原文和附件应从经授权的实际来源读取。已有附件可直接选 web.download。'
    '\n本机目录检索给出固定工具全目录摘要和 discovery.tool_details 中的相关参数详情。'
    'discovery.applications 展示操作系统发现的本机应用，按当前任务匹配排序。用户没有点名软件时也可以据此选用。'
    'inventory 说明清单来源与覆盖范围。open_formats 仅表示可打开，登记的 input_format 和 format 分别说明输入与交付格式。'
    'installed 指探测到安装，registered 指本项目登记，'
    'authorized_for_run 指本次运行的授权，创作时尚未取得。'
    '只有 availability.computer 列出的登记能力可以作为后台界面步骤。'
    '文件内容优先交给已有原生工具和受控命令行适配器。需要界面时用按钮、菜单、列表及弹窗完成特有操作，避免逐字录入文件。不得编造软件或导出能力。'
    '若确需已安装但尚未登记的应用，返回空图，在 blocker 中用 condition=tool、reference=该应用的 local_id 提出配置建议。'
)

_BLOCKER_PROMPT = """
先尝试完整路线：检查 available.tools、已有步骤与 inputs 的 available/bound；已有材料可以直接进入整理和交付。
完整可校验的图请照常返回，并填 blocker:null。无法形成完整路线时，图填 null，同一次回复给出第一个受阻的业务步骤 blocker。
step 和 needed 各摘录用户业务目标中简短的原话，分别指明卡住的动作及要取得的材料或结果；不要包含地址、文件路径、凭据。
condition 选 source_url（缺少公开起始网址）、input（缺少指定端口材料）、tool（缺少一项操作）、restriction（任务明确要求受限方式）、
page_script、cross_origin 或 coverage（这些是待核验的页面条件），其余用 unknown。reference 填对应输入 ID、工具 ID 或受限能力 ID，否则填 null。
downstream 可列最多三个当前目录已有的后续工具 ID，也可填 []。仅描述条件满足后可能进行的工作。规划从未访问页面。
已提供域名、URL 或配置了地址端口时，须区分入口和页面覆盖范围。有读取及下游操作时，不应以未观察的页面条件为由返回空图。
只给出站点名时，复用已配置的来源端口；无法唯一确定时返回缺少来源。不得编造网址或臆断网站依赖脚本。
"""


_FULL_WEB_COVERAGE = re.compile(r'排名|排行|(?:播放量|阅读量|点击量).{0,12}(?:前|最高)|'
                                r'(?:全部|所有|完整).{0,14}(?:结果|记录|页面|候选)|'
                                r'\b(?:ranking|rank(?:ed|ing)? by|top\s*\d+|all (?:results|records|pages))\b', re.I)

_CHINESE_TOP_PREFIX = r'(?:前|(?:最高|最低|最多|最少)[^\W\d_]{0,10}?的)'
_TOP_WEB_COUNT = re.compile(r'\btop\s*([1-9][0-9]?|ten)(?![a-z0-9])|' + _CHINESE_TOP_PREFIX +
                            r'\s*([1-9][0-9]?|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])(?![0-9一二两三四五六七八九十])', re.I)
_ASCENDING_WEB_RANK = re.compile(r'最少|最低|最小|升序|\b(?:least|lowest|smallest|ascending)\b', re.I)
_CHINESE_RANK_DIGITS = {**dict(zip('一二三四五六七八九', range(1, 10))), '两': 2}

# Keep the subject of successive instructions ("search X, then rank the results").
# A comparison must not borrow a count or direction from a different source.
_WEB_CLAUSE = re.compile(
    r'[，,。；;！!\n]+|\.(?=\s|$)|\b(?:but|whereas)\b|但(?:是)?|'
    r'(?:并且|并|同时|另外|随后|然后)(?=(?:从|对|将|把|读取|查找|搜索))|'
    r'\band\s+(?=(?:rank|sort|search|read|open|collect)\b)', re.I)
_LOCAL_SOURCE = re.compile(
    r'(?:^\s*|对|将|把|从|读取|基于|依据|按|统计|整理)\s*(?:本地|工作区(?:内|中)?)(?:的)?[^\s，。；]{0,12}'
    r'(?:台账|记录|表格|工作簿|文件|清单|数据|CSV|Excel)|'
    r'(?:对|从|读取|基于|依据|按)\s*(?:这份|已有的?|输入的?)?(?:台账|工作簿|CSV|Excel\s*表)|'
    r'(?:对|将|把|从|读取|基于|依据|\b(?:rank|sort|read|from|using)\s+)\s*[\w./\\ -]{1,200}\.(?:xlsx?|csv|tsv|json)(?![a-z0-9])|'
    r'(?:^\s*|\b(?:rank|sort|read|from|using|process)\s+(?:the\s+)?)'
    r'(?:local|workspace|input)\s+(?:[\w-]+\s+){0,2}(?:ledger|file|table|spreadsheet|workbook|dataset|csv)\b', re.I)
_NEGATED_WEB_GOAL = re.compile(
    r'(?:不(?:需要|要求|必|用|做|要)|无[需须]|忽略|跳过)\s*再?(?:进行|做|取|计算|获取|采集|收集|覆盖|遍历)?'
    r'(?:全局|任何|按[^，。；]{1,12}?)?\s*(?:排名|排行|' + _CHINESE_TOP_PREFIX +
    r'\s*[\d一二两三四五六七八九十]+|(?:全部|所有|完整)(?:的)?(?:结果|页面|记录|候选))|'
    r"\b(?:no(?:\s+need\s+to)?|without|skip|do\s+not|don't|not)\s+(?:(?:any|a|global|full|to|collect|collecting)\s+)*"
    r'(?:rank(?:ing|ings)?|top\s*(?:\d+|ten)|all\s+(?:results|records|pages))\b', re.I)
_FILE_SUFFIX = r'\.(?:' + '|'.join(sorted(FILE_FORMATS)) + r')(?![a-z0-9])'
_FILENAME_IN_GOAL = re.compile(
    r'''[“「《"'‘][^“”「」《》"'‘’\n]{1,240}''' + _FILE_SUFFIX + r'''[”」》"'’]|'''
    r'(?:文件(?:输出)?名(?:为)?|命名为|保存为|另存为|导出到|写入)\s*[\w./\\-]{1,240}' + _FILE_SUFFIX +
    r'|(?<![a-z0-9_./\\-])[a-z0-9_./\\-]{1,240}' + _FILE_SUFFIX, re.I)


def _top_count(value):
    if value.isascii():
        return '10' if value.casefold() == 'ten' else value
    tens, ten, units = value.partition('十')
    if ten:
        return str(_CHINESE_RANK_DIGITS.get(tens, 1) * 10 + _CHINESE_RANK_DIGITS.get(units, 0))
    return str(_CHINESE_RANK_DIGITS[value])


def _check_ranking_input(inputs, text, location):
    metric = inputs['rank_by']
    counts = {_top_count(english or chinese) for english, chinese in _TOP_WEB_COUNT.findall(text)}
    direction = 'asc' if _ASCENDING_WEB_RANK.search(text) else 'desc'
    if (not isinstance(metric, str) or metric.casefold() not in text.casefold()
            or counts != {inputs.get('max_records')} or inputs.get('rank_direction') != direction):
        raise PurposeWorkflowInvalid('PUBLIC_WEB_RANK', 'The ordering must match the operator request',
                                     (*location, 'inputs', 'rank_by'))


def _expand_domain(value, entries):
    if isinstance(value, str):
        candidate = f'https://{value.lower()}/'
        if candidate in entries:
            return candidate
    return value


def _mapped_urls(ports, input_map):
    return {item.node: ports[item.port].value for item in input_map
            if item.input == 'url' and item.port in ports and ports[item.port].kind == 'url'}


def _collection_sources(nodes, entries, mapped, prefix):
    for index, node in enumerate(nodes):
        location = (*prefix, 'nodes', index)
        if isinstance(node, PurposeNodeSpec) and node.subflow:
            yield from _collection_sources(node.subflow.nodes, entries, _mapped_urls(node.inputs, node.subflow.input_map),
                                           (*location, 'subflow'))
        elif isinstance(node, FixedNodeSpec) and node.tool in BROWSER_CU_TOOLS:
            url = _expand_domain(node.inputs.get('url', mapped.get(node.id)), entries)
            yield location, (normalize_public_url(url) if is_public_entry(url) else None, node.inputs.get('query'))


def _operator_scope(nodes, text, entries, mapped, prefix):
    sources = dict(_collection_sources(nodes, entries, mapped, prefix))
    if not sources:
        return {}
    clauses = {location: [] for location in sources}
    active = set(sources)
    queries = sorted({query.casefold() for _, query in sources.values() if isinstance(query, str) and query},
                     key=len, reverse=True)
    for clause in _WEB_CLAUSE.split(text):
        urls = public_entries(clause)
        wording = re.sub(r'https?://\S+', ' ', clause, flags=re.I)
        by_url = {loc for loc, (url, _) in sources.items() if url in urls}
        # Prefer a whole, longer query at each mention ("sea level" vs "sea").
        unmatched = wording.casefold()
        mentioned = set()
        for query in queries:
            left = r'(?<![a-z0-9])' if query[0].isascii() and query[0].isalnum() else ''
            right = r'(?![a-z0-9])' if query[-1].isascii() and query[-1].isalnum() else ''
            unmatched, count = re.subn(left + re.escape(query) + right, ' ', unmatched)
            if count:
                mentioned.add(query)
        by_query = {loc for loc, (_, query) in sources.items() if isinstance(query, str) and query.casefold() in mentioned}
        if urls:
            # A card's address can arrive through an upstream port at execution.
            candidates = by_url or {loc for loc, (url, _) in sources.items() if url is None}
            active = candidates & by_query if by_query else candidates
        elif _LOCAL_SOURCE.search(clause):
            active = set()
        elif by_query:
            active = by_query
        elif not active and mentions_web(clause):
            active = set(sources)
        affirmative = _NEGATED_WEB_GOAL.sub(' ', _FILENAME_IN_GOAL.sub(' ', wording))
        for loc in active:
            # Words in the search term itself describe the subject, not the
            # requested ordering ("search for 'top ten', open one result").
            query = sources[loc][1]
            clause_text = affirmative
            if isinstance(query, str) and query:
                search_term = r'(?:搜索|检索|\bsearch(?:\s+for)?|[“「"\x27])\s*[“「"\x27]?' + re.escape(query)
                clause_text = re.sub(search_term, ' ', affirmative, flags=re.I)
            clauses[loc].append(clause_text)
    return {loc: '\n'.join(parts) for loc, parts in clauses.items()}


def _apply_web_conditions(nodes, entries, scoped_text, prefix):
    result = []
    for index, node in enumerate(nodes):
        location = (*prefix, 'nodes', index)
        if isinstance(node, PurposeNodeSpec) and node.subflow:
            steps = _apply_web_conditions(node.subflow.nodes, entries, scoped_text, (*location, 'subflow'))
            subflow = node.subflow.model_copy(update={'nodes': steps})
            inputs = {name: item.model_copy(update={'value': _expand_domain(item.value, entries)})
                      if item.kind == 'url' else item for name, item in node.inputs.items()}
            node = PurposeNodeSpec.model_validate({**node.model_dump(mode='json'), 'subflow': subflow, 'inputs': inputs})
        elif isinstance(node, FixedNodeSpec) and ('url' in node.inputs or location in scoped_text):
            values = dict(node.inputs)
            if 'url' in values:
                values['url'] = _expand_domain(values['url'], entries)
            if location in scoped_text:
                relevant = scoped_text[location]
                if 'rank_by' in values:
                    _check_ranking_input(values, relevant, location)
                if _FULL_WEB_COVERAGE.search(relevant) or _TOP_WEB_COUNT.search(relevant):
                    values['coverage'] = 'exhausted'
            node = FixedNodeSpec.model_validate({**node.model_dump(mode='json'), 'inputs': values})
        result.append(node)
    return tuple(result)


def _with_web_conditions(nodes, text, *, mapped=None, prefix=()):
    entries = public_entries(text)
    scoped = _operator_scope(nodes, text, entries, mapped or {}, prefix)
    return _apply_web_conditions(nodes, entries, scoped, prefix)


def _request_candidate(gateway, task, available, *, expansion, record, catalog_context=None):
    capabilities = {
        'computer': sorted(available['computer'], key=lambda item: item['id']),
        'tool_environments': {name: tool['environment'] for name, tool in sorted(available['tools'].items())
                              if 'environment' in tool},
    }
    system = (_EXPANSION_PROMPT if expansion else _DRAFT_PROMPT) + _BLOCKER_PROMPT
    system += '\n独立核验要求由宿主按操作者的明确要求附加。只生成响应格式列出的计划字段。'
    template = 'purpose_expansion_v5' if expansion else 'purpose_draft_v6'
    if restrictions := available.get('restrictions'):
        capabilities['restrictions'] = restrictions
        system += ('\n仅当任务必须使用 availability.restrictions 中已禁用的能力时，返回空方案并将 '
                   'required_capability 填为对应标识。已有本地材料足以交付时继续编排。'
                   '其他情况将 required_capability 填 null。')
        template += '_scoped'
    if catalog_context is None:
        fixed = {name: {key: value for key, value in tool.items() if key != 'environment'}
                 for name, tool in sorted(available['tools'].items())}
        prompt = {'available': {'tools': fixed, 'content': available.get('content')},
                  'availability': capabilities, **task}
    else:
        public, discovery = catalog_context
        prompt = {'available': public, 'availability': capabilities, **task, 'discovery': discovery}
        system += _CATALOG_PROMPT
        template += '_catalog'
    try:
        answer, _ = call_json(
            gateway, json.dumps(prompt, ensure_ascii=False),
            system_prompt=system,
            schema=planning_response_schema(available, expansion=expansion), max_output_tokens=4096,
            record=record, role='planner', template=template,
            schema_version=AUTHORED_WORKFLOW_VERSION,
        )
    except ModelError as error:
        # Transport failures remain HTTP errors. Parsed but unusable responses
        # take the same recovery path as a locally rejected structured object.
        if error.user_failure_code != 'MODEL_RESPONSE_UNUSABLE':
            raise
        raise PlanningResponseInvalid(rule='PROVIDER_RESPONSE') from None
    return decode_planning_response(answer, expansion=expansion)


def suggest_purpose_steps(gateway, workflow: PurposeWorkflowSpec, card: PurposeNodeSpec, *,
                          instruction: str, available: dict, computer_capabilities=None, record_model_call=None,
                          catalog=None, catalog_tools=(), record_response_shape=None, record_alternative=None):
    if not card.purpose.strip():
        raise WorkflowInvalid('请填写预期结果')
    bound = {binding.target.input for binding in workflow.bindings if binding.target.node == card.id}
    current = card.subflow.model_dump(mode='json', exclude={'source_positions'}) if card.subflow else None
    if current:
        for step in current['nodes']:
            step.pop('goal_checks', None)
            step.pop('suggest_pause_before', None)
            if step.get('kind') == 'content':
                if step.get('agent'):
                    step['agent'].pop('dispatch', None)
                for port in step['inputs'].values():
                    port['configured'] = port.pop('value', None) is not None
            else:
                step['inputs'] = {key: {'configured': bool(value)} for key, value in step['inputs'].items()}
    prompt = {
        'instruction': instruction,
        'purpose': card.purpose,
        'name': card.name,
        'inputs': {
            port: {'kind': item.kind, 'available': _has_input(item, port in bound), 'bound': port in bound,
                   **({'label': item.label} if item.label else {})}
            for port, item in card.inputs.items()
        },
        'outputs': {port: item.model_dump(mode='json') for port, item in card.outputs.items()},
        'completion': card.completion_criteria,
        'existing_steps': current,
    }
    authored_text = f'{card.purpose}\n{instruction}'
    confirmed_entries = [item.value for item in card.inputs.values() if item.kind == 'url' and is_public_entry(item.value)]
    if card.subflow:
        confirmed_entries.extend(step.inputs['url'] for step in card.subflow.nodes
                                 if isinstance(step, FixedNodeSpec) and is_public_entry(step.inputs.get('url')))
    prompt['public_entries'] = tuple(dict.fromkeys((*public_entries(authored_text), *confirmed_entries)))
    catalog_context = None
    if catalog is not None:
        nodes = card.subflow.nodes if card.subflow else ()
        formats = []
        for port in card.inputs.values():
            path = port.value.path if isinstance(port.value, WorkspaceFileInput) else port.value
            if port.kind in ('file', 'path', 'table', 'image', 'json', 'text') and isinstance(path, str):
                suffix = re.search(r'\.([a-zA-Z0-9]{1,12})$', path)
                if suffix:
                    formats.append(suffix[1])
        public, discovery, available = catalog.context(
            available, authored_text, requested=catalog_tools,
            formats=formats,
            configured_apps=(node.capability for node in nodes if isinstance(node, ComputerNodeSpec)),
            configured_tools=(node.tool for node in nodes if isinstance(node, FixedNodeSpec)),
        )
        catalog_context = (public, discovery)
    try:
        answer = _request_candidate(gateway, prompt, available, expansion=True, record=record_model_call,
                                    catalog_context=catalog_context)
        if record_response_shape:
            record_response_shape('empty' if answer['subflow'] is None else 'candidate')
        if answer['subflow'] is None:
            evidence_text = '\n'.join((authored_text, *card.completion.values()))
            return None, _explain_empty(answer, available, evidence_text, card=card, bound=bound,
                                        discovery=catalog_context[1] if catalog_context else None)
        result = ExpansionAnswer.model_validate({key: value for key, value in answer.items()
                                                 if key not in {'missing_input', 'required_capability', 'blocker'}})
        mapped = _mapped_urls({**card.inputs, **result.inputs}, result.subflow.input_map)
        scope_text = '\n'.join((authored_text, *card.completion.values()))
        subflow = result.subflow.model_copy(update={'nodes': _with_web_conditions(result.subflow.nodes, scope_text,
                                                                                 mapped=mapped, prefix=('subflow',))})
        _check_operations(subflow.nodes, available, authored_text, prefix=('subflow',), confirmed_entries=confirmed_entries,
                          previous_steps=card.subflow.nodes if card.subflow else ())
        required_routes = check_application_route(subflow.nodes, available, authored_text,
                                                  catalog_context[1] if catalog_context else None)
        subflow = _with_existing_inputs(card, subflow)
        subflow = preserve_goal_checks(card.subflow, subflow)
        subflow = bind_explicit_goal_checks(subflow, authored_text)
        subflow = subflow.model_copy(update={'nodes': _with_web_conditions(subflow.nodes, authored_text)})
        proposed = _with_new_ports(card, result, subflow, authored_text)
        validate_candidate_subflow(workflow, proposed)
        check_card_formats(proposed, available)
        check_card_publications(proposed, named_outputs(authored_text))
        if computer_capabilities is not None:
            computers = {step.id: step for step in subflow.nodes if isinstance(step, ComputerNodeSpec)}
            tasks = bind_computer_tasks(computers, computer_capabilities)
            mapped_targets = {entry.node for entry in subflow.input_map if entry.input == 'target'}
            if any(task.readback_only and (name in mapped_targets or 'target' in computers[name].inputs)
                   for name, task in tasks.items()):
                raise WorkflowInvalid('只读回界面结果的能力不能指定发布路径')
        for name, port in proposed.inputs.items():
            if _has_input(port, name in bound):
                continue
            if port.kind not in _MATERIAL_LABELS or (name not in card.inputs and not _route_requires_input(proposed, name)):
                raise WorkflowInvalid('新增端口需要实际的输入来源或必需的材料')
            return None, _missing_material(port, input_id=name if name in card.inputs else None, authored_text=authored_text)
        omitted = []
        requested_apps = requested_applications(available, authored_text)
        recommended = recommended_card(proposed, card, requested_apps, omitted)
        check_card_connections(recommended, required_routes, previous=card)
        if omitted:
            validate_candidate_subflow(workflow, recommended)
            if record_alternative:
                try:
                    check_card_connections(proposed, required_routes, previous=card)
                except PurposeWorkflowInvalid:
                    pass
                else:
                    record_alternative(proposed, omitted)
        return recommended, None
    except (PlanningResponseInvalid, ValidationError, WorkflowInvalid, Denied) as error:
        return None, _invalid_candidate(error)


def suggest_purpose_draft(
    gateway, instruction: str, available: dict, *, record_model_call=None, catalog=None, catalog_tools=(),
    record_response_shape=None, record_alternative=None,
) -> tuple[PurposeWorkflowSpec | None, PurposePlanningIssue | None]:
    catalog_context = None
    if catalog is not None:
        public, discovery, available = catalog.context(available, instruction, requested=catalog_tools)
        catalog_context = (public, discovery)
    try:
        task = {'instruction': instruction}
        if entries := public_entries(instruction):
            task['public_entries'] = entries
        mistaken_names = {}
        goals = named_outputs(instruction, mistaken_names=mistaken_names)
        if goals:
            task['required_outputs'] = [{'path': goal.path, 'publication': goal.publication} for goal in goals]
        answer = _request_candidate(gateway, task, available, expansion=False,
                                    record=record_model_call, catalog_context=catalog_context)
        if record_response_shape:
            record_response_shape('empty' if answer['workflow'] is None else 'candidate')
        if answer['workflow'] is None:
            return None, _explain_empty(answer, available, instruction,
                                        discovery=catalog_context[1] if catalog_context else None)
        proposed = validate_purpose_editor(answer['workflow'])
        if not proposed.nodes:
            raise PurposeWorkflowInvalid('EXECUTION_STEP_REQUIRED', 'The proposed graph is empty', ('nodes',))
        proposed = bind_explicit_goal_checks(proposed, instruction)
        proposed = proposed.model_copy(update={'nodes': _with_web_conditions(proposed.nodes, instruction)})
        _check_operations(proposed.nodes, available, instruction)
        required_routes = check_application_route(proposed.nodes, available, instruction,
                                                  catalog_context[1] if catalog_context else None)
        proposed = proposed.model_copy(update={'nodes': tuple(
            node.model_copy(update={'review': purpose_contract(node)}) if isinstance(node, PurposeNodeSpec) else node
            for node in proposed.nodes
        )})
        validate_execution_candidate(proposed)
        check_draft_formats(proposed, available)
        reviewed = remove_repeated_exports(proposed, goals, mistaken_names)
        if reviewed is not proposed:
            # A duplicate export can make a requested review stop ambiguous.
            reviewed = bind_explicit_goal_checks(reviewed, instruction)
        covered = check_named_deliveries(reviewed, goals, available)
        covered = separate_step_results(covered, instruction, goals)
        if covered is not proposed:
            validate_execution_candidate(covered)
            proposed = covered
        omitted = []
        requested_apps = requested_applications(available, instruction)
        recommended = recommended_workflow(proposed, requested_apps, omitted)
        check_draft_connections(recommended, required_routes)
        if omitted:
            validate_execution_candidate(recommended)
            if record_alternative:
                try:
                    check_draft_connections(proposed, required_routes)
                except PurposeWorkflowInvalid:
                    pass
                else:
                    record_alternative(group_draft_results(proposed), omitted)
        return group_draft_results(recommended), None
    except (PlanningResponseInvalid, ValidationError, WorkflowInvalid, Denied) as error:
        return None, _invalid_candidate(error)
