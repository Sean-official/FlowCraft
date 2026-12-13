"""Apply an approved literal edit using the shared staged-file publisher."""
from flowcraft.artifacts.store import describe_file, read_verified_artifact
from flowcraft.artifacts.text_edit import edit_text
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked


def run_text_node(tools, node, arguments, *, preview=False):
    policy = tools.policy
    source = policy.scoped(arguments['source'])
    target = policy.scoped(arguments['target']) if arguments['target'] is not None else None
    suffix = source.suffix.casefold()
    output_suffixes = {'.diff', '.txt'} if preview else {'.txt', '.md'}
    if preview and source == target:
        raise Conflict('A diff must be saved separately from its source')
    if suffix not in {'.txt', '.md'} or (target is not None and target.suffix.casefold() not in output_suffixes):
        raise tagged(Denied('Text editing accepts TXT or Markdown files'), 'INPUT_FORMAT')
    if target == source and (proposal := tools.ledger.get_proposal(tools.run_id, node)):
        state = tools.ledger.state(proposal)['state']
        if state in {'IN_FLIGHT', 'UNKNOWN'}:
            raise ReplayBlocked('The earlier edit needs reconciliation before recovery')
        if state == 'VERIFIED':
            # The original path holds the verified output after an in-place commit.
            # The shared publisher checks the archived action identity and current target hash.
            if proposal.target_hash != arguments['expected_sha256']:
                raise Conflict('The published edit refers to a different input')
            staged = policy.root / '.flowcraft-artifacts' / tools.run_id / (node + suffix)
            return tools.publish(node, 'text.edit', staged, target, generated_hash=proposal.source_hash)
    reference = describe_file(policy, source, bound=True)
    if reference['sha256'] != arguments['expected_sha256']:
        raise tagged(Conflict('The selected source changed before editing'), 'RESOURCE_CHANGED', field='source')
    raw = read_verified_artifact(policy, reference)
    edited = edit_text(raw, mode=arguments['mode'], find=arguments.get('find'), body=arguments['body'],
                       max_bytes=policy.max_bytes, heading=arguments.get('heading'),
                       first_line=arguments.get('first_line'), last_line=arguments.get('last_line'),
                       before=arguments.get('before'), after=arguments.get('after'))
    tools.control.check()
    if preview:
        from difflib import unified_diff
        # Include the line terminators in the representation so an EOF newline change stays visible.
        old = raw.decode('utf-8-sig').splitlines(keepends=True)
        new = edited.decode('utf-8-sig').splitlines(keepends=True)
        diff = unified_diff(old, new, fromfile=source.name, tofile=source.name)
        edited = ''.join(line if line.endswith(('\r', '\n')) else line + '\n\\ No newline at end of file\n'
                         for line in diff).encode('utf-8')
        suffix = '.diff'
    generated = tools.prepared_bytes(node, edited, suffix)
    if target is None:
        return generated
    return tools.publish(node, 'text.edit_preview' if preview else 'text.edit', generated['path'], target,
                         arguments, generated_hash=generated['sha256'])
