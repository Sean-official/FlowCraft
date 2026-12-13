"""Common validation error and UTF-8 decoding for artifact content."""


class OutputFormatError(ValueError):
    """The proposed result cannot represent its declared content type or format."""


def decode_text(raw):
    text = raw.decode('utf-8-sig')
    if '\0' in text:
        raise OutputFormatError('Text output contains a NUL')
    return text
