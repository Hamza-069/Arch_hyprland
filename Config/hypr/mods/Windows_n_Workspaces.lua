--------------------------------
---- WINDOWS AND WORKSPACES ----
--------------------------------

-- See https://wiki.hypr.land/Configuring/Basics/Window-Rules/
-- and https://wiki.hypr.land/Configuring/Basics/Workspace-Rules/

-- Example window rules that are useful

local suppressMaximizeRule = hl.window_rule({
	-- Ignore maximize requests from all apps. You'll probably like this.
	name = "suppress-maximize-events",
	match = { class = ".*" },

	suppress_event = "maximize",
})
-- suppressMaximizeRule:set_enabled(false)

hl.window_rule({
	-- Fix some dragging issues with XWayland
	name = "fix-xwayland-drags",
	match = {
		class = "^$",
		title = "^$",
		xwayland = true,
		float = true,
		fullscreen = false,
		pin = false,
	},

	no_focus = true,
})

-- Layer rules also return a handle.
-- local overlayLayerRule = hl.layer_rule({
--     name  = "no-anim-overlay",
--     match = { namespace = "^my-overlay$" },
--     no_anim = true,
-- })
-- overlayLayerRule:set_enabled(false)

-- Hyprland-run windowrule
hl.window_rule({
	name = "move-hyprland-run",
	match = { class = "hyprland-run" },

	move = "20 monitor_h-120",
	float = true,
})

--Make some app FLOAT
hl.window_rule({ match = { class = "^Sxiv$" }, float = true, center = true })
hl.window_rule({ match = { title = "^Save File$" }, float = true, center = true })
hl.window_rule({ match = { class = "^blueman-manager$" }, float = true, center = true })
hl.window_rule({ match = { class = "^org\\.freedesktop\\.impl\\.portal\\.desktop\\.kde$" }, opacity = "1.0 override" })

hl.window_rule({
	name = "float-pavucontrol",
	match = { class = "^org\\.pulseaudio\\.pavucontrol$" },
	float = true,
	center = true,
	size = "600 400",
	opacity = "1.0 override",
})

hl.window_rule({
	name = "float-spotify",
	match = { class = "^Spotify$" },
	float = true,
	size = "1115 600",
	center = true,
	opacity = "1.0 override",
})

--This is for Picture-in-Picture
hl.window_rule({
	name = "Picture-in-Picture",
	match = { title = "Picture-in-Picture" },
	float = true,
	size = "monitor_w / 2.5, monitor_h / 2.5", -- screensize/2.5
	pin = true,
	opacity = "1.0 override",
	move = "4 35",
})

hl.window_rule({
	name = "browser-sign",
	match = { title = "Sign in - Google Accounts — Zen Browser" },
	float = true,
	size = "485 60",
	center = true,
	opacity = "1.0 override",
})
hl.window_rule({
	match = { class = "^org\\.kde\\.kcolorchooser$", title = "Select Color — KColorChooser" },
	move = "813 33",
	opacity = "1.0 override",
})

hl.window_rule({ match = { class = "^gimp$" }, opacity = "1.0 override" })

hl.window_rule({
	name = "fix-xwayland-drags",
	match = {
		class = "^$",
		title = "^$",
		xwayland = true,
		float = true,
		fullscreen = false,
		pin = false,
	},
	no_focus = true,
})

hl.window_rule({
	name = "move-hyprland-run",
	match = {
		class = "hyprland-run",
	},
	move = "20 monitor_h-120",
	float = true,
})

hl.window_rule({
	name = "kando",
	match = {
		class = "menu.kando.Kando",
		title = "Kando Menu",
	},
	no_blur = true,
	opaque = true,
	move = { 0, 0 },
	rounding = 0,
	size = { "100%", "100%" },
	border_size = 0,
	no_anim = true,
	float = true,
	pin = true,
})

hl.layer_rule({
	match = { namespace = "swaync-control-center" },
	blur = true,
	ignore_alpha = 0.5,
})

hl.layer_rule({
	match = { namespace = "swaync-notification-window" },
	blur = true,
	ignore_alpha = 0.5,
})

-- Frosted glass for Waybar: blur behind translucent bar/module surfaces and
-- tooltips. ignore_alpha = 0.0 keeps fully transparent pixels unblurred.
hl.layer_rule({
	name = "waybar-blur",
	match = { namespace = "^waybar$" },
	blur = true,
	blur_popups = true,
	ignore_alpha = 0.0,
})

-- Frosted glass for Rofi (launcher, dmenu, wallpaper picker, powermenu).
-- Transparency comes from ~/.config/rofi/glass.rasi; Hyprland does the blur.
hl.layer_rule({
	name = "rofi-blur",
	match = { namespace = "^rofi$" },
	blur = true,
	ignore_alpha = 0.0,
})
