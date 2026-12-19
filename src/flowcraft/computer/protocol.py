"""App-independent computer actions and host-only driver contracts."""
from __future__ import annotations
from dataclasses import dataclass,field
from enum import Enum
import hashlib
from pathlib import Path
from typing import Annotated,Any,Callable,Literal,Protocol,get_args
import unicodedata
import uuid

from pydantic import BaseModel,ConfigDict,Field,ValidationError,model_validator

from flowcraft.execution.file_policy import Denied


KEYS=frozenset({'Enter','Escape','Tab','Backspace','Delete','Home','End',
                'ArrowLeft','ArrowRight','ArrowUp','ArrowDown'})
SCREENSHOT_KEYS=frozenset({'F12'})
Shortcut = Literal['select_all', 'undo']
SCRIPTED_ACTIONS = frozenset({'select_item', 'select_text'})
LIST_FOCUS_UNCONFIRMED = 'COMPUTER_LIST_FOCUS_UNCONFIRMED'
CONTROL_NOT_RESOLVED = 'COMPUTER_TARGET_UNRESOLVED'
CLOSED_WINDOW_STOPS = frozenset({LIST_FOCUS_UNCONFIRMED, CONTROL_NOT_RESOLVED})
DECISION_DENIALS = {'COMPUTER_INVALID_MODEL_ACTION': 'invalid_model_action',
                    'CU_CLICK_TARGET_UNAVAILABLE': 'click_target_unavailable',
                    'CU_PRIVATE_SHELL_DIALOG': 'local_file_dialog',
                    'CU_WINDOW_CONTROLS_INCOMPLETE': 'unverified_frame'}


def canonical_uuid(value):
    if not isinstance(value,str) or str(uuid.UUID(value))!=value:raise ValueError('Canonical UUID required')
    return value


class ComputerAction(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True,strict=True)
    action:Literal['click','open','type_text','press_key','scroll','drag','key_combo','select_item','select_text',
                   'inspect_list','find_controls','wait_for','wait','finish','blocked']
    frame_id:str
    target:str|None=None
    x:int|None=Field(default=None,ge=0,le=8191)
    y:int|None=Field(default=None,ge=0,le=8191)
    effect_region:list[Annotated[int,Field(ge=0,le=8192)]]|None=Field(default=None,min_length=4,max_length=4)
    mouse_button:Literal['left','right']|None=None
    text:str|None=Field(default=None,min_length=1,max_length=512)
    mode:Literal['insert','replace']|None=None
    key:str|None=None
    direction:Literal['up','down','left','right']|None=None
    amount:int|None=Field(default=None,ge=1,le=3)
    destination:str|None=Field(default=None,min_length=1,max_length=100)
    to_x:int|None=Field(default=None,ge=0,le=8191)
    to_y:int|None=Field(default=None,ge=0,le=8191)
    shortcut:Shortcut|None=None
    selection_start:int|None=Field(default=None,ge=0,le=2048,exclude_if=lambda value: value is None)
    selection_end:int|None=Field(default=None,ge=0,le=2048,exclude_if=lambda value: value is None)
    list_page:int|None=Field(default=None,ge=1,le=512)
    condition:Literal['visible','enabled','selected','checked','expanded','collapsed']|None=None

    @property
    def spatial(self):
        return self.x is not None or self.to_x is not None

    @property
    def points(self):
        return tuple(point for point in ((self.x,self.y),(self.to_x,self.to_y)) if point[0] is not None)

    def text_selection_range(self, value):
        """Return the requested half-open range in the observed Python string."""
        if self.action != 'select_text' or not isinstance(value, str) or not 0 < len(value) <= 2048:
            return None
        if self.selection_end is None:
            return 0, len(value)
        return (self.selection_start, self.selection_end) if self.selection_end <= len(value) else None

    @model_validator(mode='after')
    def shape(self):
        canonical_uuid(self.frame_id)
        values=self.model_dump(exclude_none=True);allowed={'action','frame_id'}
        if self.action=='blocked':
            if self.text not in {'target_unavailable','method_unavailable','evidence_insufficient'}:
                raise ValueError('A blocked decision needs a known reason')
            allowed.add('text')
        elif self.action=='click':
            if self.target is None and (self.x is None or self.y is None):raise ValueError('Click needs a target or a point')
            if self.target is not None and (self.x is not None or self.y is not None):raise ValueError('Use target or point, not both')
            allowed|={'target','x','y'}
            if self.effect_region is not None:
                if self.target is not None or min(self.effect_region[2:]) < 1:
                    raise ValueError('A visual effect region needs a point click and positive dimensions')
                allowed.add('effect_region')
            if self.mouse_button is not None:
                if self.target is not None:
                    raise ValueError('A screenshot mouse button requires a point click')
                allowed.add('mouse_button')
        elif self.action=='open':
            if self.target is None:raise ValueError('Open needs an observed target')
            allowed|={'target'}
        elif self.action=='inspect_list':
            if self.target is None or self.list_page is None:raise ValueError('List inspection needs a container and page')
            allowed|={'target','list_page'}
        elif self.action in {'find_controls','wait_for'}:
            if not self.text or not self.text.strip() or len(self.text) > 160:
                raise ValueError('A control lookup needs a short label, role or identifier')
            allowed.add('text')
            if self.action=='wait_for':
                if not self.condition:
                    raise ValueError('Select an observable condition')
                allowed.add('condition')
        elif self.action=='type_text':
            if self.target is None or self.text is None or self.mode is None:raise ValueError('Text needs target, text and explicit insert/replace mode')
            if any(unicodedata.category(c) in {'Cc','Cf','Cs'} for c in self.text):raise ValueError('Only bounded literal printable text is supported')
            allowed|={'target','text','mode'}
        elif self.action=='press_key':
            if self.key in SCREENSHOT_KEYS:
                if self.target is not None:raise ValueError('A registered screenshot key uses private window focus')
            elif self.target is None or self.key not in KEYS:
                raise ValueError('Key needs an observed target and supported key')
            allowed|={'target','key'}
        elif self.action=='scroll':
            if self.target is None or self.direction is None or self.amount is None:raise ValueError('Scroll needs target, direction and amount')
            allowed|={'target','direction','amount'}
        elif self.action=='drag':
            if self.target is None or self.destination is None or self.target == self.destination:
                raise ValueError('Drag needs two different observed targets')
            if (self.x is None) != (self.y is None) or (self.to_x is None) != (self.to_y is None):
                raise ValueError('Each drag point needs both coordinates')
            allowed|={'target','destination','x','y','to_x','to_y'}
        elif self.action=='key_combo':
            if self.target is None or self.shortcut is None:
                raise ValueError('A key combination needs an observed target and a supported shortcut')
            allowed|={'target','shortcut'}
        elif self.action in SCRIPTED_ACTIONS:
            if self.target is None:raise ValueError('Selection needs an observed target')
            allowed.add('target')
            if self.action=='select_text':
                start, end = self.selection_start, self.selection_end
                if (start is None) != (end is None) or start is not None and start >= end:
                    raise ValueError('Provide both endpoints of a nonempty selection')
                allowed|={'selection_start','selection_end'}
        if set(values)-allowed:raise ValueError('Fields do not belong to this action')
        if self.target is not None and (not self.target or len(self.target)>100):raise ValueError('Invalid target reference')
        return self
    def redacted(self):
        value=self.model_dump(exclude_none=True)
        if self.text is not None:
            value.pop('text');value.update(text_sha256=hashlib.sha256(self.text.encode('utf-8')).hexdigest(),characters=len(self.text))
        return value


@dataclass(frozen=True)
class Control:
    id:str
    role:str
    label:str
    bounds:tuple[int,int,int,int] # x,y,width,height, window-image pixels
    enabled:bool=True
    focused:bool=False
    value:str|None=None
    selected:bool|None=None
    capabilities:tuple[str,...]=()
    # Stable host-derived identity/precondition; never a model permission.
    signature:str=''
    sensitive:bool=False
    toggle_state:Literal['off','on','indeterminate']|None=None
    expand_state:Literal['collapsed','expanded','partially_expanded','leaf']|None=None
    automation_id:str|None=None
    grid_position:tuple[int,int]|None=None
    grid_id:str|None=None
    caret_at_line_end:bool|None=None
    container_id:str|None=None
    intents:tuple[str,...]=()
    text_selection:tuple[int,int]|None=field(default=None,repr=False)
    def public(self):
        return {'id':self.id,'role':self.role,'label':self.label,'bounds':list(self.bounds),
                'enabled':self.enabled,'focused':self.focused,'value':None if self.sensitive else self.value,
                'selected':self.selected,'capabilities':list(self.capabilities),
                **({'intents':list(self.intents)} if self.intents else {}),
                'toggle_state':self.toggle_state,'expand_state':self.expand_state,
                'grid_position':list(self.grid_position) if self.grid_position is not None else None,'grid_id':self.grid_id,
                **({'container_id':self.container_id} if self.container_id is not None else {})}


@dataclass(frozen=True)
class Capture:
    png:bytes
    width:int
    height:int
    scope:str
    binding:dict
    controls:tuple[Control,...]
    geometry:tuple[int,int,int,int]
    # Backend references stay in memory, never in JSON/model/checkpoints.
    private:Any=field(default=None,repr=False,compare=False)
    dpi:int|None=None  # Physical-pixel scale for Windows window observations.
    render_method:str|None=None  # Verified native window rendering path, when applicable.


@dataclass(frozen=True)
class Observation:
    session_id:str
    frame_id:str
    image:Path
    sha256:str
    captured_monotonic:float
    capture:Capture=field(repr=False)
    def public(self):
        c=self.capture
        return {'session_id':self.session_id,'frame_id':self.frame_id,'scope':c.scope,
                'width':c.width,'height':c.height,'coordinate_space':'window_image_pixels',
                'controls':[v.public() for v in c.controls]}


class VerificationEvidence(str, Enum):
    """Observed postcondition recorded by a trusted driver or application verifier."""
    TARGET_FOCUSED = 'target_focused'
    TARGET_SELECTED = 'target_selected'
    TOGGLE_CHANGED = 'toggle_state_changed'
    EXPANSION_CHANGED = 'expand_state_changed'
    TEXT_AND_CARET = 'text_and_caret_match'
    VALUE_MATCH = 'value_matches'
    SCROLL_CHANGED = 'scroll_position_changed'
    HOST_PREDICATE = 'host_predicate_satisfied'
    VISUAL_LANDMARK = 'new_visual_landmark_observed'
    VISUAL_REGION = 'stable_visual_region_transition'
    SAVE_DIALOG = 'owned_save_as_dialog_observed'
    OPEN_DIALOG = 'owned_open_dialog_observed'
    CONTROL_CONDITION_CHANGED = 'observed_control_condition_changed'
    SAVE_MENU_OPENED = 'save_menu_opened'
    DOCUMENT_SAVED = 'document_bytes_match'
    SCENE_DIALOG_OPENED = 'add_scene_dialog_opened'
    SCENE_VISIBLE = 'named_scene_visible_after_dialog'
    DIALOG_DISMISSED = 'dialog_dismissed'
    OWNED_SCOPE_CHANGED = 'owned_scope_changed'
    TARGET_TEXT_OR_SELECTION_CHANGED = 'target_text_or_selection_changed'
    FOCUS_TRANSFERRED = 'focus_transferred_from_target'
    GRID_SELECTION_MOVED = 'grid_selection_moved_from_target'
    DRAG_REORDERED = 'observed_items_reordered'
    ALL_TEXT_SELECTED = 'target_all_text_selected'
    TEXT_RANGE_SELECTED = 'target_text_range_selected'
    EDIT_UNDONE = 'target_edit_undone'
    LIST_NAVIGATED = 'list_navigation_verified'


PIXEL_CLICK_MESSAGES = {
    'left': ('WM_MOUSEMOVE', 'WM_LBUTTONDOWN', 'WM_LBUTTONUP'),
    'right': ('WM_MOUSEMOVE', 'WM_RBUTTONDOWN', 'WM_RBUTTONUP'),
}
PixelReceiverClass = Literal['xaml_bridge','input_site','standard','qt','winforms','other','unavailable']
PIXEL_RECEIVER_CLASSES = frozenset(get_args(PixelReceiverClass))


class _PixelQueueMessage(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    message: Literal['WM_MOUSEMOVE', 'WM_LBUTTONDOWN', 'WM_LBUTTONUP', 'WM_RBUTTONDOWN', 'WM_RBUTTONUP']
    state: Literal['not_attempted', 'queued', 'rejected', 'unknown']


class _PixelDispatchReceipt(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['window_message_click']
    receiver_kind: Literal['root', 'child']
    receiver_class: PixelReceiverClass
    image_point: list[Annotated[int, Field(ge=0, le=8191)]] = Field(min_length=2, max_length=2)
    client_point: list[Annotated[int, Field(ge=0, le=32767)]] = Field(min_length=2, max_length=2)
    messages: list[_PixelQueueMessage] = Field(min_length=3, max_length=3)


def normalize_dispatch_receipt(value, action=None):
    """Validate a bounded public receipt, optionally bound to its original pixel action."""
    if type(value) is not dict:
        return None
    try:
        receipt = _PixelDispatchReceipt.model_validate(value)
    except ValidationError:
        return None
    sequence = tuple(item.message for item in receipt.messages)
    if sequence not in PIXEL_CLICK_MESSAGES.values():
        return None
    stopped = False
    for message in receipt.messages:
        if stopped and message.state != 'not_attempted':
            return None
        stopped = message.state != 'queued'
    if action is not None:
        source = action.redacted() if isinstance(action, ComputerAction) else action
        if type(source) is not dict or source.get('action') != 'click' or source.get('target') is not None:
            return None
        button = source.get('mouse_button')
        if button is None:
            button = 'left'
        if (type(button) is not str or PIXEL_CLICK_MESSAGES.get(button) != sequence
                or any(type(source.get(k)) is not int for k in ('x', 'y'))
                or [source['x'], source['y']] != receipt.image_point):
            return None
    return receipt.model_dump(mode='json')


@dataclass
class PreparedAction:
    backend:str
    effect:Literal['interaction','commit','unknown']
    target:Control|None
    perform:Callable[[],None]=field(repr=False)
    verify:Callable[[Capture],bool | VerificationEvidence]=field(repr=False)
    metadata:dict=field(default_factory=dict)
    destination:Control|None=None
    readback_on_failure:Callable[[],str]|None=field(default=None,repr=False)
    dispatch_receipt:Callable[[],dict]|None=field(default=None,repr=False)


class ComputerBackend(Protocol):
    def check(self)->None:...
    def capture(self)->Capture:...
    def prepare(self,action:ComputerAction,observation:Observation)->PreparedAction:...
    def close(self)->dict:...


def action_schema(*, screenshot_keys=()):
    schema=ComputerAction.model_json_schema()
    # Scripted selection has its own trusted task entry point and policy check.
    actions = schema['properties']['action']
    actions['enum'] = [action for action in actions['enum'] if action not in SCRIPTED_ACTIONS]
    for field_name in ('selection_start', 'selection_end'):
        schema['properties'].pop(field_name)
    # Responses strict JSON requires every property; irrelevant values are null.
    schema['required']=list(schema['properties']);schema['additionalProperties']=False
    schema['properties']['key']={'anyOf':[{'type':'string','enum':sorted(KEYS | (SCREENSHOT_KEYS & set(screenshot_keys)))},{'type':'null'}]}
    return schema
