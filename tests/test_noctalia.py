"""The optional bar plugin also runs under stock Lua with a small host stand-in."""

from pathlib import Path
import shutil
import subprocess
import tomllib

import pytest


PLUGIN = Path(__file__).resolve().parents[1] / 'packaging/noctalia/gillete-battery'


def test_bar_plugin_manifest():
    manifest = tomllib.loads((PLUGIN / 'plugin.toml').read_text())
    assert manifest['id'] == 'gillete/mouse-battery'
    assert manifest['widget'] == [{'id': 'levels', 'entry': 'widget.luau'}]
    assert (PLUGIN / 'widget.luau').is_file()


@pytest.mark.skipif(not shutil.which('lua'), reason='optional Lua interpreter for the Noctalia widget')
def test_bar_handles_low_stale_missing_and_unavailable_levels():
    subprocess.run(['lua', '-'], cwd=PLUGIN, check=True, text=True, input=r'''
local callback, levels, command, children, tooltip
noctalia = {
    setUpdateInterval = function(ms) assert(ms == 60000) end,
    runAsync = function(cmd, cb) command = cmd callback = cb return true end,
    json = { decode = function() return levels end },
}
barWidget = {
    isVertical = function() return false end,
    render = function(items) children = items end,
    setTooltip = function(text) tooltip = text end,
}
ui = {
    row = function(_, items) return items end,
    glyph = function(args) return args.name end,
    label = function(args) return args end,
}
dofile("widget.luau")
update()
assert(command == "gillete battery --json")
levels = {
    naga_v2_hyperspeed = { label = "0%", low = true, detail = "replace the AA" },
    naga_v3_pro = { label = "~19%", low = true, stale = true, detail = "last reported" },
}
callback({exitCode = 0})
assert(children[2][2].text == "0%" and children[2][2].color == "error")
assert(children[3][2].text == "~19%" and children[3][2].color == "on_surface_variant")
assert(tooltip:find("replace the AA") and tooltip:find("last reported"))
levels.naga_v2_hyperspeed = nil
update()
callback({exitCode = 0})
assert(children[2][2].text == "–" and children[3][2].text == "~19%")
update()
callback({exitCode = 1})
assert(children[3][2].text == "–" and tooltip:find("service unavailable"))
onClick()
assert(command == "gtk-launch org.gillete.Gillete")
''')
