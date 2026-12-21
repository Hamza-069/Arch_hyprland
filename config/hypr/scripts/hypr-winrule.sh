#!/usr/bin/env bash
#
# hypr-winrule.sh — click a window with your cursor, then change its
# Hyprland properties from a rofi menu.
#
# Requirements: hyprctl, rofi, jq, slurp (Wayland)
# Optional:     notify-send
#
# How it works:
#   1. slurp -p: one left-click selects the window under the cursor
#      (on the active/special workspace of the monitor you clicked).
#   2. rofi -dmenu: pick a property or action.
#   3. hyprctl dispatch: apply it live to that window by address:
#        - dynamic props  -> hl.dsp.window.set_prop()
#        - window actions -> hl.dsp.window.{float,fullscreen,pin,...}()
#
# Notes:
#   * Changes are runtime-only and reset on `hyprctl reload` / logout.
#   * Window rules reference:
#     https://wiki.hypr.land/configuring/core/rules/window-rules/
#
set -uo pipefail

HYPRCTL="${HYPRCTL:-hyprctl}"
ROFI="${ROFI:-rofi}"
JQ="${JQ:-jq}"
SLURP="${SLURP:-slurp}"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
have() { command -v "$1" >/dev/null 2>&1; }

notify() {
  local msg="$1"
  if have notify-send; then
    notify-send -t 2500 -a hypr-winrule "Window rules" "$msg" 2>/dev/null || true
  fi
  printf '[hypr-winrule] %s\n' "$msg"
}

die() {
  printf '[hypr-winrule] %s\n' "$*" >&2
  exit 1
}

# Escape text for a Lua double-quoted string.
lua_escape() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

# Escape text for rofi -mesg (Pango markup).
pango_escape() {
  printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

# Run a dispatcher table; hyprctl dispatch wraps it in hl.dispatch().
run_dispatch() {
  local expr="$1" out rc
  out=$("$HYPRCTL" dispatch "$expr" 2>&1)
  rc=$?
  if [ "$rc" -ne 0 ] || [ "$out" != "ok" ]; then
    notify "Hyprland: ${out:-dispatch failed (exit $rc)}"
    return 1
  fi
  return 0
}

# Set a dynamic window prop (opacity, rounding, border_color, no_blur, ...).
set_prop() {
  local prop="$1" value="$2" esc
  esc=$(lua_escape "$value")
  run_dispatch "hl.dsp.window.set_prop({ prop = \"$prop\", value = \"$esc\", window = \"address:$ADDR\" })"
}

# Run a hl.dsp.window.* dispatcher on the selected window.
window_action() {
  local name="$1" params="${2:-}"
  if [ -n "$params" ]; then
    run_dispatch "hl.dsp.window.$name({ window = \"address:$ADDR\", $params })"
  else
    run_dispatch "hl.dsp.window.$name({ window = \"address:$ADDR\" })"
  fi
}

# Query a dynamic prop via hyprctl getprop. Returns raw string (or empty).
get_prop() {
  local prop="$1" raw
  raw=$("$HYPRCTL" getprop "address:$ADDR" "$prop" 2>/dev/null) || return 1
  # Strip common "prop: value" / trailing noise; keep the value part.
  printf '%s' "$raw" | sed -e 's/^[^:]*:[[:space:]]*//' -e 's/[[:space:]]*$//'
}

# True/false helper from getprop (handles 1/0, true/false, on/off, yes/no).
prop_is_true() {
  local v
  v=$(get_prop "$1" 2>/dev/null | tr '[:upper:]' '[:lower:]')
  case "$v" in
  1 | true | on | yes) return 0 ;;
  *) return 1 ;;
  esac
}

# Human status for a boolean prop. For "no_*" props, invert the label so
# the menu shows the *feature* state (Blur: on means no_blur=false).
prop_status() {
  local prop="$1" invert="${2:-0}"
  if prop_is_true "$prop"; then
    if [ "$invert" = 1 ]; then echo "off"; else echo "on"; fi
  else
    if [ "$invert" = 1 ]; then echo "on"; else echo "off"; fi
  fi
}

rofi_menu() { # prompt, message
  "$ROFI" -dmenu -i -no-custom -p "$1" -mesg "$2"
}

rofi_ask() { # prompt
  printf '' | "$ROFI" -dmenu -p "$1"
}

# ---------------------------------------------------------------------------
# Dependency check
# ---------------------------------------------------------------------------
have "$HYPRCTL" || die "hyprctl not found (is Hyprland running?)"
have "$ROFI" || die "rofi not found"
have "$JQ" || die "jq not found"
have "$SLURP" || die "slurp not found (install slurp for click-to-select)"
"$HYPRCTL" clients -j >/dev/null 2>&1 || die "cannot talk to Hyprland via hyprctl"

# ---------------------------------------------------------------------------
# 1. Select a window by clicking it
# ---------------------------------------------------------------------------
# -p selects a single pixel. -b dims the screen slightly so you can tell
# selection mode is active. -f prints global X Y.
POINT=$("$SLURP" -p -b 00000022 -f '%x %y')
[ -z "$POINT" ] && exit 0
read -r CX CY <<<"$POINT"

if ! [[ "$CX" =~ ^-?[0-9]+(\.[0-9]+)?$ && "$CY" =~ ^-?[0-9]+(\.[0-9]+)?$ ]]; then
  die "could not parse click coordinates from slurp: $POINT"
fi

# Find the window under the click: same monitor, active or visible special
# workspace (or pinned), containing the point. Prefer fullscreen, then
# special workspace, then floating, then most recently focused, then smallest.
WIN_TSV=$("$JQ" -n -r \
  --slurpfile CL <("$HYPRCTL" clients -j) \
  --slurpfile MO <("$HYPRCTL" monitors -j) \
  --argjson cx "$CX" --argjson cy "$CY" '
    ($CL[0]) as $clients
    | ($MO[0]) as $mons
    | ([ $mons[]
         | select(.x <= $cx and $cx < (.x + .width)
                  and .y <= $cy and $cy < (.y + .height)) ] | .[0]) as $mon
    | if $mon == null then empty else
        (($mon.specialWorkspace.id // 0)) as $sws
        | [ $clients[]
            | select(.mapped == true and .hidden != true)
            | select(.monitor == $mon.id)
            | select(.at[0] <= $cx and $cx < (.at[0] + .size[0])
                 and .at[1] <= $cy and $cy < (.at[1] + .size[1]))
            | select(.workspace.id == $mon.activeWorkspace.id
                 or .pinned == true
                 or ($sws != 0 and .workspace.id == $sws))
          ]
        | sort_by([
            (if ((.fullscreen // 0) > 0) then 0 else 1 end),
            (if ($sws != 0 and .workspace.id == $sws) then 0 else 1 end),
            (if .floating == true then 0 else 1 end),
            (.focusHistoryID // 999999),
            (.size[0] * .size[1])
          ])
        | .[0] // empty
        | [ .address,
            (.class // "?"),
            ((.title // "?") | gsub("[\t\r\n]+"; " ")),
            (.workspace.name // (.workspace.id | tostring))
          ] | @tsv
      end
')

if [ -z "$WIN_TSV" ]; then
  notify "No window under the cursor."
  exit 0
fi

IFS=$'\t' read -r ADDR CLASS TITLE WSNAME <<<"$WIN_TSV"
[[ "$ADDR" =~ ^0x[0-9a-fA-F]+$ ]] || die "unexpected window address: $ADDR"
[ -n "$CLASS" ] || CLASS="?"
[ -n "$TITLE" ] || TITLE="?"

# ---------------------------------------------------------------------------
# Window state helpers
# ---------------------------------------------------------------------------
FLOATING=false
FULLSCREEN=false
PINNED=false
WSNAME=""
TITLE="?"

refresh_state() {
  local line
  line=$("$HYPRCTL" clients -j | "$JQ" -r --arg a "$ADDR" '
        first(.[] | select(.address == $a)) // empty
        | [ (if .floating then "true" else "false" end),
            (if ((.fullscreen // 0) > 0) then "true" else "false" end),
            (if .pinned then "true" else "false" end),
            (.workspace.name // (.workspace.id | tostring)),
            ((.title // "?") | gsub("[\t\r\n]+"; " "))
          ] | @tsv')
  [ -z "$line" ] && return 1
  IFS=$'\t' read -r FLOATING FULLSCREEN PINNED WSNAME TITLE <<<"$line"
  return 0
}

refresh_state || {
  notify "That window is gone."; exit 0
}

# ---------------------------------------------------------------------------
# 2. Rofi menu loop
# ---------------------------------------------------------------------------
while true; do
  refresh_state || {
    notify "That window is gone."; exit 0
  }

  float_txt=$([ "$FLOATING" = true ] && echo floating || echo tiled)
  fs_txt=$([ "$FULLSCREEN" = true ] && echo on || echo off)
  pin_txt=$([ "$PINNED" = true ] && echo on || echo off)

  # Dynamic prop statuses (invert "no_*" so the label matches the feature)
  decorate_txt=$(prop_status decorate)
  blur_txt=$(prop_status no_blur 1)
  shadow_txt=$(prop_status no_shadow 1)
  anim_txt=$(prop_status no_anim 1)
  aspect_txt=$(prop_status keep_aspect_ratio)
  opaque_txt=$(prop_status opaque)
  dim_around_txt=$(prop_status dim_around)
  nearest_txt=$(prop_status nearest_neighbor)
  xray_txt=$(prop_status xray)
  noshare_txt=$(prop_status no_screen_share)
  nofocus_txt=$(prop_status no_focus)
  immediate_txt=$(prop_status immediate)

  msg="ws $(pango_escape "$WSNAME") · $(pango_escape "$TITLE")"

  CHOICE=$(printf '%s\n' \
    "Toggle float  [now: $float_txt]" \
    "Toggle fullscreen  [now: $fs_txt]" \
    "Toggle pin  [now: $pin_txt]" \
    "Toggle decorations  [now: $decorate_txt]" \
    "Toggle blur  [now: $blur_txt]" \
    "Toggle shadows  [now: $shadow_txt]" \
    "Toggle animations  [now: $anim_txt]" \
    "Toggle keep aspect ratio  [now: $aspect_txt]" \
    "Toggle opaque  [now: $opaque_txt]" \
    "Toggle dim around  [now: $dim_around_txt]" \
    "Toggle nearest neighbor  [now: $nearest_txt]" \
    "Toggle xray blur  [now: $xray_txt]" \
    "Toggle no screen share  [now: $noshare_txt]" \
    "Toggle no focus  [now: $nofocus_txt]" \
    "Toggle immediate (tearing)  [now: $immediate_txt]" \
    "Center window" \
    "Pseudo-tile" \
    "Move to workspace…" \
    "Move to monitor…" \
    "Opacity…" \
    "Rounding…" \
    "Border size…" \
    "Active border color…" \
    "Inactive border color…" \
    "Animation style…" \
    "Idle inhibit…" \
    "Tag…" \
    "Clear tags" \
    "Close window" \
    "Kill window" \
    "Quit menu" |
    rofi_menu "Window rules: $CLASS" "$msg")

  [ -z "$CHOICE" ] && exit 0

  case "$CHOICE" in
  "Toggle float"*)
    window_action float 'action = "toggle"' && notify "Float toggled: $CLASS"
    ;;
  "Toggle fullscreen"*)
    window_action fullscreen 'action = "toggle"' && notify "Fullscreen toggled: $CLASS"
    ;;
  "Toggle pin"*)
    if [ "$PINNED" = true ]; then
      window_action pin 'action = "toggle"' && notify "Unpinned: $CLASS"
    else
      # Pinning only works on floating windows.
      if [ "$FLOATING" != true ]; then
        window_action float 'action = "set"' || continue
      fi
      window_action pin 'action = "toggle"' && notify "Pinned (and floated): $CLASS"
    fi
    ;;
  "Toggle decorations"*)
    if prop_is_true decorate; then
      set_prop decorate false && notify "Decorations disabled"
    else
      set_prop decorate true && notify "Decorations enabled"
    fi
    ;;
  "Toggle blur"*)
    # no_blur true  => blur off
    if prop_is_true no_blur; then
      set_prop no_blur false && notify "Blur enabled"
    else
      set_prop no_blur true && notify "Blur disabled"
    fi
    ;;
  "Toggle shadows"*)
    if prop_is_true no_shadow; then
      set_prop no_shadow false && notify "Shadows enabled"
    else
      set_prop no_shadow true && notify "Shadows disabled"
    fi
    ;;
  "Toggle animations"*)
    if prop_is_true no_anim; then
      set_prop no_anim false && notify "Animations enabled"
    else
      set_prop no_anim true && notify "Animations disabled"
    fi
    ;;
  "Toggle keep aspect ratio"*)
    if prop_is_true keep_aspect_ratio; then
      set_prop keep_aspect_ratio false && notify "Keep aspect ratio disabled"
    else
      set_prop keep_aspect_ratio true && notify "Keep aspect ratio enabled"
    fi
    ;;
  "Toggle opaque"*)
    if prop_is_true opaque; then
      set_prop opaque false && notify "Opaque disabled"
    else
      set_prop opaque true && notify "Opaque enabled"
    fi
    ;;
  "Toggle dim around"*)
    if prop_is_true dim_around; then
      set_prop dim_around false && notify "Dim around disabled"
    else
      set_prop dim_around true && notify "Dim around enabled"
    fi
    ;;
  "Toggle nearest neighbor"*)
    if prop_is_true nearest_neighbor; then
      set_prop nearest_neighbor false && notify "Nearest neighbor disabled"
    else
      set_prop nearest_neighbor true && notify "Nearest neighbor enabled"
    fi
    ;;
  "Toggle xray blur"*)
    if prop_is_true xray; then
      set_prop xray false && notify "Xray blur disabled"
    else
      set_prop xray true && notify "Xray blur enabled"
    fi
    ;;
  "Toggle no screen share"*)
    if prop_is_true no_screen_share; then
      set_prop no_screen_share false && notify "Screen share unblocked"
    else
      set_prop no_screen_share true && notify "Hidden from screen share"
    fi
    ;;
  "Toggle no focus"*)
    if prop_is_true no_focus; then
      set_prop no_focus false && notify "Focus allowed"
    else
      set_prop no_focus true && notify "Focus disabled"
    fi
    ;;
  "Toggle immediate"*)
    if prop_is_true immediate; then
      set_prop immediate false && notify "Immediate (tearing) disabled"
    else
      set_prop immediate true && notify "Immediate (tearing) enabled"
    fi
    ;;
  "Center window")
    window_action center && notify "Centered: $CLASS"
    ;;
  "Pseudo-tile")
    window_action pseudo && notify "Pseudo-tiled: $CLASS"
    ;;
  "Move to workspace…")
    VAL=$(rofi_ask "Move to workspace (id or name)")
    [ -z "$VAL" ] && continue
    run_dispatch "hl.dsp.window.move({ window = \"address:$ADDR\", workspace = \"$(lua_escape "$VAL")\" })" &&
      notify "Moved to workspace $VAL"
    ;;
  "Move to monitor…")
    VAL=$(rofi_ask "Move to monitor (name or id)")
    [ -z "$VAL" ] && continue
    run_dispatch "hl.dsp.window.move({ window = \"address:$ADDR\", monitor = \"$(lua_escape "$VAL")\" })" &&
      notify "Moved to monitor $VAL"
    ;;
  "Opacity…")
    VAL=$(rofi_ask "Opacity (e.g. 0.9 or 0.9 override 0.8 override)")
    [ -z "$VAL" ] && continue
    set_prop opacity "$VAL" && notify "Opacity set to $VAL"
    ;;
  "Rounding…")
    VAL=$(rofi_ask "Rounding in px (integer)")
    [ -z "$VAL" ] && continue
    [[ "$VAL" =~ ^[0-9]+$ ]] || {
      notify "Rounding must be a whole number"; continue
    }
    set_prop rounding "$VAL" && notify "Rounding set to ${VAL}px"
    ;;
  "Border size…")
    VAL=$(rofi_ask "Border size in px (integer)")
    [ -z "$VAL" ] && continue
    [[ "$VAL" =~ ^[0-9]+$ ]] || {
      notify "Border size must be a whole number"; continue
    }
    set_prop border_size "$VAL" && notify "Border size set to ${VAL}px"
    ;;
  "Active border color…")
    VAL=$(rofi_ask "Active border color (e.g. rgb(ff0000) or rgba(ff0000ee))")
    [ -z "$VAL" ] && continue
    set_prop active_border_color "$VAL" && notify "Active border color set"
    ;;
  "Inactive border color…")
    VAL=$(rofi_ask "Inactive border color (e.g. rgb(555555))")
    [ -z "$VAL" ] && continue
    set_prop inactive_border_color "$VAL" && notify "Inactive border color set"
    ;;
  "Animation style…")
    VAL=$(rofi_ask "Animation style (e.g. popin, slide, gnomed, or empty to unset)")
    [ -z "$VAL" ] && continue
    set_prop animation "$VAL" && notify "Animation style set to $VAL"
    ;;
  "Idle inhibit…")
    VAL=$(printf '%s\n' none always focus fullscreen | rofi_menu "Idle inhibit mode" "none = allow idle")
    [ -z "$VAL" ] && continue
    set_prop idle_inhibit "$VAL" && notify "Idle inhibit: $VAL"
    ;;
  "Tag…")
    VAL=$(rofi_ask "Tag (+add / -remove / toggle name)")
    [ -z "$VAL" ] && continue
    window_action tag "tag = \"$(lua_escape "$VAL")\"" && notify "Tag: $VAL"
    ;;
  "Clear tags")
    window_action clear_tags && notify "Tags cleared"
    ;;
  "Close window")
    window_action close && notify "Closed: $CLASS"
    exit 0
    ;;
  "Kill window")
    # Force-kill via hyprctl kill if available, else close
    if run_dispatch "hl.dsp.window.kill({ window = \"address:$ADDR\" })" 2>/dev/null; then
      notify "Killed: $CLASS"
    else
      # Fallback: older / alternate name
      "$HYPRCTL" dispatch "killwindow address:$ADDR" 2>/dev/null &&
        notify "Killed: $CLASS" ||
        notify "Kill failed"
    fi
    exit 0
    ;;
  "Quit menu" | *)
    exit 0
    ;;
  esac
done
