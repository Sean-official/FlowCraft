"""Discover native tools and observed OS applications for workflow planning."""
from dataclasses import dataclass, field
import hashlib
import json
import re
from typing import Callable
import unicodedata

from flowcraft.computer.installed_apps import AppDiscoveryError
from flowcraft.execution.file_policy import Conflict


_TOPICS = {
    'archive': ('压缩包', '压缩', '归档', '打包', 'zip', 'archive'),
    'browser': ('网页', '页面', '网站', '站内', '链接', '公开显示', 'http', 'site', 'website', 'webpage', 'browser'),
    'data': ('表格', '筛选', '分组', '排序', 'csv', 'table', 'filter', 'sort', 'aggregate'),
    'document': ('文档', '正文', '段落', 'pdf', 'docx', 'document'),
    'excel': ('表格', '工作簿', '电子表格', 'csv', 'xlsx', 'workbook', 'spreadsheet', 'excel'),
    'file': ('查找', '复制', '文件', 'file', 'find', 'copy', 'verify'),
    'image': ('图片', '照片', '裁剪', '缩放', 'png', 'jpeg', 'jpg', 'image', 'photo', 'crop', 'resize'),
    'json': ('结构化', '字段', '嵌套', 'json', 'nested', 'object'),
    'media': ('视频', '音频', 'mp4', 'mov', 'video', 'audio'),
    'text': ('文字', '文本', '交接说明', 'txt', 'markdown', 'text', 'write'),
    'word': ('文档', '报告', 'docx', 'word', 'document', 'report'),
}
_OPERATIONS = {
    'text.edit': ('替换', '追加', '末尾加', '改成', '改为', '换成', '编辑文件', '修改文本', '修改原件', '修改原文件',
                  '批量替换', 'append', 'replace', 'edit text'),
    'text.edit_preview': ('修改差异', '预览差异', '先看差异', '差异清单', 'preview changes'),
    'text.write': ('写入文件', '写入文本', '新建文本', '保存为文本', '生成文本', 'write text', 'create text'),
    'media.extract_frame': ('抽帧', '取帧', '视频画面', '提取画面', '视频截图', '关键帧', 'extract frame', 'video frame', 'still image'),
    'data.transform': ('筛选', '保留', '排序', '升序', '降序', '统计', '分组', '汇总', '求和', '去重',
                       '平均', '最高', '最低', '最大值', '最小值', '百分比', '比率', '占比', '取前',
                       'filter', 'sort', 'group by', 'average', 'percentage', 'ratio'),
    'data.join': ('关联', '联表', '对账', '匹配记录', 'join tables'),
    'data.chart': ('绘图', '画图', '画成', '画出', '绘制', '柱状图', '条形图', '饼图', '图表', 'bar chart', 'pie chart'),
    'json.select': ('json', '对象路径', '字段路径', '嵌套', '数组', '提取字段', 'json path'),
    'browser.collect': ('站内搜索', '详情链接', '网页表格', '网页列表', '抓取', '网页采集', 'web table'),
    'browser.collect_pages': ('搜索', '网页正文', '读取网页', '详情页', '页面内容', '网页内容', 'search'),
    'excel.combine': ('合并表格', '追加行', '纵向合并', 'append rows', 'stack tables'),
    'archive.pack': ('打包', '压缩成', '压缩为', '多个文件', 'pack'),
    'archive.inspect': ('独立命令', '命令核验', '命令检查', 'zipfile -t'),
    'archive.list': ('压缩包成员', '成员清单', '归档成员', 'list members'),
    'archive.extract': ('提取成员', '指定成员', '解压文件', '提取文件', 'extract member'),
    'data.export_xlsx': ('纯值', '导出xlsx', '生成xlsx', 'xlsx', 'values-only'),
    'data.export_csv': ('导出csv', '保存为csv', '生成csv', 'csv'),
    'document.extract_text': ('提取正文', '读取正文', '提取文字', '提取文本', 'extract text'),
    'document.extract_structure': ('提取结构', '文档结构', '标题层级', 'extract structure'),
    'file.collect': ('所有资料', '多份资料', '收集文件', 'all files'),
    'word.compose': ('撰写', '生成文档', '导出文档', 'docx'),
    'word.export_pdf': ('导出pdf', '导出为pdf', '转成pdf', '转为pdf', '生成pdf', 'export pdf', 'to pdf'),
}
_COMPUTER_FIELDS = ('id', 'name', 'inputs', 'outputs', 'input_format', 'output_kind', 'format', 'managed_target',
                    'terminal_only', 'visual', 'local_visual', 'screenshot_only', 'working_copy',
                    'video_content_check', 'video_reference_ms')
_LABELS = {'microsoft word': ('Word',), 'microsoft excel': ('Excel',),
           'microsoft notepad': ('Notepad', '记事本'), 'notepad': ('记事本',), '记事本': ('Notepad',)}
_AMBIGUOUS = frozenset({'word', 'photos', 'paint', 'camera', 'mail', 'maps', 'calendar', 'notes', 'terminal'})
_APP_DESCRIPTOR = (r'(?:(?:both|either|the|local|installed|registered|desktop|app(?:lication)?)\s+|'
                   r'(?:本地|本机|已安装|已登记|已注册|已授权|应用程序|软件|应用)(?:的)?\s*)*')
_APP_REFERENCE = (r'(?:(?:\b(?:use|using|open|launch|run|with|in|via)\b)[ \t]+|使用|通过|打开|启动|运行|借助|用|在)'
                  r'\s*' + _APP_DESCRIPTOR)
_QUOTED = r'''[「“"'‘]?\s*'''
_DIRECT_APP = re.compile(_APP_REFERENCE + _QUOTED + '$')
_NEGATION = (r"(?:\b(?:do\s+not|don['’]t|never|without|avoid|exclude|except|instead\s+of|rather\s+than)"
             r"(?:\s+(?:use|using|open|opening|launch|launching|run|running|work|edit|in|with|via|the|app))*"
             r"|(?:不要|不必|不需要|无需|不用|不可|不能|不得|请勿|而非|不|别|禁止|避免|排除)"
             r"(?:再|去)?(?:使用|用|在|打开|启动|运行|通过)?"
             r"(?:应用程序|软件|应用)?)")
_EXCLUDED = re.compile(_NEGATION + r'\s*' + _APP_DESCRIPTOR + _QUOTED + '$')
_JOINER = re.compile(r'(?:以及|、|或|和|与|\b(?:and|or)\b)\s*' + _QUOTED + '$')
_LIST_JOIN = re.compile(r'''[ \t"”’'」]*(?:,\s*)?(或者|或是|或|or|和|与|以及|、|,|and)[ \t「“"'‘]*''')
_NAME_DIRECTIVE = re.compile(r'(?:使用|用|在|打开|启动)\s*|(?i:\b(?:use|using|open|launch|in|with)\s+)')
_NAMED_OPERAND = re.compile(
    r'''(?:(?:应用程序|应用|软件|程序|(?i:(?:the\s+)?(?:application|app|software)))\s*[「“"‘']([^」”"'’\n]{1,100})[」”"'’]|'''
    r'((?:[A-Z][A-Za-z0-9-]*[ \t]+){1,3}(?:Studio|Viewer|Editor|Workbench|Designer|Code|CAD|IDE|Pro)'
    r'|[A-Z][A-Za-z0-9]*(?:\+\+|#))(?![A-Za-z0-9]))')
_APP_DIRECTIVE = re.compile(_NEGATION + r'|' + _APP_REFERENCE)
_EXAMPLE = re.compile(r'(?:例如|比如|举例|类似|譬如|\bfor example|\bsuch as|\be\.g\.)\s*'
                      r'(?:' + _APP_REFERENCE + r')?' + _QUOTED + '$')
_PERMITTED = re.compile(r'(?:可以|也可|允许|可选|可|\b(?:may|can|optionally)\s+)'
                        r'(?:' + _APP_REFERENCE + r')?' + _QUOTED + '$')
_CONTEXT_ONLY = re.compile(r'(?:以前|过去|曾经|平时|通常|习惯|上次|\b(?:usually|previously|formerly|used\s+to)\s*)'
                           r'(?:一直|会)?(?:' + _APP_REFERENCE + r')?' + _QUOTED + '$')
_DOCUMENT_NOUN = r'(?:表格|工作簿|文件|文档|模板|格式|tables?\b|workbooks?\b|files?\b|documents?\b|formats?\b)'
_DATA_OPERAND = re.compile(
    r'(?:目录|文件|网页|页面|表格|工作簿|文档|数据|材料|命令行|原生|现有工具|现成工具|下一|结果|输入|输出|本地|本机网络|'
    r'https?://|(?:excel|word)\s*' + _DOCUMENT_NOUN +
    r'|(?:the\s+|a\s+|an\s+)?(?:file|folder|directory|page|document|data|table|input|output|'
    r'json|csv|pdf|xlsx|docx|zip|native|command.line)(?![a-z0-9])|[\w./\\-]+\.[a-z0-9]{1,6}\b)')


def _normalize(value):
    return unicodedata.normalize('NFKC', value).casefold()


def _name_pattern(name):
    name = _normalize(name)
    left = r'(?<![a-z0-9])' if name[:1].isascii() else ''
    right = r'(?![a-z0-9])' if name[-1:].isascii() else ''
    return left + re.escape(name) + right


def _mentioned(name, text):
    return bool(re.search(_name_pattern(name), text))


def _governing_prefix(prefix):
    """Share a directive in an app list, e.g. “may use A or B”."""
    joiner = _JOINER.search(prefix)
    if joiner:
        clause = re.split(r'[，,。;；.!?？！\n]|但是|然后|\b(?:but|then)\b', prefix[:joiner.start()])[-1]
        for directive in reversed(list(_APP_DIRECTIVE.finditer(clause))):
            operand = clause[directive.end():].strip()
            if re.fullmatch(r'''[\w +、“”「」"'.-]{1,80}''', operand) and not _DATA_OPERAND.match(operand):
                return clause[:directive.end()]
    return prefix


@dataclass(frozen=True)
class AppMention:
    aliases: dict[str, str]
    intent: str
    joiner: str | None


def required_application_names(instruction):
    """An unknown, explicitly named product can still be a hard requirement."""
    text = unicodedata.normalize('NFKC', instruction)
    names = []
    for directive in _NAME_DIRECTIVE.finditer(text):
        operand = _NAMED_OPERAND.match(text, directive.end())
        if operand:
            name = (operand[1] or operand[2]).strip()
            if name:
                names.append(name)
    return names


def _mention_intent(prefix, suffix, alias, text, inherited):
    if _CONTEXT_ONLY.search(prefix) or re.match(r'^\.[a-z0-9]{1,6}\b', suffix) or re.match(_DOCUMENT_NOUN, suffix):
        return 'incidental'
    if _EXCLUDED.search(prefix) or re.match(r'(?:不要|禁止|不必|不需要)(?:使用|打开|启动|运行|用)', suffix):
        return 'excluded'
    if _EXAMPLE.search(prefix):
        return 'incidental'
    if _PERMITTED.search(prefix):
        return 'allowed'
    if _DIRECT_APP.search(prefix):
        return 'required'
    if inherited:
        return inherited
    if re.match(r'^(?:中|里|内)(?:将|把|的|操作|完成|打开|导出|编辑|生成)', suffix):
        return 'required'
    if text.strip() == _normalize(alias) and _normalize(alias) not in _AMBIGUOUS:
        return 'allowed'
    return 'incidental'


def application_mentions(names, instruction):
    """Associate each observed span with its longest registered name and aliases."""
    text = _normalize(instruction)
    spans = {}
    for name in dict.fromkeys(names):
        if not isinstance(name, str) or not name or len(name) > 120 or any(
                char in '\\/' or unicodedata.category(char).startswith('C') for char in name):
            continue
        for alias in (name, *_LABELS.get(_normalize(name), ())):
            for match in re.finditer(_name_pattern(alias) + r'(?![+#])', text):
                spans.setdefault(match.span(), {})[name] = alias
    mentions = []
    previous_end = 0
    for (start, end), aliases in sorted(spans.items(), key=lambda item: (item[0][0], -item[0][1])):
        if start < previous_end:
            continue
        joiner = _LIST_JOIN.fullmatch(text[previous_end:start]) if mentions else None
        prefix = text[:start] if joiner else _governing_prefix(text[:start])
        suffix = text[end:].lstrip(' ”」’"\'')
        intent = _mention_intent(prefix, suffix, next(iter(aliases.values())), text, mentions[-1].intent if joiner else None)
        mentions.append(AppMention(aliases, intent, joiner[1] if joiner else None))
        previous_end = end
    return mentions


def application_references(names, text):
    priority = {'incidental': 0, 'allowed': 1, 'required': 2, 'excluded': 3}
    result = {}
    for mention in application_mentions(names, text):
        for name, alias in mention.aliases.items():
            if name not in result or priority[mention.intent] > priority[result[name][1]]:
                result[name] = (alias, mention.intent)
    return result


def application_intent(name, text):
    """Classify an explicit app reference as required, allowed, excluded or incidental."""
    return application_references((name,), text).get(name, (None, None))[1]


def _catalog_words(text):
    words = set(re.findall(r'[a-z0-9]{2,}', text))
    for sequence in re.findall(r'[\u3400-\u9fff]+', text):
        words.update(sequence[i:i + 2] for i in range(len(sequence) - 1))
    return words


def searchable_tools(available, query=''):
    """Rank matching public tool IDs. An empty query enumerates the full directory."""
    query = _normalize(query).strip()
    if not query:
        return sorted(available['tools'])
    matches = []
    compact = query.replace(' ', '')
    query_words = _catalog_words(query)
    for tool in available['tools']:
        family, _, action = tool.partition('.')
        exact = _mentioned(tool, query)
        words = {family, *action.split('_'), *_TOPICS.get(family, ())}
        # File types and subjects help find a family. A requested operation is stronger
        # evidence, especially when several unrelated tools handle the same format.
        score = min(6, 2 * sum(_mentioned(word, query) for word in words if len(word) > 1))
        intent = sum(_mentioned(term, query) if term.isascii() else term in compact
                     for term in _OPERATIONS.get(tool, ()))
        if tool == 'archive.extract' and '.zip' in query and re.search(r'取出|提取|解压', query):
            intent += 1
        if tool in {'browser.collect', 'browser.collect_pages'} and 'https://' in query:
            intent += 1
        if tool == 'data.transform' and re.search(r'[\u3400-\u9fff]率(?:[，。 、,]|$)', query):
            intent += 1
        if intent:
            score += 6 + 2 * intent
        entry = available['tools'][tool]
        score += len(query_words & _catalog_words(_normalize(entry.get('title') or '')))
        score += min(2, len(query_words & _catalog_words(_normalize(entry.get('description') or ''))))
        if exact or score:
            matches.append((not exact, -score, tool))
    return [tool for _, _, tool in sorted(matches)]


def _public_operation(entry):
    return {key: value for key, value in entry.items() if key != 'environment'}


def _summary(entry):
    # Even a tool outside the eight detailed matches needs an unambiguous wiring contract.
    summary = {key: entry[key] for key in ('title', 'description', 'outputs', 'source_content', 'output_content',
                                           'effect', 'backend') if key in entry}
    if ports := entry.get('inputs_from_outputs'):
        summary['inputs_from_outputs'] = ports
    return summary


def _safe_app_name(name):
    return (isinstance(name, str) and 0 < len(name) <= 120
            and not any(c in '\\/' or unicodedata.category(c).startswith('C') for c in name)
            and not re.search(r'(?i)(?:\bsk-[a-z0-9_-]{12,}|https?:|[a-z]:\\)', name))


def _formats(values):
    return sorted({value.lower() for value in values if isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9]{1,12}', value)})


def _relevance(entry, query, refs):
    explicit = any(refs.get(key, (None, None))[1] in ('required', 'allowed')
                   for key in (entry['name'], entry.get('capability')))
    if explicit:
        return 100
    score = 0
    formats = _formats([*entry.get('open_formats', ()), entry.get('input_format'), entry.get('format')])
    for fmt in formats:
        if _mentioned(fmt, query):
            score += 8 if fmt == entry.get('input_format') else 4
    # Match meaningful name fragments on directory lookups as well as full product names.
    if query and query in _normalize(entry['name']):
        score += 6
    if entry.get('registered') and re.search(r'窗口|界面|桌面操作|desktop app|graphical interface|\bGUI\b', query, re.I):
        score += 1
    return score


@dataclass(frozen=True)
class PlanningCatalog:
    scan_apps: Callable[[], dict]
    bindings: dict[str, str]
    support: dict[str, str] = field(default_factory=dict)

    def _applications(self, available, instruction, *, configured=(), formats=(), searching=False):
        try:
            snapshot = self.scan_apps()
        except AppDiscoveryError:
            snapshot = {'apps': [], 'status': 'unavailable'}
        status = snapshot.get('status', 'ready')
        named = required_application_names(instruction)
        text = _normalize(instruction).strip()
        format_query = ' '.join((text, *_formats(formats))).strip()
        configured = set(configured)
        observed = {item['id']: item for item in snapshot['apps']
                    if _safe_app_name(item.get('name')) and isinstance(item.get('id'), str)
                    and re.fullmatch(r'[0-9a-f]{64}', item['id'])}
        registered = available['computer']
        names = [*named, *(name for item in registered for name in (item.get('name'), item['id']) if name),
                 *(entry['name'] for entry in observed.values())]
        refs = application_references(names, text)
        named_route = any(intent in ('required', 'allowed') for _, intent in refs.values())
        native_only = bool(re.search(r'(?:只用|仅用|仅使用|只使用)(?:原生|命令行)|'
                                     r'(?:无需|不要|禁止)(?:打开应用|使用界面|操作窗口)|'
                                     r'\b(?:native|cli)[ -]only\b', text))
        inline_write = (bool(re.search(r'保存|写入|写下|\b(?:save|write)\b', text))
                        and any(mark in text for mark in ('「', '“', '"')) and not formats)
        entries, active, attached = [], [], set()
        for item in registered:
            key = item['id']
            binding = self.bindings.get(key)
            host = observed.get(binding, {})
            name = item.get('name') or host.get('name') or key
            if not _safe_app_name(name):
                continue
            if binding:
                attached.add(binding)
            if any(refs.get(label, (None, None))[1] == 'excluded' for label in (name, key, host.get('name'))):
                continue
            installed = None
            if binding and status == 'ready':
                if binding in observed:
                    installed = True
                elif snapshot.get('source') != 'windows_start_shortcuts':
                    installed = False
            entry = {'name': name, 'capability': key, 'installed': installed,
                     'registered': True, 'authorized_for_run': False, 'support': self.support.get(key, 'registered'),
                     **{k: item[k] for k in ('input_format', 'format', 'output_kind') if k in item}}
            if binding:
                entry['local_id'] = binding
            if opened := _formats(host.get('open_formats', ())):
                entry['open_formats'] = opened
            relevance = _relevance(entry, format_query, refs)
            if relevance and entry['support'] == 'verified':
                relevance += 1
            if key in configured:
                relevance += 100
            unspecified_route = not named_route and not inline_write and not refs.get(name)
            if (installed is not False and entry['support'] != 'missing' and not native_only
                    and (relevance or unspecified_route)):
                active.append({field: item[field] for field in _COMPUTER_FIELDS if field in item})
            entries.append((relevance, entry))
        for app_id, item in observed.items():
            name = item['name']
            if app_id in attached or refs.get(name, (None, None))[1] == 'excluded':
                continue
            entry = {'name': name, 'local_id': app_id, 'installed': True if status == 'ready' else None,
                     'registered': False, 'authorized_for_run': False, 'support': 'unverified'}
            if opened := _formats(item.get('open_formats', ())):
                entry['open_formats'] = opened
            entries.append((_relevance(entry, format_query, refs), entry))
        shown = {_normalize(entry['name']) for _, entry in entries}
        for name in named:
            if _normalize(name) not in shown and refs.get(name, (None, None))[1] == 'required':
                absent = False if status == 'ready' and snapshot.get('source') != 'windows_start_shortcuts' else None
                entries.append((100, {'name': name, 'installed': absent,
                                      'registered': False, 'authorized_for_run': False, 'support': 'unverified'}))
                shown.add(_normalize(name))
        entries.sort(key=lambda pair: (-pair[0], not pair[1]['registered'], _normalize(pair[1]['name']),
                                      pair[1].get('capability') or pair[1].get('local_id', '')))
        rows = [entry for score, entry in entries if not searching or not text or score]
        meta = {'source': snapshot.get('source', 'host'), 'status': status,
                'scanned_at': snapshot.get('scanned_at'), 'total': len(rows)}
        return rows, active, meta

    def context(self, available, text, *, requested=(), configured_apps=(), configured_tools=(), formats=()):
        known = available['tools']
        preferred = dict.fromkeys([*requested, *configured_tools, *searchable_tools(available, text)[:8]])
        tools = {name: _public_operation(known[name]) for name in preferred if name in known}
        public = {'tools': {name: _summary(entry) for name, entry in sorted(known.items())},
                  'content': available.get('content')}
        apps, computer, inventory = self._applications(available, text, configured=configured_apps, formats=formats)
        first_page = apps[:32]
        shown_routes = {item['capability'] for item in first_page if item.get('capability')}
        computer = [item for item in computer if item['id'] in shown_routes]
        context = {'applications': first_page,
                   'inventory': {**inventory, 'shown': len(first_page), 'omitted': len(apps) - len(first_page)},
                   'tool_details': dict(sorted(tools.items()))}
        return public, context, {**available, 'computer': computer}

    def search(self, available, query, *, after='', limit=12, app_after=''):
        names = sorted(searchable_tools(available, query))
        remaining = [name for name in names if name > after]
        page = remaining[:limit]
        tools = {name:available['tools'][name] for name in page}
        if 'sandbox.compute' in tools and query.strip().casefold() == 'sandbox.compute':
            from flowcraft.execution.isolated_compute import availability
            tools['sandbox.compute'] = {**tools['sandbox.compute'], **availability(probe=True)}
        apps, _, inventory = self._applications(available, query, searching=True)
        digest = hashlib.sha256(json.dumps([query, apps], ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]
        offset = 0
        if app_after:
            match = re.fullmatch(r'([0-9a-f]{24})\.(\d{1,9})', app_after)
            if not match or match[1] != digest or int(match[2]) >= len(apps):
                raise Conflict('应用目录或查询已更新，请从首页重新读取。')
            offset = int(match[2])
        end = offset + limit
        return {'tools': tools, 'applications': apps[offset:end],
                'inventory': inventory, 'application_next': f'{digest}.{end}' if end < len(apps) else None,
                'next': page[-1] if len(remaining) > limit else None}
