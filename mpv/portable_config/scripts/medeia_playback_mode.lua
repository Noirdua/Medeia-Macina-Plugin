-- Medeia playback-mode button for the mpv/uosc control bar.
--
-- Replaces uosc's plain shuffle toggle with a single multi-state cycle button,
-- like the repeat/shuffle toggle in phone music players:
--
--   off            -> sequential playback   (repeat icon, dimmed)
--   shuffle        -> uosc shuffle          (shuffle icon, highlighted)
--   loop-playlist  -> repeat the playlist   (repeat icon, highlighted)
--   loop-one       -> repeat the file       (repeat_one icon, highlighted)
--
-- Put `button:medeia-playback-mode` in uosc's `controls=` line to show it.
-- Clicking the button sends `script-message medeia-playback-mode-cycle`.
-- The current mode is published as `user-data/medeia/playback-mode`. It is
-- always derived from the actual state (loop-file, loop-playlist, shuffle),
-- never from the mode that was merely requested.
--
-- Shuffle normally uses uosc's own shuffle mode (state.shuffle). Medeia's uosc
-- patch mirrors it to `user-data/medeia/uosc-shuffle` and accepts
-- `script-message set-shuffle yes|no`.
--
-- Fallback: if uosc's updater ever overwrites the patched uosc/main.lua, that
-- property is never published and `set-shuffle` is ignored. In that case the
-- button falls back to mpv's built-in `playlist-shuffle` / `playlist-unshuffle`
-- and tracks shuffle locally, so it keeps working.

local mp = require('mp')
local utils = require('mp.utils')
local msg = require('mp.msg')

local BUTTON_NAME = 'medeia-playback-mode'
local SHUFFLE_PROP = 'user-data/medeia/uosc-shuffle'
local MODE_PROP = 'user-data/medeia/playback-mode'

local MODES = {
	off = {icon = 'repeat', active = false, tooltip = 'Playback: normal (click for shuffle)', osd = 'Playback: normal'},
	shuffle = {icon = 'shuffle', active = true, tooltip = 'Shuffle (click for loop playlist)', osd = 'Shuffle'},
	['loop-playlist'] = {icon = 'repeat', active = true, tooltip = 'Loop playlist (click for loop one)', osd = 'Loop playlist'},
	['loop-one'] = {icon = 'repeat_one', active = true, tooltip = 'Loop one (click for normal playback)', osd = 'Loop one'},
}

local NEXT_MODE = {
	off = 'shuffle',
	shuffle = 'loop-playlist',
	['loop-playlist'] = 'loop-one',
	['loop-one'] = 'off',
}

local function is_looping(value)
	if value == nil or value == false then return false end
	if value == true then return true end
	if type(value) == 'number' then return value ~= 0 end
	local text = tostring(value):lower()
	if text == 'no' or text == 'false' or text == '0' or text == '' then return false end
	return true
end

local function is_truthy(value)
	if value == true then return true end
	if type(value) == 'string' then
		local text = value:lower()
		return text == 'yes' or text == 'true' or text == '1'
	end
	return false
end

-- Derive the displayed mode from mpv/uosc state. Loop one wins over loop
-- playlist, which wins over shuffle, when several are enabled externally.
local function derive_mode(loop_file, loop_playlist, shuffle)
	if is_looping(loop_file) then return 'loop-one' end
	if is_looping(loop_playlist) then return 'loop-playlist' end
	if is_truthy(shuffle) then return 'shuffle' end
	return 'off'
end

local current_mode = nil
local initialized = false
-- While the button itself is applying a mode, intermediate property changes
-- must not flash their own OSD messages; the click shows the final mode once.
local quiet_until = 0

-- Shuffle source -----------------------------------------------------------
-- Medeia's patched uosc publishes SHUFFLE_PROP as soon as it loads. If the
-- property is missing when shuffle has to change (e.g. uosc's updater replaced
-- main.lua), fall back to mpv's playlist-shuffle / playlist-unshuffle and track
-- the shuffle state locally.
local uosc_shuffle_available = mp.get_property_native(SHUFFLE_PROP) ~= nil
local fallback_shuffle = false
local fallback_count = nil -- playlist length when the fallback shuffle was applied

local function playlist_count()
	return #(mp.get_property_native('playlist') or {})
end

local function read_shuffle()
	local value = mp.get_property_native(SHUFFLE_PROP)
	if value ~= nil then
		uosc_shuffle_available = true
		return is_truthy(value)
	end
	if uosc_shuffle_available then
		-- uosc published it before but it is gone now; treat as off.
		return false
	end
	return fallback_shuffle
end

local function read_mode()
	return derive_mode(
		mp.get_property_native('loop-file'),
		mp.get_property_native('loop-playlist'),
		read_shuffle()
	)
end

local function set_shuffle(enabled)
	if mp.get_property_native(SHUFFLE_PROP) ~= nil then
		uosc_shuffle_available = true
	end
	if uosc_shuffle_available then
		-- uosc's shuffle is internal state; Medeia's uosc patch adds an absolute setter.
		mp.commandv('script-message', 'set-shuffle', enabled and 'yes' or 'no')
		return
	end
	-- Property not published (yet): ask uosc anyway in case it is patched but
	-- has not published, then check whether it answered.
	mp.commandv('script-message', 'set-shuffle', enabled and 'yes' or 'no')
	if mp.get_property_native(SHUFFLE_PROP) ~= nil then
		uosc_shuffle_available = true
		return
	end
	-- Fallback: unpatched uosc.
	if enabled then
		if not fallback_shuffle then
			fallback_count = playlist_count()
			mp.command('playlist-shuffle')
			fallback_shuffle = true
		end
	elseif fallback_shuffle then
		mp.command('playlist-unshuffle')
		fallback_shuffle = false
		fallback_count = nil
	end
end

-- Button / published state ---------------------------------------------------

local function push_button(mode)
	local info = MODES[mode] or MODES.off
	local payload = utils.format_json({
		icon = info.icon,
		active = info.active,
		tooltip = info.tooltip,
		command = 'script-message medeia-playback-mode-cycle',
	})
	-- Broadcast: the bundled uosc.lua shim can occupy the script name 'uosc'
	-- (the real uosc then loads as 'uosc2'), so broadcast to every script.
	mp.commandv('script-message', 'set-button', BUTTON_NAME, payload)
end

-- Re-read the actual state and publish it. Returns the actual mode.
local function refresh(announce)
	local mode = read_mode()
	local changed = mode ~= current_mode
	current_mode = mode
	mp.set_property(MODE_PROP, mode)
	push_button(mode)
	if announce and changed and initialized and mp.get_time() >= quiet_until then
		mp.osd_message(MODES[mode].osd)
	end
	initialized = true
	return mode
end

local function apply_mode(mode)
	if mode == 'shuffle' then
		mp.set_property('loop-file', 'no')
		mp.set_property('loop-playlist', 'no')
		set_shuffle(true)
	elseif mode == 'loop-playlist' then
		set_shuffle(false)
		mp.set_property('loop-file', 'no')
		mp.set_property('loop-playlist', 'inf')
	elseif mode == 'loop-one' then
		set_shuffle(false)
		mp.set_property('loop-playlist', 'no')
		mp.set_property('loop-file', 'inf')
	else
		set_shuffle(false)
		mp.set_property('loop-playlist', 'no')
		mp.set_property('loop-file', 'no')
	end
end

-- Apply a requested mode, then publish whatever state actually resulted.
local function request_mode(mode, announce_always)
	quiet_until = mp.get_time() + 0.3
	apply_mode(mode)
	local actual = read_mode()
	local previous = current_mode
	refresh(false)
	if announce_always or actual ~= previous then
		mp.osd_message(MODES[actual].osd)
	end
	msg.verbose('playback mode requested ' .. tostring(mode) .. ', actual ' .. actual)
	return actual
end

local function cycle()
	local mode = read_mode()
	request_mode(NEXT_MODE[mode] or 'off', true)
end

mp.register_script_message('medeia-playback-mode-cycle', cycle)
mp.register_script_message('medeia-playback-mode-set', function(mode)
	if MODES[mode] then
		request_mode(mode, false)
	end
end)
-- uosc asks nothing of us, but re-push when it announces itself or reloads.
mp.register_script_message('uosc-version', function()
	mp.add_timeout(0.05, function() push_button(read_mode()) end)
end)

mp.observe_property('loop-file', 'native', function() refresh(true) end)
mp.observe_property('loop-playlist', 'native', function() refresh(true) end)
mp.observe_property(SHUFFLE_PROP, 'native', function(_, value)
	if value ~= nil then uosc_shuffle_available = true end
	refresh(true)
end)
-- Fallback bookkeeping: if the playlist is replaced or manually reordered while
-- the fallback shuffle is on, stop claiming shuffle for an order we no longer own.
mp.observe_property('playlist', 'native', function(_, playlist)
	if not fallback_shuffle or uosc_shuffle_available then return end
	local names = playlist or {}
	if fallback_count and #names ~= fallback_count then
		fallback_shuffle = false
		fallback_count = nil
		refresh(true)
	end
end)

-- uosc registers its set-button handler after broadcasting uosc-version, and
-- script load order is not guaranteed, so re-send the button a few times.
for _, delay in ipairs({0.1, 0.3, 0.8, 1.5, 3.0}) do
	mp.add_timeout(delay, function() push_button(read_mode()) end)
end
