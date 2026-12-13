"""Fixed public webpage node with cached observation and guarded publication."""
import json
import os

from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.browser.errors import PublicPageUnavailable
from flowcraft.browser.public_interaction import interact_public_page
from flowcraft.browser.public_pages import read_public_page
from flowcraft.browser.url_policy import PublicSiteScope
from flowcraft.execution.routing import PreferredCapability, RouteContext, TrustedResult, execute_capability
from flowcraft.records import json_digest as digest
from flowcraft.execution.failures import public_web_failure
from flowcraft.execution.control import BudgetExceeded, RunCancelled
from flowcraft.artifacts.store import describe_file, read_verified_artifact
from flowcraft.browser.public_materials import download_public, search_public, select_link
from flowcraft.workflows.definition import BROWSE_INTERACT, BROWSE_WEB, browse_target_path


def run_browser_node(tools, node, arguments, *, tool=BROWSE_WEB):
    """Retrieve the frozen page result once and reuse it for publication approval."""
    policy = tools.policy
    url = arguments['url']
    suffix = '.' + arguments['format'] if tool == 'web.download' else '.json'
    cache = policy.root / '.flowcraft-artifacts' / tools.run_id / (node + suffix)
    destination = arguments['target']
    target = policy.bound(cache) if destination is None else browse_target_path(policy, destination, suffix=suffix)
    material = None
    if arguments.get('source') is not None:
        source = tools.source(arguments)
        material = {'path': str(source), 'sha256': arguments['expected_sha256'], 'size': source.stat().st_size}

    def check_target():
        current = policy.bound(cache) if destination is None else browse_target_path(policy, destination, suffix=suffix)
        if current != target:
            raise Conflict('The browsing output path changed during execution')
        if material is not None:
            tools.source(arguments)

    def verify_cache(output):
        try:
            return output['path'] == str(cache) and describe_file(policy, cache, bound=True) == output
        except (Denied, Conflict, OSError):
            return False

    stopped = None

    def retrieve(route):
        nonlocal stopped
        scope = tools.browser_site or PublicSiteScope.exact_origin(url)
        try:
            if tool == 'web.download':
                link = select_link(read_verified_artifact(policy, material), arguments['match'], scope=scope) if material else url
                data, evidence = download_public(link, arguments['format'], scope=scope, check=tools.control.check,
                                                 limit=policy.max_bytes)
            elif tool == 'web.search':
                page = search_public(url, arguments['query'], scope=scope, check=tools.control.check)
                backend = 'public_search_feed'
            elif tool == BROWSE_INTERACT:
                page, backend = interact_public_page(url, filter_name=arguments['filter_name'],
                                                     filter_value=arguments['filter_value'],
                                                     next_pages=int(arguments['next_pages']), check=tools.control.check,
                                                     scope=scope)
            else:
                page, backend = read_public_page(url, check=tools.control.check, scope=scope)
        except (PublicPageUnavailable, RunCancelled, BudgetExceeded) as error:
            stopped = error
            # The reader confirms its own cleanup before returning these errors.
            return TrustedResult('NO_SIDE_EFFECT', evidence={'snapshot_created': False})
        route.guard()
        if tool != 'web.download':
            data = json.dumps({'requested_url': url, **page}, ensure_ascii=False, indent=2).encode('utf-8')
            evidence = {'reader': backend, 'source_url': page['url']}
        output = tools.prepared_bytes(node, data, suffix=suffix)
        if output['path'] != str(cache):
            raise Conflict('The browser snapshot escaped its staging path')
        return TrustedResult('VERIFIED', output, evidence)

    route = RouteContext(tools.run_id, node, os.path.normcase(str(target)), digest(arguments),
                         tools.control, check=check_target, event=tools.event,
                         workflow_version=tools.workflow_version)
    try:
        backend = 'browser_public_interactive' if tool == BROWSE_INTERACT else 'browser_public'
        result = execute_capability(route, preferred=PreferredCapability(backend, True, True, retrieve),
                                    revalidate=verify_cache)
    except Unsupported:
        if isinstance(stopped, (RunCancelled, BudgetExceeded)):
            raise stopped from None
        tools.control.check()
        raise public_web_failure(stopped) from None
    if result.reused and tools.event:
        tools.event('execution_route', backend=result.backend, previous_backend=None, reason='verified_cache')
    if destination is None:
        return result.output
    return tools.publish(node, tool, result.output['path'], target,
                         generated_hash=result.output['sha256'], verify=check_target)
