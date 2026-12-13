"""Click postconditions specific to the two owned application fixtures."""
from flowcraft.computer.protocol import Capture, Control, VerificationEvidence


SAVE_LABELS = frozenset({'Save', 'Save File', 'Save Ctrl+S', 'Save File (Ctrl+S)'})


def _save_menu_visible(capture):
    return any(control.enabled and control.role in {'button', 'menuitem'} and control.label in SAVE_LABELS
               for control in capture.controls)


def verify_fixture_click(before: Capture, target: Control, after: Capture) -> bool | VerificationEvidence:
    """The native driver has already verified ownership of the before and after windows."""
    prior = before.private['host_metadata']
    current = after.private['host_metadata']
    if prior['application'] != current['application']:
        return False
    if prior['application'] == 'vscode' and before.binding == after.binding:
        if target.role in {'button', 'menuitem'} and target.label == 'File':
            if not _save_menu_visible(before) and _save_menu_visible(after):
                return VerificationEvidence.SAVE_MENU_OPENED
        if target.role in {'button', 'menuitem'} and target.label in SAVE_LABELS:
            if prior['task_document_saved'] is False and current['task_document_saved'] is True:
                return VerificationEvidence.DOCUMENT_SAVED
    if prior['application'] == 'obs' and before.scope != after.scope:
        if (target.label == 'Add' and not prior['modal'] and current['modal']
                and current['title'] == 'Add Scene'):
            return VerificationEvidence.SCENE_DIALOG_OPENED
        if prior['modal'] and prior['title'] == 'Add Scene' and not current['modal']:
            if target.label == 'Cancel':
                return VerificationEvidence.DIALOG_DISMISSED
            if target.label == 'OK':
                editors = [control for control in before.controls if control.role == 'edit' and control.value]
                if len(editors) == 1 and any(control.role == 'listitem' and control.label == editors[0].value
                                             for control in after.controls):
                    return VerificationEvidence.SCENE_VISIBLE
    return False
