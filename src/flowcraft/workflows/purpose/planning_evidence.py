"""Host evidence used to check a planner's explanation without opening files or URLs."""
import re

from flowcraft.browser.url_policy import PublicSiteScope, normalize_public_url


# A restriction is decisive only when the operator explicitly requires that
# method. A mention, a conditional, or a choice of methods is insufficient.
_REQUIRED = {
    'desktop_ui': r'(?:必须|务必|只能)(?:使用|通过|用|操作)?(?:桌面应用的|桌面的|桌面)?(?:图形界面|桌面界面|桌面UI|GUI)|must (?:use|operate) (?:the )?(?:desktop (?:UI|interface)|GUI)',
    'model_image': r'(?:必须|务必|只能)(?:(?:用|让|由)(?:视觉|多模态)?模型(?:直接)?(?:读取|识别|分析|查看|处理)(?:图片|图像)|(?:将|把)(?:图片|图像)(?:交给|发送给|发给)模型)|must (?:send (?:the )?image to (?:the )?model|use (?:a |the )?vision model)',
    'public_web': r'(?:必须|务必|只能)(?:从|访问|读取|采集|打开|使用|通过)(?:公网|公开网[页站]|公开站点)|must (?:access|read|visit|fetch) (?:the |a )?public (?:web|site|page)',
}


def explicitly_required(capability, authored_text):
    pattern = _REQUIRED.get(capability)
    if not pattern:
        return False
    for sentence in re.findall(r'[^。；！？\n;!?]+[。；！？;!?]?', authored_text):
        if (sentence.endswith(('?', '？')) or re.search(
                r'不必|不需要|无需|未要求|不(?:是|一定)?必须|并非|如果|假如|是否|或者|也可|也能|可选|'
                r'\b(?:not|if|unless|or|optional)\b', sentence, re.I)):
            continue
        if re.search(pattern, sentence, re.I):
            return True
    return False


_WEB_GOAL = re.compile(r'网[页站上络]|公开.{0,5}(?:页面|站点)|在线|页面|起始网址|查找.{1,35}上(?:的|关于)|https?://|\b(?:web(?:site|page)?|online|site|url)\b', re.I)


def mentions_web(text):
    return bool(_WEB_GOAL.search(text))


def is_public_entry(value):
    if not isinstance(value, str):
        return False
    try:
        normalize_public_url(value)
        return True
    except ValueError:
        return False


def has_public_entry(text):
    return bool(public_entries(text))


def public_entries(text):
    """Extract explicit starts, never domains embedded in another URL or file path."""
    url = r'\b[a-z][a-z0-9+.-]*://[^\s，。；！？、（）【】「」“”<>"\']+'
    entries = []
    for match in re.finditer(url, text, re.I):
        prefix = text[text.rfind('\n', 0, match.start()) + 1:match.start()].strip().casefold()
        suffix = text[match.end():].split('\n', 1)[0].strip()
        candidate = match.group() if prefix in {'', '来源', 'source'} and not suffix else match.group().rstrip('.,;!?)]}')
        if is_public_entry(candidate):
            entries.append(normalize_public_url(candidate))
    without_urls = re.sub(url, ' ', text, flags=re.I)
    domains = r'(?<![A-Za-z0-9_./@\\-])(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]{2,63}(?![A-Za-z0-9_./@\\?%#:=&-])'
    for match in re.finditer(domains, without_urls):
        candidate = 'https://' + match.group() + '/'
        if is_public_entry(candidate) and PublicSiteScope.from_url(candidate).kind == 'site':
            entries.append(normalize_public_url(candidate))
    return tuple(dict.fromkeys(entries))


def public_reader(available):
    if 'public_web' in available.get('restrictions', {}):
        return False
    return 'browser.browse' in available['tools'] or any(
        entry.get('environment') in ('public_snapshot', 'public_interactive') for entry in available['tools'].values())


_PAGE_QUESTIONS = {
    'page_script': '所需内容是否依赖网页脚本',
    'cross_origin': '所需记录是否必须跨来源读取',
    'coverage': '从该来源能否取得业务要求范围内的全部记录',
}


def page_message(condition, available):
    modes = {tool['environment'] for tool in available['tools'].values() if 'environment' in tool}
    if 'public_interactive' in modes:
        mode = '本次若绑定搜索关键词，可在授权时选择动态网页；现场仍需观察可用的搜索入口和业务数据。'
    elif 'public_snapshot' in modes:
        mode = '当前公开网页采集只沿已观察到的授权站点内链接和只读搜索入口读取，页面脚本保持禁用。'
    elif 'isolated_fixture' in modes:
        mode = '本项目的交互采集使用隔离测试页面。'
    else:
        mode = ''
    return f'{mode}本次规划没有访问目标网站，{_PAGE_QUESTIONS[condition]}仍待验证。'


_GENERIC_FIELDS = {
    'source_url': ('确定数据来源', '可供读取的公开网页入口'),
    'input': ('取得业务材料', '当前步骤所需的输入'),
    'tool': ('选择执行操作', '能够处理当前输入的操作'),
    'restriction': ('选择执行方式', '任务要求的能力'),
    'page_script': ('读取网页中的业务数据', '网页上的目标内容'),
    'cross_origin': ('跟随网页来源', '授权范围内的业务记录'),
    'coverage': ('核对来源的覆盖范围', '覆盖业务要求的记录'),
    'unknown': ('确定可执行步骤', '业务目标要求的结果'),
}


def grounded_fields(blocker, authored_text):
    # Only echo ordinary business excerpts supplied by the operator. URLs,
    # paths, identifiers and free-form model explanations stay out of errors.
    fields = {}
    for key, fallback in zip(('step', 'needed'), _GENERIC_FIELDS[blocker['condition']]):
        excerpt = blocker[key].strip()
        plain = re.fullmatch(r'[\w\s，、（）()《》“”‘’和,.%-]{1,120}', excerpt)
        sensitive = re.search(r'[\r\n_]|[a-zA-Z0-9-]{18,}|(?:token|passwd|password|secret|api.?key|密码|密钥)', excerpt, re.I)
        fields[key] = excerpt if plain and not sensitive and excerpt in authored_text else fallback
    return fields


_OPERATION_LABELS = {
    'excel.combine': '生成 Excel 工作簿', 'excel.analyze': '分析表格数据',
    'data.transform': '筛选和整理表格记录', 'browser.collect': '采集网页记录',
    'browser.collect_pages': '采集页面证据', 'browser.browse': '读取公开网页',
    'file.find': '查找项目文件', 'file.copy': '复制文件', 'text.write': '写入文本',
}


def downstream_labels(blocker, available):
    return tuple(dict.fromkeys(_OPERATION_LABELS.get(tool, tool) for tool in blocker['downstream']
                               if tool in available['tools']))
