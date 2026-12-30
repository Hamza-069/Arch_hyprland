#!/usr/bin/env bash
#
# text-extractor-paddle — copy the text from a region of your screen to the clipboard (Wayland).
#
# Runs the PaddleOCR PP-OCR models locally through RapidOCR + ONNX Runtime.
# No cloud service, no AI API, no network: the models ship with the package.
# (PaddlePaddle itself needs AVX, which this CPU lacks; RapidOCR runs the very
#  same PP-OCR models on ONNX Runtime, which works fine here.)
#
# Code captures are detected automatically: indentation and blank lines are
# rebuilt, and ligatures/typographic punctuation are converted back to ASCII.
#
# Usage: ocr_paddle.sh [--keep] [--lang LANG] [--setup] [-h]
#   --keep        keep capture.png, text.txt, meta, processed.png when a retry
#                 pass won, passes.json with every attempt, and any error log
#                 in /tmp/text_<timestamp>
#   --lang LANG   recognition language, e.g. en, sv, ch, japan (default: en)
#   --setup       run the one-time setup (create the Python venv and install
#                 RapidOCR) and exit
#
# Environment:
#   OCR_PYTHON    Python interpreter with rapidocr installed
#                 (default: ~/.local/share/ocr-venv/bin/python)
#   OCR_LANG      default recognition language (default: en)
#   OCR_TIMEOUT   seconds per OCR run (default: 120)
#   OCR_THREADS   ONNX/OpenBLAS threads (default: number of CPUs)
#   KEEP_CAPTURES true to always keep captures
#
# Setup (once):
#   Runs automatically on first launch (or with --setup). It creates
#   ~/.local/share/ocr-venv and installs rapidocr + onnxruntime using uv when
#   available, otherwise with python3 -m venv + pip:
#     uv venv --python 3.12 ~/.local/share/ocr-venv
#     uv pip install --python ~/.local/share/ocr-venv/bin/python rapidocr onnxruntime

set -euo pipefail
umask 077

readonly APP="Text Extractor"
readonly VENV_DIR="$HOME/.local/share/ocr-venv"
readonly DEFAULT_PY="$VENV_DIR/bin/python"

WORKDIR="" PYTHON="" RESULT_TEXT=""
KEEP="${KEEP_CAPTURES:-false}"
LANG_OCR="${OCR_LANG:-en}"
OCR_TIMEOUT="${OCR_TIMEOUT:-120}"
OCR_THREADS="${OCR_THREADS:-$(nproc 2>/dev/null || echo 4)}"
DO_SETUP=false

# ── Small helpers ───────────────────────────────────────────────────────────
has() { command -v "$1" >/dev/null 2>&1; }

notify() { # notify <summary> [body]
  if has notify-send; then
    local -a icon=()
    local f=/usr/share/icons/breeze-dark/status/64/dialog-positive.svg
    [[ "${2:-}" && -f "$f" ]] && icon=(-i "$f")
    notify-send -a "$APP" "${icon[@]+"${icon[@]}"}" "$@" || true
  else
    printf '%s: %s\n' "$APP" "$*" >&2
  fi
}

usage() { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; }

cleanup() {
  [[ -n "$WORKDIR" && -d "$WORKDIR" ]] || return 0
  if [[ "$KEEP" == "true" ]]; then
    local dest="/tmp/text_$(date +%Y%m%d_%H%M%S)"
    [[ -s "$WORKDIR/ocr.log" ]] || rm -f "$WORKDIR/ocr.log"
    if [[ -e "$dest" ]]; then dest="${dest}_$$"; fi
    mv "$WORKDIR" "$dest" 2>/dev/null || rm -rf "$WORKDIR"
  else
    rm -rf "$WORKDIR"
  fi
}

# ── Arguments and configuration ─────────────────────────────────────────────
parse_args() {
  while (($#)); do
    case "$1" in
    --keep) KEEP=true ;;
    --lang)
      [[ -n "${2:-}" ]] || {
        notify "--lang needs a value"
        exit 2
      }
      LANG_OCR="$2"
      shift
      ;;
    --setup) DO_SETUP=true ;;
    -h | --help)
      usage
      exit 0
      ;;
    *)
      notify "Unknown option: $1"
      exit 2
      ;;
    esac
    shift
  done
}

check_deps() {
  local -a missing=()
  local cmd
  for cmd in grim slurp wl-copy; do has "$cmd" || missing+=("$cmd"); done
  if ((${#missing[@]})); then
    notify "Missing dependencies: ${missing[*]}"
    exit 1
  fi
}

find_python() {
  local cand
  for cand in "${OCR_PYTHON:-}" "$DEFAULT_PY" python3; do
    [[ -n "$cand" ]] || continue
    if has "$cand" &&
      "$cand" -c 'import rapidocr, onnxruntime, cv2, numpy, PIL' >/dev/null 2>&1; then
      PYTHON="$cand"
      return 0
    fi
  done
  return 1
}

setup_python() {
  local log err py="" cand
  log=$(mktemp)
  notify "Setting up OCR (one-time)" "Installing RapidOCR into $VENV_DIR…"
  mkdir -p "$(dirname "$VENV_DIR")"

  # Reuse a working venv if present; otherwise rebuild it cleanly so
  # --setup is idempotent and a broken venv doesn't block retries.
  if [[ -x "$DEFAULT_PY" ]] && "$DEFAULT_PY" -c 'import rapidocr, onnxruntime' >/dev/null 2>&1; then
    notify "OCR already set up" "$VENV_DIR"
    rm -f "$log"
    exit 0
  fi
  rm -rf "$VENV_DIR" 2>/dev/null || true

  if has uv; then
    if ! uv venv --python 3.12 "$VENV_DIR" >"$log" 2>&1 ||
      ! uv pip install --python "$DEFAULT_PY" rapidocr onnxruntime >>"$log" 2>&1; then
      err=$(tail -n 1 "$log" 2>/dev/null || true)
      notify "OCR setup failed" "${err:-see $log}"$'\n'"Log: $log"
      exit 1
    fi
  else
    for cand in python3.12 python3.13 python3; do
      if has "$cand" && "$cand" -c 'import venv, ensurepip' >/dev/null 2>&1; then
        py="$cand"
        break
      fi
    done
    if [[ -z "$py" ]]; then
      rm -f "$log"
      notify "OCR setup failed" "Need uv or python3 with venv/ensurepip"
      exit 1
    fi
    if ! "$py" -m venv "$VENV_DIR" >"$log" 2>&1 ||
      ! "$DEFAULT_PY" -m pip install --disable-pip-version-check --quiet \
        rapidocr onnxruntime >>"$log" 2>&1; then
      err=$(tail -n 1 "$log" 2>/dev/null || true)
      notify "OCR setup failed" "${err:-see $log}"$'\n'"Log: $log"
      exit 1
    fi
  fi
  rm -f "$log"
}

# ── Capture ─────────────────────────────────────────────────────────────────
capture() {
  local geometry
  geometry=$(slurp -d) || exit 0 # selection cancelled
  grim -g "$geometry" "$WORKDIR/capture.png" || {
    notify "Screen capture failed"
    exit 1
  }
}

# ── Local OCR ───────────────────────────────────────────────────────────────
# Reads the image with the PaddleOCR PP-OCR models and writes plain text to
# text.txt. Boxes are put back into reading order (top to bottom, then left
# to right) and boxes on the same visual line are joined with a space.
run_ocr() { # run_ocr <image>
  local img="$1" rc=0
  local -a cmd=("$PYTHON" -)

  if has timeout; then cmd=(timeout "$OCR_TIMEOUT" "${cmd[@]}"); fi

  # Pin CPU thread counts so ONNX Runtime / OpenBLAS don't oversubscribe
  # on multi-core machines (helps consistent latency, not accuracy).
  export OMP_NUM_THREADS="$OCR_THREADS"
  export ONNXRUNTIME_NUM_THREADS="$OCR_THREADS"
  export OPENBLAS_NUM_THREADS="$OCR_THREADS"
  export MKL_NUM_THREADS="$OCR_THREADS"

  local start_ns
  start_ns=$(date +%s%N)
  OCR_IMAGE="$img" OCR_LANG="$LANG_OCR" OCR_START_NS="$start_ns" \
    OCR_META="$WORKDIR/meta" OCR_KEEP="$KEEP" "${cmd[@]}" \
    >"$WORKDIR/text.txt" 2>"$WORKDIR/ocr.log" <<'PY' || rc=$?
import json
import os
import re
import statistics
import sys
import time

from PIL import Image, ImageOps
from rapidocr import RapidOCR

try:
    started_ns = int(os.environ.get("OCR_START_NS", "0") or 0)
except ValueError:
    started_ns = 0
if not started_ns:
    started_ns = time.time_ns()

params = {
    "Rec.lang_type": os.environ.get("OCR_LANG", "en"),
    # Cap the detector input instead of upscaling every small capture to 736px
    # (RapidOCR's default): ~4x faster on this CPU, same result for screenshots.
    "Det.limit_type": "max",
    "Det.limit_side_len": 960,
    "Global.log_level": "error",
}

engine = RapidOCR(params=params)
lang = os.environ.get("OCR_LANG", "en")

CJK_LANGS = {"ch", "ch_doc", "chinese_cht", "japan", "korean"}


def is_cjk(ch):
    o = ord(ch)
    return (
        0x3400 <= o <= 0x4DBF
        or 0x4E00 <= o <= 0x9FFF
        or 0xF900 <= o <= 0xFAFF
        or 0x3040 <= o <= 0x30FF
        or 0xAC00 <= o <= 0xD7AF
    )


def is_icon(text, score):
    """Drop UI glyphs that OCR happily turns into junk text."""
    s = text.strip()
    if not s:
        return True
    alnum = sum(ch.isalnum() for ch in s)
    ratio = alnum / len(s)
    # Dingbats and arrows: "+†+", "←", "×", "☆"
    if alnum == 0 and len(s) <= 4:
        return True
    # Short symbol-heavy lines from icon clusters, e.g. "← 98% 188% ++"
    if len(s) <= 24 and ratio < 0.45 and score < 0.9:
        return True
    # A lone CJK glyph while reading a Latin language is an icon or misread
    if lang not in CJK_LANGS and len(s) <= 2 and all(is_cjk(ch) for ch in s):
        return True
    return False


CODE_START = re.compile(
    r"^(?:@[A-Za-z_]\w*|def|class|import|from|return|if|elif|else|for|while|try|except|finally|with|"
    r"function|const|let|var|public|private|protected|static|void|int|float|double|char|"
    r"struct|enum|#include|#define|package|using|namespace|async|await|switch|case|"
    r"break|continue|new|this|self)\b"
)
CODE_SYNTAX = re.compile(r"[{};]|=>|->|::|==|!=|:=|&&|\|\||\w+\(|^\s*[}\])]|^\s*//")
# Python/TypeScript style annotations: "title: str", "count: int = 0".
CODE_TYPES = re.compile(
    r"^\s*(?:async\s+)?\w+\s*:\s*"
    r"(?:str|int|float|bool|bytes|list|dict|tuple|set|frozenset|None|Any|"
    r"Optional|List|Dict|Tuple|Set|Union)\b"
)


def looks_like_code(lines):
    """Guess from the recognised text whether this capture is source code."""
    lines = [line.strip() for line in lines if line.strip()]
    if not lines:
        return False
    hits = 0
    for line in lines:
        if (
            CODE_START.match(line)
            or CODE_SYNTAX.search(line)
            or CODE_TYPES.match(line)
            or re.search(r"\w\s*=\s*\S", line)
        ):
            hits += 1
    if len(lines) == 1:
        return bool(CODE_START.match(lines[0]) or CODE_SYNTAX.search(lines[0]))
    return hits / len(lines) >= 0.5


def margin_icon(row, rows):
    """A 1-2 character box in the left margin, right next to real text, is an
    icon (Nerd Font glyphs come out as things like 'T', 'A1' or '4')."""
    s = row["text"].strip()
    if len(s) > 2 or not s.isalnum():
        return False
    if row["right"] - row["left"] > 30 or row["bottom"] - row["top"] > 30:
        return False
    height = row["bottom"] - row["top"]
    for other in rows:
        if other is row:
            continue
        if abs(other["cy"] - row["cy"]) > max(6.0, height * 0.6):
            continue
        gap = other["left"] - row["right"]
        if 0 < gap <= 14 and (other["right"] - other["left"]) > (row["right"] - row["left"]) * 2:
            return True
    return False


def render(group):
    return " ".join(r["text"] for r in group).strip()


def group_rows(rows):
    if not rows:
        return []
    heights = sorted(r["bottom"] - r["top"] for r in rows)
    tolerance = max(4.0, heights[len(heights) // 2] * 0.5)

    rows.sort(key=lambda r: (r["cy"], r["left"]))
    groups = []
    current = []
    for row in rows:
        if current and row["cy"] - current[0]["cy"] > tolerance:
            groups.append(current)
            current = []
        current.append(row)
    if current:
        groups.append(current)
    return [sorted(g, key=lambda r: r["left"]) for g in groups]


def extract(res):
    """Turn a RapidOCR result into (texts, rows, groups)."""
    ts = list(getattr(res, "txts", None) or ())
    bs = getattr(res, "boxes", None)
    sc = getattr(res, "scores", None)
    if sc is None or len(sc) != len(ts):
        sc = [1.0] * len(ts)
    rs = []
    if ts and bs is not None and len(bs) == len(ts):
        for box, text, score in zip(bs, ts, sc):
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            rs.append({
                "cy": sum(ys) / len(ys),
                "top": min(ys),
                "bottom": max(ys),
                "left": min(xs),
                "right": max(xs),
                "text": text,
                "score": float(score),
            })
        return ts, rs, group_rows(rs)
    return ts, [], None


def code_quality(groups):
    """Rank two OCR passes on code: recovered characters and punctuation are
    good, runs like '111I' (a misread pair of quotes) are not."""
    text = "\n".join(render(g) for g in groups)
    alnum = sum(ch.isalnum() for ch in text)
    punct = sum(ch in "=:;\"'()[]{}" for ch in text)
    junk = len(re.findall(r"(?<!\w)[1Il|]{3,}(?!\w)", text))
    return alnum + 2 * punct - 12 * junk


def text_weight(texts):
    """How much real text a pass found; short junk like '1' or '12' scores low."""
    return sum(ch.isalnum() for text in (texts or ()) for ch in text)


def mean_score(rows):
    return statistics.fmean(r["score"] for r in rows) if rows else 0.0


KEEP_DEBUG = os.environ.get("OCR_KEEP") == "true"
WORKDIR = os.path.dirname(os.environ.get("OCR_META", ""))
PASSES = []
chosen_pass = 0
processed_img = None


def row_data(rows):
    return [
        {
            "text": r["text"],
            "score": round(float(r["score"]), 4),
            "box": [
                round(r["left"], 1),
                round(r["top"], 1),
                round(r["right"], 1),
                round(r["bottom"], 1),
            ],
        }
        for r in rows
    ]


def record_pass(name, texts, rows, image=None):
    """Remember one OCR attempt; save its input image under --keep."""
    entry = {
        "name": name,
        "texts": list(texts or ()),
        "mean_score": round(mean_score(rows), 4),
        "rows": row_data(rows),
    }
    if KEEP_DEBUG and WORKDIR and image is not None:
        try:
            filename = f"pass_{len(PASSES):02d}_{name}.png"
            path = os.path.join(WORKDIR, filename)
            if isinstance(image, Image.Image):
                image.save(path)
            else:
                Image.fromarray(image).save(path)
            entry["image"] = filename
        except Exception:
            pass
    PASSES.append(entry)
    return len(PASSES) - 1


def better_result(alt_texts, texts):
    """Only replace when the retry recovered substantially more text."""
    return text_weight(alt_texts) >= max(2, text_weight(texts) + 2)


image_path = os.environ["OCR_IMAGE"]
result = engine(image_path)
texts, rows, groups = extract(result)
chosen_pass = record_pass("original", texts, rows)

# Low-res signs and tiny captures can come back empty or as a single digit.
# For those only, try a contrast-stretched pass (and then 2x if still empty).
# Normal captures skip this, so they keep their current speed and behaviour.
if text_weight(texts) <= 2:
    try:
        with Image.open(image_path) as im:
            if im.width * im.height <= 400_000:
                auto_img = ImageOps.autocontrast(im.convert("RGB"), cutoff=3)
                up_img = im.convert("RGB").resize((im.width * 2, im.height * 2))
            else:
                auto_img = up_img = None
        if auto_img is not None:
            alt_result = engine(auto_img)
            alt_texts, alt_rows, alt_groups = extract(alt_result)
            idx = record_pass("autocontrast", alt_texts, alt_rows, auto_img)
            if better_result(alt_texts, texts):
                result, texts, rows, groups = alt_result, alt_texts, alt_rows, alt_groups
                chosen_pass, processed_img = idx, auto_img
        if not texts and up_img is not None:
            alt_result = engine(up_img)
            alt_texts, alt_rows, alt_groups = extract(alt_result)
            idx = record_pass("upscale", alt_texts, alt_rows, up_img)
            if better_result(alt_texts, texts):
                result, texts, rows, groups = alt_result, alt_texts, alt_rows, alt_groups
                chosen_pass, processed_img = idx, up_img
    except Exception:
        pass

# Short single-line captures of coloured signage are a weak spot: a clean
# "SUSHI" can come back as "IASNS" when the crop includes a same-colour
# underline or reflection, and the scores are too high for the retries above.
# Isolate the dominant text colour, keep the tall glyph components (dropping
# thin bars), crop to them and read that pass too.  Keep it when it loses at
# most one character and scores clearly higher: a stray leading glyph can make
# the raw pass look longer without actually being better.
if (
    groups is not None
    and len(groups) == 1
    and text_weight(texts) <= 24
    and not looks_like_code([render(g) for g in groups])
):
    try:
        import cv2
        import numpy as np

        with Image.open(image_path) as im:
            rgb = np.asarray(im.convert("RGB"))
        if rgb.shape[0] * rgb.shape[1] <= 400_000:
            a = rgb.astype(np.int16)
            r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
            chroma = np.maximum.reduce((
                np.clip(r - np.maximum(g, b), 0, 255),
                np.clip(g - np.maximum(r, b), 0, 255),
                np.clip(b - np.maximum(r, g), 0, 255),
            )).astype(np.uint8)
            if int(chroma.max()) >= 80:
                mask = cv2.threshold(
                    chroma, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
                )[1]
                count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
                min_area = max(12, int(rgb.shape[0] * rgb.shape[1] * 0.0005))
                comps = [
                    s for s in stats[1:count]
                    if s[4] >= min_area and s[3] >= 4 and s[2] >= 2
                ]
                if comps:
                    tallest = max(int(s[3]) for s in comps)
                    keep = [s for s in comps if s[3] >= tallest * 0.5]
                    x0 = min(int(s[0]) for s in keep)
                    y0 = min(int(s[1]) for s in keep)
                    x1 = max(int(s[0] + s[2]) for s in keep)
                    y1 = max(int(s[1] + s[3]) for s in keep)
                    pad_x = int((x1 - x0) * 0.08)
                    pad_y = int((y1 - y0) * 0.15)
                    x0, y0 = max(0, x0 - pad_x), max(0, y0 - pad_y)
                    x1 = min(chroma.shape[1], x1 + pad_x)
                    y1 = min(chroma.shape[0], y1 + pad_y)
                    crop = chroma[y0:y1, x0:x1]
                    if crop.size:
                        crop = cv2.resize(
                            crop,
                            (int(crop.shape[1] * 1.5), int(crop.shape[0] * 1.5)),
                            interpolation=cv2.INTER_CUBIC,
                        )
                        crop_img = Image.fromarray(crop)
                        alt_result = engine(cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR))
                        alt_texts, alt_rows, alt_groups = extract(alt_result)
                        idx = record_pass(
                            "chroma-glyphs", alt_texts, alt_rows, crop_img
                        )
                        alt_weight = text_weight(alt_texts)
                        lost = max(0, text_weight(texts) - alt_weight)
                        if (
                            alt_rows
                            and alt_weight >= 2
                            and lost <= 1
                            and mean_score(alt_rows)
                            >= mean_score(rows) + 0.02 + 0.03 * lost
                        ):
                            result, texts, rows, groups = (
                                alt_result,
                                alt_texts,
                                alt_rows,
                                alt_groups,
                            )
                            chosen_pass, processed_img = idx, crop_img
    except Exception:
        pass

lines = [render(g) for g in groups] if groups is not None else texts
# Decide on the joined lines, not raw fragments: "duration_ms:" + "int = 0"
# is still code.
code_mode = looks_like_code(lines)

# Thin quote marks and "= 0" often vanish from dim terminal captures.  For
# small code crops, try a contrast-stretched second pass and keep it only if
# it actually recovers more of the code.  Full-screen captures skip this:
# doubling a ~12s run is not worth it.
# Only worth a second pass when the first one looks like it lost the thin
# bits: a trailing "=" or a bare "name: type" annotation.
needs_contrast = any(
    re.search(r"=\s*$", line) or re.match(r"^\s*\w+\s*:\s*\w+\s*$", line)
    for line in lines
)
if code_mode and groups is not None and needs_contrast:
    try:
        with Image.open(image_path) as im:
            small = im.width * im.height <= 630_000
            alt_img = ImageOps.autocontrast(im.convert("RGB"), cutoff=3) if small else None
        if alt_img is not None:
            alt_result = engine(alt_img)
            alt_texts, alt_rows, alt_groups = extract(alt_result)
            alt_lines = (
                [render(g) for g in alt_groups] if alt_groups is not None else alt_texts
            )
            idx = record_pass("autocontrast-code", alt_texts, alt_rows, alt_img)
            if alt_groups is not None and len(alt_lines) >= len(lines) and (
                code_quality(alt_groups) > code_quality(groups)
            ):
                result, texts, rows, groups = alt_result, alt_texts, alt_rows, alt_groups
                lines = alt_lines
                chosen_pass, processed_img = idx, alt_img
    except Exception:
        pass

if groups is not None and not code_mode:
    rows = [
        r for r in rows
        if not is_icon(r["text"], r["score"]) and not margin_icon(r, rows)
    ]
    groups = group_rows(rows)


# Common OCR substitutions that hurt code: font ligatures (-> looks like an
# arrow), typographic dashes/quotes and full-width punctuation.
CODE_MAP = str.maketrans({
    "→": "->", "⇒": "=>", "←": "<-", "⇐": "<=",
    "≥": ">=", "≤": "<=", "≠": "!=", "≈": "~=",
    "−": "-", "–": "-", "—": "-", "…": "...",
    "“": '"', "”": '"', "‘": "'", "’": "'",
    "×": "*", "÷": "/", "｜": "|", "\u00a0": " ",
    "（": "(", "）": ")", "｛": "{", "｝": "}", "：": ":", "；": ";",
    "，": ",", "．": ".", "／": "/", "＝": "=", "＋": "+", "－": "-",
    "＊": "*", "＜": "<", "＞": ">", "！": "!", "？": "?",
    "［": "[", "］": "]", "＿": "_", "＄": "$", "＃": "#",
})


def code_lines(groups):
    """Rebuild leading indentation and blank lines from box positions."""
    lefts = sorted({round(min(r["left"] for r in g), 1) for g in groups})
    base = lefts[0]
    gaps = [b - a for a, b in zip(lefts, lefts[1:]) if b - a > 5]
    unit = min(gaps) if gaps else 0

    centers = [statistics.fmean(r["cy"] for r in g) for g in groups]
    diffs = [b - a for a, b in zip(centers, centers[1:]) if b - a > 0]
    advance = statistics.median(diffs) if diffs else 0

    out = []
    previous = None
    for group, center in zip(groups, centers):
        if previous is not None and advance:
            blanks = round((center - previous) / advance) - 1
            if blanks > 0:
                out.extend([""] * min(blanks, 3))
        level = round((min(r["left"] for r in group) - base) / unit) if unit else 0
        text = render(group).translate(CODE_MAP).rstrip()
        out.append(" " * (max(level, 0) * 4) + text)
        previous = center
    return out


if groups is not None:
    lines = code_lines(groups) if code_mode else [render(g) for g in groups]
else:
    lines = texts

if lines:
    sys.stdout.write("\n".join(lines))

# Wall clock, not just RapidOCR's inference time: include startup, model load
# and every retry/contrast pass.
wall = (time.time_ns() - started_ns) / 1e9
with open(os.environ["OCR_META"], "w", encoding="utf-8") as fh:
    fh.write(f"{len(lines)}\n{wall:.1f}\n{int(code_mode)}\n")

# --keep debug bundle: the exact image sent to the winning OCR pass plus a
# report of every attempt, its boxes/scores and why it was or was not chosen.
if KEEP_DEBUG and WORKDIR:
    try:
        with Image.open(image_path) as im:
            width, height = im.size
        if processed_img is not None:
            path = os.path.join(WORKDIR, "processed.png")
            if isinstance(processed_img, Image.Image):
                processed_img.save(path)
            else:
                Image.fromarray(processed_img).save(path)
        report = {
            "capture": "capture.png",
            "width": width,
            "height": height,
            "lang": lang,
            "params": params,
            "elapsed_seconds": round(wall, 2),
            "code_mode": bool(code_mode),
            "chosen": PASSES[chosen_pass]["name"] if PASSES else None,
            "lines": lines,
            "rows": row_data(rows),
            "passes": [
                {**entry, "selected": i == chosen_pass}
                for i, entry in enumerate(PASSES)
            ],
        }
        with open(os.path.join(WORKDIR, "passes.json"), "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, ensure_ascii=False)
    except Exception:
        pass
PY

  if ((rc != 0)); then
    local err
    if ((rc == 124)); then
      err="timed out after ${OCR_TIMEOUT}s"
    else
      err=$(tail -n 1 "$WORKDIR/ocr.log" 2>/dev/null || true)
    fi
    notify "OCR failed" "${err:-see $WORKDIR/ocr.log}"
    exit 1
  fi
}

# ── Main ────────────────────────────────────────────────────────────────────
main() {
  parse_args "$@"
  if [[ "$DO_SETUP" == "true" ]]; then
    setup_python
    notify "OCR setup complete" "Installed into $VENV_DIR"
    exit 0
  fi
  check_deps
  if ! find_python; then
    setup_python
    find_python || {
      notify "OCR setup failed" "RapidOCR is still not importable from $VENV_DIR"
      exit 1
    }
  fi

  WORKDIR=$(mktemp -d)
  trap cleanup EXIT
  capture
  run_ocr "$WORKDIR/capture.png"

  RESULT_TEXT=$(cat "$WORKDIR/text.txt")
  if [[ -z "$RESULT_TEXT" ]]; then
    notify "No text found"
    exit 0
  fi

  printf '%s' "$RESULT_TEXT" | wl-copy

  local lines=0 secs=0 is_code=0 words label="PaddleOCR PP-OCRv6 (ONNX)"
  if [[ -s "$WORKDIR/meta" ]]; then
    { read -r lines; read -r secs; read -r is_code; } <"$WORKDIR/meta"
  fi
  if [[ "$is_code" == "1" ]]; then label+=" · code"; fi
  words=$(wc -w <<<"$RESULT_TEXT")
  notify "Text copied to clipboard" \
    "${#RESULT_TEXT} characters · ${words//[[:space:]]/} words"$'\n'"${label} · ${lines} lines · ${secs}s"
}

# Run only when executed, not when sourced (handy for testing).
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
