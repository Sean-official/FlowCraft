"""Text normalization shared by private-desktop Notepad readers."""


def normalized_text(text):
    # RichEdit TextPattern adds a terminal paragraph marker absent from the file.
    return text.replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')
