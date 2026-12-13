"""Produce checked deliverables from bound local source material."""
from flowcraft.artifacts.media_and_code import check_source, clip_wave, source_diff
from flowcraft.artifacts.store import read_verified_artifact
from flowcraft.workflows.definition import goal_file_path


def run_media_code_node(tools, node, tool, arguments):
    def read(path, digest):
        source = tools.source({'source':path,'expected_sha256':digest})
        return read_verified_artifact(tools.policy, {'path':str(source),'size':source.stat().st_size,'sha256':digest})
    raw = read(arguments['source'], arguments['expected_sha256'])
    if tool in {'media.clip_video','media.extract_frame','media.transcribe'}:
        import json
        from flowcraft.execution.media_backends import clip_video, extract_frame, transcribe_wave
        options = {'directory':tools.control.directory,'limit':tools.policy.max_bytes,'check':tools.control.check}
        if tool == 'media.clip_video':
            result, suffix = clip_video(raw,arguments['start_ms'],arguments['end_ms'],**options), '.mp4'
        elif tool == 'media.extract_frame':
            from flowcraft.artifacts.formats import image_metadata
            from flowcraft.execution.file_policy import Conflict
            result = extract_frame(raw, arguments['at_ms'], **options)
            if image_metadata(result, allow_animated=False)[0] != 'png':
                raise Conflict('The decoded video frame is not a single PNG image')
            suffix = '.png'
        else:
            transcript = transcribe_wave(raw,arguments['language'],arguments['engine'],**options)
            transcript['source_sha256'] = arguments['expected_sha256']
            result,suffix = json.dumps(transcript,ensure_ascii=False,allow_nan=False).encode('utf-8'), '.json'
        if tools.event:
            tools.event('checked_file_command', command=tool)
    elif tool == 'media.clip_audio':
        result, suffix = clip_wave(raw,arguments['start_ms'],arguments['end_ms']), '.wav'
    elif tool == 'code.diff':
        result = source_diff(raw,read(arguments['second_source'],arguments['second_sha256']),
                             tools.policy.max_bytes,tools.control.check)
        suffix = '.diff'
    elif arguments['check_id'] == 'python.cases':
        from pathlib import Path
        from flowcraft.artifacts.code_cases import check_cases
        from flowcraft.execution.file_policy import Denied
        if Path(arguments['source']).suffix.lower() != '.py' or Path(arguments['second_source']).suffix.lower() != '.json':
            raise Denied('Select Python calculation source and a JSON test case file')
        result = check_cases(raw, read(arguments['second_source'],arguments['second_sha256']),
                             limit=tools.policy.max_bytes, check=tools.control.check)
        suffix = '.json'
        if tools.event:
            tools.event('isolated_calculation', backend='bubblewrap', program_sha256=arguments['expected_sha256'],
                        cases_sha256=arguments['second_sha256'])
    else:
        result, suffix = check_source(raw,arguments['check_id']), '.json'
    tools.control.check()
    output = tools.prepared_bytes(node,result,suffix)
    if arguments['target'] is None:
        return output
    return tools.publish(node,tool,output['path'],goal_file_path(tools.policy,arguments['target']),arguments,
                         generated_hash=output['sha256'])
