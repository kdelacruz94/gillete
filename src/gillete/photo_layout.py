"""Hotspots on the product pictures and the label layout around them.

Ported from the approved layout A wireframe (functions ``stack`` and ``stage``).
Hotspots are percentages of the processed pictures in ``device_images``; the
label side is L, R, T or B. ``_scroll`` is the V2's scroll mode button, which the
mouse handles itself and Gillete cannot remap.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import MODELS

V2, V3 = MODELS
SCROLL_MODE = '_scroll'

NAMES = {'left_click': 'Left click', 'right_click': 'Right click', 'wheel_click': 'Wheel click',
         'wheel_up': 'Wheel up', 'wheel_down': 'Wheel down', 'wheel_tilt_left': 'Tilt left',
         'wheel_tilt_right': 'Tilt right', 'dpi_up': 'DPI up', 'dpi_down': 'DPI down',
         'ring_finger': 'Ring finger', 'top_front': 'Scroll mode', 'top_rear': 'AI Prompt',
         'profile_button': 'Profile button', SCROLL_MODE: 'Scroll mode',
         **{f'side_{i}': f'Side {i}' for i in range(1, 13)}}
SHORT_MODEL = {V2: 'Naga V2', V3: 'Naga V3'}

SIDE = tuple(f'side_{i}' for i in range(1, 13))
TOP = {V2: ('left_click', 'right_click', 'dpi_up', 'dpi_down'),
       V3: ('left_click', 'right_click', 'dpi_up', 'dpi_down', 'top_front', 'top_rear',
            'ring_finger', 'profile_button')}
WHEEL = ('wheel_up', 'wheel_down', 'wheel_click', 'wheel_tilt_left', 'wheel_tilt_right')


def groups(model):
    return (('Side plate', SIDE), ('Top', TOP[model]), ('Wheel', WHEEL))


def short_name(control):
    return control[5:] if control.startswith('side_') else NAMES[control]


# [x %, y %, label side]. Side plate: front column 1 (bottom) to 3 (top), front at the left.
HOT = {
    V2: {
        'side': {'side_1': (44, 71, 'B'), 'side_2': (43, 56, 'L'), 'side_3': (41.5, 39.5, 'T'),
                 'side_4': (51.5, 70, 'B'), 'side_5': (50, 53, 'L'), 'side_6': (48.5, 37.5, 'T'),
                 'side_7': (58, 67.5, 'B'), 'side_8': (56.5, 51, 'R'), 'side_9': (55, 35, 'T'),
                 'side_10': (64.5, 66, 'B'), 'side_11': (63, 49, 'R'), 'side_12': (61.5, 32.5, 'T')},
        'top': {'dpi_up': (9, 9.5, 'L'), 'dpi_down': (9, 21, 'L'), 'left_click': (27, 12, 'L'),
                'wheel_tilt_left': (36.5, 24, 'L'), 'wheel_up': (45.5, 15.5, 'R'),
                'right_click': (72, 12, 'R'), 'wheel_click': (45.5, 20.5, 'R'),
                'wheel_tilt_right': (54.5, 24, 'R'), 'wheel_down': (45.5, 29.5, 'R'),
                SCROLL_MODE: (45.5, 41, 'R')},
    },
    V3: {
        'side': {'side_1': (43, 71, 'B'), 'side_2': (41.5, 53, 'L'), 'side_3': (40, 34.5, 'T'),
                 'side_4': (50.5, 69, 'B'), 'side_5': (49, 50.5, 'L'), 'side_6': (47.5, 32, 'T'),
                 'side_7': (57.5, 66.5, 'B'), 'side_8': (56, 48.5, 'R'), 'side_9': (54.5, 30, 'T'),
                 'side_10': (64.5, 64, 'B'), 'side_11': (63.5, 46.5, 'R'), 'side_12': (62, 28.5, 'T')},
        'top': {'dpi_up': (10, 10.5, 'L'), 'dpi_down': (10, 21, 'L'), 'left_click': (27, 12, 'L'),
                'wheel_tilt_left': (35, 22, 'L'), 'wheel_up': (45.5, 16, 'R'),
                'right_click': (72, 12, 'R'), 'wheel_click': (45.5, 26, 'R'),
                'wheel_tilt_right': (56, 22, 'R'), 'wheel_down': (45.5, 31, 'R'),
                'top_front': (45.5, 39, 'R'), 'top_rear': (45.5, 47.5, 'R'), 'ring_finger': (93, 30, 'R')},
    },
}
# The V3's profile button is underneath; it is shown as a chip under the top view.
UNDERSIDE = {V3: 'profile_button'}
# Processed picture sizes (see device_images.SOURCES); only the aspect ratio matters here.
ASPECT = {(V2, 'top'): 647 / 989, (V2, 'side'): 665 / 265, (V3, 'top'): 218 / 346, (V3, 'side'): 710 / 275}


def view_of(model, control):
    return 'side' if control in HOT[model]['side'] else 'top'


@dataclass
class Item:
    control: str
    side: str
    x: float          # hotspot centre
    y0: float         # hotspot y within the picture
    cy: float = 0     # hotspot centre in the stage
    lx: float = 0     # label centre x (T and B rows)
    ly: float = 0     # label centre y
    line: tuple = ()  # (x1, y1, x2, y2)
    rect: tuple = ()  # label (left, top, width, height)
    hot: tuple = ()   # hotspot (left, top, width, height)

    @property
    def fixed(self):
        return self.control == SCROLL_MODE


@dataclass(frozen=True)
class Options:
    iw: float = 0          # picture width, or
    ih: float = 0          # picture height
    lw: float = 0          # label column width (0 = no labels)
    g: float = 0           # gap between label column and picture
    lh: float = 24         # label row height
    tw: float = 150        # width of a label above or below the picture
    hot: float = 18        # hotspot size
    gv: float = 22         # gap between the picture and a row of labels above or below
    pad_v: float = 12      # padding when there is no label row above or below
    all_right: bool = False


@dataclass
class Stage:
    width: int
    height: int
    image: tuple           # (left, top, width, height)
    items: list
    key_shape: bool        # side plate keys are drawn as rounded squares


def stack(items, lo, hi, lh):
    items.sort(key=lambda it: (it.cy, it.x))
    for i, it in enumerate(items):
        it.ly = max(it.cy, items[i - 1].ly + lh if i else lo)
    if items and items[-1].ly > hi:
        items[-1].ly = hi
        for i in range(len(items) - 2, -1, -1):
            items[i].ly = min(items[i].ly, items[i + 1].ly - lh)


def layout(model, view, o: Options) -> Stage:
    aspect = ASPECT[model, view]
    iw = o.iw or round(o.ih * aspect)
    ih = o.ih or round(o.iw / aspect)
    lw, g, lh, tw, hot = o.lw, o.g, o.lh, o.tw, o.hot
    items = [Item(control, 'R' if o.all_right else side, lw + g + x / 100 * iw, y / 100 * ih)
             for control, (x, y, side) in HOT[model][view].items()]
    by = lambda side: [it for it in items if it.side == side]  # noqa: E731
    left, right = by('L'), by('R')
    above, below = (by('T'), by('B')) if lw else ([], [])
    need = max(len(left), len(right)) * lh if lw else 0
    pad_t = lh + o.gv if above else o.pad_v
    pad_b = lh + o.gv if below else o.pad_v
    lw_l, g_l = (0, 0) if o.all_right else (lw, g)
    for it in items:
        it.x -= lw + g - lw_l - g_l
    width = lw_l + lw + g_l + g + iw
    height = round(max(ih, need) + pad_t + pad_b)
    top = pad_t + (max(ih, need) - ih) / 2
    for it in items:
        it.cy = top + it.y0
    key = view == 'side'
    hw, hh = hot, (round(hot * 0.92) if key else hot)
    if lw:
        stack(left, pad_t + lh / 2, height - pad_b - lh / 2, lh)
        stack(right, pad_t + lh / 2, height - pad_b - lh / 2, lh)
        for row, ly in ((above, lh / 2), (below, height - lh / 2)):
            row.sort(key=lambda it: it.x)
            cx = sum(it.x for it in row) / (len(row) or 1)
            x0 = max(0, min(width - tw * len(row), cx - tw * len(row) / 2))
            for i, it in enumerate(row):
                it.lx, it.ly = x0 + tw * i + tw / 2, ly
    for it in items:
        it.hot = (it.x - hw / 2, it.cy - hh / 2, hw, hh)
        if not lw:
            continue
        vertical = it.side in 'TB'
        x2 = it.lx if vertical else lw_l if it.side == 'L' else width - lw
        y2 = it.ly + lh / 2 if it.side == 'T' else it.ly - lh / 2 if it.side == 'B' else it.ly
        y1 = it.cy - hh / 2 if it.side == 'T' else it.cy + hh / 2 if it.side == 'B' else it.cy
        it.line = (it.x, y1, x2, y2)
        if vertical:
            it.rect = (it.lx - tw / 2 + 3, it.ly - lh / 2, tw - 6, lh)
        elif it.side == 'L':
            it.rect = (0, it.ly - lh / 2, lw - 4, lh)
        else:
            it.rect = (width - lw + 4, it.ly - lh / 2, lw - 4, lh)
    return Stage(round(width), height, (lw_l + g_l, top, iw, ih), items, key)
