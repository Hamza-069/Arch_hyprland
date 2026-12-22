#!/bin/bash
set -euo pipefail

LOG_FILE="/tmp/arch_hyprland_install.log"

ALL_STEPS=false
LIST_ONLY=false

# Package Lists
OFFICIAL_PACKAGES=(
  gnome-keyring rofi swaync nwg-look pavucontrol blueman
  ttf-nerd-fonts-symbols-common ttf-nerd-fonts-symbols-mono
  ttf-jetbrains-mono ttf-dejavu noto-fonts-emoji noto-fonts-cjk noto-fonts-extra
  ttf-fira-code ttf-sourcecodepro-nerd adw-gtk-theme ffmpeg 7zip jq poppler
  fd ripgrep fzf zoxide resvg imagemagick breeze breeze-icons qt6ct
  brightnessctl easyeffects git base-devel hyprpaper hyprlock hypridle
  hyprpolkitagent python-pip polkit-kde-agent python
  pyright lua-language-server ncdu impala gvfs gvfs-mtp gvfs-gphoto2
  gvfs-smb hyprshot hyprpicker neovim lsp-plugins lazygit luarocks lua51
  plasma-workspace kde-cli-tools btop eza imv tesseract tesseract-data-eng
  grim slurp rofi-emoji wtype fastfetch bat bluetui cmatrix calf
  mda.lv2 zam-plugins-lv2 x42-plugins-lv2 kio-admin kcolorchooser
  github-cli yazi mpv audacity opencode wf-recorder
)

AUR_PACKAGES=(
  ttf-jetbrains-mono-nerd clipvault tree-sitter-cli qrc waybar-git localsend-bin
  rofi-calc peaclock spotify spotify-adblock
)

STEPS=(
  official
  yay
  aur
  spotify
  powerkey
  defaults
)

declare -A STEP_DESC=(
  [official]="Official repo packages"
  [yay]="yay AUR helper"
  [aur]="AUR packages"
  [spotify]="spotify-adblock from source"
  [powerkey]="Power key handling"
  [defaults]="Default applications"
)

declare -A CHOSEN=()
SELECTED_STEPS=()
MENU_MESSAGE=""

if [[ -t 1 ]]; then
  BOLD=$'\e[1m'
  DIM=$'\e[2m'
  RESET=$'\e[0m'
  RED=$'\e[31m'
  GREEN=$'\e[32m'
  YELLOW=$'\e[33m'
  CYAN=$'\e[36m'
  REVERSE=$'\e[7m'
else
  BOLD=''
  DIM=''
  RESET=''
  RED=''
  GREEN=''
  YELLOW=''
  CYAN=''
  REVERSE=''
fi

log() {
  local level="$1"
  shift
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] [$level] $*" | tee -a "$LOG_FILE"
}

info() { log "INFO" "$@"; }
warn() { log "WARN" "$@"; }
error() { log "ERROR" "$@"; }

usage() {
  cat <<EOF
Usage: $0 [OPTIONS]
  Install Arch Hyprland packages and apply system tweaks

Options:
  --all             Run all steps without the interactive checklist
  --list            List steps and their status, then exit
  -h, --help        Show this help

Checklist controls:
  up/down, k/j      Move
  space, enter      Toggle selection / confirm selection
  a / n             Select all / none
  q / esc           Quit without changes

Examples:
  $0                # Pick steps from the checklist and run them
  $0 --all          # Run every step non-interactively
EOF
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case $1 in
    --all)
      ALL_STEPS=true
      ;;
    --list)
      LIST_ONLY=true
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      error "Unknown option: $1"
      usage
      exit 1
      ;;
    esac
    shift
  done
}

STATUS_WIDTH=20

format_status() {
  local color="$1"
  local text="$2"
  printf '%s%*s%s' "$color" "$STATUS_WIDTH" "$text" "$RESET"
}

count_installed() {
  local count
  count=$(pacman -Qq "$@" 2>/dev/null | wc -l) || true
  printf '%s' "$count"
}

step_status() {
  local name="$1"
  local total count

  case "$name" in
  official)
    total=${#OFFICIAL_PACKAGES[@]}
    count=$(count_installed "${OFFICIAL_PACKAGES[@]}")
    if ((count == total)); then
      format_status "$GREEN" "$count/$total installed"
    else
      format_status "$YELLOW" "$count/$total installed"
    fi
    ;;
  yay)
    if command -v yay &>/dev/null; then
      format_status "$GREEN" "installed"
    else
      format_status "$YELLOW" "not installed"
    fi
    ;;
  aur)
    total=${#AUR_PACKAGES[@]}
    count=$(count_installed "${AUR_PACKAGES[@]}")
    if ((count == total)); then
      format_status "$GREEN" "$count/$total installed"
    elif ((count > 0)); then
      format_status "$YELLOW" "$count/$total installed"
    else
      format_status "$DIM" "$count/$total installed"
    fi
    ;;
  spotify)
    if [[ -e /usr/local/lib/spotify-adblock.so ]]; then
      format_status "$GREEN" "installed"
    else
      format_status "$DIM" "not built"
    fi
    ;;
  powerkey)
    if grep -q '^HandlePowerKey=ignore' /etc/systemd/logind.conf 2>/dev/null; then
      format_status "$GREEN" "configured"
    else
      format_status "$DIM" "not configured"
    fi
    ;;
  defaults)
    format_status "$DIM" "user"
    ;;
  esac
}

list_steps() {
  local name

  printf '%-12s %-30s %*s\n' "STEP" "DESCRIPTION" "$STATUS_WIDTH" "STATUS"
  for name in "${STEPS[@]}"; do
    printf '%-12s %-30s %s\n' "$name" "${STEP_DESC[$name]}" "$(step_status "$name")"
  done
}

# --- TUI -------------------------------------------------------------------

tui_active=false

cleanup_tui() {
  if [[ "$tui_active" == true ]]; then
    tui_active=false
    printf '\e[?25h\e[?1049l'
  fi
}

trap cleanup_tui EXIT

read_key() {
  local key rest

  IFS= read -rsn1 key || return 1

  if [[ "$key" == $'\e' ]]; then
    if IFS= read -rsn1 -t 0.05 rest; then
      if [[ "$rest" == '[' || "$rest" == 'O' ]]; then
        IFS= read -rsn1 -t 0.05 rest || true
        case "$rest" in
        A) printf 'up' ;;
        B) printf 'down' ;;
        H) printf 'home' ;;
        F) printf 'end' ;;
        *) printf 'other' ;;
        esac
        return 0
      fi
    fi
    printf 'esc'
    return 0
  fi

  case "$key" in
  ' ') printf 'space' ;;
  $'\n' | '') printf 'enter' ;;
  k | K) printf 'up' ;;
  j | J) printf 'down' ;;
  a | A) printf 'all' ;;
  n | N) printf 'none' ;;
  q | Q) printf 'quit' ;;
  *) printf '%s' "$key" ;;
  esac
}

draw_menu() {
  local cursor="$1"
  local width
  width=$(tput cols 2>/dev/null || echo 80)
  [[ "$width" =~ ^[0-9]+$ ]] || width=80
  ((width < 60)) && width=60

  local desc_width=$((width - 48))
  ((desc_width < 16)) && desc_width=16

  local total=${#STEPS[@]}
  local selected=0
  local i name desc status pointer box

  for name in "${STEPS[@]}"; do
    if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
      selected=$((selected + 1))
    fi
  done

  printf '\e[H'
  printf '\e[K\n'
  printf '\e[K  %s\n' "${BOLD}${CYAN}Arch Hyprland · Installer${RESET}"
  printf '\e[K  %s\n' "${DIM}System update first · Hyprland reload at the end${RESET}"
  printf '\e[K  %s\n' "${DIM}Log: $LOG_FILE${RESET}"
  printf '\e[K\n'

  for i in "${!STEPS[@]}"; do
    name="${STEPS[$i]}"
    desc="${STEP_DESC[$name]}"
    status="$(step_status "$name")"

    if ((i == cursor)); then
      pointer="${CYAN}▸${RESET}"
    else
      pointer=" "
    fi

    if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
      box="${GREEN}[x]${RESET}"
    else
      box="${DIM}[ ]${RESET}"
    fi

    printf '\e[K %s %s %-12s %-*s %s\n' "$pointer" "$box" "$name" "$desc_width" "$desc" "$status"
  done

  printf '\e[K\n'

  local action="Confirm selection — run $selected step(s)"
  if ((cursor == total)); then
    printf '\e[K  %s\n' "${REVERSE}${BOLD}  $action  ${RESET}"
  else
    printf '\e[K  %s\n' "${GREEN}[ $action ]${RESET}"
  fi

  printf '\e[K\n'
  if [[ -n "$MENU_MESSAGE" ]]; then
    printf '\e[K  %s\n' "${YELLOW}$MENU_MESSAGE${RESET}"
  else
    printf '\e[K\n'
  fi
  if ((cursor == total)); then
    printf '\e[K  %s\n' "${DIM}up/down move · enter/space confirm · a all · n none · q quit${RESET}"
  else
    printf '\e[K  %s\n' "${DIM}up/down move · enter/space toggle · a all · n none · q quit${RESET}"
  fi
  printf '\e[K  %s\n' "${BOLD}$selected${RESET} of ${BOLD}$total${RESET} selected"
  printf '\e[J'
}

tui_select() {
  local key cursor=0 total=${#STEPS[@]} name

  CHOSEN=()
  for name in "${STEPS[@]}"; do
    CHOSEN[$name]=0
  done
  MENU_MESSAGE=""

  tui_active=true
  printf '\e[?1049h\e[?25l'
  trap 'cleanup_tui; exit 130' INT TERM

  while true; do
    draw_menu "$cursor"

    if ! key=$(read_key); then
      cleanup_tui
      trap - INT TERM
      error "Input closed before a selection was made"
      return 1
    fi

    MENU_MESSAGE=""

    case "$key" in
    up)
      if ((cursor > 0)); then
        cursor=$((cursor - 1))
      fi
      ;;
    down)
      if ((cursor < total)); then
        cursor=$((cursor + 1))
      fi
      ;;
    space | enter)
      if ((cursor == total)); then
        local selected=0
        for name in "${STEPS[@]}"; do
          if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
            selected=$((selected + 1))
          fi
        done
        if ((selected == 0)); then
          MENU_MESSAGE="Nothing selected — toggle at least one step first."
          continue
        fi
        break
      fi

      name="${STEPS[$cursor]}"
      if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
        CHOSEN[$name]=0
      else
        CHOSEN[$name]=1
      fi
      ;;
    all)
      for name in "${STEPS[@]}"; do
        CHOSEN[$name]=1
      done
      ;;
    none)
      for name in "${STEPS[@]}"; do
        CHOSEN[$name]=0
      done
      ;;
    quit | esc)
      cleanup_tui
      trap - INT TERM
      printf 'Aborted. No changes made.\n'
      return 1
      ;;
    esac
  done

  cleanup_tui
  trap - INT TERM

  SELECTED_STEPS=()
  for name in "${STEPS[@]}"; do
    if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
      SELECTED_STEPS+=("$name")
    fi
  done

  if ((${#SELECTED_STEPS[@]} == 0)); then
    warn "No steps selected"
    return 1
  fi

  return 0
}

# --- Install steps ----------------------------------------------------------

run_update() {
  info "Updating system..."
  sudo pacman -Syu 2>&1 | tee -a "$LOG_FILE"
}

run_official() {
  info "Installing official repo packages..."
  sudo pacman -S --needed "${OFFICIAL_PACKAGES[@]}" 2>&1 | tee -a "$LOG_FILE"
}

run_yay() {
  if command -v yay &>/dev/null; then
    info "yay is already installed"
    return 0
  fi

  info "Installing yay..."
  local tmp
  tmp="$(mktemp -d)"
  git clone https://aur.archlinux.org/yay.git --depth=1 "$tmp/yay"
  (cd "$tmp/yay" && makepkg -si 2>&1 | tee -a "$LOG_FILE")
  rm -rf "$tmp"
}

run_aur() {
  if ! command -v yay &>/dev/null; then
    warn "yay not found; skipping AUR packages (select the yay step first)"
    return 0
  fi

  info "Installing AUR packages..."
  yay -S --needed --removemake --noconfirm --answerclean All "${AUR_PACKAGES[@]}" 2>&1 | tee -a "$LOG_FILE"
}

run_spotify() {
  if ! command -v git &>/dev/null || ! command -v make &>/dev/null; then
    warn "git/make not found; skipping spotify-adblock (install base-devel first)"
    return 0
  fi

  info "Building spotify-adblock..."
  local tmp
  tmp="$(mktemp -d)"
  git clone https://github.com/abba23/spotify-adblock.git "$tmp/spotify-adblock"
  (cd "$tmp/spotify-adblock" && make 2>&1 | tee -a "$LOG_FILE")
  (cd "$tmp/spotify-adblock" && sudo make install 2>&1 | tee -a "$LOG_FILE")
  rm -rf "$tmp"
}

run_powerkey() {
  info "Configuring power key handling..."
  sudo sed -i \
    -e 's/^#\?HandlePowerKey=.*/HandlePowerKey=ignore/' \
    -e 's/^#\?HandlePowerKeyLongPress=.*/HandlePowerKeyLongPress=poweroff/' \
    /etc/systemd/logind.conf

  grep -q '^HandlePowerKey=' /etc/systemd/logind.conf ||
    echo 'HandlePowerKey=ignore' | sudo tee -a /etc/systemd/logind.conf >/dev/null

  grep -q '^HandlePowerKeyLongPress=' /etc/systemd/logind.conf ||
    echo 'HandlePowerKeyLongPress=poweroff' | sudo tee -a /etc/systemd/logind.conf >/dev/null
}

run_defaults() {
  info "Setting default applications..."

  if command -v xdg-mime &>/dev/null; then
    # Text/Code -> nvim
    for mime in text/plain text/markdown text/x-c text/x-c++src text/x-python text/x-shellscript text/x-lua text/css text/html application/json application/xml; do
      xdg-mime default nvim.desktop "$mime"
    done

    # Images -> imv
    for mime in image/jpeg image/png image/gif image/webp; do
      xdg-mime default imv.desktop "$mime"
    done

    # Video -> mpv
    for mime in video/mp4 video/x-matroska video/webm; do
      xdg-mime default mpv.desktop "$mime"
    done
  else
    warn "xdg-mime not found; skipping MIME defaults"
  fi

  # KDE terminal
  if command -v kwriteconfig6 &>/dev/null && command -v kbuildsycoca6 &>/dev/null; then
    kwriteconfig6 --file kdeglobals --group General --key TerminalApplication kitty
    XDG_MENU_PREFIX=plasma- kbuildsycoca6
  else
    warn "KDE tools not found; skipping terminal default"
  fi
}

run_reload() {
  if command -v hyprctl &>/dev/null; then
    info "Reloading Hyprland..."
    if ! hyprctl reload >>"$LOG_FILE" 2>&1; then
      warn "hyprctl reload failed (is Hyprland running?)"
    fi
  else
    warn "hyprctl not found, skipping reload"
  fi
}

run_step() {
  case "$1" in
  official) run_official ;;
  yay) run_yay ;;
  aur) run_aur ;;
  spotify) run_spotify ;;
  powerkey) run_powerkey ;;
  defaults) run_defaults ;;
  esac
}

run_steps() {
  local name

  run_update

  info "Running ${#SELECTED_STEPS[@]} step(s): ${SELECTED_STEPS[*]}"
  for name in "${SELECTED_STEPS[@]}"; do
    info "==> $name: ${STEP_DESC[$name]}"
    run_step "$name"
  done

  run_reload

  info "Install complete! Log: $LOG_FILE"
}

main() {
  parse_args "$@"

  echo "=== Arch Hyprland Install - $(date) ===" | tee "$LOG_FILE"

  if [[ "$LIST_ONLY" == true ]]; then
    list_steps
    exit 0
  fi

  if [[ "$ALL_STEPS" == true ]]; then
    SELECTED_STEPS=("${STEPS[@]}")
  elif [[ -t 0 && -t 1 ]]; then
    if ! tui_select; then
      exit 0
    fi
  else
    warn "No interactive terminal detected; running all steps (use --all to silence this)"
    SELECTED_STEPS=("${STEPS[@]}")
  fi

  sudo -v

  run_steps
}

main "$@"
