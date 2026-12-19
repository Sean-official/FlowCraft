"""Shared fixed identities for the synthetic Win32 controls experiment."""

CONTROLS_MODE = 'controls'
CHOICES = ('Standard', 'Review', 'Archive')
COMBO_ID = 105
MODAL_TITLE = 'FlowCraft Review Options'
OPEN_MODAL_LABEL = 'Review options'
WM_OPEN_MODAL = 0x8001  # Private command in the fixture's own message loop.
WM_RELAYOUT = 0x8002  # Test-only, fixed layout change. No coordinates or input from the caller.

CB_GETCURSEL = 0x0147
CB_ADDSTRING = 0x0143
CB_GETCOUNT = 0x0146
CB_SETCURSEL = 0x014E
CB_SHOWDROPDOWN = 0x014F
CB_GETDROPPEDSTATE = 0x0157
