"""Choose a bounded set of actual controls from a live search observation."""
import re
import unicodedata

from flowcraft.workflows.interactive_search import query_related


def _normalized(text):
    return unicodedata.normalize('NFKC', text).casefold()


def interactive_controls(page, query, *, limit):
    controls = page['controls']
    if len(controls) <= limit:
        return list(controls)
    phrase = _normalized(query or '').strip()
    words = {word for word in re.findall(r'[^\W_]+', phrase) if len(word) >= 2}

    def priority(index):
        control = controls[index]
        if control.get('blocked'):
            return (0, 0)
        if control.get('query_input') and (control.get('focused') or control.get('query_filled')):
            return (6, 0)
        if control.get('query_input') or control.get('query_trigger'):
            return (5, 0)
        label = _normalized(control.get('label') or '')
        if phrase and control.get('href') and query_related(phrase, label):
            return (4, 0)
        matches = sum(word in label for word in words)
        if matches and control.get('href'):
            return (3, matches)
        if control.get('rel') == 'next':
            return (2, 0)
        return (1, 0)

    # Preserve the observed reading order and original frame-bound IDs. Relevance
    # only decides which controls survive the model's input limit.
    chosen = sorted(range(len(controls)), key=priority, reverse=True)[:limit]
    return [controls[index] for index in sorted(chosen)]
