"""Synthetic Responses API event streams shared by model and workflow tests."""
import json

import httpx


class EventStream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.closed = False

    def __iter__(self):
        yield from self.chunks

    def close(self):
        self.closed = True


def sse_event(kind, **fields):
    data = json.dumps({'type': kind, **fields}, ensure_ascii=False)
    return f'event: {kind}\ndata: {data}\n\n'.encode('utf-8')


def sse_response(chunks):
    return httpx.Response(200, stream=EventStream(chunks),
                          headers={'content-type': 'text/event-stream', 'x-request-id': 'req_example'})


def completed_content(result, *, tokens, model='test-content-model', before_terminal=None):
    def events():
        yield sse_event('response.created', response={'status': 'queued'})
        yield sse_event('response.output_text.delta', delta='{"result":')
        if before_terminal:
            before_terminal()
        yield sse_event('response.completed', response={
            'status': 'completed', 'model': model, 'usage': tokens,
            'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(result)}]}],
        })

    return sse_response(events())
