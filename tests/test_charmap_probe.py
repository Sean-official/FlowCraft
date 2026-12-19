from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from flowcraft.computer.window_messages import WindowBinding
from flowcraft.diagnostics.charmap_probe import CharacterMapWindow, _cell_evidence, grid_cell
from flowcraft.execution.file_policy import Conflict


def synthetic_grid():
    image = Image.new('RGB', (572, 527), 'white')
    draw = ImageDraw.Draw(image)
    for column in range(21):
        x = 36 + 24 * column
        draw.line((x, 99, x, 409), fill='black')
    for row in range(11):
        y = 99 + 31 * row
        draw.line((36, y, 516, y), fill='black')
    return image


def test_fixed_cell_requires_a_recognized_grid():
    image = synthetic_grid()
    assert grid_cell(image) == (336, 145, 24, 31)
    with pytest.raises(ValueError, match='Unrecognized Character Map grid'):
        grid_cell(Image.new('RGB', image.size, 'white'))


def test_effect_requires_the_same_glyph_in_the_local_preview():
    before = synthetic_grid()
    cell = grid_cell(before)
    x, y, _, _ = cell
    draw = ImageDraw.Draw(before)
    draw.line((x - 2, y - 4, x - 2, y + 4), fill='black', width=2)
    draw.line((x - 1, y + 3, x + 3, y + 3), fill='black', width=2)
    after = before.copy()
    draw = ImageDraw.Draw(after)
    draw.rectangle((x - 31, y - 28, x + 31, y + 28), fill='white')
    glyph = before.crop((x - 2, y - 4, x + 4, y + 5)).resize((18, 27), Image.Resampling.NEAREST)
    after.paste(glyph, (x - 9, y - 14))
    assert _cell_evidence(before, after, cell) == {'cell_changed': True, 'magnified_cell': True}

    ImageDraw.Draw(after).rectangle((x - 14, y - 14, x + 14, y + 14), fill='black')
    assert _cell_evidence(before, after, cell) == {'cell_changed': True, 'magnified_cell': False}
    assert _cell_evidence(before, before.copy(), cell) == {'cell_changed': False, 'magnified_cell': False}


def test_click_rejects_non_grid_control_before_dispatch(tmp_path: Path):
    binding = WindowBinding(1, 2, 3, 'FlowCraft-' + 'a' * 32)
    native = Mock()
    native.hit.return_value = (4, (12, 12))
    window = CharacterMapWindow(binding, tmp_path, native=native)
    frame = {'frame_id': 'frame', 'controls': [{'hwnd': 4, 'enabled': True, 'class': 'Button'}]}
    window._fresh = Mock(return_value=frame)
    window._act = Mock()

    with pytest.raises(Conflict, match='owned character grid'):
        window.select_cell(frame, (336, 145, 24, 31), verify=Mock())
    window._act.assert_not_called()
    native.private_focus.assert_not_called()
    native.post_pixel_click.assert_not_called()
