#!/usr/bin/env bash
#
# ai_api.sh — save / manage AI provider keys in ~/.config/ai_api.env
#
# Usage: ai_api.sh [--pause] [--list] [--switch PROVIDER]
#   --list            show which keys are saved (values masked)
#   --switch PROVIDER change the active provider without entering a key
#
# Writes per-provider keys  (GEMINI_API_KEY, GROQ_API_KEY, …)  and sets
# AI_PROVIDER to the chosen provider.  Every existing setting in the file
# is preserved; only the targeted key + AI_PROVIDER are updated atomically.
#
# Supported providers
#   gemini      Google Gemini  — https://aistudio.google.com   (free)
#   groq        Groq           — https://console.groq.com      (free)
#   anthropic   Anthropic      — https://console.anthropic.com (paid)
#   openrouter  OpenRouter     — https://openrouter.ai         (free tier)
#   openai      OpenAI         — https://platform.openai.com   (paid)

set -euo pipefail
umask 077

CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
CONFIG_FILE="$CONFIG_DIR/ai_api.env"
PAUSE=false
LIST=false
SWITCH_TO=""

for arg in "$@"; do
  case "$arg" in
    --pause)   PAUSE=true ;;
    --list)    LIST=true ;;
    --switch)  ;;   # value comes next — handled below
    *)
      if [[ "${prev_arg:-}" == "--switch" ]]; then
        SWITCH_TO="$arg"
      fi
      ;;
  esac
  prev_arg="$arg"
done
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  if [[ "${args[$i]}" == "--switch" && $((i+1)) -lt ${#args[@]} ]]; then
    SWITCH_TO="${args[$((i+1))]}"
  fi
done

# ── Provider metadata ─────────────────────────────────────────────────────────
declare -A PROVIDER_KEY_VAR=(
  [gemini]=GEMINI_API_KEY
  [groq]=GROQ_API_KEY
  [anthropic]=ANTHROPIC_API_KEY
  [openrouter]=OPENROUTER_API_KEY
  [openai]=OPENAI_API_KEY
)
declare -A PROVIDER_LABEL=(
  [gemini]="Google Gemini  (https://aistudio.google.com)"
  [groq]="Groq           (https://console.groq.com)"
  [anthropic]="Anthropic      (https://console.anthropic.com)"
  [openrouter]="OpenRouter     (https://openrouter.ai)"
  [openai]="OpenAI         (https://platform.openai.com)"
)
PROVIDERS=(gemini groq anthropic openrouter openai)

# ── Helpers ───────────────────────────────────────────────────────────────────
finish() { if $PAUSE; then read -rp "Press Enter to close…" _ || true; fi; }
trap finish EXIT

has_key_var() {   # has_key_var VAR_NAME
  local var="$1"
  [[ -f "$CONFIG_FILE" ]] && \
    grep -Eq "^[[:space:]]*(export[[:space:]]+)?${var}[[:space:]]*=[[:space:]]*[\"']?[^\"'[:space:]]" \
      "$CONFIG_FILE"
}

get_active_provider() {
  [[ -f "$CONFIG_FILE" ]] || { echo ""; return; }
  grep -E "^[[:space:]]*(export[[:space:]]+)?AI_PROVIDER[[:space:]]*=" "$CONFIG_FILE" \
    | tail -1 | sed "s/.*=[[:space:]]*//" | tr -d '"'"'" | tr -d '[:space:]'
}

mask_key() {   # show only last 4 chars
  local k="$1"
  printf '…%s' "${k: -4}"
}

read_key_from_file() {   # read_key_from_file VAR_NAME
  local var="$1"
  [[ -f "$CONFIG_FILE" ]] || { echo ""; return; }
  grep -E "^[[:space:]]*(export[[:space:]]+)?${var}[[:space:]]*=" "$CONFIG_FILE" \
    | tail -1 | sed "s/.*=[[:space:]]*//" | tr -d '"'"'"
}

detect_provider_from_key() {
  local k="$1"
  case "$k" in
    AQ.*|AIza*) echo "gemini" ;;
    gsk_*)      echo "groq" ;;
    sk-ant-*)   echo "anthropic" ;;
    sk-or-*)    echo "openrouter" ;;
    sk-*)       echo "openai" ;;
    *)          echo "" ;;
  esac
}

# Rewrite CONFIG_FILE atomically, replacing the named variable (and AI_PROVIDER).
# Any other lines are preserved.
save_to_file() {   # save_to_file VAR_NAME VALUE [AI_PROVIDER_VALUE]
  local var="$1" val="$2" new_provider="${3:-}"
  mkdir -p "$CONFIG_DIR"
  local tmp
  tmp=$(mktemp "$CONFIG_DIR/.ai_api.XXXXXX")
  trap 'rm -f "$tmp"; finish' EXIT

  if [[ -f "$CONFIG_FILE" ]]; then
    # Strip the lines we're about to rewrite
    local strip_pat="^[[:space:]]*(export[[:space:]]+)?(${var}|AI_PROVIDER)[[:space:]]*="
    grep -Ev "$strip_pat" "$CONFIG_FILE" > "$tmp" || true
  else
    printf '# AI provider keys — managed by ai_api.sh\n' > "$tmp"
  fi

  printf '%s="%s"\n' "$var" "$val" >> "$tmp"
  if [[ -n "$new_provider" ]]; then
    printf 'AI_PROVIDER=%s\n' "$new_provider" >> "$tmp"
  fi

  chmod 600 "$tmp"
  mv "$tmp" "$CONFIG_FILE"
}

switch_provider_in_file() {   # switch_provider_in_file PROVIDER
  local prov="$1"
  mkdir -p "$CONFIG_DIR"
  local tmp
  tmp=$(mktemp "$CONFIG_DIR/.ai_api.XXXXXX")
  trap 'rm -f "$tmp"; finish' EXIT

  if [[ -f "$CONFIG_FILE" ]]; then
    grep -Ev "^[[:space:]]*(export[[:space:]]+)?AI_PROVIDER[[:space:]]*=" "$CONFIG_FILE" > "$tmp" || true
  else
    printf '# AI provider keys — managed by ai_api.sh\n' > "$tmp"
  fi
  printf 'AI_PROVIDER=%s\n' "$prov" >> "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$CONFIG_FILE"
}

# ── No terminal? Reopen in one ────────────────────────────────────────────────
if [[ ! -t 0 && -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]]; then
  for term in foot kitty alacritty wezterm konsole gnome-terminal xterm; do
    command -v "$term" > /dev/null 2>&1 || continue
    case "$term" in
      foot|kitty)      exec "$term" "$0" --pause ;;
      wezterm)         exec wezterm start -- "$0" --pause ;;
      gnome-terminal)  exec gnome-terminal -- "$0" --pause ;;
      *)               exec "$term" -e "$0" --pause ;;
    esac
  done
fi

# ── --list ────────────────────────────────────────────────────────────────────
if $LIST; then
  echo "AI provider keys in $CONFIG_FILE"
  echo
  active=$(get_active_provider)
  for prov in "${PROVIDERS[@]}"; do
    var="${PROVIDER_KEY_VAR[$prov]}"
    val=$(read_key_from_file "$var")
    marker=""
    [[ "$prov" == "$active" ]] && marker=" ◀ active"
    if [[ -n "$val" ]]; then
      printf "  %-12s %-20s  %s%s\n" "$prov" "$(mask_key "$val")" "${PROVIDER_LABEL[$prov]%%(*}" "$marker"
    else
      printf "  %-12s %-20s  %s\n" "$prov" "(not set)" "${PROVIDER_LABEL[$prov]%%(*}"
    fi
  done
  echo
  [[ -n "$active" ]] && echo "Active provider: $active" || echo "Active provider: auto-detect"
  exit 0
fi

# ── --switch ──────────────────────────────────────────────────────────────────
if [[ -n "$SWITCH_TO" ]]; then
  SWITCH_TO="${SWITCH_TO,,}"
  if [[ -z "${PROVIDER_KEY_VAR[$SWITCH_TO]+x}" ]]; then
    echo "Unknown provider: $SWITCH_TO"
    echo "Valid providers: ${PROVIDERS[*]}"
    exit 1
  fi
  var="${PROVIDER_KEY_VAR[$SWITCH_TO]}"
  if ! has_key_var "$var"; then
    echo "No key saved for '$SWITCH_TO' yet. Run ai_api.sh without --switch to add one first."
    exit 1
  fi
  switch_provider_in_file "$SWITCH_TO"
  echo "Switched active provider to: $SWITCH_TO"
  exit 0
fi

# ── Interactive: add / replace a key ─────────────────────────────────────────
echo "AI API key setup"
echo
echo "Choose a provider:"
for i in "${!PROVIDERS[@]}"; do
  prov="${PROVIDERS[$i]}"
  var="${PROVIDER_KEY_VAR[$prov]}"
  saved=""
  has_key_var "$var" && saved=" [saved: $(mask_key "$(read_key_from_file "$var")")]"
  printf "  %d) %s%s\n" "$((i+1))" "${PROVIDER_LABEL[$prov]}" "$saved"
done
echo "  q) Quit"
echo

read -rp "Enter number (1-${#PROVIDERS[@]}): " choice
[[ "$choice" == "q" || "$choice" == "Q" ]] && { echo "Cancelled."; exit 0; }

if ! [[ "$choice" =~ ^[0-9]+$ ]] || (( choice < 1 || choice > ${#PROVIDERS[@]} )); then
  echo "Invalid choice." >&2; exit 1
fi

selected="${PROVIDERS[$((choice-1))]}"
var="${PROVIDER_KEY_VAR[$selected]}"

echo
if has_key_var "$var"; then
  read -rp "A key for '$selected' is already saved. Replace it? [y/N] " answer
  [[ "$answer" =~ ^[Yy] ]] || { echo "Nothing changed."; exit 0; }
fi

echo
echo "Paste your ${PROVIDER_LABEL[$selected]%%(*} key (input hidden), then press Enter."
read -rsp "API key: " key
echo
key=$(printf '%s' "$key" | tr -d '[:space:]"'"'")
[[ -n "$key" ]] || { echo "No key entered; nothing saved." >&2; exit 1; }

# Auto-detect mismatch warning
detected=$(detect_provider_from_key "$key")
if [[ -n "$detected" && "$detected" != "$selected" ]]; then
  echo "⚠  Key prefix looks like a '$detected' key, but you chose '$selected'."
  read -rp "   Save it anyway? [y/N] " warn_ans
  [[ "$warn_ans" =~ ^[Yy] ]] || { echo "Cancelled."; exit 0; }
fi

save_to_file "$var" "$key" "$selected"

echo
echo "Saved $selected key ($(mask_key "$key")) to $CONFIG_FILE"
echo "Active provider set to: $selected"
echo
echo "To switch provider later:   ai_api.sh --switch groq"
echo "To list saved keys:         ai_api.sh --list"
