#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_FILE="/tmp/arch_hyprland_setup.log"

ALL_CONFIGS=false
LIST_ONLY=false
BACKUPS_MADE=0
BACKUP_DIR="$HOME/.config-backup/$(date +%Y%m%d-%H%M%S)"

# Populated by discover_configs() from every entry in config/
CONFIG_DIRS=()

declare -A CONFIG_DESC=(
  [clipvault]="Clipboard history"
  [dolphinrc]="Dolphin file manager"
  [fastfetch]="System information"
  [fish]="Fish shell"
  [hypr]="Hyprland compositor"
  [kitty]="Kitty terminal"
  [mpv]="Video player"
  [nvim]="Neovim editor"
  [rofi]="Application launcher"
  [swaync]="Notification daemon"
  [waybar]="Status bar"
  [yazi]="Terminal file manager"
  [zsh]="Zsh shell"
)

discover_configs() {
  local entry name

  CONFIG_DIRS=()
  shopt -s nullglob
  for entry in "$SCRIPT_DIR"/config/*; do
    name="$(basename "$entry")"
    [[ "$name" == .* ]] && continue
    CONFIG_DIRS+=("$name")
  done
  shopt -u nullglob

  if ((${#CONFIG_DIRS[@]} == 0)); then
    error "No configs found in $SCRIPT_DIR/config"
    exit 1
  fi
}

declare -A CHOSEN=()
SELECTED_CONFIGS=()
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
  Deploy Hyprland dotfiles configs to ~/.config/

Options:
  --all             Deploy all configs without the interactive checklist
  --list            List configs and their status, then exit
  -h, --help        Show this help

Checklist controls:
  up/down, k/j      Move
  space, enter      Toggle selection / confirm selection
  a / n             Select all / none
  q / esc           Quit without changes

Examples:
  $0                # Pick configs from the checklist and deploy
  $0 --all          # Deploy every config non-interactively
EOF
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case $1 in
    --all)
      ALL_CONFIGS=true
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

config_status() {
  local name="$1"
  local src="$SCRIPT_DIR/config/$name"
  local target="$HOME/.config/$name"

  if [[ ! -e "$src" ]]; then
    printf '%s' "${RED}missing source${RESET}"
  elif [[ -e "$target" || -L "$target" ]]; then
    printf '%s' "${YELLOW}backup + overwrite${RESET}"
  else
    printf '%s' "${GREEN}new${RESET}"
  fi
}

list_configs() {
  local name

  printf '%-12s %-26s %s\n' "CONFIG" "DESCRIPTION" "STATUS"
  for name in "${CONFIG_DIRS[@]}"; do
    printf '%-12s %-26s %s\n' "$name" "${CONFIG_DESC[$name]:-Custom config}" "$(config_status "$name")"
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

  local total=${#CONFIG_DIRS[@]}
  local selected=0
  local i name desc status pointer box

  for name in "${CONFIG_DIRS[@]}"; do
    if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
      selected=$((selected + 1))
    fi
  done

  printf '\e[H'
  printf '\e[K\n'
  printf '\e[K  %s\n' "${BOLD}${CYAN}Arch Hyprland · Config Deployer${RESET}"
  printf '\e[K  %s\n' "${DIM}Source: $SCRIPT_DIR/config${RESET}"
  printf '\e[K  %s\n' "${DIM}Backup: $BACKUP_DIR${RESET}"
  printf '\e[K\n'

  for i in "${!CONFIG_DIRS[@]}"; do
    name="${CONFIG_DIRS[$i]}"
    desc="${CONFIG_DESC[$name]:-Custom config}"
    status="$(config_status "$name")"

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

  local action="Confirm selection — deploy $selected config(s)"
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
  local key cursor=0 total=${#CONFIG_DIRS[@]} name

  CHOSEN=()
  for name in "${CONFIG_DIRS[@]}"; do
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
        for name in "${CONFIG_DIRS[@]}"; do
          if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
            selected=$((selected + 1))
          fi
        done
        if ((selected == 0)); then
          MENU_MESSAGE="Nothing selected — toggle at least one config first."
          continue
        fi
        break
      fi

      name="${CONFIG_DIRS[$cursor]}"
      if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
        CHOSEN[$name]=0
      else
        CHOSEN[$name]=1
      fi
      ;;
    all)
      for name in "${CONFIG_DIRS[@]}"; do
        CHOSEN[$name]=1
      done
      ;;
    none)
      for name in "${CONFIG_DIRS[@]}"; do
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

  SELECTED_CONFIGS=()
  for name in "${CONFIG_DIRS[@]}"; do
    if [[ "${CHOSEN[$name]:-0}" == 1 ]]; then
      SELECTED_CONFIGS+=("$name")
    fi
  done

  if ((${#SELECTED_CONFIGS[@]} == 0)); then
    warn "No configs selected"
    return 1
  fi

  return 0
}

# --- Deployment -------------------------------------------------------------

backup_config() {
  local target="$1"
  local name
  name="$(basename "$target")"
  local backup_target="$BACKUP_DIR/$name"

  info "Backing up $target -> $backup_target"

  mkdir -p "$BACKUP_DIR"
  cp -a "$target" "$backup_target"
  BACKUPS_MADE=$((BACKUPS_MADE + 1))
}

deploy_configs() {
  local name src target
  local deployed=0 missing=0

  info "Deploying ${#SELECTED_CONFIGS[@]} config(s): ${SELECTED_CONFIGS[*]}"

  mkdir -p "$HOME/.config"

  for name in "${SELECTED_CONFIGS[@]}"; do
    src="$SCRIPT_DIR/config/$name"
    target="$HOME/.config/$name"

    if [[ ! -e "$src" ]]; then
      warn "Source not found: $src (skipping)"
      missing=$((missing + 1))
      continue
    fi

    if [[ -e "$target" || -L "$target" ]]; then
      backup_config "$target"
      if [[ (-d "$src" && ! -d "$target") || (! -d "$src" && -d "$target") ]]; then
        warn "Type mismatch at $target; replacing backed-up entry"
        rm -rf "$target"
      fi
    fi

    if [[ -d "$src" ]]; then
      info "Copying $name/ -> $target/"
      mkdir -p "$target"
      cp -a "$src"/. "$target"/
    else
      info "Copying $name -> $target"
      cp -a "$src" "$target"
    fi
    deployed=$((deployed + 1))
  done

  info "Config deployment complete ($deployed deployed, $missing missing)"
  if ((BACKUPS_MADE > 0)); then
    info "Backups saved to $BACKUP_DIR"
  fi
}

reload_hyprland() {
  if command -v hyprctl &>/dev/null; then
    info "Reloading Hyprland..."
    if ! hyprctl reload >>"$LOG_FILE" 2>&1; then
      warn "hyprctl reload failed (is Hyprland running?)"
    fi
  else
    warn "hyprctl not found, skipping reload"
  fi
}

selected_includes() {
  local wanted="$1"
  local name

  for name in "${SELECTED_CONFIGS[@]}"; do
    if [[ "$name" == "$wanted" ]]; then
      return 0
    fi
  done
  return 1
}

main() {
  parse_args "$@"
  discover_configs

  echo "=== Arch Hyprland Setup - $(date) ===" | tee "$LOG_FILE"

  if [[ "$LIST_ONLY" == true ]]; then
    list_configs
    exit 0
  fi

  if [[ "$ALL_CONFIGS" == true ]]; then
    SELECTED_CONFIGS=("${CONFIG_DIRS[@]}")
  elif [[ -t 0 && -t 1 ]]; then
    if ! tui_select; then
      exit 0
    fi
  else
    warn "No interactive terminal detected; selecting all configs (use --all to silence this)"
    SELECTED_CONFIGS=("${CONFIG_DIRS[@]}")
  fi

  deploy_configs

  if selected_includes hypr; then
    reload_hyprland
  fi

  info "Setup complete! Log: $LOG_FILE"
}

main "$@"
