"""Versioned workflow schema and a small, explicitly typed capability registry."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PureWindowsPath
import stat
from typing import Annotated, ClassVar, Literal

from pydantic import (Discriminator, Field, JsonValue, StrictStr, StringConstraints,
                      Tag, ValidationError, ValidationInfo, field_validator, model_serializer, model_validator)
from pydantic_core import PydanticCustomError

from flowcraft.applications.office.capabilities import (
    EXCEL_ANALYZE, EXCEL_COMBINE, EXCEL_TABLE_TOOLS, WORD_COMPOSE, WORD_MATERIALS,
    WORD_MATERIAL_SUFFIXES, WORD_SOURCE_SUFFIXES, ExcelAnalysis,
)
from flowcraft.artifacts.documents import DOCUMENT_FORMATS, DOCUMENT_INPUTS
from flowcraft.artifacts.analysis_formats import ANALYSIS_LABELS, ANALYSIS_SUFFIXES, OFFICE_REGION_EDITS
from flowcraft.execution.inspection_commands import INSPECTION_COMMANDS
from flowcraft.artifacts.data_transform import DATA_EXPORT_CSV, DATA_EXPORT_XLSX, DATA_SOURCE_SUFFIXES, DATA_TOOLS, DATA_TRANSFORM, parse_table_rules
from flowcraft.artifacts.zip_members import check_member_selection
from flowcraft.artifacts.json_selection import JSON_SELECT, parse_selection
from flowcraft.artifacts.tabular_records import parse_record_mapping
from flowcraft.artifacts.formats import ContentKind, FILE_FORMATS, OUTPUT_FORMATS, format_from_path
from flowcraft.models.schema import FrozenModel

from flowcraft.execution.file_policy import Denied, FilePolicy
from flowcraft.execution.failures import tagged
from flowcraft.browser.url_policy import normalize_public_url
from flowcraft.workspace.listing import file_query_parts
from flowcraft.workspace.paths import path_metadata, workspace_metadata_path, workspace_path_parts
from flowcraft.workflows.purpose.goal_contracts import FilterGoal, SelectionGoal


class WorkflowInvalid(ValueError):
    format_detail: str | None = None


class OutputRef(FrozenModel):
    node: StrictStr
    output: StrictStr


Value = StrictStr | OutputRef
NodeName = Annotated[StrictStr, Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}$')]
ContentKind = Literal['text', 'table', 'image', 'json', 'file']
OUTPUT_FORMATS = {
    'text': frozenset({'txt', 'md'}), 'table': frozenset({'csv', 'xlsx'}),
    'image': frozenset({'png', 'jpeg', 'webp', 'gif', 'bmp'}), 'json': frozenset({'json'}),
}
FILE_FORMATS = frozenset({'pdf', 'zip', 'docx', 'pptx', 'bin'}).union(*OUTPUT_FORMATS.values())


class WorkspaceFileInput(FrozenModel):
    """A single workspace selection with the fingerprint recorded when it was chosen."""
    path: Annotated[StrictStr, Field(min_length=1, max_length=4096)]
    sha256: Annotated[StrictStr, Field(pattern=r'^[0-9a-f]{64}$')]

    @field_validator('path')
    @classmethod
    def relative_file(cls, value):
        try:
            if value == '/'.join(workspace_path_parts(value)):
                return value
        except Denied:
            pass
        raise ValueError('A workspace file needs a canonical relative path')


CONTENT_PROCESS = 'ai.process_content'
MAX_CONTENT_MATERIALS = 12
CONTENT_IMAGE_FORMATS = ('png', 'jpeg')
ContentMaterialKind = Literal['text', 'json', 'table', 'image']
ContentLabel = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=120)]
ContentInstruction = Annotated[StrictStr, Field(max_length=4000)]
ContentFieldName = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=128)]


class ContentOutputSpec(FrozenModel):
    kind: Literal['text', 'json']
    required_fields: tuple[ContentFieldName, ...] = Field(default=(), max_length=32, exclude_if=lambda value: not value)

    @model_validator(mode='after')
    def object_fields(self):
        if self.required_fields and (self.kind != 'json' or len(set(self.required_fields)) != len(self.required_fields)):
            raise ValueError('Required JSON fields must be unique and belong to a JSON output')
        return self


class ContentMaterialSpec(FrozenModel):
    kind: ContentMaterialKind
    label: ContentLabel | None = Field(default=None, exclude_if=lambda value: not value)


class ContentMaterial(ContentMaterialSpec):
    source: OutputRef | WorkspaceFileInput


ContentAgentTool = Literal[DATA_TRANSFORM, JSON_SELECT, 'text.search', 'artifact.read_slice']


class ContentAgentSpec(FrozenModel):
    version: Literal[1] = 1
    tools: tuple[ContentAgentTool, ...] = Field(min_length=1, max_length=4)
    initial_tools: tuple[ContentAgentTool, ...] = Field(default=(), max_length=2)
    max_model_calls: int = Field(default=4, ge=1, le=8, strict=True)
    max_tool_calls: int = Field(default=2, ge=1, le=4, strict=True)
    max_tokens: int = Field(default=16384, ge=1024, le=65536, strict=True)
    # This opt-in rule is part of the saved workflow, including its authorization digest.
    dispatch: FilterGoal | SelectionGoal | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='before')
    @classmethod
    def scoped_dispatch_defaults(cls, value):
        if isinstance(value, dict) and value.get('dispatch') is not None:
            return {'initial_tools': value.get('tools', ()), 'max_model_calls': 1, 'max_tool_calls': 1, **value}
        return value

    @model_validator(mode='after')
    def tool_scope(self):
        if self.dispatch is not None:
            tool = DATA_TRANSFORM if self.dispatch.kind == 'filter_eq' else JSON_SELECT
            if (self.tools != (tool,) or self.initial_tools != (tool,)
                    or self.max_model_calls != 1 or self.max_tool_calls != 1):
                raise ValueError('On-demand processing requires one matching tool and a single decision')
        if (len(set(self.tools)) != len(self.tools) or len(set(self.initial_tools)) != len(self.initial_tools)
                or not set(self.initial_tools) <= set(self.tools)):
            raise ValueError('Initial tools must be unique and belong to the allowed tool scope')
        return self


class ContentProcessInputs(FrozenModel):
    instruction: ContentInstruction
    materials: dict[NodeName, ContentMaterial] = Field(min_length=1, max_length=MAX_CONTENT_MATERIALS)
    output: ContentOutputSpec
    agent: ContentAgentSpec | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def agent_output(self):
        if self.agent is not None and self.output.kind != 'json':
            raise ValueError('A material-driven node must declare a JSON output')
        if self.agent and self.agent.dispatch:
            kinds = ('table', 'json') if self.agent.dispatch.kind == 'filter_eq' else ('json',)
            if len(self.materials) != 1 or next(iter(self.materials.values())).kind not in kinds:
                raise ValueError('On-demand processing requires one compatible structured material')
        return self

    @field_validator('instruction')
    @classmethod
    def required_instruction(cls, value):
        if not value.strip():
            raise ValueError('State what should be done with the selected materials')
        return value


class GoalOutputRef(OutputRef):
    node: NodeName
    output: StrictStr = Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}(?:\.(?:path|sha256|size))?$')
    columns: tuple[Annotated[StrictStr, Field(min_length=1, max_length=128)], ...] | None = Field(
        default=None, min_length=1, max_length=64, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def distinct_columns(self):
        if self.columns and len(set(self.columns)) != len(self.columns):
            raise ValueError('Selected table columns must be unique')
        return self


class ArchivedOutputRef(GoalOutputRef):
    run_id: Annotated[StrictStr, Field(pattern=r'^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$')]
    output: NodeName


class InspectInputs(FrozenModel):
    path: Value
    expected_sha256: Value | None = None


class TextWriteInputs(FrozenModel):
    body: Annotated[StrictStr, Field(max_length=8192)]
    target: StrictStr | None

    @model_validator(mode='after')
    def check_text(self):
        if '\0' in self.body or (self.target is not None and Path(self.target).suffix.lower() not in {'.txt', '.md'}):
            raise ValueError('Text publication requires UTF-8 content and a .txt or .md destination')
        return self


class CopyInputs(FrozenModel):
    source: Value
    target: StrictStr | None
    expected_sha256: Value


class ComputeInputs(CopyInputs):
    program: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=8000)] = Field(
        description='Offline Python calculation. Read the bound JSON as data and assign the JSON result to result.')


class AudioClipInputs(CopyInputs):
    start_ms: Annotated[StrictStr, Field(pattern=r'^[0-9]{1,10}$')]
    end_ms: Annotated[StrictStr, Field(pattern=r'^[0-9]{1,10}$')]


class VideoFrameInputs(CopyInputs):
    at_ms: Annotated[StrictStr, Field(pattern=r'^[0-9]{1,10}$')]


class SpeechInputs(CopyInputs):
    language: StrictStr = Field(default='en-US',pattern=r'^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8}){0,2}$')
    engine: Literal['auto','pocketsphinx','windows_sapi'] = 'auto'


class SourceDiffInputs(CopyInputs):
    second_source: Value
    second_sha256: Value


class SourceCheckInputs(CopyInputs):
    check_id: Literal['python.syntax','json.syntax','toml.syntax','python.cases']
    second_source: Value | None = None
    second_sha256: Value | None = None

    @model_validator(mode='after')
    def case_file(self):
        needs_cases = self.check_id == 'python.cases'
        if (self.second_source is not None) != needs_cases or (self.second_sha256 is not None) != needs_cases:
            raise ValueError('Only python.cases requires a verified second JSON file containing test cases')
        return self


ImageDimension = Annotated[StrictStr, Field(pattern=r'^[1-9][0-9]{0,3}$')]
ImageOffset = Annotated[StrictStr, Field(pattern=r'^(?:0|[1-9][0-9]{0,3})$')]


class ImageConvertInputs(CopyInputs):
    format: Literal['png', 'jpeg'] = 'png'

    @model_validator(mode='after')
    def target_matches_format(self):
        if self.target is not None:
            suffix = Path(self.target).suffix.lower()
            if suffix not in (('.jpg', '.jpeg') if self.format == 'jpeg' else ('.png',)):
                raise ValueError('The image filename must match the selected output format')
        return self


class ImageCropInputs(ImageConvertInputs):
    left: ImageOffset = '0'
    top: ImageOffset = '0'
    width: ImageDimension
    height: ImageDimension


class ImageResizeInputs(ImageConvertInputs):
    width: ImageDimension
    height: ImageDimension


class FindInputs(FrozenModel):
    directory: StrictStr
    pattern: StrictStr


class FileCollectionInputs(FrozenModel):
    directory: StrictStr
    pattern: StrictStr
    limit: Annotated[StrictStr, Field(pattern=r'^(?:[1-9]|[1-9][0-9]|1[01][0-9]|12[0-8])$')] = '64'
    target: StrictStr | None = None

    @model_validator(mode='after')
    def query_and_target(self):
        file_query_parts(self.directory, self.pattern)
        if self.target is not None and Path(self.target).suffix.casefold() != '.json':
            raise ValueError('A file collection is saved as .json')
        return self


class ArchiveCollectionInputs(CopyInputs):
    allow_partial: Literal['no', 'yes'] = 'no'

    @model_validator(mode='after')
    def target_format(self):
        if self.target is not None and Path(self.target).suffix.casefold() != '.zip':
            raise ValueError('Archive collection output must use .zip')
        return self


class ArchiveInspectionInputs(CopyInputs):
    @model_validator(mode='after')
    def manifest_format(self):
        if self.target is not None and Path(self.target).suffix.casefold() != '.json':
            raise ValueError('Archive inspection is saved as .json')
        return self


class ArchiveExtractInputs(CopyInputs):
    member: StrictStr = Field(min_length=1, max_length=4096, description='One complete relative ZIP member name, using / between directories.')

    @field_validator('member')
    @classmethod
    def exact_member(cls, value):
        try:
            check_member_selection(value)
        except Denied as error:
            raise ValueError('Select one visible, relative ZIP file member') from error
        return value


ExcelColumn = Annotated[StrictStr, Field(min_length=1, max_length=120)]
ExcelNumber = Annotated[StrictStr, Field(max_length=32, pattern=r'^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$')]


class MappedTableInputs(CopyInputs):
    record_mapping: StrictStr | None = Field(default=None, max_length=8192, description=(
        'JSON record mapping. Provide for JSON inputs. Example: '
        '{"records_path":"/records","columns":{"Output header":"record_key"},"missing_value":""}.'))

    @field_validator('record_mapping')
    @classmethod
    def valid_record_mapping(cls, value, info: ValidationInfo):
        try:
            parse_record_mapping(value, allow_record_groups=bool((info.context or {}).get('allow_record_groups')))
        except Denied as error:
            raise ValueError(str(error)) from None
        return value


class ExcelCombineInputs(MappedTableInputs):
    second_source: Value | None = None
    second_sha256: Value | None = None
    columns: StrictStr | None = Field(default=None, max_length=2048)

    @model_validator(mode='after')
    def paired_sources(self):
        if (self.second_source is None) != (self.second_sha256 is None):
            raise ValueError('The second table requires both its path and verified fingerprint')
        return self


class DataTransformInputs(MappedTableInputs):
    rules: StrictStr = Field(default='{}', min_length=2, max_length=8192, description=(
        'JSON object applied in order: types maps columns to text, number, boolean or date. '
        'Optional date_order maps date columns to ymd/dmy/mdy for localized numeric dates. '
        'where is an array of {column,op,value} with eq, ne, lt, lte, gt, gte, is_null or is_not_null '
        '(null checks omit value). distinct_by lists key columns to keep the first matching row. '
        'group is {by:[column],measures:[{operation:count|sum|avg|max|min,name,column?}]}; '
        'count counts rows without a column. sum, avg, max and min require a numeric column and ignore nulls; '
        'if there are no numeric values, sum yields zero, and avg, max and min yield null. '
        'ratios is an array of {name,numerator,denominator,unit:ratio|percent} using numeric columns after grouping. '
        'Missing operands or a zero denominator yield null. sort is an array of {column,direction:asc|desc}; '
        'limit is the first 0 to 4096 rows after stable sorting. select lists output columns in order.'))

    @field_validator('rules')
    @classmethod
    def valid_rules(cls, value):
        try:
            parse_table_rules(value)
        except Denied as error:
            raise ValueError(str(error)) from None
        return value


class JoinInputs(MappedTableInputs):
    second_source: Value
    second_sha256: Value
    left_key: ExcelColumn
    right_key: ExcelColumn
    second_mapping: StrictStr | None = Field(default=None, max_length=8192)


class ChartInputs(MappedTableInputs):
    label_column: ExcelColumn
    value_column: ExcelColumn
    title: StrictStr = Field(default='', max_length=160)
    chart_type: Literal['bar', 'pie'] = Field(default='bar', exclude_if=lambda value: value == 'bar')


class PdfAssemblyInputs(CopyInputs):
    pages: StrictStr = Field(default='all', min_length=1, max_length=512,
                             description='One-based pages in order, e.g. 3,1-2 or all.')
    second_source: Value | None = None
    second_sha256: Value | None = None
    second_pages: StrictStr = Field(default='all', min_length=1, max_length=512)

    @model_validator(mode='after')
    def second_document(self):
        if (self.second_source is None) != (self.second_sha256 is None):
            raise ValueError('The second document requires a verified fingerprint')
        if self.second_source is None and self.second_pages != 'all':
            raise ValueError('Select the second PDF before specifying its pages')
        return self


class QueryInputs(CopyInputs):
    query: StrictStr = Field(min_length=1, max_length=8192, description='One read-only SQLite query. Use parameters for scalar values.')
    parameters: StrictStr = Field(default='[]', max_length=4096, description='JSON array or object of query bindings.')


class PdfPageInputs(CopyInputs):
    page: StrictStr = Field(pattern=r'^[1-9][0-9]{0,3}$', description='One-based PDF page number.')


class OcrInputs(CopyInputs):
    language: StrictStr = Field(default='eng', pattern=r'^[A-Za-z0-9_]{2,16}(\+[A-Za-z0-9_]{2,16}){0,3}$')


class CalendarRangeInputs(FrozenModel):
    start: StrictStr = Field(min_length=10, max_length=48, description='ISO 8601 start with explicit timezone.')
    end: StrictStr = Field(min_length=10, max_length=48, description='ISO 8601 end with explicit timezone.')
    target: StrictStr | None


class CalendarDraftInputs(CalendarRangeInputs):
    summary: StrictStr = Field(min_length=1, max_length=500)
    location: StrictStr = Field(default='', max_length=500)
    description: StrictStr = Field(default='', max_length=3000)
    uid: StrictStr | None = Field(default=None, pattern=r'^[a-zA-Z0-9][A-Za-z0-9._@+-]{0,199}$')


class CalendarSubmitInputs(FrozenModel):
    source: Value
    expected_sha256: Value


class SheetRangeInputs(CopyInputs):
    sheet: ExcelColumn
    range: StrictStr = Field(min_length=2, max_length=27, description='A1 notation, e.g. B2:D12.')


class SheetUpdateInputs(CopyInputs):
    sheet: ExcelColumn
    cells: StrictStr = Field(min_length=2, max_length=8192, description='JSON object mapping A1 cell references to scalar values.')


class WordEditInputs(CopyInputs):
    selector: StrictStr = Field(default='{}', max_length=1024, description='JSON: {} for unique text, {"heading":"..."} or one-based {"table":1,"row":1,"column":2}.')
    find: StrictStr = Field(min_length=1, max_length=2048)
    replacement: StrictStr = Field(max_length=4096)


class JsonSelectionInputs(CopyInputs):
    selection: StrictStr = Field(min_length=2, max_length=4096, description=(
        'JSON array of literal object keys and zero-based array indices. [] selects the root. '
        'The selected value must be an object or array.'))

    @field_validator('selection')
    @classmethod
    def valid_selection(cls, value):
        parse_selection(value)
        return value


@dataclass(frozen=True)
class ParameterRule:
    """An operation requires one alternative, or distinct values in the given fields."""
    field: str
    message: str
    alternatives: tuple[dict[str, bool | tuple[str, ...]], ...] = ()
    distinct: tuple[str, ...] = ()

    def describe(self):
        if self.distinct:
            return {'distinct': self.distinct}
        return {'any_of': [
            {name: ({'present': test} if isinstance(test, bool) else {'one_of': test})
             for name, test in alternative.items()}
            for alternative in self.alternatives
        ]}

    def validate(self, arguments, unknown):
        def matches(name, test):
            if name in unknown:
                return True
            value = arguments.get(name)
            return (value is not None) == test if isinstance(test, bool) else value in test

        if self.distinct:
            selected = [arguments[name] for name in self.distinct
                        if name not in unknown and arguments.get(name) is not None]
            valid = len(set(selected)) == len(selected)
        else:
            valid = any(all(matches(name, test) for name, test in alternative.items())
                        for alternative in self.alternatives)
        if not valid:
            raise PydanticCustomError('parameter_combination', self.message, {'field': self.field})


class OperationParameterRules(FrozenModel):
    parameter_rules: ClassVar[tuple[ParameterRule, ...]] = ()

    @classmethod
    def validate_known_parameters(cls, arguments, *, unknown=frozenset()):
        known = {name: arguments[name] if name in arguments else field.get_default()
                 for name, field in cls.model_fields.items() if name not in unknown}
        for rule in cls.parameter_rules:
            rule.validate(known, unknown)

    @model_validator(mode='after')
    def validate_parameter_combinations(self):
        self.validate_known_parameters(dict(self))
        return self


class TextEditInputs(CopyInputs, OperationParameterRules):
    mode: Literal['replace', 'append']
    body: StrictStr = Field(max_length=8192, description='替换或追加的文字，可用空字符串删除匹配项。')
    find: StrictStr | None = Field(default=None, min_length=1, max_length=8192, description='需要替换的唯一原文。')
    heading: StrictStr | None = Field(default=None, min_length=1, max_length=240, description='范围可限定到一个 Markdown 标题及其下级章节。')
    before: StrictStr | None = Field(default=None, min_length=1, max_length=2048, description='匹配文字紧邻的前文，原样保留。')
    after: StrictStr | None = Field(default=None, min_length=1, max_length=2048, description='匹配文字紧邻的后文，原样保留。')
    first_line: StrictStr | None = Field(default=None, pattern=r'^[1-9][0-9]{0,6}$', description='首行，从 1 开始。')
    last_line: StrictStr | None = Field(default=None, pattern=r'^[1-9][0-9]{0,6}$', description='末行，包含该行。')
    parameter_rules = (
        ParameterRule('find', '替换须提供查找原文，追加只需填写正文。', (
            {'mode': ('replace',), 'find': True}, {'mode': ('append',), 'find': False, 'before':False, 'after':False},
        )),
    )

    @field_validator('body', 'find', 'before', 'after', 'heading')
    @classmethod
    def utf8_literal(cls, value):
        if value is not None and ('\0' in value or any(0xD800 <= ord(char) <= 0xDFFF for char in value)):
            raise ValueError('The edit requires valid UTF-8 text')
        return value


class EvidenceSliceInputs(CopyInputs):
    expand_collection: Literal['yes','no'] = Field(default='yes', description='把文件清单作为所列文件读取。选择 no 时只读取绑定文件本身。')
    start_file: StrictStr = Field(default='0', pattern=r'^[0-9]{1,3}$', description='从上次结果的 next.start_file 继续。')
    start: StrictStr = Field(default='0', pattern=r'^[0-9]{1,7}$', description='从上次结果的 next.start 继续。')
    limit: StrictStr = Field(default='12', pattern=r'^(?:[1-9]|[12][0-9]|3[0-2])$')
    locations: StrictStr | None = Field(default=None, max_length=8192, description='可选 JSON 数组，按 path、segment 和可选 sha256 读回多个命中位置。')


class EvidenceSearchInputs(CopyInputs):
    expand_collection: Literal['yes','no'] = Field(default='yes', description='可在集合成员中检索，也可仅检索所绑定的清单正文。')
    query: StrictStr = Field(min_length=1, max_length=256, description='按字面内容或位置搜索，忽略大小写。')
    start_file: StrictStr = Field(default='0', pattern=r'^[0-9]{1,3}$')
    start: StrictStr = Field(default='0', pattern=r'^[0-9]{1,7}$')
    limit: StrictStr = Field(default='12', pattern=r'^(?:[1-9]|[12][0-9]|3[0-2])$')


class MoveFilesInputs(FrozenModel):
    transfers: StrictStr = Field(min_length=2, max_length=8192, description='JSON 数组，每项为项目相对 source、destination 和来源 sha256。')
    mode: Literal['preview', 'apply'] = 'preview'
    target: StrictStr | None = None


class ExcelAnalyzeInputs(CopyInputs, OperationParameterRules):
    operation: ExcelAnalysis
    value: ExcelColumn
    group_by: ExcelColumn | None = None
    baseline: ExcelColumn | None = None
    threshold: ExcelNumber | None = None

    parameter_rules = (
        ParameterRule('group_by', '按组汇总需要填写分组列。', (
            {'operation': ('group_sum',), 'group_by': True},
            {'operation': ('difference', 'above_threshold')},
        )),
        ParameterRule('baseline', '对比差值时须填写基准列，其他分析方式请留空。', (
            {'operation': ('difference',), 'baseline': True},
            {'operation': ('group_sum', 'above_threshold'), 'baseline': False},
        )),
        ParameterRule('threshold', '按阈值筛选时须填写数字阈值，其他分析方式请留空。', (
            {'operation': ('above_threshold',), 'threshold': True},
            {'operation': ('group_sum', 'difference'), 'threshold': False},
        )),
        ParameterRule('value', '请选择不同的分析列。', distinct=('group_by', 'baseline', 'value')),
    )


class WordComposeInputs(OperationParameterRules):
    source: Value | None = None
    expected_sha256: Value | None = None
    text: Value | None = None
    text_sha256: Value | None = None
    table: Value | None = None
    table_sha256: Value | None = None
    image: Value | None = None
    image_sha256: Value | None = None
    title: StrictStr = Field(min_length=1, max_length=200, pattern=r'\S')
    intro: StrictStr | None = Field(default=None, max_length=4000)
    target: StrictStr | None

    parameter_rules = (
        ParameterRule('text', '选择至少一份正文、表格或图片。', tuple({name: True} for name in ('source', *WORD_MATERIALS))),
    )

    @model_validator(mode='after')
    def paired_fingerprints(self):
        for name, digest in dict(source='expected_sha256', **WORD_MATERIALS).items():
            if (getattr(self, name) is None) != (getattr(self, digest) is None):
                raise PydanticCustomError('parameter_combination', '请选择文件或连接上游产物。', {'field': name})
        return self


class BrowseInputs(FrozenModel):
    target_suffix: ClassVar[str] = '.json'
    url: StrictStr = Field(max_length=2048)
    target: StrictStr | None

    @field_validator('url')
    @classmethod
    def valid_url(cls, value):
        normalize_public_url(value)
        return value

    @field_validator('target')
    @classmethod
    def valid_target(cls, value):
        if value is not None:
            try:
                _browse_path_parts(value, cls.target_suffix)
            except Denied as error:
                raise ValueError(str(error)) from None
        return value


BrowserFilterText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=240)]


class PublicSearchInputs(BrowseInputs):
    url: StrictStr = Field(default='https://www.bing.com/search', max_length=2048,
                           description='Authorized public RSS or Atom search endpoint accepting the q parameter.')
    query: BrowserFilterText


class PublicDownloadInputs(FrozenModel):
    url: StrictStr = Field(max_length=2048, description='Public file URL, or authorized site when selecting an observed link.')
    format: Literal['pdf', 'csv', 'json', 'txt', 'xlsx', 'docx']
    target: StrictStr | None
    source: Value | None = None
    expected_sha256: Value | None = None
    match: BrowserFilterText | None = None

    @model_validator(mode='after')
    def verify_selection(self):
        normalize_public_url(self.url)
        if (self.source is None) != (self.expected_sha256 is None) or (self.source is None) != (self.match is None):
            raise ValueError('A link selection needs an evidence file, its digest and a label or URL fragment')
        if self.target is not None:
            try:
                _browse_path_parts(self.target, '.' + self.format)
            except Denied as error:
                raise ValueError(str(error)) from None
        return self


_NEXT_PAGE_COUNTS = ('1', '2', '3')


class BrowserInteractionInputs(BrowseInputs, OperationParameterRules):
    filter_name: BrowserFilterText | None = None
    filter_value: BrowserFilterText | None = None
    next_pages: Literal['0', *_NEXT_PAGE_COUNTS] = '0'

    parameter_rules = (
        ParameterRule('filter_name', '筛选需要同时填写筛选字段和选项。', (
            {'filter_name': True, 'filter_value': True},
            {'filter_name': False, 'filter_value': False},
        )),
        ParameterRule('next_pages', '请填写筛选字段及选项，或设置至少翻一页。', (
            {'filter_name': True, 'filter_value': True},
            {'next_pages': _NEXT_PAGE_COUNTS},
        )),
    )


class BrowserTraversalInputs(BrowseInputs):
    task: Annotated[StrictStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)] = Field(
        description='Specify the authorized page scope, criteria for relevant observations, and the stopping condition.')
    query: Annotated[StrictStr, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None = Field(
        default=None, description='Exact search keywords from the operator, sent only through an observed site search form.')
    coverage: Literal['bounded', 'exhausted'] = Field(
        default='bounded', exclude_if=lambda value: value == 'bounded',
        description='Use exhausted for ranking or full coverage. Require corroborated end-of-results evidence.')
    max_records: Annotated[StrictStr, Field(pattern=r'^(?:[1-9]|[1-4][0-9]|50)$')] = Field(
        default='10', description='Stop after this many distinct verified records or source pages, a string from 1 to 50.')


class BrowserPageTraversalInputs(BrowserTraversalInputs):
    search_goal: Literal['detail'] | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description='Use detail to verify one related search result and capture its opened page. Requires a query and max_records of 1.')

    @model_validator(mode='after')
    def validate_search_goal(self):
        if self.search_goal and (not self.query or self.max_records != '1' or self.coverage != 'bounded'):
            raise ValueError('Verifying one search detail requires keywords and a bounded limit of one page')
        return self


class BrowserCollectionInputs(BrowserTraversalInputs):
    target_suffix = '.csv'
    columns: Annotated[StrictStr, Field(min_length=1, max_length=2048)] = Field(
        description='Comma-separated output column labels. Use only the fields the downstream step needs.')
    key_column: Annotated[StrictStr, Field(min_length=1, max_length=120)] = Field(
        description='One of columns. Its observed value uniquely identifies an item, such as its verified source link.')
    missing_value: Annotated[StrictStr, Field(max_length=120)] = Field(
        default='', description='Optional cell text for a field confirmed missing. Pending records are never filled.')
    rank_by: BrowserFilterText | None = Field(default=None, description='For an explicit top-N task, name the actual numeric sort column.')
    rank_direction: Literal['asc', 'desc'] | None = Field(default=None, description='Required when rank_by is used.')
    archive_link_label: BrowserFilterText | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional exact same-origin archive link label. Require operator confirmation after a missing next page.')
    archive_scope_text: BrowserFilterText | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Exact visible line identifying the reporting scope on both the original collection and its archive.')

    @property
    def headings(self):
        return tuple(name.strip() for name in self.columns.replace('，', ',').split(','))

    @model_validator(mode='after')
    def valid_columns(self):
        headings = self.headings
        if not 1 <= len(headings) <= 24 or len({name.casefold() for name in headings}) != len(headings) or any(
            not name or len(name) > 120 or any(ord(char) < 32 or ord(char) == 127 for char in name) for name in headings
        ):
            raise ValueError('Specify up to 24 distinct, nonempty column labels')
        if self.key_column not in headings:
            raise ValueError('The unique key must name one of the output columns')
        if self.rank_by is not None and (self.coverage != 'exhausted' or self.rank_by not in headings
                                         or self.rank_by == self.key_column or self.rank_direction is None):
            raise ValueError('Ranking requires exhausted coverage, a distinct numeric column and a sort direction')
        if self.rank_direction is not None and self.rank_by is None:
            raise ValueError('A ranking direction requires a ranking column')
        if ((self.archive_link_label is None) != (self.archive_scope_text is None)
                or self.archive_link_label is not None and (self.coverage != 'exhausted' or self.query or self.rank_by)):
            raise ValueError('Archive confirmation requires both archive fields and exhaustive collection without search or ranking')
        return self


class BackgroundArtifactInputs(CopyInputs):
    target: StrictStr | None = None


class VerifyInputs(FrozenModel):
    path: Value
    expected_sha256: Value


class ListInputs(FrozenModel):
    path: Value
    target: StrictStr | None


class ArchiveVerifyInputs(FrozenModel):
    path: Value
    source: Value
    expected_sha256: Value
    archive_sha256: Value | None = None


REUSE_ARTIFACT = 'artifact.reuse'


class ReuseArtifactInputs(FrozenModel):
    run_id: Annotated[StrictStr, Field(pattern=r'^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$')]
    node: NodeName
    output: NodeName


class NodeSpec(FrozenModel):
    id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}$')
    tool: StrictStr
    inputs: dict


def _goal_path_parts(relative: str) -> tuple[str, ...]:
    parts = workspace_path_parts(relative)
    if (not parts or relative.endswith(('/', '\\'))
            or any(PureWindowsPath(part).is_reserved() or any(c in part for c in '<>"|?*') for part in parts)):
        raise Denied('Goal output must name a visible workspace file')
    return parts


def goal_file_path(policy: FilePolicy, relative: str) -> Path:
    """Resolve a declared destination through existing, visible workspace directories."""
    parts = _goal_path_parts(relative)
    parent, info = workspace_metadata_path(policy, parts[:-1], reject_reparse=True)
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError('Goal output requires a directory')
    path = parent / parts[-1]
    if policy.scoped(path) != path:
        raise Denied('Goal output path was redirected')
    try:
        info = path_metadata(path, reject_reparse=True)
    except FileNotFoundError:
        return path
    if not stat.S_ISREG(info.st_mode):
        raise Denied('Goal output must be a regular file')
    return path


def _browse_path_parts(relative: str, suffix: str):
    if Path(relative).suffix.casefold() != suffix:
        raise Denied(f'Browser output must name a workspace-relative {suffix} file')
    return _goal_path_parts(relative)


def browse_target_path(policy: FilePolicy, relative: str, *, suffix='.json') -> Path:
    _browse_path_parts(relative, suffix)
    return goal_file_path(policy, relative)


class GoalOutputSpec(FrozenModel):
    kind: ContentKind
    format: Annotated[StrictStr, Field(pattern=r'^[a-z][a-z0-9]{0,11}$')] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    publish_path: StrictStr | None = Field(default=None, min_length=1, max_length=4096,
                                           exclude_if=lambda value: value is None)

    @property
    def _path_format(self):
        suffix = Path(self.publish_path or '').suffix.lower().lstrip('.')
        suffix = 'jpeg' if suffix == 'jpg' else suffix
        return suffix if suffix in FILE_FORMATS else None

    @property
    def requested_format(self):
        return self.format or self._path_format

    @property
    def file_backed(self):
        return self.kind in {'file', 'table', 'image'} or bool(self.format or self.publish_path)

    @model_validator(mode='after')
    def check_path(self):
        if self.publish_path:
            try:
                _goal_path_parts(self.publish_path)
            except Denied:
                raise PydanticCustomError('goal_output_path', 'Expected a visible workspace-relative file path') from None
        allowed = OUTPUT_FORMATS.get(self.kind, FILE_FORMATS)
        if ((self.requested_format and self.requested_format not in allowed)
                or (self.format and self._path_format and self.format != self._path_format)):
            raise PydanticCustomError('goal_output_format', 'Output format must match its content type and publication filename')
        return self


class GoalNodeSpec(FrozenModel):
    id: NodeName
    kind: Literal['goal']
    goal: StrictStr = Field(max_length=4000)
    inputs: dict[NodeName, Annotated[StrictStr, Field(max_length=2048)] | ArchivedOutputRef | GoalOutputRef] = Field(
        default_factory=dict, max_length=16)
    input_types: dict[NodeName, ContentKind] = Field(default_factory=dict, max_length=16, exclude_if=lambda value: not value)
    outputs: dict[NodeName, GoalOutputSpec] = Field(max_length=16)
    completion: StrictStr = Field(max_length=4000)


def _node_kind(node):
    return 'goal' if isinstance(node, GoalNodeSpec) or isinstance(node, dict) and node.get('kind') == 'goal' else 'tool'


WorkflowNode = Annotated[
    Annotated[NodeSpec, Tag('tool')] | Annotated[GoalNodeSpec, Tag('goal')], Discriminator(_node_kind)
]


class EdgeSpec(FrozenModel):
    source: StrictStr
    target: StrictStr


class DeliverableSpec(FrozenModel):
    name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=120)]
    source: OutputRef


class WorkflowSpec(FrozenModel):
    allow_incomplete_goals: ClassVar[bool] = False
    schema_version: Literal[3]
    name: str = Field(min_length=1, max_length=120)
    nodes: tuple[WorkflowNode, ...] = Field(min_length=1, max_length=12)
    edges: tuple[EdgeSpec, ...] = ()
    deliverables: tuple[DeliverableSpec, ...] = ()

    @model_validator(mode='after')
    def complete_nodes(self):
        for node in self.nodes:
            if isinstance(node, GoalNodeSpec):
                if node.input_types.keys() - node.inputs.keys():
                    raise PydanticCustomError('goal_input_type', 'Input types must name existing inputs')
                if self.allow_incomplete_goals:
                    continue
                if not node.goal.strip() or not node.completion.strip():
                    raise PydanticCustomError('goal_incomplete', 'Goal and completion condition must contain text')
                if not node.outputs:
                    raise PydanticCustomError('goal_outputs_missing', 'A goal node must declare at least one output')
        return self

    @model_serializer(mode='wrap')
    def dump(self, handler):
        value = handler(self)
        if not self.deliverables:
            value.pop('deliverables', None)
        return value

    @property
    def canonical_json(self):
        return json.dumps(self.model_dump(mode='json'), ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'))

    @property
    def digest(self):
        return hashlib.sha256(self.canonical_json.encode('utf-8')).hexdigest()


class RevisedExecutionSpec(WorkflowSpec):
    # A twelve-step authored graph can gain one verified preparation per original step.
    nodes: tuple[WorkflowNode, ...] = Field(min_length=1, max_length=24)


@dataclass(frozen=True)
class ToolDefinition:
    inputs: type[FrozenModel]
    input_types: dict[str, str]
    path_output_from: str | None
    outputs: tuple[tuple[str, str], ...] = (('path', 'path'), ('sha256', 'sha256'), ('size', 'integer'))
    effect: str = 'read'
    verifier: str = 'sha256'
    retry: str = 'verified_only'
    title: str = ''
    description: str = ''


BROWSE_WEB = 'browser.browse'
BROWSE_INTERACT = 'browser.interact'
BROWSER_COLLECT = 'browser.collect'
BROWSER_COLLECT_PAGES = 'browser.collect_pages'
BROWSER_CU_TOOLS = frozenset({BROWSER_COLLECT, BROWSER_COLLECT_PAGES})
PUBLIC_WEB_TOOLS = frozenset({BROWSE_WEB, BROWSE_INTERACT, 'web.search', 'web.download'}) | BROWSER_CU_TOOLS
IMAGE_CROP = 'image.crop'
IMAGE_RESIZE = 'image.resize'
IMAGE_CONVERT = 'image.convert'
IMAGE_TOOLS = frozenset({IMAGE_CROP, IMAGE_RESIZE, IMAGE_CONVERT})
FIXED_FILE_KINDS: dict[str, ContentKind] = {
    'media.extract_frame': 'image',
    'media.transcribe':'json',
    'code.diff':'text', 'code.check':'json',
    'data.chart': 'image',
    'calendar.query': 'json', 'calendar.draft': 'file', 'calendar.submit': 'json',
    'sandbox.compute': 'json',
    'data.join': 'json', 'data.query': 'json', 'pdf.render_page': 'image', 'ocr.read': 'json',
    'xlsx.read_range': 'json', 'xlsx.update_cells': 'table', 'docx.update_text': 'file',
    **dict.fromkeys((*INSPECTION_COMMANDS, 'artifact.read_slice', 'text.search', 'file.move'), 'json'),
    'text.edit_preview': 'text',
    'web.search': 'json',
    'text.edit': 'text',
    **dict.fromkeys(IMAGE_TOOLS, 'image'),
    'fs.list': 'json', BROWSE_WEB: 'json', BROWSE_INTERACT: 'json', BROWSER_COLLECT: 'table', BROWSER_COLLECT_PAGES: 'json',
    'text.read': 'text', 'text.index': 'text', 'text.write': 'text', 'text.summarize': 'text', 'app.save_text': 'text',
    'excel.summarize': 'table', 'excel.orders_summary': 'table', 'excel.export_csv': 'table',
    EXCEL_COMBINE: 'table', EXCEL_ANALYZE: 'table',
    DATA_TRANSFORM: 'json',
    JSON_SELECT: 'json',
    DATA_EXPORT_CSV: 'table',
    DATA_EXPORT_XLSX: 'table',
    'document.extract_text': 'text', 'document.extract_structure': 'json',
    'file.collect': 'json',
    'archive.inspect': 'json', 'archive.list': 'json',
}
FIXED_SOURCE_KINDS: dict[str, ContentKind] = {
    'data.chart': 'table',
    'sandbox.compute': 'json',
    'data.join': 'table', 'ocr.read': 'image', 'xlsx.read_range': 'table', 'xlsx.update_cells': 'table',
    'text.edit_preview': 'text',
    'web.download': 'json',
    'text.edit': 'text',
    **dict.fromkeys(IMAGE_TOOLS, 'image'),
    'excel.summarize': 'table', 'excel.orders_summary': 'table', 'excel.export_csv': 'table', 'word.report': 'table',
    'text.index': 'json', 'text.summarize': 'text', 'app.save_text': 'text',
    EXCEL_COMBINE: 'table', EXCEL_ANALYZE: 'table',
    **dict.fromkeys(DATA_TOOLS, 'table'),
    JSON_SELECT: 'json',
    'archive.pack': 'json',
}
FIXED_SOURCE_PARAMETER_RULES = {
    EXCEL_COMBINE: {
        'json': ParameterRule('record_mapping', '使用 JSON 记录时，需要填写记录列映射。',
                              ({'record_mapping': True},)),
    },
}

FIXED_OPERATION_SUFFIXES = {
    'media.extract_frame': {'source': {'.mp4', '.m4v', '.mov'}, 'target': {'.png'}},
    'media.clip_video':{'source':{'.mp4','.m4v','.mov'},'target':{'.mp4'}},
    'media.transcribe':{'source':{'.wav','.wave'},'target':{'.json'}},
    'media.clip_audio': {'source':{'.wav'},'target':{'.wav'}},
    'code.diff': {'target':{'.txt','.patch','.diff'}}, 'code.check':{'target':{'.json'}},
    'calendar.query': {'target': {'.json'}}, 'calendar.draft': {'target': {'.ics'}},
    'calendar.submit': {'source': {'.ics'}},
    'sandbox.compute': {'source': {'.json'}, 'target': {'.json'}},
    **ANALYSIS_SUFFIXES,
    **{name: {'source': spec.suffixes, 'target': {'.json'}} for name, spec in INSPECTION_COMMANDS.items()},
    **{name: {'target': {'.json'}} for name in ('text.search', 'artifact.read_slice', 'file.move')},
    'text.edit_preview': {'source': {'.md', '.txt'}, 'target': {'.diff', '.txt'}},
    'text.edit': {'source': {'.txt', '.md'}, 'target': {'.txt', '.md'}},
    **{tool: {'source': {'.png', '.jpg', '.jpeg'}, 'target': {'.png', '.jpg', '.jpeg'}} for tool in IMAGE_TOOLS},
    'file.collect': {'target': {'.json'}},
    'archive.pack': {'source': {'.json'}, 'target': {'.zip'}},
    'archive.inspect': {'source': {'.zip'}, 'target': {'.json'}},
    'archive.list': {'source': {'.zip'}, 'target': {'.json'}},
    'archive.extract': {'source': {'.zip'}},
    **{tool: {'source': DOCUMENT_INPUTS, 'target': {suffix}} for tool, suffix in DOCUMENT_FORMATS.items()},
    WORD_COMPOSE: {'source': WORD_SOURCE_SUFFIXES, **WORD_MATERIAL_SUFFIXES, 'target': {'.docx'}},
    'word.export_pdf': {'source': {'.docx'}, 'target': {'.pdf'}},
    **{tool: {'source': DATA_SOURCE_SUFFIXES, 'target': {suffix}} for tool, suffix in DATA_TOOLS.items()},
    JSON_SELECT: {'source': {'.json'}, 'target': {'.json'}},
}


def fixed_file_input_kind(tool, name):
    if name in {'source', 'second_source'}:
        return FIXED_SOURCE_KINDS.get(tool)
    if tool == WORD_COMPOSE and name in WORD_MATERIALS:
        return name
    return None


def fixed_source_accepts(tool, actual, expected):
    return actual in {expected, 'file'} or (
        actual == 'json' and expected == 'table' and (tool in DATA_TOOLS or tool in {'data.join', 'data.chart', EXCEL_COMBINE, WORD_COMPOSE}))

TOOLS = {
    'media.extract_frame': ToolDefinition(VideoFrameInputs, {'source':'path','expected_sha256':'sha256',
        'at_ms':'integer','target':'path'}, 'target', effect='command', verifier='decoded_png_frame',
        title='提取视频帧', description='在指定时间点截取本地视频画面，保存为 PNG 图片。'),
    'media.clip_video': ToolDefinition(AudioClipInputs, {'source':'path','expected_sha256':'sha256','target':'path',
        'start_ms':'integer','end_ms':'integer'},'target',effect='command',verifier='decoded_video_interval',
        title='裁剪视频',description='按起止时间截取本地 MP4 视频片段，保留第一条音轨并核验时长。'),
    'media.transcribe': ToolDefinition(SpeechInputs, {'source':'path','expected_sha256':'sha256','target':'path',
        'language':'text','engine':'text'},'target',effect='command',verifier='bounded_transcript_segments',
        title='语音转写',description='使用本机离线语言模型将 PCM WAV 音频转成文字，保存为带起止时间的 JSON。'),
    'media.clip_audio': ToolDefinition(AudioClipInputs, {'source':'path','expected_sha256':'sha256',
        'start_ms':'integer','end_ms':'integer','target':'path'},'target',effect='write',verifier='pcm_frame_readback',
        title='裁剪音频',description='按毫秒截取本地 PCM WAV，保留采样率、声道和原始采样。'),
    'code.diff': ToolDefinition(SourceDiffInputs, {'source':'path','expected_sha256':'sha256','second_source':'path',
        'second_sha256':'sha256','target':'path'},'target',effect='write',verifier='source_pair_diff',
        title='比较源码文件',description='比较两份已绑定的 UTF-8 版本，输出统一差异。'),
    'code.check': ToolDefinition(SourceCheckInputs, {'source':'path','expected_sha256':'sha256','check_id':'text',
        'second_source':'path','second_sha256':'sha256','target':'path'},'target',effect='write',
        verifier='registered_check_report',title='检查源码或配置',
        description='检查 Python、JSON 或 TOML 语法；python.cases 绑定第二份 JSON 输入和预期结果，在隔离进程中执行数据计算用例。'),
    'sandbox.compute': ToolDefinition(ComputeInputs, {'source':'path', 'expected_sha256':'sha256', 'program':'text',
        'target':'path'}, 'target', effect='command', verifier='isolated_json', title='隔离计算',
        description='在独立的无网络进程中按临时 Python 规则处理绑定的 JSON，交付可读回的结果。'),
    **{name: ToolDefinition(CopyInputs, {'source':'path', 'expected_sha256':'sha256', 'target':'path'},
                           'target', effect='command', verifier=entry.verifier, title=entry.title,
                           description=entry.description) for name, entry in INSPECTION_COMMANDS.items()},
    'text.search': ToolDefinition(EvidenceSearchInputs, {'source':'path', 'expected_sha256':'sha256', 'target':'path',
        'query':'text', 'expand_collection':'text', 'start_file':'integer', 'start':'integer', 'limit':'integer'}, 'target', effect='write',
        verifier='bound_evidence', title='搜索材料正文', description='在绑定文件或文件集合中查找关键词，返回路径、定位信息、原文摘录和游标。'),
    'artifact.read_slice': ToolDefinition(EvidenceSliceInputs, {'source':'path', 'expected_sha256':'sha256', 'target':'path',
        'locations':'text', 'expand_collection':'text', 'start_file':'integer', 'start':'integer', 'limit':'integer'}, 'target', effect='write',
        verifier='bound_evidence', title='读取材料片段', description='分页读取文件、表格、PDF 或文件集合，也可按多个命中的位置读回原文。'),
    'file.move': ToolDefinition(MoveFilesInputs, {'transfers':'text', 'mode':'text', 'target':'path'},
        'target', effect='write', verifier='move_receipt', retry='checkpoint_only', title='移动或重命名文件',
        description='按清单预览移动和重名冲突，逐项批准后执行并核验。'),
    'web.search': ToolDefinition(PublicSearchInputs, {'url': 'url', 'query': 'text', 'target': 'path'}, 'target',
                                 effect='browser', verifier='observed_search_results', title='搜索公开资料',
                                 description='用关键词查询公开 RSS 或 Atom 搜索入口，交付可复核的候选链接。'),
    'web.download': ToolDefinition(PublicDownloadInputs, {'url': 'url', 'format': 'text', 'target': 'path',
        'source': 'path', 'expected_sha256': 'sha256', 'match': 'text'}, 'target',
        effect='browser', verifier='download_format_and_sha256', title='下载公开附件',
        description='从获准站点下载指定格式的文件，可按已观察到的链接名称定位。'),
    'file.inspect': ToolDefinition(InspectInputs, {'path': 'path', 'expected_sha256': 'sha256'}, 'path'),
    'file.find': ToolDefinition(FindInputs, {'directory': 'directory', 'pattern': 'filename_pattern'}, None,
        title='查找文件', description='在项目目录及子目录中按文件名或通配符查找，恰好匹配一个文件时返回该文件。'),
    'file.collect': ToolDefinition(FileCollectionInputs, {'directory': 'directory', 'pattern': 'filename_pattern',
        'limit': 'integer', 'target': 'path'}, 'target', effect='write', verifier='workspace_collection'),
    'archive.pack': ToolDefinition(ArchiveCollectionInputs, {'source': 'path', 'expected_sha256': 'sha256',
        'allow_partial': 'text', 'target': 'path'}, 'target', effect='write', verifier='zip_members'),
    'archive.inspect': ToolDefinition(ArchiveInspectionInputs, {'source': 'path', 'expected_sha256': 'sha256',
        'target': 'path'}, 'target', effect='command', verifier='zip_members_and_crc'),
    'archive.list': ToolDefinition(ArchiveInspectionInputs, {'source': 'path', 'expected_sha256': 'sha256',
        'target': 'path'}, 'target', effect='write', verifier='zip_members_and_crc'),
    'archive.extract': ToolDefinition(ArchiveExtractInputs, {'source': 'path', 'expected_sha256': 'sha256',
        'member': 'text', 'target': 'path'}, 'target', effect='write', verifier='zip_member_bytes'),
    'file.copy': ToolDefinition(CopyInputs, {'source': 'path', 'target': 'path',
                                          'expected_sha256': 'sha256'}, 'target',effect='write'),
    'file.verify': ToolDefinition(VerifyInputs, {'path': 'path', 'expected_sha256': 'sha256'}, 'path'),
    'fs.list': ToolDefinition(ListInputs, {'path':'directory','target':'path'},'target',effect='write',verifier='bounded_manifest'),
    'text.read': ToolDefinition(InspectInputs, {'path':'path', 'expected_sha256':'sha256'},'path',verifier='utf8'),
    'text.write': ToolDefinition(TextWriteInputs, {'body': 'text', 'target': 'path'}, 'target',
                                 effect='write', verifier='utf8'),
    'text.edit': ToolDefinition(TextEditInputs, {'source': 'path', 'expected_sha256': 'sha256', 'mode': 'text',
                                'body': 'text', 'find': 'text', 'heading':'text', 'before':'text','after':'text',
                                'first_line':'integer', 'last_line':'integer', 'target': 'path'}, 'target',
                                effect='write', verifier='verified_text_edit'),
    'text.edit_preview': ToolDefinition(TextEditInputs, {'source':'path', 'expected_sha256':'sha256', 'mode':'text',
        'body':'text', 'find':'text', 'heading':'text', 'before':'text','after':'text',
        'first_line':'integer', 'last_line':'integer', 'target':'path'},
        'target', effect='write', verifier='text_diff', title='预览文本修改', description='按标题或行范围生成局部替换、追加的统一差异。'),
    'text.index': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='write',verifier='index_fields'),
    'text.summarize': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='model',verifier='summary_schema',retry='no_automatic_model_replay'),
    'app.save_text': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='gui'),
    'archive.create': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='write',verifier='zip_members'),
    'archive.verify': ToolDefinition(ArchiveVerifyInputs, {
        'path':'path','source':'path','expected_sha256':'sha256','archive_sha256':'sha256',
    }, 'path', verifier='zip_members'),
    REUSE_ARTIFACT: ToolDefinition(ReuseArtifactInputs, {'run_id':'text','node':'text','output':'text'}, None,
                                  verifier='committed_snapshot'),
    BROWSE_WEB: ToolDefinition(BrowseInputs, {'url': 'url', 'target': 'path'}, 'target',
                               effect='browser', verifier='public_page_json'),
    BROWSE_INTERACT: ToolDefinition(BrowserInteractionInputs,
                                    {'url': 'url', 'target': 'path', 'filter_name': 'text',
                                     'filter_value': 'text', 'next_pages': 'integer'}, 'target',
                                    effect='browser', verifier='public_page_interaction'),
    BROWSER_COLLECT: ToolDefinition(BrowserCollectionInputs, {
        'url': 'url', 'task': 'text', 'columns': 'text', 'key_column': 'text', 'max_records': 'integer',
        'missing_value': 'text', 'query': 'text', 'coverage': 'text', 'rank_by': 'text', 'rank_direction': 'text',
        'archive_link_label': 'text', 'archive_scope_text': 'text', 'target': 'path',
    }, 'target', effect='browser', verifier='observed_csv', retry='checkpoint_only'),
    BROWSER_COLLECT_PAGES: ToolDefinition(BrowserPageTraversalInputs, {
        'url': 'url', 'task': 'text', 'max_records': 'integer', 'query': 'text', 'coverage': 'text',
        'search_goal': 'text', 'target': 'path',
    }, 'target', effect='browser', verifier='observed_pages', retry='checkpoint_only'),
    IMAGE_CROP: ToolDefinition(ImageCropInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'target': 'path', 'format': 'text',
        'left': 'integer', 'top': 'integer', 'width': 'integer', 'height': 'integer',
    }, 'target', effect='write', verifier='image_pixels'),
    IMAGE_RESIZE: ToolDefinition(ImageResizeInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'target': 'path', 'format': 'text', 'width': 'integer', 'height': 'integer',
    }, 'target', effect='write', verifier='image_pixels'),
    IMAGE_CONVERT: ToolDefinition(ImageConvertInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'target': 'path', 'format': 'text',
    }, 'target', effect='write', verifier='image_pixels'),
    'excel.summarize': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='office',verifier='xlsx_summary'),
    'excel.orders_summary': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='office',verifier='orders_summary'),
    'excel.export_csv': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='office',verifier='summary_csv'),
    EXCEL_COMBINE: ToolDefinition(ExcelCombineInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'second_source': 'path', 'second_sha256': 'sha256',
        'columns': 'text', 'record_mapping': 'text', 'target': 'path',
    }, 'target', effect='office', verifier='xlsx_combined_table',
        title='合并表格', description='按同名列对齐表格或 JSON 记录，依次追加各行并生成 Excel 工作簿。'),
    EXCEL_ANALYZE: ToolDefinition(ExcelAnalyzeInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'operation': 'text', 'value': 'text', 'group_by': 'text',
        'baseline': 'text', 'threshold': 'text', 'target': 'path',
    }, 'target', effect='office', verifier='xlsx_table_analysis'),
    **{name: ToolDefinition(CopyInputs, {'source': 'path', 'expected_sha256': 'sha256', 'target': 'path'},
                            'target', effect='write', verifier='bounded_document_text')
       for name in DOCUMENT_FORMATS},
    **{name: ToolDefinition(model, {'source':'path', 'expected_sha256':'sha256', 'target':'path', **fields},
                            'target', effect=effect, verifier=verifier,
                            title=ANALYSIS_LABELS[name][0], description=ANALYSIS_LABELS[name][1])
       for name, model, fields, effect, verifier in (
           ('data.join', JoinInputs, {'second_source':'path','second_sha256':'sha256','left_key':'text','right_key':'text',
                                      'record_mapping':'text','second_mapping':'text'}, 'write', 'join_with_unmatched_rows'),
           ('data.chart', ChartInputs, {'label_column':'text','value_column':'text','title':'text','record_mapping':'text','chart_type':'text'},
            'write', 'verified_chart_png'),
           ('pdf.assemble', PdfAssemblyInputs, {'pages':'text','second_source':'path','second_sha256':'sha256','second_pages':'text'},
            'write', 'ordered_pdf_page_content'),
           ('data.query', QueryInputs, {'query':'text','parameters':'text'}, 'write', 'readonly_snapshot_table'),
           ('pdf.render_page', PdfPageInputs, {'page':'integer'}, 'command', 'decoded_page_png'),
           ('ocr.read', OcrInputs, {'language':'text'}, 'command', 'bounded_word_boxes'),
           ('xlsx.read_range', SheetRangeInputs, {'sheet':'text','range':'text'}, 'write', 'worksheet_region'),
           ('xlsx.update_cells', SheetUpdateInputs, {'sheet':'text','cells':'text'}, 'write', 'worksheet_cell_readback'),
           ('docx.update_text', WordEditInputs, {'selector':'text','find':'text','replacement':'text'}, 'write', 'paragraph_readback'),
       )},
    'calendar.query': ToolDefinition(CalendarRangeInputs, {'start':'text','end':'text','target':'path'}, 'target',
        effect='connector_read', verifier='caldav_time_range', title='查询日历', description='从项目已配置的 CalDAV 日历只读查询指定时间段。'),
    'calendar.draft': ToolDefinition(CalendarDraftInputs, {'start':'text','end':'text','summary':'text','location':'text',
        'description':'text','uid':'text','target':'path'}, 'target', effect='write', verifier='icalendar_event',
        title='起草日历事件', description='离线生成可导入日历的单个 UTC 事件草稿。'),
    'calendar.submit': ToolDefinition(CalendarSubmitInputs, {'source':'path','expected_sha256':'sha256'}, None,
        effect='external_create', verifier='caldav_create_and_readback', retry='checkpoint_only',
        title='提交日历事件', description='由操作者逐次批准，将草稿创建到项目绑定的 CalDAV 日历并读回。'),
    DATA_TRANSFORM: ToolDefinition(DataTransformInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'rules': 'text', 'record_mapping': 'text', 'target': 'path',
    }, 'target', effect='write', verifier='bounded_tabular_records'),
    JSON_SELECT: ToolDefinition(JsonSelectionInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'selection': 'text', 'target': 'path',
    }, 'target', effect='write', verifier='bounded_json_selection'),
    DATA_EXPORT_CSV: ToolDefinition(MappedTableInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'record_mapping': 'text', 'target': 'path',
    }, 'target', effect='write', verifier='csv_textual_cells'),
    DATA_EXPORT_XLSX: ToolDefinition(MappedTableInputs, {
        'source': 'path', 'expected_sha256': 'sha256', 'record_mapping': 'text', 'target': 'path',
    }, 'target', effect='write', verifier='xlsx_scalar_cells'),
    WORD_COMPOSE: ToolDefinition(WordComposeInputs, {
        'source': 'path', 'expected_sha256': 'sha256',
        'text': 'path', 'text_sha256': 'sha256', 'table': 'path', 'table_sha256': 'sha256',
        'image': 'path', 'image_sha256': 'sha256', 'title': 'text', 'intro': 'text', 'target': 'path',
    }, 'target', effect='office', verifier='docx_literal_content'),
    'word.report': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='office',verifier='docx_report'),
    'word.export_pdf': ToolDefinition(CopyInputs, {'source':'path','target':'path','expected_sha256':'sha256'},'target',effect='office',verifier='pdf_document'),
}

RETIRED_PURPOSE_TOOLS = frozenset({'app.save_text', 'text.summarize'})
MANAGED_TARGET_TOOLS = frozenset(
    name for name, definition in TOOLS.items()
    if definition.path_output_from == 'target' and name not in RETIRED_PURPOSE_TOOLS
)

# Only an embedding host can admit this tool for named nodes in a workflow.
BACKGROUND_ARTIFACT = 'app.background_artifact'
BACKGROUND_ARTIFACT_TOOL = ToolDefinition(
    BackgroundArtifactInputs, {'source': 'path', 'target': 'path', 'expected_sha256': 'sha256'},
    'target', effect='gui', verifier='host_artifact', retry='no_automatic_gui_replay',
)
CONTENT_PROCESS_TOOL = ToolDefinition(
    ContentProcessInputs, {}, None, effect='model', verifier='content_result', retry='no_automatic_model_replay',
)


@dataclass(frozen=True)
class ResolvedDeliverable:
    name: str
    source: OutputRef
    kind: ContentKind
    fixed_file: bool = False
    file_backed: bool = False

    def read_value(self, outputs: dict[str, dict[str, JsonValue]]) -> JsonValue:
        """Read a completed node result, including the existing evidence for files."""
        node_result = outputs[self.source.node]
        if self.fixed_file:
            return {key: node_result[key] for key in ('path', 'sha256', 'size', 'format', 'preview', 'provenance')
                    if key in node_result}
        return node_result[self.source.output]


@dataclass(frozen=True)
class ValidatedWorkflow:
    # Reparsed from canonical JSON so caller-owned mutable input dictionaries are detached.
    spec: WorkflowSpec
    order: tuple[str, ...]
    inputs: dict[str, FrozenModel]


def workflow_format_error(error: ValidationError) -> WorkflowInvalid:
    details = error.errors(include_input=False, include_context=False, include_url=False)
    if any(detail['loc'][-1:] == ('schema_version',) and detail['type'] in {'literal_error', 'missing'}
           for detail in details):
        return tagged(_format_error('Expected workflow schema_version 3', '工作流格式已更新，请用当前版本重新创建。'),
                      'WORKFLOW_VERSION_RETIRED')
    goal_messages = {
        'goal_incomplete': '请填写目标和完成条件。',
        'goal_outputs_missing': '每个目标节点至少需要一个命名输出。',
        'goal_output_path': '请选择工作空间内可见文件的相对发布路径。',
        'goal_output_format': '输出格式需要与内容类型及发布文件名一致。',
        'goal_input_type': '只为已有的输入指定内容类型。',
    }
    for detail in details:
        code = detail['type']
        if code in goal_messages:
            return _format_error(detail['msg'], goal_messages[code])
    if any('deliverables' in detail['loc'] for detail in details):
        return _format_error('Each deliverable needs a display name and a node output source',
                             '每项交付物都要填写名称和节点输出来源。')
    for detail in details:
        loc = detail['loc']
        if 'nodes' in loc:
            index = loc.index('nodes') + 1
            if len(loc) > index and isinstance(loc[index], int):
                position = loc[index] + 1
                return _format_error(f'Invalid node fields or types at position {position}',
                                     f'第 {position} 个节点的字段或类型不符合工作流格式。')
            return _format_error('Workflow nodes are missing or invalid', '请检查工作流的节点列表。')
    return _format_error('Expected workflow JSON with a name, nodes and optional edges',
                         '工作流 JSON 应包含名称和节点，也可包含依赖连线。')


def _format_error(message: str, format_detail: str) -> WorkflowInvalid:
    error = WorkflowInvalid(message)
    error.format_detail = format_detail
    return error


def validate_deliverables(spec: WorkflowSpec) -> tuple[ResolvedDeliverable, ...]:
    """Resolve declared deliveries without requiring executable inputs or workspace access."""
    if not spec.deliverables:
        return ()
    nodes = {node.id: node for node in spec.nodes}
    names = set()
    result = []
    for declaration in spec.deliverables:
        if declaration.name in names:
            raise tagged(_format_error('Deliverable names must be unique', '交付物名称必须各不相同。'),
                         'INVALID_DELIVERABLES', field='deliverables')
        names.add(declaration.name)
        source = declaration.source
        node = nodes.get(source.node)
        kind = None
        fixed_file = False
        file_backed = False
        if isinstance(node, GoalNodeSpec):
            output = node.outputs.get(source.output)
            if output is not None:
                kind = output.kind
                file_backed = output.file_backed
        elif isinstance(node, NodeSpec):
            definition = {BACKGROUND_ARTIFACT: BACKGROUND_ARTIFACT_TOOL, CONTENT_PROCESS: CONTENT_PROCESS_TOOL}.get(
                node.tool) or TOOLS.get(node.tool)
            if definition is not None:
                outputs = dict(definition.outputs)
                output_type = outputs.get(source.output)
                fixed_file = (source.output == 'path' and output_type == 'path'
                              and outputs.get('sha256') == 'sha256' and outputs.get('size') == 'integer')
                if fixed_file:
                    if node.tool == CONTENT_PROCESS:
                        try:
                            kind = ContentProcessInputs.model_validate(node.inputs).output.kind
                        except ValidationError:
                            raise tagged(WorkflowInvalid('Invalid AI content result format'), 'INVALID_WORKFLOW',
                                         node_id=node.id, field='output') from None
                    else:
                        kind = FIXED_FILE_KINDS.get(node.tool, 'file')
                    file_backed = True
                elif output_type == 'sha256':
                    kind = 'text'
                elif output_type == 'integer':
                    kind = 'json'
        if kind is None:
            raise tagged(_format_error('Deliverable source must name an existing node output',
                                       '请选择工作流内现有的命名输出作为交付物。'),
                         'INVALID_DELIVERABLES', field='deliverables')
        result.append(ResolvedDeliverable(declaration.name, source, kind, fixed_file, file_backed))
    return tuple(result)


def load_spec(path: Path):
    try:
        return WorkflowSpec.model_validate_json(path.read_text(encoding='utf-8-sig'))
    except ValidationError as error:
        raise workflow_format_error(error) from None
    except UnicodeDecodeError:
        raise _format_error('Workflow JSON must use UTF-8', '工作流 JSON 必须使用 UTF-8 编码。') from None


def validate_workflow(spec: WorkflowSpec, policy: FilePolicy, *, artifact_tasks=None, check_input_kinds=True,
                      allow_content=False, runtime_revision=False) -> ValidatedWorkflow:
    if not spec.nodes:
        raise tagged(WorkflowInvalid('An executable workflow requires at least one node'), 'INVALID_WORKFLOW', field='nodes')
    try:
        model = RevisedExecutionSpec if runtime_revision else WorkflowSpec
        spec = model.model_validate_json(spec.canonical_json)
    except ValidationError as error:
        raise workflow_format_error(error) from None
    nodes = {node.id: node for node in spec.nodes}
    if len(nodes) != len(spec.nodes) or any(n in {'START', 'END', '__start__', '__end__'} for n in nodes):
        raise WorkflowInvalid('Node IDs must be unique and cannot use reserved names')
    if len({node_id.casefold() for node_id in nodes}) != len(nodes):
        raise WorkflowInvalid('Node IDs must be unique regardless of capitalization')
    validate_deliverables(spec)
    parents = {n: set() for n in nodes}
    for edge in spec.edges:
        if edge.source not in nodes or edge.target not in nodes or edge.source == edge.target:
            raise WorkflowInvalid('Edge endpoint is missing or self-referential')
        if edge.source in parents[edge.target]:
            raise WorkflowInvalid('Duplicate edge')
        parents[edge.target].add(edge.source)
    order = []
    while len(order) < len(nodes):
        ready = [n for n in nodes if n not in order and parents[n].issubset(order)]
        if not ready:
            raise WorkflowInvalid('Workflow contains a cycle')
        # Stable serial schedule, preserving document order for otherwise independent nodes.
        order.append(ready[0])
    definitions = dict(TOOLS)
    if artifact_tasks:
        definitions[BACKGROUND_ARTIFACT] = BACKGROUND_ARTIFACT_TOOL
    if allow_content:
        definitions[CONTENT_PROCESS] = CONTENT_PROCESS_TOOL
    ancestors, typed_inputs, output_types, output_paths, content_types = {}, {}, {}, {}, {}
    for node_id in order:
        node = nodes[node_id]
        ancestors[node_id] = set(parents[node_id])
        for parent in parents[node_id]:
            ancestors[node_id].update(ancestors[parent])
        if isinstance(node, GoalNodeSpec):
            if len({name.casefold() for name in node.outputs}) != len(node.outputs):
                raise tagged(WorkflowInvalid('Goal output names must be unique regardless of capitalization'),
                             'INVALID_WORKFLOW', node_id=node_id)
            for key, value in node.inputs.items():
                if isinstance(value, ArchivedOutputRef):
                    if value.columns and node.input_types.get(key, 'table') != 'table':
                        raise WorkflowInvalid(f'Table column selection requires a table input on node {node_id}')
                elif isinstance(value, GoalOutputRef):
                    _reference_type(value, node_id, ancestors, output_types)
                    actual = content_types[value.node][value.output]
                    if check_input_kinds and ((key in node.input_types and node.input_types[key] != actual)
                                              or (value.columns and actual != 'table')):
                        raise tagged(WorkflowInvalid(f'Reference output has the wrong content type on node {node_id}'),
                                     'INVALID_REFERENCE', node_id=node_id, field='inputs')
            output_types[node_id] = {name: output.kind for name, output in node.outputs.items()}
            content_types[node_id] = dict(output_types[node_id])
            destinations = set()
            for name, output in node.outputs.items():
                if output.publish_path:
                    try:
                        path = goal_file_path(policy, output.publish_path)
                    except (FileNotFoundError, NotADirectoryError):
                        raise tagged(WorkflowInvalid('Goal output directory must already exist'),
                                     'TARGET_DIRECTORY_MISSING', field='target', node_id=node_id) from None
                    if path in destinations:
                        raise tagged(WorkflowInvalid('Goal publications need distinct destinations'),
                                     'INVALID_WORKFLOW', field='target', node_id=node_id)
                    destinations.add(path)
                if output.file_backed:
                    output_types[node_id].update({f'{name}.path': 'path', f'{name}.sha256': 'sha256',
                                                  f'{name}.size': 'integer'})
                    content_types[node_id].update({f'{name}.path': 'text', f'{name}.sha256': 'text', f'{name}.size': 'json'})
            typed_inputs[node_id] = node
            continue
        if node.tool not in definitions or (node.tool == BACKGROUND_ARTIFACT and artifact_tasks.get(node_id) is None):
            raise WorkflowInvalid(f'Unknown tool on node {node_id}')
        definition = definitions[node.tool]
        try:
            arguments = definition.inputs.model_validate(
                node.inputs, context={'allow_record_groups': runtime_revision and node.tool in DATA_TOOLS})
        except ValidationError as error:
            if node.tool in PUBLIC_WEB_TOOLS and any(item['loc'] == ('url',) for item in error.errors(include_input=False)):
                raise tagged(WorkflowInvalid('Browser URL must be a literal public HTTPS address'),
                             'PUBLIC_WEB_URL_INVALID', field='url', node_id=node_id) from None
            raise WorkflowInvalid(f'Input fields or types are invalid on node {node_id}') from None
        if isinstance(arguments, ContentProcessInputs):
            for name, material in arguments.materials.items():
                source = material.source
                if not isinstance(source, OutputRef):
                    policy.scoped(source.path)
                    if material.kind == 'image' and format_from_path(source.path) not in CONTENT_IMAGE_FORMATS:
                        raise tagged(WorkflowInvalid('Select a PNG or JPEG image for the content material'),
                                     'CONTENT_IMAGE_FORMAT', node_id=node_id, field=name)
                    continue
                if (source.output != 'path' or _reference_type(source, node_id, ancestors, output_types) != 'path'
                        or output_types[source.node].get('sha256') != 'sha256'
                        or output_types[source.node].get('size') != 'integer'
                        or check_input_kinds and content_types[source.node]['path'] not in {'file', material.kind}):
                    raise tagged(WorkflowInvalid('Content input needs a matching verified file output'),
                                 'INVALID_REFERENCE', node_id=node_id, field=name)
                if material.kind == 'image':
                    output_path = output_paths.get((source.node, 'path'))
                    output_suffix = getattr((artifact_tasks or {}).get(source.node), 'output_suffix', None)
                    if ((output_path and format_from_path(output_path) not in CONTENT_IMAGE_FORMATS)
                            or (output_suffix and format_from_path(f'output{output_suffix}') not in CONTENT_IMAGE_FORMATS)):
                        raise tagged(WorkflowInvalid('Content image requires a PNG or JPEG producer output'),
                                     'CONTENT_IMAGE_FORMAT', node_id=node_id, field=name)
        if isinstance(arguments, BackgroundArtifactInputs):
            source, digest = arguments.source, arguments.expected_sha256
            if isinstance(source, OutputRef) != isinstance(digest, OutputRef) or (
                isinstance(source, OutputRef) and (source.node != digest.node
                or source.output.rpartition('.')[0] != digest.output.rpartition('.')[0])
            ):
                raise WorkflowInvalid(f'Artifact path and fingerprint must name the same source on {node_id}')
            task = artifact_tasks[node_id]
            readback_only = getattr(task, 'readback_only', False)
            if (readback_only and arguments.target is not None) or (
                arguments.target is None and not readback_only and not allow_content
            ):
                raise tagged(WorkflowInvalid('Target must match the admitted application result'),
                             'INVALID_WORKFLOW', node_id=node_id, field='target')
        elif (definition.path_output_from == 'target' and arguments.target is None
              and not (allow_content and node.tool in MANAGED_TARGET_TOOLS)):
            raise tagged(WorkflowInvalid('Operation requires a publication target'), 'INVALID_WORKFLOW',
                         node_id=node_id, field='target')
        if isinstance(arguments, (FindInputs, FileCollectionInputs)):
            try:
                file_query_parts(arguments.directory, arguments.pattern)
            except ValueError as error:
                raise tagged(WorkflowInvalid(str(error)), 'INVALID_REQUEST', node_id=node_id) from None
        resolved_paths = {}
        if isinstance(arguments, BrowseInputs):
            if arguments.target is not None:
                try:
                    resolved_paths['target'] = str(browse_target_path(policy, arguments.target,
                                                                     suffix=arguments.target_suffix))
                except (FileNotFoundError, NotADirectoryError):
                    raise tagged(WorkflowInvalid('Browser output directory must already exist'),
                                 'TARGET_DIRECTORY_MISSING', field='target', node_id=node_id) from None
        for key, expected_type in definition.input_types.items():
            if key in resolved_paths:
                continue
            value = getattr(arguments, key)
            if value is None:
                continue
            if isinstance(value, OutputRef):
                if _reference_type(value, node_id, ancestors, output_types) != expected_type:
                    raise WorkflowInvalid(f'Reference output is missing or has the wrong type on node {node_id}')
                if check_input_kinds and (required := fixed_file_input_kind(node.tool, key)):
                    producer = nodes[value.node]
                    actual = (producer.outputs[value.output.partition('.')[0]].kind if isinstance(producer, GoalNodeSpec)
                              else content_types[value.node][value.output])
                    if not fixed_source_accepts(node.tool, actual, required):
                        raise tagged(WorkflowInvalid(f'Reference output has the wrong content type on node {node_id}'),
                                     'INVALID_REFERENCE', node_id=node_id, field=key)
                    if rule := FIXED_SOURCE_PARAMETER_RULES.get(node.tool, {}).get(actual):
                        try:
                            rule.validate(dict(arguments), frozenset())
                        except PydanticCustomError:
                            raise tagged(WorkflowInvalid(rule.message), 'EXCEL_RECORD_MAPPING',
                                         node_id=node_id, field=rule.field) from None
                if (value.node, value.output) in output_paths:
                    resolved_paths[key] = output_paths[value.node, value.output]
            elif expected_type in {'path','directory'}:
                if key == 'directory' and isinstance(arguments, (FindInputs, FileCollectionInputs)):
                    # The file query validates the directory as a root-relative
                    # literal, including an empty string for the workspace root.
                    continue
                path = policy.scoped(value)
                if any(part.casefold() == '.flowcraft-artifacts' for part in path.relative_to(policy.root).parts):
                    raise WorkflowInvalid('Secret and internal artifact paths are not workflow resources')
                resolved_paths[key] = str(path)
            elif expected_type == 'sha256':
                if len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
                    raise WorkflowInvalid(f'Expected SHA-256 must be lowercase hexadecimal on node {node_id}')
        if 'source' in resolved_paths and 'target' in resolved_paths:
            if node.tool not in {'text.edit', *OFFICE_REGION_EDITS} and resolved_paths['source'] == resolved_paths['target']:
                raise WorkflowInvalid('Copy source and target must differ')
            if not Path(resolved_paths['target']).parent.is_dir():
                raise tagged(WorkflowInvalid('Copy destination directory must already exist'),
                             'TARGET_DIRECTORY_MISSING',field='target',node_id=node_id)
        if 'target' in resolved_paths and not Path(resolved_paths['target']).parent.is_dir():
            raise tagged(WorkflowInvalid('Destination directory must already exist'),
                         'TARGET_DIRECTORY_MISSING',field='target',node_id=node_id)
        if node.tool in EXCEL_TABLE_TOOLS:
            for key in ('source', 'second_source', 'target'):
                if key not in resolved_paths:
                    continue
                path = Path(resolved_paths[key])
                extensions = ({'.xlsx'} if key == 'target' else
                              DATA_SOURCE_SUFFIXES if node.tool == EXCEL_COMBINE else {'.csv', '.xlsx'})
                if (path.suffix.casefold() not in extensions
                        or key == 'second_source' and resolved_paths[key] == resolved_paths.get('target')):
                    raise tagged(WorkflowInvalid('Select a supported table and a separate XLSX output'),
                                 'INVALID_WORKFLOW', node_id=node_id, field=key)
                if path.suffix.casefold() == '.json' and not (arguments.record_mapping or '').strip():
                    raise tagged(WorkflowInvalid('JSON records require a mapping'),
                                 'EXCEL_RECORD_MAPPING', node_id=node_id, field='record_mapping')
        for key, allowed in FIXED_OPERATION_SUFFIXES.get(node.tool, {}).items():
            if key in resolved_paths and (Path(resolved_paths[key]).suffix.casefold() not in allowed
                    or node.tool not in {'text.edit', *OFFICE_REGION_EDITS} and key != 'target' and resolved_paths[key] == resolved_paths.get('target')):
                raise tagged(WorkflowInvalid('The selected file must match the operation input or output'),
                             'INVALID_WORKFLOW', node_id=node_id, field=key)
        if isinstance(arguments, BackgroundArtifactInputs):
            for key, suffix in (('source', 'input_suffix'), ('target', 'output_suffix')):
                expected = getattr(task, suffix, None)
                if expected is not None and key in resolved_paths and Path(resolved_paths[key]).suffix.lower() != expected:
                    raise tagged(WorkflowInvalid('File extension must match the admitted application capability'),
                                 'INVALID_WORKFLOW', node_id=node_id, field=key)
        output_types[node_id] = dict(definition.outputs)
        kind = arguments.output.kind if isinstance(arguments, ContentProcessInputs) else FIXED_FILE_KINDS.get(node.tool, 'file')
        content_types[node_id] = {'path': kind, 'sha256': 'text', 'size': 'json'}
        if definition.path_output_from in resolved_paths:
            output_paths[node_id, 'path'] = resolved_paths[definition.path_output_from]
        typed_inputs[node_id] = arguments
    return ValidatedWorkflow(spec, tuple(order), typed_inputs)


def _reference_type(reference: OutputRef, node_id: str, ancestors: dict, output_types: dict) -> str:
    if reference.node not in ancestors[node_id]:
        raise WorkflowInvalid(f'Reference must name an upstream dependency on node {node_id}')
    try:
        return output_types[reference.node][reference.output]
    except KeyError:
        raise WorkflowInvalid(f'Reference output is missing or has the wrong type on node {node_id}') from None


def _resolve_value(value, outputs):
    if not isinstance(value, OutputRef):
        return value
    upstream = outputs[value.node]
    name, sep, field = value.output.partition('.')
    return upstream[name][field] if sep else upstream[name]


def resolve_inputs(arguments: FrozenModel, outputs: dict, *, nodes=None) -> dict:
    if isinstance(arguments, ContentProcessInputs):
        materials = {}
        for name, material in arguments.materials.items():
            source = material.source
            resolved = {'kind': material.kind, 'label': material.label}
            if isinstance(source, OutputRef):
                resolved['source'] = outputs[source.node]
                resolved['upstream'] = {'node': source.node, 'output': source.output, 'tool': nodes[source.node].tool}
            else:
                resolved['source'] = source.model_dump()
            materials[name] = resolved
        result = {'instruction': arguments.instruction, 'materials': materials, 'output': arguments.output}
        if arguments.agent is not None:
            result['agent'] = arguments.agent
        return result
    result = {key: _resolve_value(getattr(arguments, key), outputs) for key in type(arguments).model_fields}
    if isinstance(arguments, BrowserTraversalInputs):
        # Preserve action and checkpoint digests for definitions saved before these inputs existed.
        for key in ('query', 'coverage', 'rank_by', 'rank_direction', 'search_goal'):
            if key not in arguments.model_fields_set:
                result.pop(key, None)
    return result


def resolve_goal_inputs(node: GoalNodeSpec, outputs: dict, *, archived=None) -> dict:
    return {key: (archived(key, value) if isinstance(value, ArchivedOutputRef) else _resolve_value(value, outputs))
            for key, value in node.inputs.items()}
