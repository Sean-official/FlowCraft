"""Bounded content decoding for public live-browser responses."""
from gzip import BadGzipFile, GzipFile
from io import BytesIO
from zlib import decompressobj, error as ZlibError

from .errors import PublicNetworkError


ACCEPT_ENCODING = 'gzip, deflate'
_BLOCK_BYTES = 16384


def resource_encoding(value, *, live):
    name = (value or 'identity').strip().lower()
    if name == 'identity' or (live and name in {'gzip', 'deflate'}):
        return name
    if live and name == 'x-gzip':
        return 'gzip'
    raise PublicNetworkError('network_encoding' if live else 'network_response')


def decode_resource_body(body, encoding, *, max_bytes, check, read_bytes):
    if encoding == 'identity':
        return bytes(body)
    with BytesIO(body) as encoded:
        if encoding == 'gzip':
            with GzipFile(fileobj=encoded) as source:
                return _read_expanded(source.read, max_bytes, check, read_bytes)
        return _read_expanded(_deflate_reader(encoded, check), max_bytes, check, read_bytes)


def _deflate_reader(encoded, check):
    decoder = decompressobj()  # HTTP deflate wraps its stream in the zlib format.
    pending = b''

    def read(size):
        nonlocal pending
        while not decoder.eof:
            check()
            data = pending or encoded.read(_BLOCK_BYTES)
            block = decoder.decompress(data, size)
            pending = decoder.unconsumed_tail
            if block:
                return block
            if not data and not decoder.eof:
                raise EOFError
        if decoder.unused_data or encoded.read(1):
            raise ZlibError
        return b''

    return read


def _read_expanded(read, max_bytes, check, read_bytes):
    # The transport has already bounded and charged the encoded body. Limit
    # inflation independently and charge the expanded bytes as they are read.
    expanded = bytearray()
    while True:
        check()
        try:
            block = read(min(_BLOCK_BYTES, max_bytes + 1 - len(expanded)))
        except (BadGzipFile, EOFError, ZlibError):
            raise PublicNetworkError('network_response') from None
        if not block:
            return bytes(expanded)
        if read_bytes is not None:
            read_bytes(len(block))
        if len(expanded) + len(block) > max_bytes:
            raise PublicNetworkError('network_response_limit')
        expanded.extend(block)
