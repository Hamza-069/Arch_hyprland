#!/usr/bin/env bash

WAYBAR_CSS="$HOME/.config/waybar/style.css"
ROFI_THEME="$HOME/.config/rofi/launchers/type-1/style-5.rasi"
HYPR_LOOK="$HOME/.config/hypr/mods/Look_n_Feel.lua"
HYPR_WIN="$HOME/.config/hypr/mods/Windows_n_Workspaces.lua"
ROFI_GLASS_SH="$HOME/.config/hypr/scripts/rofi-glass.sh"

choose_property() {
  printf "border-radius\ntransparency\nblur\n" | rofi -dmenu -p "What do you want to change?" -theme-str 'window { width: 350px; }' -lines 3
}

choose_target() {
  printf "waybar\nrofi\n" | rofi -dmenu -p "Apply to:" -theme-str 'window { width: 350px; }' -lines 2
}

choose_value() {
  local presets=(
    "0px (square)"
    "5px (default)"
    "10px (rounded)"
    "Custom..."
  )
  printf "%s\n" "${presets[@]}" | rofi -dmenu -p "Select border-radius:" -theme-str 'window { width: 350px; }' -lines 4 -select "5px (default)"
}

choose_transparency() {
  local presets=(
    "100% (solid)"
    "45% (tinted glass)"
    "30% (frosted)"
    "18% (glass, default)"
    "10% (ultra clear)"
    "Custom..."
  )
  printf "%s\n" "${presets[@]}" | rofi -dmenu -p "Pill opacity (lower = clearer):" -theme-str 'window { width: 400px; }' -lines 6 -select "18% (glass, default)"
}

choose_rofi_transparency() {
  local presets=(
    "100% (solid)"
    "45% (tinted glass)"
    "30% (frosted, default)"
    "18% (glass)"
    "10% (ultra clear)"
    "Custom..."
  )
  local current p
  local select="30% (frosted, default)" found=""
  current="$("$ROFI_GLASS_SH" get 2>/dev/null || echo 30)"
  for p in "${presets[@]}"; do
    if [[ "$p" == "${current}%"* ]]; then
      select="$p"
      found=1
    fi
  done
  [ -n "$found" ] || select="Custom..."
  printf "%s\n" "${presets[@]}" | rofi -dmenu -p "Rofi opacity (lower = clearer):" -theme-str 'window { width: 400px; }' -lines 6 -select "$select"
}

choose_layer_blur() {
  local rule="$1" label="$2"
  local current="Enabled (frosted glass)"
  if [ -f "$HYPR_WIN" ] && sed -n "/name = \"$rule\"/,/^})/p" "$HYPR_WIN" | grep -q 'blur = false'; then
    current="Disabled (sharp transparency)"
  fi
  printf "Enabled (frosted glass)\nDisabled (sharp transparency)\n" | rofi -dmenu -p "$label:" -theme-str 'window { width: 350px; }' -lines 2 -select "$current"
}

input_custom() {
  local val
  val=$(printf "" | rofi -dmenu -p "Border-radius (px):" -theme-str 'window { width: 350px; }' -mesg "0 = square corners")
  [ -z "$val" ] && exit 1
  echo "$val" | grep -qE '^[0-9]+$' || {
    rofi -e "Invalid value: $val"
    exit 1
  }
  [ "$val" -gt 50 ] && {
    rofi -e "Value too large (max 50)"
    exit 1
  }
  echo "$val"
}

input_custom_percent() {
  local prompt="${1:-Pill opacity % (0-100):}"
  local hint="${2:-Lower = more transparent (18 = glass default)}"
  local val
  val=$(printf "" | rofi -dmenu -p "$prompt" -theme-str 'window { width: 350px; }' -mesg "$hint")
  [ -z "$val" ] && exit 1
  val="${val%\%}"
  echo "$val" | grep -qE '^[0-9]+$' || {
    rofi -e "Invalid value: $val"
    exit 1
  }
  [ "$val" -gt 100 ] && {
    rofi -e "Value too large (max 100)"
    exit 1
  }
  echo "$val"
}

restart_waybar() {
  pkill -x waybar 2>/dev/null
  sleep 0.2
  nohup waybar >/dev/null 2>&1 &
}

notify() {
  command -v notify-send >/dev/null 2>&1 && notify-send "$1" "$2"
}

apply_waybar() {
  local val="$1"
  [ -f "$WAYBAR_CSS" ] || return 0
  sed -i "s/border-radius: [0-9]*px;/border-radius: ${val}px;/g" "$WAYBAR_CSS"
  restart_waybar
}

apply_waybar_transparency() {
  local pct="$1"
  local a ta
  a=$(awk -v p="$pct" 'BEGIN { printf "%.2f", p / 100 }')
  # Tooltips stay readable: 27 points more opaque than the pills, capped at 100%.
  ta=$(awk -v p="$pct" 'BEGIN { t = (p + 27) / 100; if (t > 1) t = 1; printf "%.2f", t }')
  [ -f "$WAYBAR_CSS" ] || return 0
  sed -i -E \
    -e "s/(@define-color glass_pill alpha\\(@bg, )[0-9.]+\);/\1${a}\\);/" \
    -e "s/(@define-color glass_media alpha\\(@media_bg, )[0-9.]+\);/\1${a}\\);/" \
    -e "s/(@define-color glass_tooltip alpha\\(@bg, )[0-9.]+\);/\1${ta}\\);/" \
    "$WAYBAR_CSS"
  restart_waybar
}

apply_layer_blur() {
  local rule="$1" state="$2"
  [ -f "$HYPR_WIN" ] || return 0
  sed -i -E "/name = \"${rule}\"/,/^}\)?/ {
    s/^([[:space:]]*blur = )(true|false)/\1${state}/
    s/^([[:space:]]*blur_popups = )(true|false)/\1${state}/
  }" "$HYPR_WIN"
  hyprctl reload >/dev/null 2>&1 || true
}

apply_rofi() {
  local val="$1"
  [ -f "$ROFI_THEME" ] || return 0
  sed -i -E "s/(border-radius:[[:space:]]*)[0-9]+px;/\1${val}px;/g" "$ROFI_THEME"
}

apply_hypr() {
  local val="$1"
  [ -f "$HYPR_LOOK" ] || return 0
  sed -i -E "s/rounding = [0-9]+/rounding = ${val}/" "$HYPR_LOOK"
  hyprctl reload >/dev/null 2>&1 || true
}

apply_all() {
  local val="$1"
  apply_waybar "$val"
  apply_rofi "$val"
  apply_hypr "$val"
}

property=$(choose_property)
[ -z "$property" ] && exit 0

case "$property" in
*border-radius* | *border*radius*)
  choice=$(choose_value)
  [ -z "$choice" ] && exit 0
  case "$choice" in
  *Custom*)
    value=$(input_custom)
    ;;
  *)
    value=$(echo "$choice" | grep -oE '^[0-9]+')
    ;;
  esac
  [ -z "$value" ] && exit 1
  apply_all "$value"
  notify "Border radius" "Set to ${value}px"
  ;;
*transparen*)
  target=$(choose_target)
  [ -z "$target" ] && exit 0
  case "$target" in
  waybar*)
    choice=$(choose_transparency)
    [ -z "$choice" ] && exit 0
    case "$choice" in
    *Custom*)
      pct=$(input_custom_percent)
      ;;
    *)
      pct=$(echo "$choice" | grep -oE '^[0-9]+')
      ;;
    esac
    [ -z "$pct" ] && exit 1
    apply_waybar_transparency "$pct"
    notify "Waybar transparency" "Pill opacity set to ${pct}%"
    ;;
  rofi*)
    choice=$(choose_rofi_transparency)
    [ -z "$choice" ] && exit 0
    case "$choice" in
    *Custom*)
      pct=$(input_custom_percent "Rofi opacity % (0-100):" "Lower = more transparent (30 = frosted default)")
      ;;
    *)
      pct=$(echo "$choice" | grep -oE '^[0-9]+')
      ;;
    esac
    [ -z "$pct" ] && exit 1
    "$ROFI_GLASS_SH" set "$pct"
    notify "Rofi transparency" "Window opacity set to ${pct}%"
    ;;
  esac
  ;;
*blur*)
  target=$(choose_target)
  [ -z "$target" ] && exit 0
  case "$target" in
  waybar*)
    choice=$(choose_layer_blur "waybar-blur" "Waybar blur")
    [ -z "$choice" ] && exit 0
    case "$choice" in
    Enabled*)
      state=true
      label="enabled"
      ;;
    Disabled*)
      state=false
      label="disabled"
      ;;
    *)
      exit 0
      ;;
    esac
    apply_layer_blur "waybar-blur" "$state"
    restart_waybar
    notify "Waybar blur" "Blur ${label}"
    ;;
  rofi*)
    choice=$(choose_layer_blur "rofi-blur" "Rofi blur")
    [ -z "$choice" ] && exit 0
    case "$choice" in
    Enabled*)
      state=true
      label="enabled"
      ;;
    Disabled*)
      state=false
      label="disabled"
      ;;
    *)
      exit 0
      ;;
    esac
    apply_layer_blur "rofi-blur" "$state"
    notify "Rofi blur" "Blur ${label}"
    ;;
  esac
  ;;
*)
  rofi -e "Not supported yet: $property"
  exit 0
  ;;
esac
