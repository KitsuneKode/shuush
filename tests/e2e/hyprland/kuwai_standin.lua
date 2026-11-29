-- A stand-in for kuwai's bind registry, loaded into the private Hyprland only (`hyprctl eval
-- 'dofile(...)'`): kuwai.palette() lists a few binds the way kuwai's own does, kuwai.run(id)
-- runs one. Each leaves a mark in MARKS_DIR (the harness fills it in), or does what kuwai's bind does, so a voice command
-- can be seen to run the same function as the key.
local marks = "MARKS_DIR"
local function mark(name)
	return function()
		local f = io.open(marks .. "/" .. name, "a")
		if f then
			f:write("1\n")
			f:close()
		end
	end
end
local binds = {
	{ group = "Windows", text = "Fullscreen", act = function() hl.dispatch(hl.dsp.window.fullscreen({ mode = "fullscreen" })) end },
	{ group = "Workspaces", text = "Move window to workspace 4", act = function() hl.dispatch(hl.dsp.window.move({ workspace = 4 })) end },
	{ group = "Shell", text = "Next wallpaper", act = mark("next-wallpaper") },
	{ group = "Windows", text = "Quit Hyprland", act = mark("quit") },
	{ group = "Hardware|Audio", text = "Volume up", act = mark("volume-up") },
	{ group = "Screens", text = "Next screen", act = mark("next-screen") },
}
kuwai = kuwai or {}
function kuwai.palette()
	local out = {}
	for i, b in ipairs(binds) do
		out[#out + 1] = ('{"id":"b%d","kind":"bind","group":"%s","text":"%s","keys":"SUPER + %d"}'):format(i, b.group, b.text, i)
	end
	return "[" .. table.concat(out, ",") .. "]"
end
function kuwai.run(id)
	local n = tonumber(tostring(id):match("^b(%d+)$"))
	if n and binds[n] then
		binds[n].act()
	end
	return hl.dsp.no_op()
end
