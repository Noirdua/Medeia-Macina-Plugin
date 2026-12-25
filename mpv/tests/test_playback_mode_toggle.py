"""Playback-mode toggle (off -> shuffle -> loop playlist -> loop one) for the mpv/uosc window.

Runs mpv/portable_config/scripts/medeia_playback_mode.lua under plain Lua with a
small mocked `mp` table, so the mode cycling, button payload (icon / active /
tooltip / command), and published `user-data/medeia/playback-mode` can be
checked without X11 or a running mpv.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]  # repo root (mpv/tests/<file>)
CONFIG = ROOT / "mpv" / "portable_config"
SCRIPT = CONFIG / "scripts" / "medeia_playback_mode.lua"
UOSC_MAIN = CONFIG / "scripts" / "uosc" / "main.lua"
UOSC_CONFS = [CONFIG / "script-opts" / "uosc.conf", CONFIG / "uosc.medeia.conf"]

LUA = shutil.which("lua") or shutil.which("luajit") or shutil.which("lua5.1") or shutil.which("lua5.2")
LUAC = shutil.which("luac") or shutil.which("luac5.1") or shutil.which("luac5.2")


def _controls(conf: Path) -> list[str]:
    for line in conf.read_text(encoding="utf-8").splitlines():
        if line.startswith("controls="):
            return [c.strip() for c in line[len("controls="):].split(",")]
    raise AssertionError(f"no controls= line in {conf}")


@pytest.mark.parametrize("conf", UOSC_CONFS, ids=lambda p: p.name)
def test_uosc_controls_use_playback_mode_button(conf: Path) -> None:
    controls = _controls(conf)
    assert "button:medeia-playback-mode" in controls
    assert "shuffle" not in controls
    # The button sits where the shuffle toggle used to be.
    i = controls.index("button:medeia-playback-mode")
    assert controls[i - 1] == "gap" and controls[i + 1] == "gap"


def test_uosc_patch_publishes_and_accepts_shuffle() -> None:
    src = UOSC_MAIN.read_text(encoding="utf-8")
    assert "user-data/medeia/uosc-shuffle" in src
    assert "mp.register_script_message('set-shuffle'" in src


@pytest.mark.skipif(not (LUAC or LUA), reason="no Lua compiler available")
def test_playback_mode_script_syntax() -> None:
    if LUAC:
        cmd = [LUAC, "-p", str(SCRIPT)]
    else:
        cmd = [LUA, "-e", f"assert(loadfile({json.dumps(str(SCRIPT))}))"]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


# --- mocked mp runtime -------------------------------------------------------

MOCK = r'''
local script_path = ...
local props = {
  ['loop-file'] = 'no',
  ['loop-playlist'] = 'no',
  playlist = {{filename='a'}, {filename='b'}, {filename='c'}, {filename='d'}},
}
local observers, messages, timeouts = {}, {}, {}
local now = 0
local log = {buttons = {}, osd = {}, commands = {}}
local uosc_mode = UOSC_MODE  -- 'patched' | 'unpatched' | 'broken'

local function notify(name)
  for _, cb in ipairs(observers[name] or {}) do cb(name, props[name]) end
end

local mp = {}
function mp.get_property_native(name) return props[name] end
function mp.set_property(name, value)
  props[name] = value
  notify(name)
end
function mp.set_property_native(name, value) props[name] = value; notify(name) end
function mp.observe_property(name, _, cb)
  observers[name] = observers[name] or {}
  table.insert(observers[name], cb)
  cb(name, props[name])
end
function mp.register_script_message(name, fn)
  messages[name] = messages[name] or {}
  table.insert(messages[name], fn)
end
function mp.add_timeout(_, fn) table.insert(timeouts, fn); return {kill = function() end} end
function mp.get_time() return now end
function mp.osd_message(text) table.insert(log.osd, text) end
function mp.command(cmd)
  table.insert(log.commands, cmd)
  if cmd == 'playlist-shuffle' then
    props.playlist = {props.playlist[3], props.playlist[1], props.playlist[4], props.playlist[2]}
    notify('playlist')
  end
end

local function dispatch(name, ...)
  for _, fn in ipairs(messages[name] or {}) do fn(...) end
end

function mp.commandv(...)
  local args = {...}
  table.insert(log.commands, table.concat(args, ' '))
  if args[1] == 'script-message' then
    if args[2] == 'set-button' then
      table.insert(log.buttons, args[4])
    elseif args[2] == 'set-shuffle' then
      if uosc_mode == 'patched' then
        local v = tostring(args[3])
        props['user-data/medeia/uosc-shuffle'] = (v == 'yes' or v == 'true' or v == '1')
        notify('user-data/medeia/uosc-shuffle')
      end
    else
      dispatch(args[2], select(3, ...))
    end
  end
end

local function json_encode(t)
  local parts = {}
  for k, v in pairs(t) do
    local val
    if type(v) == 'boolean' then val = tostring(v)
    elseif type(v) == 'number' then val = tostring(v)
    else val = string.format('%q', tostring(v)) end
    table.insert(parts, string.format('%q', k) .. ':' .. val)
  end
  return '{' .. table.concat(parts, ',') .. '}'
end

package.preload['mp'] = function() return mp end
package.preload['mp.utils'] = function() return {format_json = json_encode} end
package.preload['mp.msg'] = function()
  return {verbose = function() end, info = function() end, warn = function() end, error = function() end}
end

if uosc_mode == 'patched' then props['user-data/medeia/uosc-shuffle'] = false end

assert(loadfile(script_path))()

function H_send(name, arg) if arg == nil then dispatch(name) else dispatch(name, arg) end end
function H_set(name, value) mp.set_property(name, value) end
function H_run_timeouts() local t = timeouts; timeouts = {}; for _, fn in ipairs(t) do fn() end end
function H_mode() return tostring(props['user-data/medeia/playback-mode']) end
function H_button() return log.buttons[#log.buttons] or 'null' end
function H_osd() return log.osd[#log.osd] or '' end
function H_commands() return table.concat(log.commands, '|') end
'''

STEP = r'''
local function step(label)
  io.write('{"label":"' .. label .. '","mode":"' .. H_mode() .. '","button":' .. H_button()
    .. ',"osd":' .. string.format('%q', H_osd()) .. '}\n')
end
'''

CYCLE = STEP + r'''
step('start')
for i = 1, 5 do H_send('medeia-playback-mode-cycle'); step('click' .. i) end
'''

EXPECTED = {
    "off": {"icon": "repeat", "active": False},
    "shuffle": {"icon": "shuffle", "active": True},
    "loop-playlist": {"icon": "repeat", "active": True},
    "loop-one": {"icon": "repeat_one", "active": True},
}
CYCLE_ORDER = ["off", "shuffle", "loop-playlist", "loop-one", "off", "shuffle"]

needs_lua = pytest.mark.skipif(not LUA, reason="lua interpreter not installed")


def run_lua(uosc_mode: str, scenario: str) -> list[dict]:
    """Run the script with the mock; the scenario prints one JSON object per step."""
    code = MOCK.replace("UOSC_MODE", json.dumps(uosc_mode)) + "\n" + scenario
    res = subprocess.run(
        [LUA, "-", str(SCRIPT)], input=code, capture_output=True, text=True, timeout=30
    )
    assert res.returncode == 0, res.stderr
    return [json.loads(line) for line in res.stdout.splitlines() if line.strip()]


def _check_cycle(steps: list[dict]) -> None:
    assert [s["label"] for s in steps] == ["start", "click1", "click2", "click3", "click4", "click5"]
    assert [s["mode"] for s in steps] == CYCLE_ORDER
    tooltips = set()
    for s in steps:
        exp = EXPECTED[s["mode"]]
        assert s["button"]["icon"] == exp["icon"], s
        assert s["button"]["active"] is exp["active"], s
        assert s["button"]["command"] == "script-message medeia-playback-mode-cycle"
        assert s["button"]["tooltip"]
        tooltips.add(s["button"]["tooltip"])
    assert len(tooltips) == 4


@needs_lua
def test_cycle_with_patched_uosc() -> None:
    _check_cycle(run_lua("patched", CYCLE))


@needs_lua
def test_cycle_falls_back_when_uosc_is_unpatched() -> None:
    steps = run_lua(
        "unpatched",
        CYCLE
        + r'''
io.write('{"label":"cmds","mode":"x","button":null,"osd":' .. string.format('%q', H_commands()) .. '}\n')
''',
    )
    _check_cycle(steps[:-1])
    cmds = steps[-1]["osd"].split("|")
    assert "playlist-shuffle" in cmds
    assert "playlist-unshuffle" in cmds


@needs_lua
def test_published_mode_reflects_actual_state_when_shuffle_does_not_activate() -> None:
    # uosc publishes its shuffle flag but ignores set-shuffle (e.g. a partially
    # overwritten patch): requesting shuffle must not report shuffle.
    steps = run_lua(
        "broken",
        STEP
        + r'''
H_set('user-data/medeia/uosc-shuffle', false)
step('start')
H_send('medeia-playback-mode-cycle'); step('click1')
H_send('medeia-playback-mode-set', 'shuffle'); step('set-shuffle')
''',
    )
    assert steps[1]["mode"] == "off"
    assert steps[1]["button"]["icon"] == "repeat"
    assert steps[1]["button"]["active"] is False
    assert steps[1]["osd"] == "Playback: normal"
    assert steps[2]["mode"] == "off"


@needs_lua
def test_external_loop_changes_update_published_mode() -> None:
    steps = run_lua(
        "patched",
        STEP
        + r'''
step('start')
H_set('loop-playlist', 'inf'); step('loop-playlist')
H_set('loop-file', 'inf'); step('loop-one')
H_set('loop-file', 'no'); H_set('loop-playlist', 'no'); step('off')
H_set('user-data/medeia/uosc-shuffle', true); step('shuffle')
H_send('medeia-playback-mode-set', 'loop-one'); step('set-loop-one')
H_send('medeia-playback-mode-set', 'off'); step('set-off')
H_run_timeouts(); step('timeouts')
''',
    )
    assert [s["mode"] for s in steps] == [
        "off", "loop-playlist", "loop-one", "off", "shuffle", "loop-one", "off", "off",
    ]
    assert steps[5]["button"]["icon"] == "repeat_one"
    assert steps[-1]["button"]["icon"] == "repeat"
