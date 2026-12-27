#!/usr/bin/env python3
"""spotify-save — save Spotify playlists, albums, artists or a single track as a tagged true-FLAC/AAC-M4A/Opus archive.

One-file tool. On first run it bootstraps its own Python virtual environment
under ~/.local/share/spotify-save/venv (requires network access to PyPI).

Pipeline:
  Spotify partner GraphQL API (anonymous web-player token) -> Deezer + iTunes
  Search enrichment -> installed Flacora extensions (Odesli resolves each
  Spotify track to Tidal, falling back to Tidal search from Spotify
  ISRC/title/artist/duration; Nereus downloads true lossless FLAC at the highest
  available quality, with Triton as a Tidal fallback and Hades as a Deezer
  lossless fallback) -> tagged FLAC with embedded cover -> cover.jpg,
  playlist/album/artist/track JSON + CSV + M3U8, README.md.
  --format aac runs the same lossless FLAC pipeline and transcodes each FLAC to
  AAC 256 kbps in an .m4a container (ffmpeg), tagging it as MP4/iTunes atoms
  and removing the FLAC only after the .m4a passed codec/duration checks.
  --format opus keeps the legacy spotdl/yt-dlp YouTube Music path.
  FLAC mode never silently degrades to YouTube Music: lossy-sourced fallback
  is opt-in via --allow-youtube-fallback.

Usage:
  spotify-save [options] URL [URL ...]

Run `spotify-save --help` for options.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import html as html_lib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import platform
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

VERSION = "1.6.0"

HELP_TEXT = """spotify-save — save Spotify playlists, albums, artists and songs as tagged true-FLAC/AAC-M4A/Opus archives

Usage:
  spotify-save [options] URL [URL ...]

URLs:
  Spotify playlist link  https://open.spotify.com/playlist/<id>...
  Spotify album link     https://open.spotify.com/album/<id>...
  Spotify artist link    https://open.spotify.com/artist/<id>...
  Spotify track link     https://open.spotify.com/track/<id>...
  (spotify:playlist:<id> / spotify:album:<id> / spotify:artist:<id> /
   spotify:track:<id> URIs and raw 22-character IDs are also accepted)

Each playlist is saved to <dest>/<Playlist Name>/, each album to
<dest>/<Artist> - <Album Name>/, each artist to <dest>/<Artist Name>/ and
each song to <dest>/<Artist> - <Title>/:
  NN - Artist - Title.flac ...   True lossless FLAC from Tidal/Deezer via Flacora
                                  (default), AAC 256 kbps in .m4a (--format aac)
                                  or Opus (--format opus)
  cover.jpg                      playlist/album cover, artist portrait or
                                  best-resolution track artwork
  playlist.json/csv/m3u8         (or album.json/csv/m3u8, artist.json/csv/m3u8,
                                  or track.json/csv/m3u8 for a single song)
  README.md                      details, quality note and metadata sources

Options:
  -d, --dest DIR       Library root (default: ~/Music)
      --data-dir DIR   Cache and working directory
                       (default: ~/.local/share/spotify-save)
  -t, --threads N      Concurrent downloads for the initial pass (default: 3)
      --format FMT     Audio format: flac (default; true lossless Tidal/Deezer
                       via Flacora), aac (alias m4a; the same true lossless FLAC
                       transcoded to AAC 256 kbps in .m4a, FLAC removed after
                       verification) or opus (legacy YouTube Music/spotdl)
      --allow-youtube-fallback
                       In flac and aac modes, allow remaining tracks to fall
                       back to YouTube Music via spotdl (lossy-sourced FLAC,
                       converted to AAC in aac mode; not true lossless).
                       Off by default.
  -y, --yes            Skip the download-size confirmation prompt (y/N)
      --metadata-only  Fetch and enrich metadata only; do not download audio
      --skip-itunes    Do not query the iTunes Search API
      --keep-duplicates
                       Keep duplicate recordings across releases in artist
                       archives (default: collapse them to one copy)
      --no-retries     Skip retry passes after the initial download pass
      --server         Start a web page for submitting Spotify links from another device
                       (FLAC, AAC or Opus can be chosen per link)
      --host HOST      Server bind address (default: 0.0.0.0 with --server)
      --port PORT      Server port (default: 8765)
  -v, --verbose        Stream full Flacora/spotdl download output to the terminal
      --version        Print version and exit
  -h, --help           Show this help and exit

Notes:
  - FLAC downloads use installed Flacora lossless extensions. Each track is
    resolved from Spotify to Tidal via Odesli, with a Tidal search fallback
    (using Spotify ISRC/title/artist/duration) when Odesli has no link.
    Nereus downloads the true lossless Tidal FLAC stream at the highest
    available quality (Hi-Res 24-bit when available, falling back to CD
    lossless 16-bit/44.1 kHz); if Nereus cannot deliver a track, Triton is
    tried for the Tidal track, then Hades for the matching Deezer track
    (using the enriched Deezer track ID / ISRC). No lossy source or lossy
    transcode is involved unless you explicitly opt in with
    --allow-youtube-fallback.
  - --format aac (alias --format m4a) downloads through the same true lossless
    Flacora pipeline as --format flac, then transcodes each FLAC with ffmpeg
    (AAC encoder, 256 kbps target) into an .m4a file tagged with the same
    metadata and embedded cover. Sources above 48 kHz are resampled to 48 kHz.
    The FLAC is deleted only after the .m4a passed codec and duration checks,
    so an aac archive contains .m4a files only. AAC is lossy: it is a transcode
    of the lossless download, labelled as such in the archive metadata/README.
  - --allow-youtube-fallback lets flac and aac modes fall back to YouTube Music
    via spotdl for tracks no lossless provider can deliver. Those files are
    re-encoded lossy-sourced FLAC (converted to .m4a in aac mode) and are
    labelled as such in the archive metadata/README.
  - --format opus opts into the legacy spotdl/yt-dlp YouTube Music path.
    Existing Opus files are left untouched when saving FLAC into the same
    folder; pass --format opus explicitly to resume an old Opus archive.
  - Existing files are skipped, so re-running a URL resumes an interrupted job.
  - Before downloading, the estimated audio size is shown (MiB or GiB, cover
    art excluded) and you are asked to confirm with y/N. Use --yes for scripts
    or non-interactive runs.
  - All formats carry the same full metadata, tags and embedded cover.
  - An artist archive saves the artist's own Spotify discography (albums, EPs
    and singles) in chronological order; appears-on credits are not included.
    Duplicate recordings across singles/albums are collapsed to one copy by
    default (matching metadata and identical downloaded audio are pruned);
    use --keep-duplicates to keep every release track.
  - Requires ffmpeg and ffprobe on PATH (provided by the system), and Flacora
    installed with its Nereus downloader extension (plus ideally Odesli, Triton
    and Hades for resolution/fallback).
  - First run sets up a private venv in ~/.local/share/spotify-save/venv.
    Installing `uv` (e.g. `sudo pacman -S uv`) makes dependency setup much faster.
"""

PACKAGES = [
    "spotdl==4.4.4",
    "yt-dlp==2026.12.12",
    "ytmusicapi==1.12.4",
    "rapidfuzz==3.14.7",
    "mutagen==1.48.1",
    "requests==2.34.2",
]


def _early_exit():
    args = sys.argv[1:]
    if not args or "-h" in args or "--help" in args:
        print(HELP_TEXT, end="")
        raise SystemExit(0)
    if "--version" in args:
        print(f"spotify-save {VERSION}")
        raise SystemExit(0)


def _find_uv():
    """Return the path to `uv` if available (much faster package installer)."""
    found = shutil.which("uv")
    if found:
        return found
    for cand in (
        Path.home() / ".local/bin/uv",
        Path.home() / ".cargo/bin/uv",
        Path("/usr/bin/uv"),
        Path("/usr/local/bin/uv"),
    ):
        if cand.exists():
            return str(cand)
    return None


def _install_deps(py: Path):
    """Install PACKAGES for the venv Python `py`. Returns the installer exit code."""
    uv = _find_uv()
    if uv:
        return subprocess.call(
            [uv, "pip", "install", "--python", str(py), "-q", *PACKAGES]
        )
    devnull = subprocess.DEVNULL
    if subprocess.call(
        [str(py), "-m", "pip", "--version"], stdout=devnull, stderr=devnull
    ) == 0:
        pip_cmd = [str(py), "-m", "pip"]
    elif (
        subprocess.call(
            [sys.executable, "-m", "pip", "--version"], stdout=devnull, stderr=devnull
        )
        == 0
        and subprocess.call(
            [sys.executable, "-m", "pip", "--python", str(py), "--version"],
            stdout=devnull,
            stderr=devnull,
        )
        == 0
    ):
        pip_cmd = [sys.executable, "-m", "pip", "--python", str(py)]
    else:
        # Last resort: bootstrap pip inside the venv (~7s but always works).
        rc = subprocess.call([str(py), "-m", "ensurepip", "--default-pip"])
        if rc != 0:
            return rc or 1
        pip_cmd = [str(py), "-m", "pip"]
    # --no-compile skips bytecode precompilation (compiled lazily on import),
    # which cuts install time roughly in half.
    return subprocess.call(
        [*pip_cmd, "install", "--disable-pip-version-check", "-q", "--no-compile", *PACKAGES]
    )


def _bootstrap():
    required = ["requests", "rapidfuzz", "mutagen", "ytmusicapi", "spotdl", "yt_dlp"]

    def have_all():
        import importlib.util

        try:
            return all(importlib.util.find_spec(name) for name in required)
        except Exception:
            return False

    if have_all():
        return
    venv_dir = Path(
        os.environ.get(
            "SPOTIFY_SAVE_VENV", str(Path.home() / ".local/share/spotify-save/venv")
        )
    ).expanduser()
    py = venv_dir / "bin" / "python"
    if Path(sys.prefix).resolve() == venv_dir.resolve():
        raise SystemExit(
            "spotify-save: Python dependencies are missing from the runtime venv.\n"
            f"Reinstall them by deleting {venv_dir} and running spotify-save again."
        )
    check_code = (
        "import importlib.util, sys; "
        f"sys.exit(0 if all(importlib.util.find_spec(m) for m in {required!r}) else 1)"
    )
    if py.exists():
        if subprocess.call(
            [str(py), "-c", check_code],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) != 0:
            print("[setup] Reinstalling dependencies ...", file=sys.stderr, flush=True)
            rc = _install_deps(py)
            if rc != 0:
                raise SystemExit("[setup] pip install failed; check network access and try again.")
        os.execv(str(py), [str(py), str(Path(__file__).resolve()), *sys.argv[1:]])
    print(f"[setup] Creating virtual environment in {venv_dir} ...", file=sys.stderr, flush=True)
    try:
        uv = _find_uv()
        if uv:
            subprocess.check_call(
                [uv, "venv", "--python", sys.executable, str(venv_dir)],
                stdout=subprocess.DEVNULL,
            )
        else:
            # --without-pip skips ensurepip (~8s); pip comes from the system
            # Python when available (or is bootstrapped lazily by _install_deps).
            subprocess.check_call(
                [sys.executable, "-m", "venv", "--without-pip", str(venv_dir)]
            )
    except Exception as e:
        raise SystemExit(f"[setup] Could not create venv: {e}")
    print(
        "[setup] Installing dependencies (first run only; this may take a minute) ...",
        file=sys.stderr,
        flush=True,
    )
    rc = _install_deps(py)
    if rc != 0:
        raise SystemExit("[setup] pip install failed; check network access and try again.")
    os.execv(str(py), [str(py), str(Path(__file__).resolve()), *sys.argv[1:]])


if __name__ == "__main__":
    _early_exit()
    _bootstrap()

import requests  # noqa: E402
from rapidfuzz import fuzz  # noqa: E402
from mutagen.flac import FLAC, Picture  # noqa: E402
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm  # noqa: E402
from mutagen.oggopus import OggOpus  # noqa: E402
from ytmusicapi import YTMusic  # noqa: E402


UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Safari/537.36"
)
SPOTIFY_SESSION = requests.Session()
SPOTIFY_SESSION.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})

TIDAL_TRACK_RE = re.compile(
    r"https?://(?:listen\.)?tidal\.com/(?:track|browse/track)/(\d+)"
)

HASH_PLAYLIST = "5c94045b048151be305a86df3e5c339309cbe07082e2f7975dbf14b055b06e6b"
HASH_TRACK = "e7b1bf4e95cb3d733d48b442f93006e9712fd504e8b88d7a82e6e3bac9306a6b"
HASH_ALBUM = "0b6ce3511e1b02e4a40fa95440f992acbe85080eb308af9194322d708fc1914f"
HASH_ARTIST_OVERVIEW = "eafb1620d783ece118e72fbfede2b0064483e029d3c1aafafa1c2de0e25a89e7"
HASH_ARTIST_DISCOGRAPHY = "5e07d323febb57b4a56a42abbf781490e58764aa45feb6e3dc0591564fc56599"

DATA_DIR = Path(
    os.environ.get("SPOTIFY_SAVE_DATA", str(Path.home() / ".local/share/spotify-save"))
).expanduser()
CACHE = DATA_DIR / "cache"
SKIP_ITUNES = False

# Server-mode in-flight saves: job_id -> {"status","dest","file","error"}
SAVE_JOBS = {}
SAVE_JOBS_LOCK = threading.Lock()

BANNED_EXTRA_TOKENS = {
    "remix", "rmx", "cover", "karaoke", "instrumental", "live", "sped", "slowed",
    "nightcore", "8d", "female", "reverb", "mashup", "megamix", "tribute",
}

GENRE_MAP = {
    "rap/hip hop": "Hip-Hop/Rap",
    "hip-hop": "Hip-Hop/Rap",
    "hip-hop/rap": "Hip-Hop/Rap",
    "hip hop": "Hip-Hop/Rap",
    "asiatisk musik": "Asian Music",
    "indisk musik": "Indian Music",
    "internationell pop": "International Pop",
    "pop": "Pop",
    "punjabi pop": "Punjabi Pop",
    "r&b": "R&B",
    "reggae": "Reggae",
    "dance": "Dance",
    "new age": "New Age",
    "worldwide": "World",
    "world": "World",
    "filmmusik": "Soundtrack",
    "soundtrack": "Soundtrack",
    "rock": "Rock",
    "elektronisk musik": "Electronic",
    "electronic": "Electronic",
    "alternativ": "Alternative",
    "alternative": "Alternative",
    "övrigt": "Other",
    "jazz": "Jazz",
    "klassisk": "Classical",
    "classical": "Classical",
    "country": "Country",
    "folk": "Folk",
    "blues": "Blues",
    "latin": "Latin",
    "metal": "Metal",
    "soul": "Soul",
    "funk": "Funk",
}


def configure_data_dir(data_dir: Path):
    global DATA_DIR, CACHE
    DATA_DIR = Path(data_dir).expanduser().resolve()
    CACHE = DATA_DIR / "cache"
    for sub in ("itunes", "deezer_search", "deezer_track", "deezer_album"):
        (CACHE / sub).mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "work").mkdir(parents=True, exist_ok=True)


def map_genre(g):
    if not g:
        return None
    return GENRE_MAP.get(g.strip().lower(), g.strip())


def choose_genres(it, dz):
    """Combine iTunes + Deezer genre hints, normalized to English, best first."""
    it_g = map_genre(it.get("genre")) if it else None
    dz_g = [map_genre(g) for g in (dz.get("genres") or [])] if dz else []
    dz_g = [g for g in dz_g if g]
    all_g = []
    for g in ([it_g] if it_g else []) + dz_g:
        if g not in all_g:
            all_g.append(g)
    if not all_g:
        return []
    hiphop = {"Hip-Hop/Rap", "Hip-Hop"}
    best = None
    for g in all_g:
        if g.lower() in {x.lower() for x in hiphop}:
            best = "Hip-Hop/Rap"
            break
    if not best and "Punjabi Pop" in all_g:
        best = "Punjabi Pop"
    if not best and it_g and it_g not in {"New Age", "World", "Other", "Asian Music", "Indian Music", "International Pop"}:
        best = it_g
    if not best:
        for g in dz_g:
            if g not in {"Other"}:
                best = g
                break
    if not best:
        best = all_g[0]
    ordered = [best] + [g for g in all_g if g != best]
    return ordered[:4]


class RateLimiter:
    def __init__(self, min_interval: float):
        self.lock = threading.Lock()
        self.min_interval = min_interval
        self.next_allowed = 0.0

    def wait(self):
        while True:
            with self.lock:
                now = time.monotonic()
                if now >= self.next_allowed:
                    self.next_allowed = now + self.min_interval
                    return
                delay = self.next_allowed - now
            time.sleep(min(delay, 0.25))


DEEZER_LIMIT = RateLimiter(0.14)
APPLE_LIMIT = RateLimiter(2.5)
APPLE_STATE = {"blocked_until": 0.0, "last_status": None}
APPLE_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# General helpers
# ---------------------------------------------------------------------------

def sanitize_component(name: str, max_len: int = 140) -> str:
    s = unicodedata.normalize("NFC", name or "")
    s = s.replace("/", "_").replace("\x00", "")
    s = re.sub(r"[\x00-\x1f\x7f]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[:max_len].rstrip()
    return s or "Untitled"


def parse_spotify_ref(value: str):
    v = (value or "").strip()
    m = re.search(r"spotify\.com/(?:intl-[a-zA-Z-]+/)?(playlist|track|album|artist)/([A-Za-z0-9]+)", v)
    if m:
        return m.group(1).lower(), m.group(2)
    if "spotify.com/" in v:
        m = re.search(r"/(playlist|track|album|artist)/([A-Za-z0-9]{22})", v)
        if m:
            return m.group(1).lower(), m.group(2)
    m = re.match(r"spotify:(playlist|track|album|artist):([A-Za-z0-9]+)", v, re.I)
    if m:
        return m.group(1).lower(), m.group(2)
    if v.startswith(("http://", "https://")):
        try:
            r = SPOTIFY_SESSION.get(v, timeout=20, allow_redirects=True)
            if re.search(r"/(?:playlist|track|album|artist)/", r.url or ""):
                return parse_spotify_ref(r.url)
            m = re.search(
                r"open\.spotify\.com/(?:intl-[a-zA-Z-]+/)?(playlist|track|album|artist)/([A-Za-z0-9]{22})",
                r.text or "",
            )
            if m:
                return m.group(1).lower(), m.group(2)
        except Exception:
            pass
    if re.fullmatch(r"[A-Za-z0-9]{22}", v):
        for kind in ("playlist", "album", "artist", "track"):
            try:
                r = SPOTIFY_SESSION.get(
                    f"https://open.spotify.com/embed/{kind}/{v}", timeout=20
                )
                if r.status_code != 200:
                    continue
                m = re.search(
                    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
                    r.text,
                    re.S,
                )
                if not m:
                    continue
                state = json.loads(m.group(1)).get("props", {}).get("pageProps", {}).get("state") or {}
                ent = (state.get("data") or {}).get("entity") or {}
                if ent.get("id") == v and ent.get("type") == kind:
                    return kind, v
            except Exception:
                continue
    raise ValueError(f"Not a Spotify playlist, album, artist or track link: {value}")


def image_dimensions(data: bytes):
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            w = int.from_bytes(data[26:28], "little") & 0x3FFF
            h = int.from_bytes(data[28:30], "little") & 0x3FFF
            return int(w), int(h)
        if chunk == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return int(w), int(h)
        if chunk == b"VP8X" and len(data) >= 30:
            w = int.from_bytes(data[24:27], "little") + 1
            h = int.from_bytes(data[27:30], "little") + 1
            return int(w), int(h)
    if data[:2] == b"\xff\xd8":
        i, n = 2, len(data)
        while i < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > n:
                break
            seglen = int.from_bytes(data[i : i + 2], "big")
            if marker in (
                0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
            ):
                if i + 7 <= n:
                    h = int.from_bytes(data[i + 3 : i + 5], "big")
                    w = int.from_bytes(data[i + 5 : i + 7], "big")
                    return int(w), int(h)
            i += seglen
    return None, None


def file_hashes(path: Path):
    h256 = hashlib.sha256()
    hmd5 = hashlib.md5()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h256.update(chunk)
            hmd5.update(chunk)
    return h256.hexdigest(), hmd5.hexdigest()


def _picture_info(pic):
    w, h = image_dimensions(pic.data)
    return {
        "mime": pic.mime,
        "width": w,
        "height": h,
        "size_bytes": len(pic.data),
        "picture_type": pic.type,
        "description": pic.desc or "",
    }


M4A_ATOM_TO_CANON = {
    "©nam": "title",
    "©ART": "artist",
    "aART": "albumartist",
    "©alb": "album",
    "©day": "date",
    "©gen": "genre",
    "©cmt": "comment",
    "©too": "encoder",
    "©wrt": "composer",
    "©lyr": "lyrics",
    "cprt": "copyright",
}
M4A_FREEFORM_TO_CANON = {
    "isrc": "isrc",
    "label": "encodedby",
    "encodedby": "encodedby",
    "woas": "woas",
    "bpm": "bpm",
    "initialkey": "initialkey",
    "camelot": "camelot",
    "genres": "genres",
    "album_type": "album_type",
    "explicit": "explicit",
    "playcount": "playcount",
    "added_at": "added_at",
    "added_by": "added_by",
    "spotify_id": "spotify_id",
    "spotify_album_id": "spotify_album_id",
    "spotify_album_url": "spotify_album_url",
    "source_provider": "source_provider",
    "upc": "upc",
}
M4A_FREEFORM_MAP = {
    "isrc": "ISRC",
    "encodedby": "LABEL",
    "woas": "WOAS",
    "bpm": "BPM",
    "initialkey": "INITIALKEY",
    "camelot": "CAMELOT",
    "genres": "GENRES",
    "album_type": "ALBUM_TYPE",
    "explicit": "EXPLICIT",
    "playcount": "PLAYCOUNT",
    "added_at": "ADDED_AT",
    "added_by": "ADDED_BY",
    "spotify_id": "SPOTIFY_ID",
    "spotify_album_id": "SPOTIFY_ALBUM_ID",
    "spotify_album_url": "SPOTIFY_ALBUM_URL",
    "source_provider": "SOURCE_PROVIDER",
    "upc": "UPC",
}


def _m4a_tags_flat(audio):
    """Read MP4/M4A tags into the same canonical names used for FLAC/Opus."""
    grouped = {}

    def add(key, value):
        if value is None:
            return
        val = str(value).strip()
        if not val:
            return
        grouped.setdefault(key, []).append(val)

    tmpo = []
    for key, vals in (audio.tags or {}).items():
        if key == "covr":
            continue
        if key.startswith("----:"):
            name = key.split(":")[-1].lower()
            canon = M4A_FREEFORM_TO_CANON.get(name, name)
            for v in vals:
                s = (
                    bytes(v).decode("utf-8", "replace")
                    if isinstance(v, (bytes, bytearray))
                    else str(v)
                )
                add(canon, s)
        elif key in ("trkn", "disk"):
            number_key = "tracknumber" if key == "trkn" else "discnumber"
            total_key = "tracktotal" if key == "trkn" else "disctotal"
            for pair in vals:
                try:
                    number, total = int(pair[0]), int(pair[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if number:
                    add(number_key, number)
                if total:
                    add(total_key, total)
        elif key == "tmpo":
            tmpo = [str(int(v)) for v in vals if v]
        elif key == "rtng":
            for v in vals:
                add("itunesadvisory", v)
        elif key == "©ART":
            for v in vals:
                for part in str(v).split(";"):
                    add("artist", part.strip())
        elif key in M4A_ATOM_TO_CANON:
            for v in vals:
                add(M4A_ATOM_TO_CANON[key], v)
        else:
            for v in vals:
                add(str(key).lower(), v)
    if "bpm" not in grouped and tmpo:
        grouped["bpm"] = tmpo
    return {k: (v[0] if len(v) == 1 else v) for k, v in sorted(grouped.items())}


def _m4a_picture_info(audio):
    covers = (audio.tags or {}).get("covr") or []
    if not covers:
        return None
    cover = covers[0]
    data = bytes(cover)
    image_format = getattr(cover, "imageformat", None)
    mime = "image/png" if image_format == MP4Cover.FORMAT_PNG else "image/jpeg"
    width, height = image_dimensions(data)
    return {
        "mime": mime,
        "width": width,
        "height": height,
        "size_bytes": len(data),
        "picture_type": 3,
        "description": "Cover",
    }


def read_audio(path: Path):
    """Read tags, embedded cover and audio info from a FLAC, Opus or M4A file."""
    ext = path.suffix.lower().lstrip(".")
    tags = {}
    pic_info = None
    if ext in ("m4a", "mp4"):
        audio = MP4(str(path))
        info = audio.info
        length = float(info.length)
        channels = int(info.channels)
        sample_rate = int(info.sample_rate)
        bits_per_sample = None
        audio_md5_hex = None
        for k, v in _m4a_tags_flat(audio).items():
            tags[k.lower()] = v if isinstance(v, list) else [str(v)]
        pic_info = _m4a_picture_info(audio)
    elif ext == "opus":
        audio = OggOpus(str(path))
        info = audio.info
        length = float(info.length)
        channels = int(info.channels)
        sample_rate = 48000  # Opus always decodes at 48 kHz
        bits_per_sample = None
        audio_md5_hex = None
        for k, vals in (audio.tags or {}).items():
            if isinstance(vals, str):
                vals = [vals]
            for v in vals:
                tags.setdefault(k.lower(), []).append(str(v))
        mbp = tags.get("metadata_block_picture")
        if mbp:
            try:
                pic_info = _picture_info(Picture(base64.b64decode(mbp[0])))
            except Exception:
                pic_info = None
        # Cover is stored as a Vorbis comment; keep it out of the exported
        # embedded_tags (matches FLAC, where the cover is a separate block).
        tags.pop("metadata_block_picture", None)
    else:
        audio = FLAC(str(path))
        info = audio.info
        length = float(info.length)
        channels = int(info.channels)
        sample_rate = int(info.sample_rate)
        bits_per_sample = int(info.bits_per_sample)
        audio_md5_hex = (
            format(info.md5_signature, "032x")
            if hasattr(info, "md5_signature")
            else None
        )
        for k, vals in (audio.tags or {}).items():
            if isinstance(vals, str):
                vals = [vals]
            for v in vals:
                tags.setdefault(k.lower(), []).append(str(v))
        if audio.pictures:
            pic_info = _picture_info(audio.pictures[0])
    tags_flat = {k: (v[0] if len(v) == 1 else v) for k, v in sorted(tags.items())}
    sha256, md5 = file_hashes(path)
    st = path.stat()
    source_url = None
    c = tags.get("comment")
    if c:
        m = re.search(r"https?://[^\s]+", c[0])
        if m:
            source_url = m.group(0).rstrip(").,;")
    tidal_url = None
    if source_url:
        m = TIDAL_TRACK_RE.search(source_url)
        if m:
            tidal_url = f"https://tidal.com/track/{m.group(1)}"
    yt_url = None
    if source_url and re.search(
        r"(?:youtube\.com|youtu\.be|music\.youtube\.com)", source_url, re.I
    ):
        yt_url = source_url
    yt_id = None
    if yt_url:
        m = re.search(r"[?&]v=([A-Za-z0-9_-]{6,})", yt_url)
        if m:
            yt_id = m.group(1)
    return {
        "tags": tags_flat,
        "picture": pic_info,
        "info": {
            "length": length,
            "channels": channels,
            "sample_rate": sample_rate,
            "bits_per_sample": bits_per_sample,
        },
        "sha256": sha256,
        "md5": md5,
        "size_bytes": st.st_size,
        "source_url": source_url,
        "tidal_url": tidal_url,
        "youtube_url": yt_url,
        "youtube_video_id": yt_id,
        "audio_md5_hex": audio_md5_hex,
    }


# ---------------------------------------------------------------------------
# Spotify metadata fetch (partner GraphQL API via anonymous embed token)
# ---------------------------------------------------------------------------

def get_embed_token(kind: str, sid: str) -> str:
    url = f"https://open.spotify.com/embed/{kind}/{sid}"
    r = SPOTIFY_SESSION.get(url, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"Spotify embed page returned HTTP {r.status_code} for {url}")
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        r.text,
        re.S,
    )
    if not m:
        raise RuntimeError(f"Spotify embed page format changed ({url})")
    data = json.loads(m.group(1))
    try:
        token = data["props"]["pageProps"]["state"]["settings"]["session"]["accessToken"]
    except Exception:
        token = None
    if not token:
        def find(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    if k == "accessToken" and isinstance(v, str) and len(v) > 20:
                        return v
                    found = find(v)
                    if found:
                        return found
            elif isinstance(o, list):
                for v in o:
                    found = find(v)
                    if found:
                        return found
            return None

        token = find(data)
    if not token:
        raise RuntimeError(f"Could not obtain a Spotify embed token ({url})")
    return token


def partner_query(kind, sid, token_box, operation, variables, sha256_hash):
    url = "https://api-partner.spotify.com/pathfinder/v2/query"
    body = {
        "variables": variables,
        "operationName": operation,
        "extensions": {"persistedQuery": {"version": 1, "sha256Hash": sha256_hash}},
    }
    last_err = None
    for attempt in range(3):
        if not token_box.get("token"):
            token_box["token"] = get_embed_token(kind, sid)
        headers = {
            "Authorization": f"Bearer {token_box['token']}",
            "Content-Type": "application/json",
            "App-Platform": "WebPlayer",
            "Accept": "application/json",
            "User-Agent": UA,
            "Origin": "https://open.spotify.com",
            "Referer": "https://open.spotify.com/",
        }
        try:
            r = SPOTIFY_SESSION.post(url, headers=headers, json=body, timeout=30)
        except requests.RequestException as e:
            last_err = RuntimeError(str(e))
            time.sleep(1.2 * (attempt + 1))
            continue
        if r.status_code == 200:
            try:
                data = r.json()
            except ValueError:
                last_err = RuntimeError("invalid JSON from Spotify API")
                time.sleep(1.0)
                continue
            if data.get("errors"):
                if attempt == 0:
                    token_box["token"] = None
                    continue
                raise RuntimeError(
                    "Spotify API error: " + json.dumps(data["errors"], ensure_ascii=False)[:600]
                )
            return data
        last_err = RuntimeError(f"Spotify API HTTP {r.status_code}: {r.text[:300]}")
        if r.status_code in (401, 403):
            token_box["token"] = None
            time.sleep(0.8 * (attempt + 1))
            continue
        if r.status_code >= 500:
            time.sleep(1.2 * (attempt + 1))
            continue
        break
    raise RuntimeError(f"Spotify API request failed: {last_err}")


def fetch_playlist(sid: str, workdir: Path):
    workdir.mkdir(parents=True, exist_ok=True)
    for old in workdir.glob("pf_resp_*.json"):
        try:
            old.unlink()
        except OSError:
            pass
    token_box = {}
    offset = 0
    limit = 100
    p0 = None
    total = None
    items = []
    while True:
        data = partner_query(
            "playlist",
            sid,
            token_box,
            "fetchPlaylist",
            {
                "uri": f"spotify:playlist:{sid}",
                "offset": offset,
                "limit": limit,
                "enableWatchFeedEntrypoint": False,
                "includeEpisodeContentRatingsV2": False,
            },
            HASH_PLAYLIST,
        )
        pv = (data.get("data") or {}).get("playlistV2")
        if not pv:
            raise RuntimeError("Playlist not found or is not public")
        (workdir / f"pf_resp_{offset}.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )
        if p0 is None:
            p0 = pv
        content = pv.get("content") or {}
        page_items = content.get("items") or []
        total = content.get("totalCount", total)
        items.extend(page_items)
        offset += limit
        if not page_items or (total is not None and offset >= int(total)) or len(page_items) < limit:
            break
        time.sleep(0.4)

    sources = []
    try:
        imgs = p0.get("images") or {}
        for img_item in imgs.get("items") or []:
            for s in img_item.get("sources") or []:
                if s.get("url"):
                    sources.append(
                        {"url": s["url"], "width": s.get("width"), "height": s.get("height")}
                    )
        if not sources:
            srcs = p0["visualIdentity"]["squareCoverImage"]["image"]["data"]["sources"]
            sources = [
                {
                    "url": s["url"],
                    "width": s.get("maxWidth"),
                    "height": s.get("maxHeight"),
                    "format": s.get("imageFormat"),
                }
                for s in srcs
                if s.get("url")
            ]
    except Exception:
        pass

    subject = {
        "kind": "playlist",
        "id": sid,
        "name": p0.get("name") or f"Playlist {sid}",
        "description": p0.get("description") or "",
        "owner": ((p0.get("ownerV2") or {}).get("data") or {}).get("name"),
        "owner_uri": ((p0.get("ownerV2") or {}).get("data") or {}).get("uri"),
        "url": f"https://open.spotify.com/playlist/{sid}",
        "uri": p0.get("uri"),
        "total_items": len(items),
        "followers": p0.get("followers"),
        "revision_id": p0.get("revisionId"),
        "share_url": (p0.get("sharingInfo") or {}).get("shareUrl"),
        "cover_sources": sources,
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    brief = {
        "kind": "playlist",
        "id": sid,
        "name": subject["name"],
        "owner": subject["owner"],
        "total_items": len(items),
        "totalCount_field": total,
        "retrieved_at": subject["retrieved_at"],
    }
    (workdir / "meta_brief.json").write_text(
        json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return subject, items


def fetch_track(sid: str, workdir: Path):
    workdir.mkdir(parents=True, exist_ok=True)
    token_box = {}
    data = partner_query(
        "track", sid, token_box, "getTrack", {"uri": f"spotify:track:{sid}"}, HASH_TRACK
    )
    (workdir / "track_resp.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    tr = (data.get("data") or {}).get("trackUnion")
    if not tr or tr.get("__typename") != "Track":
        raise RuntimeError("Track not found, or link is not a Spotify track")
    name = (tr.get("name") or "").strip()
    artists = []
    for group_key in ("firstArtist", "otherArtists"):
        for a in ((tr.get(group_key) or {}).get("items") or []):
            n = (((a or {}).get("profile") or {}).get("name") or "").strip()
            if n and n not in artists:
                artists.append(n)
    if not artists:
        raise RuntimeError(f"No artist metadata returned for track {sid}")
    album = tr.get("albumOfTrack") or {}
    album_name = (album.get("name") or "").strip()
    if not name or not album_name:
        raise RuntimeError(f"Incomplete Spotify metadata for track {sid}")
    sources = []
    for s in ((album.get("coverArt") or {}).get("sources") or []):
        if s.get("url"):
            sources.append({"url": s["url"], "width": s.get("width"), "height": s.get("height")})
    subject = {
        "kind": "track",
        "id": sid,
        "name": f"{artists[0]} - {name}",
        "title": name,
        "artists": artists,
        "album": album_name,
        "description": "",
        "owner": artists[0],
        "owner_uri": None,
        "url": f"https://open.spotify.com/track/{sid}",
        "uri": tr.get("uri"),
        "total_items": 1,
        "followers": None,
        "revision_id": None,
        "share_url": (tr.get("sharingInfo") or {}).get("shareUrl"),
        "cover_sources": sources,
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    brief = {
        "kind": "track",
        "id": sid,
        "name": subject["name"],
        "title": name,
        "artists": artists,
        "album": album_name,
        "retrieved_at": subject["retrieved_at"],
    }
    (workdir / "meta_brief.json").write_text(
        json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return subject, tr


def _album_item_sort_key(it):
    tr = (it or {}).get("track") or (it or {})
    try:
        return (int(tr.get("discNumber") or 1), int(tr.get("trackNumber") or 0))
    except Exception:
        return (1, 0)


def fetch_album(sid: str, workdir: Path):
    workdir.mkdir(parents=True, exist_ok=True)
    for old in workdir.glob("album_resp_*.json"):
        try:
            old.unlink()
        except OSError:
            pass
    token_box = {}
    offset = 0
    limit = 100
    p0 = None
    total = None
    items = []
    for _page in range(50):
        data = partner_query(
            "album",
            sid,
            token_box,
            "getAlbum",
            {"uri": f"spotify:album:{sid}", "offset": offset, "limit": limit},
            HASH_ALBUM,
        )
        al = (data.get("data") or {}).get("albumUnion")
        if not al or al.get("__typename") != "Album":
            raise RuntimeError("Album not found, or link is not a Spotify album")
        (workdir / f"album_resp_{offset}.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )
        if p0 is None:
            p0 = al
        trblock = al.get("tracksV2") or al.get("tracks") or {}
        page_items = trblock.get("items") or []
        if total is None:
            total = trblock.get("totalCount")
        items.extend(page_items)
        if not page_items:
            break
        offset += len(page_items)
        if total is not None and len(items) >= int(total):
            break
        time.sleep(0.4)
    items.sort(key=_album_item_sort_key)

    album_name = (p0.get("name") or "").strip()
    if not album_name:
        raise RuntimeError(f"Incomplete Spotify metadata for album {sid}")
    album_artists = []
    artist_items = (p0.get("artists") or {}).get("items") or []
    for a in artist_items:
        n = (((a or {}).get("profile") or {}).get("name") or "").strip()
        if n and n not in album_artists:
            album_artists.append(n)
    if not album_artists:
        raise RuntimeError(f"No artist metadata returned for album {sid}")
    first_artist = artist_items[0] or {}
    date_info = p0.get("date") or {}
    iso = date_info.get("isoString") or ""
    date = iso[:10] if iso else ""
    sources = []
    for s in ((p0.get("coverArt") or {}).get("sources") or []):
        if s.get("url"):
            sources.append({"url": s["url"], "width": s.get("width"), "height": s.get("height")})
    sources.sort(key=lambda s: (s.get("width") or 0) * (s.get("height") or 0), reverse=True)
    copyright_txt = "; ".join(
        c.get("text", "")
        for c in ((p0.get("copyright") or {}).get("items") or [])
        if c.get("text")
    ) or None
    album_artist = album_artists[0] if len(album_artists) == 1 else ", ".join(album_artists)
    subject = {
        "kind": "album",
        "id": sid,
        "name": f"{album_artists[0]} - {album_name}",
        "title": album_name,
        "album": album_name,
        "album_name": album_name,
        "artists": album_artists,
        "album_artist": album_artist,
        "description": "",
        "owner": album_artists[0],
        "owner_uri": first_artist.get("uri"),
        "url": f"https://open.spotify.com/album/{sid}",
        "uri": p0.get("uri") or f"spotify:album:{sid}",
        "total_items": len(items),
        "followers": None,
        "revision_id": None,
        "share_url": (p0.get("sharingInfo") or {}).get("shareUrl"),
        "cover_sources": sources,
        "release_date": date,
        "release_date_precision": date_info.get("precision"),
        "album_type": (p0.get("type") or "").lower() or None,
        "label": p0.get("label"),
        "copyright": copyright_txt,
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    brief = {
        "kind": "album",
        "id": sid,
        "name": subject["name"],
        "title": album_name,
        "artists": album_artists,
        "total_items": len(items),
        "totalCount_field": total,
        "retrieved_at": subject["retrieved_at"],
    }
    (workdir / "meta_brief.json").write_text(
        json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return subject, items


def _artist_release_sort_key(item):
    rid, rel = item
    date_info = rel.get("date") or {}
    iso = date_info.get("isoString") or ""
    year = date_info.get("year")
    if iso:
        key = iso
    elif year:
        key = f"{int(year):04d}-01-01"
    else:
        key = "9999-99-99"
    return (0 if iso or year else 1, key, (rel.get("name") or "").lower(), rid)


def _fetch_artist_release_album(rid: str, artist_sid: str, token_box, workdir: Path):
    """Fetch an albumUnion (with all tracks) using an artist work dir/context."""
    offset = 0
    limit = 100
    first = None
    items = []
    total = None
    for _page in range(50):
        data = partner_query(
            "artist",
            artist_sid,
            token_box,
            "getAlbum",
            {"uri": f"spotify:album:{rid}", "offset": offset, "limit": limit},
            HASH_ALBUM,
        )
        al = (data.get("data") or {}).get("albumUnion")
        if not al or al.get("__typename") != "Album":
            raise RuntimeError(f"album metadata missing for {rid}")
        if first is None:
            first = al
        block = al.get("tracksV2") or al.get("tracks") or {}
        page_items = block.get("items") or []
        if total is None:
            total = block.get("totalCount")
        items.extend(page_items)
        if not page_items:
            break
        offset += len(page_items)
        if total is not None and len(items) >= int(total):
            break
        if total is None and len(page_items) < limit:
            break
        time.sleep(0.2)
    if first is None:
        raise RuntimeError(f"album metadata missing for {rid}")
    return first, items


def fetch_artist(sid: str, workdir: Path):
    workdir.mkdir(parents=True, exist_ok=True)
    for old in workdir.glob("artist_disco_*.json"):
        try:
            old.unlink()
        except OSError:
            pass
    token_box = {}
    ov = partner_query(
        "artist",
        sid,
        token_box,
        "queryArtistOverview",
        {
            "uri": f"spotify:artist:{sid}",
            "locale": "",
            "preReleaseV2": False,
            "includeMusicVideoPreviews": False,
        },
        HASH_ARTIST_OVERVIEW,
    )
    (workdir / "artist_overview.json").write_text(
        json.dumps(ov, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    au = (ov.get("data") or {}).get("artistUnion")
    if not au or au.get("__typename") != "Artist":
        raise RuntimeError("Artist not found, or link is not a Spotify artist")
    profile = au.get("profile") or {}
    artist_name = (profile.get("name") or "").strip()
    if not artist_name:
        raise RuntimeError(f"Incomplete Spotify metadata for artist {sid}")

    # Paginated complete discography (albums, EPs, singles).
    offset = 0
    limit = 50
    groups = []
    total_groups = None
    for _page in range(100):
        data = partner_query(
            "artist",
            sid,
            token_box,
            "queryArtistDiscographyAll",
            {
                "uri": f"spotify:artist:{sid}",
                "offset": offset,
                "limit": limit,
                "order": "DATE_DESC",
            },
            HASH_ARTIST_DISCOGRAPHY,
        )
        disc = (
            ((data.get("data") or {}).get("artistUnion") or {}).get("discography") or {}
        )
        all_block = disc.get("all") or {}
        page_items = all_block.get("items") or []
        if total_groups is None:
            total_groups = all_block.get("totalCount")
        (workdir / f"artist_disco_{offset}.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )
        groups.extend(page_items)
        offset += len(page_items)
        if not page_items:
            break
        if total_groups is not None and offset >= int(total_groups):
            break
        if total_groups is None and len(page_items) < limit:
            break
        time.sleep(0.3)

    releases = {}
    for group in groups:
        for rel in ((group or {}).get("releases") or {}).get("items") or []:
            rid = rel.get("id") or ((rel.get("uri") or "").split(":")[-1])
            if rid and rid not in releases:
                releases[rid] = rel
    ordered = sorted(releases.items(), key=_artist_release_sort_key)

    bio = ((profile.get("biography") or {}).get("text") or "").strip()
    bio = html_lib.unescape(bio)
    external_links = []
    for link in ((profile.get("externalLinks") or {}).get("items") or []):
        if link.get("url"):
            external_links.append(
                {"name": link.get("name") or "link", "url": link.get("url")}
            )

    avatar_sources = []
    for s in (
        (((au.get("visuals") or {}).get("avatarImage") or {}).get("sources")) or []
    ):
        if s.get("url"):
            avatar_sources.append(
                {
                    "url": s["url"],
                    "width": s.get("width"),
                    "height": s.get("height"),
                }
            )
    avatar_sources.sort(
        key=lambda s: (s.get("width") or 0) * (s.get("height") or 0), reverse=True
    )
    header_sources = []
    for s in (
        (((au.get("headerImage") or {}).get("data") or {}).get("sources")) or []
    ):
        if s.get("url"):
            header_sources.append(
                {
                    "url": s["url"],
                    "width": s.get("maxWidth") or s.get("width"),
                    "height": s.get("maxHeight") or s.get("height"),
                }
            )
    header_sources.sort(
        key=lambda s: (s.get("width") or 0) * (s.get("height") or 0), reverse=True
    )

    release_summaries = []
    release_entries = []
    release_errors = []
    running_pos = 0
    n_rel = len(ordered)
    print(f"  Artist: {artist_name} — {n_rel} release(s) in discography", flush=True)
    for idx, (rid, rel_meta) in enumerate(ordered, 1):
        rel_name = (rel_meta.get("name") or "").strip() or f"Release {rid}"
        try:
            al, items = _fetch_artist_release_album(rid, sid, token_box, workdir)
        except Exception as e:  # noqa
            print(f"    WARN: release {rid} ({rel_name}) failed: {e}", flush=True)
            release_errors.append({"id": rid, "name": rel_name, "error": str(e)})
            release_summaries.append(
                {
                    "position": idx,
                    "id": rid,
                    "name": rel_name,
                    "type": (rel_meta.get("type") or "").lower() or None,
                    "release_date": (rel_meta.get("date") or {}).get("isoString", "")[:10],
                    "url": f"https://open.spotify.com/album/{rid}",
                    "uri": f"spotify:album:{rid}",
                    "track_count": 0,
                    "error": str(e),
                }
            )
            continue
        album_name = (al.get("name") or rel_name).strip()
        album_artists = []
        for a in ((al.get("artists") or {}).get("items") or []):
            n = (((a or {}).get("profile") or {}).get("name") or "").strip()
            if n and n not in album_artists:
                album_artists.append(n)
        if not album_artists:
            album_artists = [artist_name]
        date_info = al.get("date") or rel_meta.get("date") or {}
        iso = date_info.get("isoString") or ""
        date = iso[:10] if iso else (
            f"{int(date_info['year']):04d}" if date_info.get("year") else ""
        )
        cover_sources = []
        for s in ((al.get("coverArt") or {}).get("sources") or []):
            if s.get("url"):
                cover_sources.append(
                    {"url": s["url"], "width": s.get("width"), "height": s.get("height")}
                )
        if not cover_sources:
            for s in ((rel_meta.get("coverArt") or {}).get("sources") or []):
                if s.get("url"):
                    cover_sources.append(
                        {"url": s["url"], "width": s.get("width"), "height": s.get("height")}
                    )
        cover_sources.sort(
            key=lambda s: (s.get("width") or 0) * (s.get("height") or 0), reverse=True
        )
        copyright_txt = "; ".join(
            c.get("text", "")
            for c in ((al.get("copyright") or {}).get("items") or [])
            if c.get("text")
        ) or None
        album_type = (
            (al.get("type") or rel_meta.get("type") or "").lower() or None
        )
        album_artist = (
            album_artists[0] if len(album_artists) == 1 else ", ".join(album_artists)
        )
        items = sorted(items, key=_album_item_sort_key)
        release_subject = {
            "kind": "album",
            "id": rid,
            "name": f"{album_artists[0]} - {album_name}",
            "title": album_name,
            "album": album_name,
            "album_name": album_name,
            "artists": album_artists,
            "album_artist": album_artist,
            "url": f"https://open.spotify.com/album/{rid}",
            "uri": al.get("uri") or rel_meta.get("uri") or f"spotify:album:{rid}",
            "total_items": len(items),
            "share_url": (al.get("sharingInfo") or {}).get("shareUrl")
            or (rel_meta.get("sharingInfo") or {}).get("shareUrl"),
            "cover_sources": cover_sources,
            "release_date": date,
            "release_date_precision": date_info.get("precision"),
            "album_type": album_type,
            "label": al.get("label"),
            "copyright": copyright_txt,
        }
        start_pos = running_pos + 1
        running_pos += len(items)
        release_summaries.append(
            {
                "position": idx,
                "id": rid,
                "name": album_name,
                "type": album_type,
                "release_date": date,
                "url": f"https://open.spotify.com/album/{rid}",
                "uri": release_subject["uri"],
                "artists": album_artists,
                "album_artist": album_artist,
                "track_count": len(items),
                "track_start": start_pos,
                "track_end": running_pos,
                "label": al.get("label"),
                "copyright": copyright_txt,
                "cover_url": cover_sources[0]["url"] if cover_sources else None,
            }
        )
        release_entries.append(
            {"release_id": rid, "subject": release_subject, "items": items}
        )
        if idx == 1 or idx % 10 == 0 or idx == n_rel:
            print(
                f"    fetched release {idx}/{n_rel} ({running_pos} tracks so far)",
                flush=True,
            )
        time.sleep(0.15)

    stats = au.get("stats") or {}
    subject = {
        "kind": "artist",
        "id": sid,
        "name": artist_name,
        "title": artist_name,
        "description": bio,
        "owner": artist_name,
        "owner_uri": f"spotify:artist:{sid}",
        "url": f"https://open.spotify.com/artist/{sid}",
        "uri": au.get("uri") or f"spotify:artist:{sid}",
        "total_items": running_pos,
        "followers": stats.get("followers"),
        "monthly_listeners": stats.get("monthlyListeners"),
        "world_rank": stats.get("worldRank"),
        "revision_id": None,
        "share_url": (au.get("sharingInfo") or {}).get("shareUrl"),
        "cover_sources": avatar_sources,
        "header_image_sources": header_sources,
        "external_links": external_links,
        "releases": release_summaries,
        "release_count": sum(1 for r in release_summaries if not r.get("error")),
        "release_errors": release_errors,
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    brief = {
        "kind": "artist",
        "id": sid,
        "name": artist_name,
        "releases": len(release_summaries),
        "releases_fetched": subject["release_count"],
        "total_items": running_pos,
        "release_errors": len(release_errors),
        "retrieved_at": subject["retrieved_at"],
    }
    (workdir / "meta_brief.json").write_text(
        json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return subject, release_entries


# ---------------------------------------------------------------------------
# Enrichment: Deezer + iTunes Search API
# ---------------------------------------------------------------------------

def norm_text(s: str) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s).lower()
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
    s = re.sub(r"\((?:feat|ft|featuring|with)\b[^)]*\)", " ", s)
    s = re.sub(r"\[(?:feat|ft|featuring|with)\b[^\]]*\]", " ", s)
    s = re.sub(r"[^0-9a-z\u00c0-\uffff]+", " ", s)
    return " ".join(s.split())


def split_artists(s: str):
    if not s:
        return []
    parts = re.split(
        r"\s*(?:,|&|;|/|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b|\bx\b|\bwith\b|\band\b)\s*",
        s,
        flags=re.I,
    )
    return [p.strip() for p in parts if p and p.strip()]


def artist_match(sp_artists, cand_artist_str):
    if not cand_artist_str:
        return False, 0.0
    nc = norm_text(cand_artist_str)
    cand_parts = [norm_text(a) for a in split_artists(cand_artist_str)]
    matched = []
    for a in sp_artists:
        na = norm_text(a)
        if not na:
            matched.append(False)
            continue
        hit = (f" {na} " in f" {nc} ") or any(
            fuzz.ratio(na, cp) >= 92 or (len(na) >= 4 and f" {na} " in f" {cp} ")
            for cp in cand_parts
        )
        matched.append(hit)
    primary_hit = bool(matched and matched[0])
    frac = sum(1 for x in matched if x) / max(1, len(matched))
    return primary_hit, frac * 100.0


def score_candidate(sp, cand_title, cand_artist, cand_album, cand_dur_ms):
    nt = norm_text(sp["title"])
    nc = norm_text(cand_title)
    if not nt or not nc:
        return None
    base_title = fuzz.ratio(nt, nc)
    extra = set(nc.split()) - set(nt.split()) - {
        "feat", "ft", "the", "a", "an", "version", "remastered", "remaster", "edit", "from",
    }
    if extra & BANNED_EXTRA_TOKENS:
        return None
    a_ok, a_score = artist_match(sp["artists"], cand_artist)
    if not a_ok:
        return None
    na = norm_text(sp["album"])
    nalb = norm_text(cand_album)
    album_sim = max(fuzz.ratio(na, nalb), fuzz.token_set_ratio(na, nalb)) if na and nalb else 0.0
    diff = abs(int(cand_dur_ms) - int(sp["duration_ms"])) if cand_dur_ms else 99999
    if diff > 8000:
        return None
    if base_title < 85:
        return None
    dur_score = max(0.0, 100.0 - diff / 70.0)
    total = base_title * 0.55 + a_score * 0.15 + album_sim * 0.15 + dur_score * 0.15
    if nt == nc:
        total += 5
    if diff <= 1500:
        total += 3
    return {
        "score": round(total, 2),
        "title_sim": round(base_title, 1),
        "artist_score": round(a_score, 1),
        "album_sim": round(album_sim, 1),
        "dur_diff_ms": diff,
    }


def read_cache(path: Path):
    if path.exists() and path.stat().st_size > 0:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "error" in data and not data.get("data") and not data.get("results"):
                return None
            return data
        except Exception:
            return None
    return None


def write_cache(path: Path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def itunes_search(term, country):
    key = re.sub(r"[^a-zA-Z0-9]+", "_", f"{country}_{term}")[:140]
    cache_file = CACHE / "itunes" / f"{key}.json"
    cached = read_cache(cache_file)
    if cached is not None:
        return cached.get("results", []) if isinstance(cached, dict) else []
    if SKIP_ITUNES:
        return []
    for attempt in range(3):
        APPLE_LIMIT.wait()
        with APPLE_LOCK:
            if time.time() < APPLE_STATE["blocked_until"]:
                return []
        try:
            r = SPOTIFY_SESSION.get(
                "https://itunes.apple.com/search",
                params={"term": term, "entity": "song", "limit": 12, "country": country},
                timeout=15,
            )
            APPLE_STATE["last_status"] = r.status_code
            if r.status_code == 200:
                data = r.json()
                write_cache(cache_file, data)
                return data.get("results", [])
            if r.status_code in (403, 429):
                if attempt < 2:
                    time.sleep(20 * (attempt + 1))
                    continue
                with APPLE_LOCK:
                    APPLE_STATE["blocked_until"] = time.time() + 600
                return []
        except Exception:
            pass
        time.sleep(2.0)
    return []


def deezer_get(path, cache_file: Path, params=None):
    cached = read_cache(cache_file)
    if cached is not None:
        return cached
    for attempt in range(6):
        DEEZER_LIMIT.wait()
        try:
            r = SPOTIFY_SESSION.get(f"https://api.deezer.com/{path}", params=params, timeout=15)
            if r.status_code != 200:
                time.sleep(1.5 * (attempt + 1))
                continue
            data = r.json()
            if isinstance(data, dict) and "error" in data:
                code = (data.get("error") or {}).get("code")
                wait = 3.0 * (attempt + 1) if code == 4 else 2.0
                time.sleep(wait)
                continue
            write_cache(cache_file, data)
            return data
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return {}


def deezer_search(term, tag=""):
    key = re.sub(r"[^a-zA-Z0-9]+", "_", term)[:120]
    if tag:
        key = f"{key}__{tag}"
    cache_file = CACHE / "deezer_search" / f"{key}.json"
    data = deezer_get("search", cache_file, params={"q": term, "limit": 15})
    return data.get("data", []) if isinstance(data, dict) else []


def match_itunes(sp):
    primary = sp["artists"][0] if sp["artists"] else ""
    terms = [
        (f"{sp['title']} {primary}".strip(), "IN"),
        (f"{sp['title']} {primary}".strip(), "US"),
        (f"{sp['title']} {primary} {sp['album']}".strip(), "US"),
    ]
    for term, country in terms:
        results = itunes_search(term, country)
        scored = []
        for r in results:
            sc = score_candidate(
                sp,
                r.get("trackName", ""),
                r.get("artistName", ""),
                r.get("collectionName", ""),
                r.get("trackTimeMillis"),
            )
            if sc:
                scored.append((sc["score"], r, sc))
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            top_score, top_r, top_sc = scored[0]
            margin = top_score - (scored[1][0] if len(scored) > 1 else 0)
            au = top_r.get("artworkUrl100") or ""
            art = re.sub(r"/\d+x\d+bb\.(?:jpg|png)$", "/3000x3000bb.jpg", au) if au else ""
            return {
                "match": top_sc,
                "margin": round(margin, 2),
                "country": country,
                "track_id": top_r.get("trackId"),
                "track_name": top_r.get("trackName"),
                "artist_name": top_r.get("artistName"),
                "collection_name": top_r.get("collectionName"),
                "collection_id": top_r.get("collectionId"),
                "track_number": top_r.get("trackNumber"),
                "track_count": top_r.get("trackCount"),
                "disc_number": top_r.get("discNumber"),
                "disc_count": top_r.get("discCount"),
                "genre": top_r.get("primaryGenreName"),
                "release_date": (top_r.get("releaseDate") or "")[:10],
                "duration_ms": top_r.get("trackTimeMillis"),
                "artwork_url": art,
                "collection_view_url": top_r.get("collectionViewUrl"),
                "track_view_url": top_r.get("trackViewUrl"),
                "explicit": top_r.get("trackExplicitness") == "explicit",
            }
    return None


def score_candidate_relaxed(sp, cand_title, cand_artist, cand_album, cand_dur_ms):
    """Fallback for compilation/various-artist or alternate-primary listings."""
    nt = norm_text(sp["title"])
    nc = norm_text(cand_title)
    if not nt or not nc or nt != nc:
        return None
    na = norm_text(sp["album"])
    nalb = norm_text(cand_album)
    if not na or not nalb:
        return None
    album_sim = max(fuzz.ratio(na, nalb), fuzz.token_set_ratio(na, nalb))
    if album_sim < 95:
        return None
    diff = abs(int(cand_dur_ms) - int(sp["duration_ms"])) if cand_dur_ms else 99999
    if diff > 2000:
        return None
    ncand = norm_text(cand_artist)
    any_artist = False
    for a in sp["artists"]:
        aa = norm_text(a)
        if not aa:
            continue
        if f" {aa} " in f" {ncand} " or fuzz.token_set_ratio(aa, ncand) >= 90 or fuzz.ratio(aa, ncand) >= 92:
            any_artist = True
            break
    if not any_artist and not (album_sim >= 99 and diff <= 1000):
        return None
    base = 93.0 if any_artist else 91.0
    return {
        "score": round(base + max(0.0, 2.0 - diff / 1000.0), 2),
        "title_sim": 100.0,
        "artist_score": 100.0 if any_artist else 0.0,
        "album_sim": round(album_sim, 1),
        "dur_diff_ms": diff,
        "relaxed": True,
    }


def make_deezer_result(top_score, margin, top_r, top_sc):
    dz_id = top_r.get("id")
    td = deezer_get(f"track/{dz_id}", CACHE / "deezer_track" / f"{dz_id}.json") if dz_id else {}
    album_id = (td.get("album") or {}).get("id") or (top_r.get("album") or {}).get("id")
    ad = deezer_get(f"album/{album_id}", CACHE / "deezer_album" / f"{album_id}.json") if album_id else {}
    genres = []
    if isinstance(ad.get("genres"), dict):
        genres = [g.get("name") for g in ad["genres"].get("data", []) if g.get("name")]
    contributors = [c.get("name") for c in (td.get("contributors") or []) if c.get("name")]
    return {
        "match": top_sc,
        "margin": round(margin, 2),
        "id": dz_id,
        "title": td.get("title") or top_r.get("title"),
        "artist": (td.get("artist") or {}).get("name") or (top_r.get("artist") or {}).get("name"),
        "contributors": contributors,
        "album": (td.get("album") or {}).get("title") or (top_r.get("album") or {}).get("title"),
        "album_id": album_id,
        "duration": td.get("duration") or top_r.get("duration"),
        "isrc": td.get("isrc") or top_r.get("isrc"),
        "track_position": td.get("track_position"),
        "disk_number": td.get("disk_number"),
        "release_date": td.get("release_date"),
        "explicit": td.get("explicit_lyrics"),
        "bpm": td.get("bpm") or None,
        "label": ad.get("label"),
        "genres": genres,
        "nb_tracks": ad.get("nb_tracks"),
        "record_type": ad.get("record_type"),
        "cover_xl": (td.get("album") or {}).get("cover_xl") or (top_r.get("album") or {}).get("cover_xl"),
    }


def match_deezer(sp):
    primary = sp["artists"][0] if sp["artists"] else ""
    queries = [
        (f"{sp['title']} {primary}".strip(), ""),
        (f"{norm_text(sp['title'])} {norm_text(primary)}".strip(), "norm"),
        (f"{sp['title']} {sp['album']} {primary}".strip(), "album"),
    ]
    relaxed_pool = []
    for term, tag in queries:
        results = deezer_search(term, tag)
        scored = []
        for r in results:
            rt = r.get("title", "")
            ra = (r.get("artist") or {}).get("name", "")
            ral = (r.get("album") or {}).get("title", "")
            rd = (r.get("duration") or 0) * 1000
            sc = score_candidate(sp, rt, ra, ral, rd)
            if sc:
                scored.append((sc["score"], r, sc))
            else:
                rsc = score_candidate_relaxed(sp, rt, ra, ral, rd)
                if rsc:
                    relaxed_pool.append((rsc["score"], r, rsc))
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            top_score, top_r, top_sc = scored[0]
            margin = top_score - (scored[1][0] if len(scored) > 1 else 0)
            return make_deezer_result(top_score, margin, top_r, top_sc)
    if relaxed_pool:
        relaxed_pool.sort(key=lambda x: x[0], reverse=True)
        top_score, top_r, top_sc = relaxed_pool[0]
        margin = top_score - (relaxed_pool[1][0] if len(relaxed_pool) > 1 else 0)
        return make_deezer_result(top_score, margin, top_r, top_sc)
    return None


def enrich_track(sp):
    out = {"itunes": None, "deezer": None}
    try:
        out["deezer"] = match_deezer(sp)
    except Exception as e:  # noqa
        out["deezer_error"] = repr(e)
    try:
        out["itunes"] = match_itunes(sp)
    except Exception as e:  # noqa
        out["itunes_error"] = repr(e)
    return out


# ---------------------------------------------------------------------------
# Build unified metadata + .spotdl input
# ---------------------------------------------------------------------------

def _playlist_item_to_track(it, position):
    t2 = it.get("itemV2", {}).get("data") or {}
    t3 = it.get("itemV3", {}).get("data") or {}
    if t2.get("__typename") != "Track":
        return {
            "position": position,
            "spotify_id": "",
            "uri": t2.get("uri") or "",
            "available": False,
            "reason": f"unsupported item type: {t2.get('__typename')}",
            "title": t2.get("name"),
            "artists": [],
            "album": None,
            "added_at": (it.get("addedAt") or {}).get("isoString"),
            "skip": True,
            "skip_reason": f"unsupported item type: {t2.get('__typename')}",
        }
    uri = t2.get("uri") or ""
    tid = uri.split(":")[-1] if uri else ""
    name = (t2.get("name") or "").strip()
    artists = [
        a.get("profile", {}).get("name", "")
        for a in (t2.get("artists") or {}).get("items", [])
    ]
    artists = [a for a in artists if a]
    album = t2.get("albumOfTrack") or {}
    album_name = (album.get("name") or "").strip()
    album_uri = album.get("uri") or ""
    album_id = album_uri.split(":")[-1] if album_uri else ""
    date_info = album.get("date") or {}
    iso = date_info.get("isoString") or ""
    date = iso[:10] if iso else ""
    precision = date_info.get("precision")
    cover_sources = (album.get("coverArt") or {}).get("sources") or []
    cover_spotify = max(
        cover_sources,
        key=lambda s: (s.get("width") or 0) * (s.get("height") or 0),
        default={},
    ).get("url")
    dur_ms = (t2.get("trackDuration") or {}).get("totalMilliseconds") or 0
    explicit = (t2.get("contentRating") or {}).get("label") == "EXPLICIT"
    playability = t2.get("playability") or {}
    playable = bool(playability.get("playable"))
    added_at = (it.get("addedAt") or {}).get("isoString")
    added_by = ((it.get("addedBy") or {}).get("data") or {}).get("name")
    paa = t2.get("playlistAudioAttributes") or {}
    keyinfo = paa.get("key") or {}
    formats = ((t3.get("consumptionExperienceTrait") or {}).get("formats")) or []
    if not name or not artists or not album_name or not tid:
        return {
            "position": position,
            "spotify_id": tid,
            "uri": uri,
            "available": False,
            "reason": playability.get("reason") or "UNKNOWN",
            "title": name or None,
            "artists": artists,
            "album": album_name or None,
            "added_at": added_at,
            "skip": True,
            "skip_reason": "empty/unavailable placeholder in playlist",
        }
    return {
        "position": position,
        "spotify_id": tid,
        "uri": uri,
        "spotify_url": f"https://open.spotify.com/track/{tid}",
        "title": name,
        "artists": artists,
        "primary_artist": artists[0],
        "album": album_name,
        "album_id": album_id,
        "album_uri": album_uri,
        "date": date,
        "date_precision": precision,
        "track_number": t2.get("trackNumber") or 1,
        "disc_number": t2.get("discNumber") or 1,
        "duration_ms": dur_ms,
        "duration_sec": int(dur_ms / 1000),
        "explicit": explicit,
        "available": playable,
        "playability_reason": playability.get("reason"),
        "added_at": added_at,
        "added_by": added_by,
        "playcount": t2.get("playcount"),
        "bpm": paa.get("bpm"),
        "key": keyinfo.get("key"),
        "key_mode": keyinfo.get("mode"),
        "camelot": (keyinfo.get("camelotKey") or {}).get("value"),
        "spotify_formats": formats,
        "cover_spotify": cover_spotify,
        "album_type_spotify": (album.get("type") or "").lower() or None,
        "skip": False,
    }


def _track_union_to_track(sid, tr, subject):
    album = tr.get("albumOfTrack") or {}
    album_name = (album.get("name") or "").strip()
    album_uri = album.get("uri") or ""
    album_id = album.get("id") or (album_uri.split(":")[-1] if album_uri else "")
    date_info = album.get("date") or {}
    iso = date_info.get("isoString") or ""
    date = iso[:10] if iso else ""
    precision = date_info.get("precision")
    cover_sources = (album.get("coverArt") or {}).get("sources") or []
    cover_spotify = max(
        cover_sources,
        key=lambda s: (s.get("width") or 0) * (s.get("height") or 0),
        default={},
    ).get("url")
    dur_ms = (tr.get("duration") or {}).get("totalMilliseconds") or 0
    explicit = (tr.get("contentRating") or {}).get("label") == "EXPLICIT"
    playability = tr.get("playability") or {}
    album_track_count = (album.get("tracks") or {}).get("totalCount")
    return {
        "position": 1,
        "spotify_id": sid,
        "uri": tr.get("uri") or f"spotify:track:{sid}",
        "spotify_url": f"https://open.spotify.com/track/{sid}",
        "title": subject["title"],
        "artists": subject["artists"],
        "primary_artist": subject["artists"][0],
        "album": album_name,
        "album_id": album_id,
        "album_uri": album_uri or f"spotify:album:{album_id}",
        "date": date,
        "date_precision": precision,
        "track_number": int(tr.get("trackNumber") or 1),
        "disc_number": int(tr.get("discNumber") or 1),
        "duration_ms": dur_ms,
        "duration_sec": int(dur_ms / 1000),
        "explicit": explicit,
        "available": bool(playability.get("playable")),
        "playability_reason": playability.get("reason"),
        "added_at": None,
        "added_by": None,
        "playcount": tr.get("playcount"),
        "bpm": None,
        "key": None,
        "key_mode": None,
        "camelot": None,
        "spotify_formats": [],
        "cover_spotify": cover_spotify,
        "album_type_spotify": (album.get("type") or "").lower() or None,
        "album_track_count_spotify": album_track_count,
        "skip": False,
    }


def _album_item_to_track(it, position, sid, subject):
    tr = (it or {}).get("track") or (it or {})
    uri = tr.get("uri") or ""
    tid = uri.split(":")[-1] if uri else ""
    name = (tr.get("name") or "").strip()
    artists = []
    for a in ((tr.get("artists") or {}).get("items") or []):
        n = (((a or {}).get("profile") or {}).get("name") or "").strip()
        if n and n not in artists:
            artists.append(n)
    playability = tr.get("playability") or {}
    if not name or not artists or not tid:
        return {
            "position": position,
            "spotify_id": tid,
            "uri": uri,
            "available": False,
            "reason": playability.get("reason") or "UNKNOWN",
            "title": name or None,
            "artists": artists,
            "album": subject.get("album_name"),
            "added_at": None,
            "skip": True,
            "skip_reason": "empty/unavailable track in album",
        }
    album_name = subject.get("album_name") or subject.get("title") or ""
    album_uri = subject.get("uri") or f"spotify:album:{sid}"
    cover_sources = subject.get("cover_sources") or []
    cover_spotify = max(
        cover_sources,
        key=lambda s: (s.get("width") or 0) * (s.get("height") or 0),
        default={},
    ).get("url")
    dur_ms = (tr.get("duration") or {}).get("totalMilliseconds") or 0
    explicit = (tr.get("contentRating") or {}).get("label") == "EXPLICIT"
    return {
        "position": position,
        "spotify_id": tid,
        "uri": uri,
        "spotify_url": f"https://open.spotify.com/track/{tid}",
        "title": name,
        "artists": artists,
        "primary_artist": artists[0],
        "album": album_name,
        "album_id": sid,
        "album_uri": album_uri,
        "album_artist": subject.get("album_artist")
        or (artists[0] if len(artists) == 1 else ", ".join(artists)),
        "date": subject.get("release_date") or "",
        "date_precision": subject.get("release_date_precision"),
        "track_number": int(tr.get("trackNumber") or 1),
        "disc_number": int(tr.get("discNumber") or 1),
        "duration_ms": dur_ms,
        "duration_sec": int(dur_ms / 1000),
        "explicit": explicit,
        "available": bool(playability.get("playable")),
        "playability_reason": playability.get("reason"),
        "added_at": None,
        "added_by": None,
        "playcount": tr.get("playcount"),
        "bpm": None,
        "key": None,
        "key_mode": None,
        "camelot": None,
        "spotify_formats": [],
        "cover_spotify": cover_spotify,
        "album_type_spotify": subject.get("album_type") or "album",
        "album_track_count_spotify": subject.get("total_items"),
        "skip": False,
    }


def download_cover(workdir: Path, candidates):
    """Try candidate (url, label) pairs; save first working image as pl_cover.jpg."""
    path = workdir / "pl_cover.jpg"
    seen = set()
    for url, label in candidates:
        if not url or url in seen:
            continue
        seen.add(url)
        try:
            r = SPOTIFY_SESSION.get(url, timeout=30)
            if r.status_code == 200 and len(r.content) > 100:
                path.write_bytes(r.content)
                return url, label
        except Exception as e:
            print(f"    WARN: cover download failed ({e})")
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass
    return None, None


def _artist_dedupe_title(title: str) -> str:
    s = re.sub(r'\s*\((?:from|from the)\b[^)]*\)', "", title or "", flags=re.I)
    return norm_text(s)


def _artist_dedupe_base_title(title: str) -> str:
    n = _artist_dedupe_title(title)
    return re.sub(r"\s+(?:-\s*)?(?:remix|rmx)(?:\s+.*)?$", "", n).strip()


def _artist_track_rank(t: dict):
    return (
        0 if str(t.get("isrc") or "").strip() else 1,
        t.get("date") or "9999-99-99",
        int(t["position"]),
    )


def _recompute_artist_release_ranges(releases: list, tracks: list):
    """Recompute release track counts/ranges after tracks were deduplicated."""
    per_release = {}
    for t in tracks:
        if t.get("skip"):
            continue
        per_release.setdefault(t.get("album_id"), []).append(int(t["position"]))
    for r in releases:
        rid = r.get("id")
        positions = per_release.get(rid, [])
        orig = r.get("tracks_on_release")
        if orig is None:
            orig = r.get("track_count")
            r["tracks_on_release"] = orig
        r["track_count"] = len(positions)
        r["track_start"] = positions[0] if positions else None
        r["track_end"] = positions[-1] if positions else None
        if orig is not None and len(positions) < int(orig):
            r["tracks_deduplicated"] = int(orig) - len(positions)
        else:
            r.pop("tracks_deduplicated", None)


def _dedupe_artist_tracks(tracks: list, subject: dict):
    """Collapse duplicate recordings across an artist's releases.

    Rules (any match merges two entries):
      * identical non-empty ISRC;
      * same base title (ignoring trailing 'remix'/'rmx') + primary artist,
        with durations within 10 seconds;
      * same title, durations within 2 seconds, and same album or release date
        (catches duplicate releases with shifted artist credits).

    The kept representative prefers an entry with ISRC, then the earliest
    release date, then the earliest discography position. Returns
    (deduped_tracks, duplicate_records).
    """
    candidates = [
        t
        for t in tracks
        if not t.get("skip") and t.get("title") and t.get("primary_artist")
    ]
    if len(candidates) < 2:
        return tracks, []

    parent = {int(t["position"]): int(t["position"]) for t in candidates}

    def find(x):
        x = int(x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    def dur(t):
        if t.get("duration_ms"):
            return float(t["duration_ms"]) / 1000.0
        return float(t.get("duration_sec") or 0)

    # Rule 1: same ISRC.
    groups = {}
    for t in candidates:
        isrc = str(t.get("isrc") or "").strip().upper()
        if isrc:
            groups.setdefault(isrc, []).append(t)
    for v in groups.values():
        for t in v[1:]:
            union(v[0]["position"], t["position"])

    # Rule 2: same base title + primary artist, close duration.
    groups = {}
    for t in candidates:
        key = (
            _artist_dedupe_base_title(t.get("title")),
            norm_text(t.get("primary_artist")),
        )
        if key[0] and key[1]:
            groups.setdefault(key, []).append(t)
    for v in groups.values():
        for i in range(len(v)):
            for j in range(i + 1, len(v)):
                if abs(dur(v[i]) - dur(v[j])) <= 10.0 + 1e-9:
                    union(v[i]["position"], v[j]["position"])

    # Rule 3: same title + near-identical duration on same album/release date.
    groups = {}
    for t in candidates:
        key = _artist_dedupe_title(t.get("title"))
        if key:
            groups.setdefault(key, []).append(t)
    for v in groups.values():
        for i in range(len(v)):
            for j in range(i + 1, len(v)):
                a, b = v[i], v[j]
                if abs(dur(a) - dur(b)) > 2.0 + 1e-9:
                    continue
                album_a, album_b = norm_text(a.get("album")), norm_text(b.get("album"))
                same_album = bool(album_a and album_a == album_b)
                same_date = bool(a.get("date") and a.get("date") == b.get("date"))
                if same_album or same_date:
                    union(a["position"], b["position"])

    clusters = {}
    for t in candidates:
        clusters.setdefault(find(t["position"]), []).append(t)

    kept_ids = set()
    removed = []
    for group in clusters.values():
        rep = min(group, key=_artist_track_rank)
        kept_ids.add(id(rep))
        for t in group:
            if t is rep:
                continue
            ti = str(t.get("isrc") or "").strip().upper()
            ri = str(rep.get("isrc") or "").strip().upper()
            if ti and ti == ri:
                reason = "same ISRC"
            elif (
                _artist_dedupe_base_title(t.get("title"))
                == _artist_dedupe_base_title(rep.get("title"))
            ):
                if _artist_dedupe_base_title(t.get("title")) != _artist_dedupe_title(
                    t.get("title")
                ) or _artist_dedupe_base_title(rep.get("title")) != _artist_dedupe_title(
                    rep.get("title")
                ):
                    reason = "remix/base title with matching artist and duration"
                else:
                    reason = "same title, artist and duration"
            else:
                reason = "same title and duration on matching release"
            removed.append(
                {
                    "spotify_id": t.get("spotify_id"),
                    "title": t.get("title"),
                    "artists": t.get("artists"),
                    "album": t.get("album"),
                    "album_id": t.get("album_id"),
                    "album_type": t.get("album_type"),
                    "release_date": t.get("date"),
                    "isrc": t.get("isrc"),
                    "original_position": int(t["position"]),
                    "duplicate_of_spotify_id": rep.get("spotify_id"),
                    "duplicate_of_title": rep.get("title"),
                    "duplicate_of_album": rep.get("album"),
                    "duplicate_of_position": int(rep["position"]),
                    "reason": reason,
                }
            )

    kept_tracks = [
        t for t in tracks if t.get("skip") or id(t) in kept_ids
    ]
    old_to_new = {}
    for new_pos, t in enumerate(kept_tracks, 1):
        old_pos = int(t["position"])
        old_to_new[old_pos] = new_pos
        t["position"] = new_pos
    for rec in removed:
        rec["duplicate_of_position"] = old_to_new.get(
            rec["duplicate_of_position"], rec["duplicate_of_position"]
        )
    removed.sort(key=lambda r: r["original_position"])

    # Recompute release track ranges for the deduped archive.
    _recompute_artist_release_ranges(subject.get("releases") or [], kept_tracks)
    return kept_tracks, removed


def _audio_stream_md5(path: Path):
    """Return a fast MD5 of the encoded audio packets (ignores tags/container)."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-f",
        "streamhash",
        "-hash",
        "md5",
        "-",
    ]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    for line in reversed((r.stdout or "").splitlines()):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 3 and re.fullmatch(r"[0-9a-fA-F]{32}", parts[-1]):
            return parts[-1].lower()
    return None


def _prune_exact_audio_duplicates(meta: dict, dest: Path, fmt: str):
    """Drop downloaded artist tracks whose encoded audio stream is identical.

    Metadata dedupe catches known re-releases before download; this catches
    cases where different Spotify entries resolve to the same downloaded
    audio stream. Keeps the best representative (ISRC, earliest release date, first
    discography position), deletes the duplicate file, renumbers positions and
    renames remaining files so the archive stays contiguous.
    """
    if meta.get("kind") != "artist" or not meta.get("dedupe_artist", True):
        return []
    files_by_pos = {}
    for p in sorted(dest.glob(f"*.{audio_ext(fmt)}")):
        m = re.match(r"^(\d+)\s+-", p.name)
        if m:
            files_by_pos[int(m.group(1))] = p
    tracks = meta.get("tracks") or []
    downloaded = []
    for t in tracks:
        if t.get("skip"):
            continue
        p = files_by_pos.get(int(t["position"]))
        if p:
            downloaded.append((t, p))
    if len(downloaded) < 2:
        return []

    hashes = {}
    with ThreadPoolExecutor(max_workers=min(4, len(downloaded))) as ex:
        futs = {ex.submit(_audio_stream_md5, p): t for t, p in downloaded}
        for fut in as_completed(futs):
            t = futs[fut]
            try:
                h = fut.result()
            except Exception:
                h = None
            if h:
                hashes[id(t)] = h

    groups = {}
    for t, _ in downloaded:
        h = hashes.get(id(t))
        if h:
            groups.setdefault(h, []).append(t)

    removed_now = []
    for h, group in groups.items():
        if len(group) < 2:
            continue
        rep = min(group, key=_artist_track_rank)
        for t in group:
            if t is not rep:
                removed_now.append((t, rep, h))
    if not removed_now:
        return []

    removed_ids = {id(t) for t, _, _ in removed_now}
    old_pos_by_id = {id(t): int(t["position"]) for t in tracks}
    removed_by_spotify = {t.get("spotify_id"): rep for t, rep, _ in removed_now}

    # Delete duplicate files first (the kept representative stays on disk).
    for t, _, _ in removed_now:
        p = files_by_pos.get(int(t["position"]))
        if p and p.exists():
            try:
                p.unlink()
            except OSError as e:
                raise RuntimeError(f"could not remove duplicate audio {p}: {e}")

    new_tracks = [t for t in tracks if id(t) not in removed_ids]
    new_pos_by_old = {}
    for new_pos, t in enumerate(new_tracks, 1):
        old_pos = int(t["position"])
        new_pos_by_old[old_pos] = new_pos
        t["position"] = new_pos
    by_spotify = {t.get("spotify_id"): t for t in new_tracks if t.get("spotify_id")}

    def resolve_kept(spotify_id):
        seen = set()
        while spotify_id in removed_by_spotify and spotify_id not in seen:
            seen.add(spotify_id)
            spotify_id = removed_by_spotify[spotify_id].get("spotify_id")
        return spotify_id

    def tighten_record(rec):
        old_sp = rec.get("duplicate_of_spotify_id")
        new_sp = resolve_kept(old_sp)
        target = by_spotify.get(new_sp)
        if target is not None:
            rec["duplicate_of_spotify_id"] = new_sp
            rec["duplicate_of_title"] = target.get("title")
            rec["duplicate_of_album"] = target.get("album")
            rec["duplicate_of_position"] = int(target["position"])
        else:
            rec["duplicate_of_position"] = new_pos_by_old.get(
                int(rec.get("duplicate_of_position") or 0),
                rec.get("duplicate_of_position"),
            )

    existing = meta.get("duplicates_removed") or []
    for rec in existing:
        tighten_record(rec)

    added = []
    for t, rep, h in removed_now:
        rec = {
            "spotify_id": t.get("spotify_id"),
            "title": t.get("title"),
            "artists": t.get("artists"),
            "album": t.get("album"),
            "album_id": t.get("album_id"),
            "album_type": t.get("album_type"),
            "release_date": t.get("date"),
            "isrc": t.get("isrc"),
            "original_position": old_pos_by_id.get(id(t)),
            "duplicate_of_spotify_id": rep.get("spotify_id"),
            "duplicate_of_title": rep.get("title"),
            "duplicate_of_album": rep.get("album"),
            "duplicate_of_position": int(rep["position"]),
            "reason": "identical downloaded audio stream",
            "stage": "post_download_audio_hash",
            "audio_stream_md5": h,
        }
        tighten_record(rec)
        added.append(rec)

    meta["tracks"] = new_tracks
    meta["total_items"] = len(new_tracks)
    meta["track_count_downloadable"] = sum(1 for t in new_tracks if not t.get("skip"))
    meta["duplicates_removed"] = existing + added
    _recompute_artist_release_ranges(meta.get("releases") or [], new_tracks)

    # Rename all remaining audio files to their compacted positions (two-phase).
    digits = max(2, len(str(meta["total_items"])))
    renames = []
    for t, p in downloaded:
        if id(t) in removed_ids:
            continue
        m = re.match(r"^\d+\s+-(.*)$", p.name)
        suffix = m.group(1) if m else f" - {t.get('primary_artist')} - {t.get('title')}.{audio_ext(fmt)}"
        want = dest / f"{int(t['position']):0{digits}d} -{suffix}"
        if p != want:
            renames.append((p, want))
    temps = []
    for idx, (src, want) in enumerate(renames):
        tmp = dest / f".spotify-save-renumber-{idx}.{audio_ext(fmt)}"
        src.rename(tmp)
        temps.append((tmp, want))
    for tmp, want in temps:
        tmp.rename(want)

    print(
        f"  Dedupe post-download: removed {len(added)} exact audio duplicate(s), "
        f"renumbered archive to {len(new_tracks)} track(s)",
        flush=True,
    )
    return added


def _tighten_duplicate_records(records, kept_tracks):
    """Point every duplicate record at a kept track/position after renumbering."""
    kept_by_id = {t.get("spotify_id"): t for t in kept_tracks if t.get("spotify_id")}
    removed_map = {
        r.get("spotify_id"): r.get("duplicate_of_spotify_id")
        for r in records
        if r.get("spotify_id")
    }
    for rec in records:
        target_id = rec.get("duplicate_of_spotify_id")
        seen = {rec.get("spotify_id")} if rec.get("spotify_id") else set()
        while target_id not in kept_by_id and target_id not in seen:
            seen.add(target_id)
            nxt = removed_map.get(target_id)
            if not nxt or nxt == target_id:
                break
            target_id = nxt
        target = kept_by_id.get(target_id)
        if target is not None:
            rec["duplicate_of_spotify_id"] = target_id
            rec["duplicate_of_title"] = target.get("title")
            rec["duplicate_of_album"] = target.get("album")
            rec["duplicate_of_position"] = int(target["position"])
        else:
            rec["duplicate_of_position"] = int(rec.get("duplicate_of_position") or 0)
    return records


def _apply_recorded_audio_duplicates(tracks, metadata_records, prev_audio_records, subject):
    """Reapply post-download duplicate removals from a previous run on resume.

    Files in an existing archive were compacted/renamed after the exact-audio
    prune. Rebuilding metadata from Spotify lists the removed entries again, so
    we have to drop them (by Spotify ID) before matching downloaded files to
    positions.
    """
    if not prev_audio_records:
        return tracks, metadata_records
    present_ids = {t.get("spotify_id") for t in tracks}
    applicable = [
        dict(r)
        for r in prev_audio_records
        if r.get("spotify_id") and r.get("spotify_id") in present_ids
    ]
    if not applicable:
        return tracks, metadata_records
    removed_ids = {r["spotify_id"] for r in applicable}
    records = [dict(r) for r in metadata_records] + applicable
    new_tracks = []
    for new_pos, t in enumerate(
        [t for t in tracks if t.get("spotify_id") not in removed_ids], 1
    ):
        t["position"] = new_pos
        new_tracks.append(t)
    _tighten_duplicate_records(records, new_tracks)
    _recompute_artist_release_ranges(subject.get("releases") or [], new_tracks)
    subject["total_items"] = len(new_tracks)
    print(
        f"  Resume: reapplied {len(applicable)} post-download audio duplicate removal(s); "
        f"{len(new_tracks)} track(s) kept",
        flush=True,
    )
    return new_tracks, records


def build_archive(
    kind: str,
    sid: str,
    workdir: Path,
    subject: dict,
    raw,
    dedupe_artist: bool = True,
):
    workdir.mkdir(parents=True, exist_ok=True)
    if kind == "playlist":
        tracks = []
        for pos, it in enumerate(raw, 1):
            tracks.append(_playlist_item_to_track(it, pos))
    elif kind == "album":
        tracks = [_album_item_to_track(it, pos, sid, subject) for pos, it in enumerate(raw, 1)]
    elif kind == "artist":
        tracks = []
        pos = 0
        for entry in raw:
            rel_id = entry.get("release_id") or ""
            rel_subject = entry.get("subject") or {}
            rel_items = sorted(entry.get("items") or [], key=_album_item_sort_key)
            for it in rel_items:
                pos += 1
                tracks.append(_album_item_to_track(it, pos, rel_id, rel_subject))
    else:
        tracks = [_track_union_to_track(sid, raw, subject)]

    previous = {}
    prev_audio_duplicates = []
    prev_path = workdir / "archive_meta.json"
    if prev_path.exists():
        try:
            prev = json.loads(prev_path.read_text(encoding="utf-8"))
            previous = {t.get("spotify_id"): t for t in prev.get("tracks", [])}
            prev_audio_duplicates = [
                r
                for r in (prev.get("duplicates_removed") or [])
                if r.get("stage") == "post_download_audio_hash"
            ]
        except Exception:
            previous = {}
            prev_audio_duplicates = []

    to_enrich = [t for t in tracks if not t.get("skip")]
    for t in to_enrich:
        p = previous.get(t["spotify_id"])
        if p and p.get("itunes"):
            t["_itunes_prev"] = p["itunes"]

    print(f"  Enriching {len(to_enrich)} track(s) (Deezer + iTunes) ...", flush=True)
    results = {}
    if to_enrich:
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(to_enrich)))) as ex:
            futs = {ex.submit(enrich_track, t): t["position"] for t in to_enrich}
            done = 0
            for fut in as_completed(futs):
                pos = futs[fut]
                try:
                    results[pos] = fut.result()
                except Exception as e:  # noqa
                    results[pos] = {"itunes": None, "deezer": None, "error": repr(e)}
                done += 1
                if done % 10 == 0 or done == len(to_enrich):
                    print(
                        f"  enriched {done}/{len(to_enrich)} (apple status: {APPLE_STATE['last_status']})",
                        flush=True,
                    )

    spotdl_songs = []
    n_it = n_dz = n_art = 0
    for t in to_enrich:
        en = results.get(t["position"], {})
        it = en.get("itunes") or t.get("_itunes_prev")
        dz = en.get("deezer")
        p = previous.get(t["spotify_id"]) or {}
        if it is None and p.get("itunes"):
            it = p["itunes"]
        if dz is None and p.get("deezer"):
            dz = p["deezer"]
        t.pop("_itunes_prev", None)
        t["itunes"] = it
        t["deezer"] = dz
        dz_album_ok = bool(
            dz
            and dz["match"]["score"] >= 84
            and dz["match"]["title_sim"] >= 90
            and float(dz["match"]["album_sim"]) >= 88
        )
        cover_url = t.get("cover_spotify") or ""
        cover_source = "spotify_640"
        if (
            it
            and it.get("artwork_url")
            and float(it["match"]["album_sim"]) >= 90
            and it["match"]["title_sim"] >= 90
        ):
            cover_url = it["artwork_url"]
            cover_source = "itunes_3000"
            n_art += 1
        elif dz_album_ok and dz.get("cover_xl"):
            cover_url = dz["cover_xl"]
            cover_source = "deezer_1000"
        if not cover_url:
            cover_url = t.get("cover_spotify") or ""
        t["cover_url"] = cover_url
        t["cover_source"] = cover_source
        genres = choose_genres(it, dz)
        t["genres"] = genres
        t["isrc"] = dz.get("isrc") if dz_album_ok else None
        t["label"] = dz.get("label") if dz_album_ok else None
        if it:
            n_it += 1
        if dz:
            n_dz += 1

        tracks_count = None
        disc_count = max(1, int(t["disc_number"]))
        if dz and dz.get("nb_tracks") and int(dz["nb_tracks"]) >= int(t["track_number"]):
            tracks_count = int(dz["nb_tracks"])
        elif it and it.get("track_count") and it["match"]["score"] >= 80:
            tracks_count = int(it["track_count"])
        elif t.get("album_track_count_spotify") and int(t["album_track_count_spotify"]) >= int(t["track_number"]):
            tracks_count = int(t["album_track_count_spotify"])
        if it and it["match"]["score"] >= 80 and it.get("disc_count"):
            disc_count = max(disc_count, int(it["disc_count"]))
        if not tracks_count or tracks_count < int(t["track_number"]):
            tracks_count = int(t["track_number"])
        t["tracks_count"] = tracks_count
        t["disc_count"] = disc_count

        date = t.get("date") or ""
        year = int(date[:4]) if len(date) >= 4 and date[:4].isdigit() else 0
        if len(date) == 4:
            date = f"{date}-01-01"
        elif len(date) == 7:
            date = f"{date}-01"
        t["date"] = date
        t["year"] = year
        if kind == "album":
            t["album_artist"] = subject.get("album_artist") or t["primary_artist"]
        elif kind == "artist":
            t["album_artist"] = t.get("album_artist") or t["primary_artist"]
        else:
            t["album_artist"] = t["primary_artist"]
        t["publisher"] = (dz.get("label") if dz_album_ok and dz.get("label") else "") or ""
        t["album_type"] = (
            (dz.get("record_type") if dz else None)
            or t.get("album_type_spotify")
            or "album"
        )
        t["itunes_match"] = it is not None
        t["deezer_match"] = dz is not None

    print(
        f"  Matched iTunes: {n_it}/{len(to_enrich)}, Deezer: {n_dz}/{len(to_enrich)}, "
        f"hi-res iTunes art: {n_art}; apple status: {APPLE_STATE['last_status']}",
        flush=True,
    )

    tracks_before_dedupe = len(tracks)
    duplicates_removed = []
    if kind == "artist" and dedupe_artist:
        tracks, duplicates_removed = _dedupe_artist_tracks(tracks, subject)
        subject["total_items"] = len(tracks)
        print(
            f"  Dedupe: kept {len(tracks)} unique track(s) from {tracks_before_dedupe} "
            f"discography entries; removed {len(duplicates_removed)} duplicate(s)",
            flush=True,
        )
    elif kind == "artist":
        print(
            f"  Dedupe: disabled (--keep-duplicates); keeping {len(tracks)} discography entries",
            flush=True,
        )
    if kind == "artist" and (duplicates_removed or prev_audio_duplicates):
        tracks, duplicates_removed = _apply_recorded_audio_duplicates(
            tracks, duplicates_removed, prev_audio_duplicates, subject
        )
    elif kind == "artist":
        subject["total_items"] = len(tracks)
    to_enrich = [t for t in tracks if not t.get("skip")]

    # Build the spotdl input from the deduped track list.
    for t in to_enrich:
        song = {
            "name": t["title"],
            "artists": t["artists"],
            "artist": t["primary_artist"],
            "genres": t.get("genres") if t.get("genres") else [],
            "disc_number": int(t["disc_number"]),
            "disc_count": int(t["disc_count"]),
            "album_name": t["album"],
            "album_artist": t["album_artist"],
            "duration": int(t["duration_sec"]),
            "year": int(t["year"]),
            "date": t["date"],
            "track_number": int(t["track_number"]),
            "tracks_count": int(t["tracks_count"]),
            "song_id": t["spotify_id"],
            "explicit": bool(t["explicit"]),
            "publisher": t["publisher"],
            "url": t["spotify_url"],
            "isrc": t.get("isrc") or "",
            "cover_url": t.get("cover_url"),
            "copyright_text": None,
            "download_url": None,
            "lyrics": None,
            "popularity": None,
            "album_id": t["album_id"] or f"spotify-album-{t['spotify_id']}",
            "list_name": subject["name"],
            "list_url": subject["url"],
            "list_position": int(t["position"]),
            "list_length": int(subject["total_items"]),
            "artist_id": None,
            "album_type": t["album_type"],
        }
        spotdl_songs.append(song)
        t["filename"] = None

    # Post-pass: clean dubious secondary genres and fill missing genres.
    for t in to_enrich:
        gl = [g for g in (t.get("genres") or []) if g]
        if len(gl) > 1 and "New Age" in gl:
            gl = [g for g in gl if g != "New Age"]
        t["genres"] = gl

    album_genres = {}
    artist_genres = {}
    for t in to_enrich:
        if t["genres"]:
            album_genres.setdefault(t["album_id"], Counter())[t["genres"][0]] += 1
            artist_genres.setdefault(t["primary_artist"], Counter())[t["genres"][0]] += 1
    for t in to_enrich:
        if not t["genres"]:
            g = None
            if t["album_id"] in album_genres:
                g = album_genres[t["album_id"]].most_common(1)[0][0]
            elif t["primary_artist"] in artist_genres:
                g = artist_genres[t["primary_artist"]].most_common(1)[0][0]
            t["genres"] = [g] if g else ["Pop"]

    genres_by_pos = {int(t["position"]): t["genres"] for t in to_enrich}
    for s in spotdl_songs:
        s["genres"] = genres_by_pos.get(int(s["list_position"]), s.get("genres") or [])

    # Archive-level cover artwork
    cover_candidates = []
    if kind == "playlist":
        for s in subject.get("cover_sources") or []:
            cover_candidates.append((s.get("url"), "spotify_playlist"))
        for t in to_enrich:
            cover_candidates.append((t.get("cover_url"), t.get("cover_source") or "spotify_640"))
        for t in to_enrich:
            cover_candidates.append((t.get("cover_spotify"), "spotify_640"))
    elif kind == "album":
        for t in to_enrich:
            if t.get("cover_source") in ("itunes_3000", "deezer_1000") and t.get("cover_url"):
                cover_candidates.append((t.get("cover_url"), t.get("cover_source")))
        for s in subject.get("cover_sources") or []:
            cover_candidates.append((s.get("url"), "spotify_album"))
        for t in to_enrich:
            cover_candidates.append((t.get("cover_url"), t.get("cover_source") or "spotify_640"))
            cover_candidates.append((t.get("cover_spotify"), "spotify_640"))
    elif kind == "artist":
        for s in subject.get("cover_sources") or []:
            cover_candidates.append((s.get("url"), "spotify_artist"))
        for t in to_enrich[:3]:
            cover_candidates.append((t.get("cover_url"), t.get("cover_source") or "spotify_640"))
            cover_candidates.append((t.get("cover_spotify"), "spotify_640"))
    else:
        for t in to_enrich:
            cover_candidates.append((t.get("cover_url"), t.get("cover_source") or "spotify_640"))
            cover_candidates.append((t.get("cover_spotify"), "spotify_640"))
    cover_url_used, cover_label_used = download_cover(workdir, cover_candidates)
    if cover_url_used:
        print(f"  Cover artwork: {cover_label_used} ({cover_url_used[:70]}...)", flush=True)
    else:
        print("  WARN: no cover artwork could be downloaded", flush=True)

    meta = {
        "kind": kind,
        "id": sid,
        "name": subject["name"],
        "title": subject.get("title"),
        "artists": subject.get("artists"),
        "album": subject.get("album"),
        "album_name": subject.get("album_name"),
        "album_artist": subject.get("album_artist"),
        "release_date": subject.get("release_date"),
        "album_type": subject.get("album_type"),
        "label": subject.get("label"),
        "copyright": subject.get("copyright"),
        "description": subject.get("description") or "",
        "owner": subject.get("owner"),
        "owner_uri": subject.get("owner_uri"),
        "url": subject["url"],
        "uri": subject.get("uri"),
        "total_items": subject["total_items"],
        "followers": subject.get("followers"),
        "monthly_listeners": subject.get("monthly_listeners"),
        "external_links": subject.get("external_links") or [],
        "releases": subject.get("releases") or [],
        "release_count": subject.get("release_count"),
        "release_errors": subject.get("release_errors") or [],
        "revision_id": subject.get("revision_id"),
        "share_url": subject.get("share_url"),
        "cover_sources": (
            [{"url": cover_url_used, "width": None, "height": None}]
            if cover_url_used
            else []
        ),
        "cover_source": cover_label_used,
        "retrieved_at": subject.get("retrieved_at"),
        "tracks": tracks,
        "track_count_downloadable": len(spotdl_songs),
        "tracks_before_dedupe": tracks_before_dedupe,
        "duplicates_removed": duplicates_removed,
        "dedupe_artist": bool(dedupe_artist),
    }
    prev_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (workdir / "spotdl_input.spotdl").write_text(
        json.dumps(spotdl_songs, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        f"  Metadata ready: {len(spotdl_songs)} downloadable track(s) -> {prev_path}",
        flush=True,
    )
    return meta, spotdl_songs


# ---------------------------------------------------------------------------
# Download + retries
# ---------------------------------------------------------------------------

AUDIO_FORMATS = ("flac", "opus", "aac")
ARCHIVE_FORMATS = ("flac", "opus", "aac")
FORMAT_LABEL = {"flac": "FLAC", "opus": "Opus", "aac": "AAC (M4A)"}
# Audio format -> file extension. "aac" downloads true lossless FLAC through
# the Flacora pipeline and transcodes it to AAC in an .m4a container.
FORMAT_EXT = {"flac": "flac", "opus": "opus", "aac": "m4a"}
AAC_BITRATE = "256k"
AAC_SAMPLE_RATE_CAP = 48000  # Hi-Res 96 kHz sources are resampled to 48 kHz


def canonical_format(value) -> str | None:
    """Normalize a format name ("aac", "m4a", "AAC (M4A)", ...) to a format key."""
    v = str(value or "").strip().lower()
    if v in ARCHIVE_FORMATS:
        return v
    if v in ("m4a", "mp4", "aac (m4a)", "aac/m4a"):
        return "aac"
    return None


def audio_ext(fmt: str) -> str:
    """File extension used on disk for an audio format key."""
    return FORMAT_EXT.get(fmt, fmt)


def detect_archive_format(dest: Path):
    """Return the audio format already present in an archive, or None."""
    if not dest.exists():
        return None
    marker = dest / ".spotify-save.json"
    if marker.exists():
        try:
            fmt = canonical_format(json.loads(marker.read_text(encoding="utf-8")).get("format"))
            if fmt:
                return fmt
        except Exception:
            pass
    counts = {fmt: len(list(dest.glob(f"*.{audio_ext(fmt)}"))) for fmt in ARCHIVE_FORMATS}
    present = [fmt for fmt in ARCHIVE_FORMATS if counts[fmt]]
    if len(present) == 1:
        return present[0]
    for name in ("playlist.json", "album.json", "artist.json", "track.json"):
        meta_file = dest / name
        if not meta_file.exists():
            continue
        try:
            d = json.loads(meta_file.read_text(encoding="utf-8"))
            block = (
                d.get(d.get("kind") or "")
                or d.get("playlist")
                or d.get("album")
                or d.get("artist")
                or d.get("track")
                or {}
            )
            of = canonical_format((block.get("audio") or {}).get("output_format"))
            if of:
                return of
        except Exception:
            pass
    return None


def saved_positions(dest: Path, fmt: str = "flac"):
    have = set()
    if not dest.exists():
        return have
    for p in dest.glob(f"*.{audio_ext(fmt)}"):
        m = re.match(r"^(\d+)\s+-", p.name)
        if m:
            have.add(int(m.group(1)))
    return have


def get_missing(meta, dest: Path, fmt: str = "flac"):
    have = saved_positions(dest, fmt)
    return [t for t in meta["tracks"] if not t.get("skip") and int(t["position"]) not in have]


# ---------------------------------------------------------------------------
# Flacora (true lossless Tidal/Deezer FLAC) download backend
# ---------------------------------------------------------------------------

FLACORA_DEFAULT_QUALITY = "hires"
FLACORA_DEFAULT_FALLBACK = "cd"
FLACORA_EXT_TIMEOUT = 900


def _flacora_root() -> Path:
    env = os.environ.get("FLACORA_HOME")
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".local" / "share")
    return base / "flacora"


def _flacora_platform_key() -> str:
    sysname = platform.system().lower()
    mach = (platform.machine() or "").lower()
    arm = mach in ("arm64", "aarch64")
    if sysname == "windows":
        return "windows-x64"
    if sysname == "darwin":
        return "macos-arm64" if arm else "macos-x64"
    return "linux-arm64" if arm else "linux-x64"


def _flacora_extension_executable(ext_id: str):
    root = _flacora_root()
    ext_dir = root / "extensions" / ext_id
    manifest = ext_dir / "extension.json"
    if manifest.exists():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            rel = (data.get("executable") or {}).get(_flacora_platform_key())
            if rel:
                cand = ext_dir / rel
                if cand.is_file():
                    return cand
        except Exception:
            pass
    bin_dir = ext_dir / "bin"
    if bin_dir.exists():
        for folder in sorted(bin_dir.glob("*")):
            for name in (ext_id, f"{ext_id}.exe"):
                cand = folder / name
                if cand.is_file():
                    return cand
    return None


def _flacora_quality_options():
    quality = FLACORA_DEFAULT_QUALITY
    fallback = FLACORA_DEFAULT_FALLBACK
    try:
        data = json.loads(
            (_flacora_root() / "settings.json").read_text(encoding="utf-8")
        )
        opts = data.get("options") or {}
        q = str(opts.get("nereus/quality") or "").strip().lower()
        f = str(opts.get("nereus/fallback") or "").strip().lower()
        if q in ("lossless", "hires"):
            quality = q
        if f in ("off", "cd"):
            fallback = f
    except Exception:
        pass
    return quality, fallback


def _flacora_events(output: str):
    events = []
    for line in (output or "").splitlines():
        line = line.strip()
        if not line.startswith("@flacora "):
            continue
        try:
            ev = json.loads(line[len("@flacora "):])
        except Exception:
            continue
        if isinstance(ev, dict):
            events.append(ev)
    return events


def _extract_tidal_url(output: str):
    for ev in _flacora_events(output):
        if ev.get("event") != "links":
            continue
        links = ev.get("links")
        if not isinstance(links, dict):
            continue
        for key, value in links.items():
            if str(key).strip().lower() == "tidal" and isinstance(value, str):
                m = TIDAL_TRACK_RE.search(value)
                if m:
                    return f"https://tidal.com/track/{m.group(1)}"
    m = TIDAL_TRACK_RE.search(output or "")
    if m:
        return f"https://tidal.com/track/{m.group(1)}"
    return None


def _flacora_last_message(output: str) -> str:
    for line in reversed((output or "").splitlines()):
        s = line.strip()
        if not s or s.startswith("@flacora "):
            continue
        if re.fullmatch(r"\d+/\d+ segments, .*", s):
            continue
        return s
    return "no output"


def _run_flacora_extension(
    executable: Path,
    args: list,
    workdir: Path,
    timeout: float = FLACORA_EXT_TIMEOUT,
):
    env = dict(os.environ)
    env["FLACORA_EVENTS"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    try:
        proc = subprocess.run(
            [str(executable), *args],
            cwd=str(workdir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, proc.stdout or ""
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return 124, f"{out}\nError: timed out after {timeout}s"
    except Exception as exc:
        return 1, f"Error: {exc}"


def _save_flacora_link_cache(cache_path: Path, cache: dict, lock: threading.Lock):
    with lock:
        payload = json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True)
    try:
        tmp = cache_path.with_name(
            f"{cache_path.name}.tmp{os.getpid()}-{threading.get_ident()}"
        )
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(cache_path)
    except Exception:
        pass


def _norm_match_text(text: str) -> str:
    s = unicodedata.normalize("NFKD", str(text or "")).casefold()
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)
    s = s.replace("&", " and ")
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return " ".join(s.split())


def _norm_isrc(value) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


_TIDAL_AUTH_URL = "https://auth.odskyler.workers.dev/token"
_TIDAL_API_BASE = "https://api.tidal.com/v1"
_TIDAL_TOKEN_LOCK = threading.Lock()
_TIDAL_TOKEN = {"value": "", "expires_at": 0.0}


def _tidal_access_token(force: bool = False) -> str:
    now = time.time()
    with _TIDAL_TOKEN_LOCK:
        if (
            not force
            and _TIDAL_TOKEN["value"]
            and _TIDAL_TOKEN["expires_at"] > now + 60
        ):
            return _TIDAL_TOKEN["value"]
        try:
            resp = requests.get(
                _TIDAL_AUTH_URL, headers={"User-Agent": UA}, timeout=25
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise RuntimeError(f"Tidal auth request failed: {exc}") from exc
        token = str(data.get("access_token") or "")
        if not token:
            raise RuntimeError("Tidal auth response did not include an access token")
        try:
            ttl = float(data.get("expires_in") or 3600)
        except (TypeError, ValueError):
            ttl = 3600.0
        _TIDAL_TOKEN["value"] = token
        _TIDAL_TOKEN["expires_at"] = now + max(60.0, ttl)
        return token


def _tidal_search_candidates(query: str, log_chunks: list) -> list:
    market = (os.environ.get("FLACORA_TIDAL_COUNTRY") or "US").strip() or "US"
    params = {"query": query, "limit": 25, "countryCode": market}
    log_chunks.append(f"Tidal search: {query!r} (market {market})")
    try:
        resp = None
        for attempt in (1, 2):
            token = _tidal_access_token(force=attempt == 2)
            resp = requests.get(
                f"{_TIDAL_API_BASE}/search/tracks",
                params=params,
                headers={
                    "Authorization": f"Bearer {token}",
                    "User-Agent": UA,
                    "Accept": "application/json",
                },
                timeout=25,
            )
            if resp.status_code == 401 and attempt == 1:
                continue
            break
        if resp is None:
            return []
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}")
        data = resp.json()
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _match_tidal_candidate(track: dict, items: list):
    want_isrc = _norm_isrc(track.get("isrc"))
    want_title = _norm_match_text(track.get("title") or "")
    want_album = _norm_match_text(track.get("album") or "")
    raw_artists = track.get("artists") or []
    if isinstance(raw_artists, str):
        raw_artists = [raw_artists]
    artist_names = [str(a) for a in raw_artists if a]
    primary = str(track.get("primary_artist") or "").strip()
    if primary and primary not in artist_names:
        artist_names.insert(0, primary)
    want_artists = [n for n in (_norm_match_text(a) for a in artist_names) if n]
    want_dur = 0.0
    try:
        if track.get("duration_ms"):
            want_dur = float(track["duration_ms"]) / 1000.0
        elif track.get("duration_sec"):
            want_dur = float(track["duration_sec"])
    except (TypeError, ValueError):
        want_dur = 0.0
    if not want_title:
        return None

    best = None
    best_rank = None
    for item in items:
        if item.get("streamReady") is False or item.get("allowStreaming") is False:
            continue
        cand_title = _norm_match_text(item.get("title") or "")
        if not cand_title:
            continue
        title_score = fuzz.token_set_ratio(want_title, cand_title) / 100.0

        cand_artists = []
        for a in item.get("artists") or []:
            if isinstance(a, dict) and a.get("name"):
                cand_artists.append(str(a["name"]))
        if not cand_artists and isinstance(item.get("artist"), dict):
            name = item["artist"].get("name")
            if name:
                cand_artists.append(str(name))
        cand_artist_norms = [
            n for n in (_norm_match_text(a) for a in cand_artists) if n
        ]
        artist_score = 0.0
        for ca in cand_artist_norms:
            for wa in want_artists:
                artist_score = max(
                    artist_score, fuzz.token_set_ratio(wa, ca) / 100.0
                )

        cand_dur = 0.0
        try:
            if item.get("duration"):
                cand_dur = float(item["duration"])
        except (TypeError, ValueError):
            cand_dur = 0.0
        dur_diff = abs(want_dur - cand_dur) if want_dur and cand_dur else None

        isrc_match = bool(
            want_isrc and want_isrc == _norm_isrc(item.get("isrc"))
        )
        album_obj = item.get("album")
        if isinstance(album_obj, dict):
            cand_album = str(album_obj.get("title") or "")
        elif isinstance(album_obj, str):
            cand_album = album_obj
        else:
            cand_album = ""
        cand_album_norm = _norm_match_text(cand_album)
        album_score = 0.0
        if want_album and cand_album_norm:
            album_score = fuzz.token_set_ratio(want_album, cand_album_norm) / 100.0

        accepted = False
        if isrc_match and title_score >= 0.75 and (
            dur_diff is None or dur_diff <= 20
        ):
            accepted = True
        elif (
            title_score >= 0.9
            and (not want_artists or artist_score >= 0.85)
            and (dur_diff is None or dur_diff <= 10)
        ):
            accepted = True
        if not accepted:
            continue
        rank = (
            1 if isrc_match else 0,
            title_score,
            artist_score,
            album_score,
            -(dur_diff or 0.0),
        )
        if best_rank is None or rank > best_rank:
            best = item
            best_rank = rank
    return best


def _resolve_tidal_via_search(track: dict, log_chunks: list) -> str:
    title = str(track.get("title") or "").strip()
    artist = str(track.get("primary_artist") or "").strip()
    if not artist:
        artists = track.get("artists") or []
        if isinstance(artists, list) and artists:
            artist = str(artists[0]).strip()
    if not title:
        raise RuntimeError("track has no title for Tidal search")
    queries = []
    if artist:
        queries.append(f"{artist} {title}")
    queries.append(title)
    seen = set()
    errors = []
    for query in queries:
        key = query.strip().casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        try:
            items = _tidal_search_candidates(query, log_chunks)
        except Exception as exc:
            errors.append(str(exc))
            log_chunks.append(f"Tidal search error: {exc}")
            continue
        match = _match_tidal_candidate(track, items)
        if match is not None and match.get("id") is not None:
            names = ", ".join(
                str(a.get("name"))
                for a in (match.get("artists") or [])
                if isinstance(a, dict) and a.get("name")
            )
            log_chunks.append(
                f"Tidal search matched: {match.get('title')} — {names} "
                f"(id {match['id']}, isrc {match.get('isrc') or 'unknown'})"
            )
            return f"https://tidal.com/track/{match['id']}"
        if items:
            log_chunks.append(
                f"Tidal search: {len(items)} result(s), no confident match"
            )
    detail = f" ({'; '.join(errors)})" if errors else ""
    raise RuntimeError(f"no confident Tidal search match{detail}")


def _resolve_tidal_url(
    track: dict,
    spotify_url: str,
    workdir: Path,
    cache: dict,
    cache_lock: threading.Lock,
    cache_path: Path,
    log_chunks: list,
) -> str:
    with cache_lock:
        cached = cache.get(spotify_url)
    if cached:
        return cached
    errors = []
    resolver = _flacora_extension_executable("odesli")
    if resolver is not None:
        last_error = "unknown error"
        for attempt in range(1, 3):
            log_chunks.append(f"$ {resolver} {spotify_url}  # attempt {attempt}")
            rc, output = _run_flacora_extension(
                resolver, [spotify_url], workdir, timeout=60
            )
            if output:
                log_chunks.append(output.rstrip())
            tidal_url = _extract_tidal_url(output)
            if rc == 0 and tidal_url:
                with cache_lock:
                    cache[spotify_url] = tidal_url
                _save_flacora_link_cache(cache_path, cache, cache_lock)
                return tidal_url
            last_error = f"rc={rc}: {_flacora_last_message(output)}"
            low = last_error.casefold()
            if (
                "found this track on no other service" in low
                or "doesn't know this link" in low
            ):
                break
            if attempt < 2:
                time.sleep(2)
        errors.append(f"Odesli: {last_error}")
    else:
        errors.append("Odesli extension not installed")
    log_chunks.append("Falling back to Tidal search from Spotify metadata ...")
    try:
        tidal_url = _resolve_tidal_via_search(track, log_chunks)
    except Exception as exc:
        errors.append(f"Tidal search: {exc}")
        raise RuntimeError(
            "could not resolve Tidal link (" + "; ".join(errors) + ")"
        ) from exc
    with cache_lock:
        cache[spotify_url] = tidal_url
    _save_flacora_link_cache(cache_path, cache, cache_lock)
    return tidal_url


def _probe_audio(path: Path):
    """Return codec/sample rate/channels/duration of the first audio stream, or None."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_name,sample_rate,channels:format=duration",
        "-of",
        "json",
        str(path),
    ]
    try:
        r = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120
        )
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout or "{}")
        streams = data.get("streams") or []
        if not streams:
            return None
        return {
            "codec": str(streams[0].get("codec_name") or "").lower(),
            "sample_rate": int(streams[0].get("sample_rate") or 0),
            "channels": int(streams[0].get("channels") or 0),
            "duration": float((data.get("format") or {}).get("duration") or 0.0),
        }
    except Exception:
        return None


def _transcode_flac_to_m4a(src: Path, target: Path, src_info: dict | None = None) -> dict:
    """Transcode FLAC `src` to AAC (AAC_BITRATE) in an .m4a container at `target`.

    Returns the ffprobe info of the produced file. Raises RuntimeError when
    ffmpeg fails, or when the output is not AAC or its duration does not match
    the source FLAC.
    """
    if src_info is None:
        src_info = _probe_audio(src) or {}
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(src),
        "-map",
        "0:a:0",
        "-vn",
        "-map_metadata",
        "-1",
        "-c:a",
        "aac",
        "-b:a",
        AAC_BITRATE,
    ]
    if int(src_info.get("sample_rate") or 0) > AAC_SAMPLE_RATE_CAP:
        cmd += ["-ar", str(AAC_SAMPLE_RATE_CAP)]
    if int(src_info.get("channels") or 0) > 2:
        cmd += ["-ac", "2"]
    cmd += ["-movflags", "+faststart", "-f", "ipod", str(target)]
    try:
        r = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=900,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"ffmpeg timed out transcoding {src.name}") from exc
    except OSError as exc:
        raise RuntimeError(f"could not run ffmpeg: {exc}") from exc
    if r.returncode != 0 or not target.exists() or target.stat().st_size == 0:
        tail = (r.stderr or "").strip()[-300:]
        raise RuntimeError(f"ffmpeg failed transcoding {src.name}: {tail}")
    out = _probe_audio(target)
    if not out or out.get("codec") != "aac":
        raise RuntimeError(f"transcoded file is not an AAC stream: {target.name}")
    src_dur = float(src_info.get("duration") or 0.0)
    tolerance = max(1.5, src_dur * 0.02)
    if src_dur > 0 and abs(float(out.get("duration") or 0.0) - src_dur) > tolerance:
        raise RuntimeError(
            f"duration mismatch converting {src.name}: FLAC {src_dur:.1f}s vs "
            f"AAC {float(out.get('duration') or 0.0):.1f}s"
        )
    return out


def _flac_to_m4a(src: Path, target: Path, track: dict, cover: bytes | None) -> dict:
    """Convert a FLAC file to a tagged AAC .m4a at `target` (the FLAC is untouched).

    Codec and duration are verified before tagging and again after, so callers
    may delete the source FLAC once this returns.
    """
    src_info = _probe_audio(src)
    info = _transcode_flac_to_m4a(src, target, src_info)
    _write_audio_metadata(target, track, "aac", cover)
    final = _probe_audio(target)
    if not final or final.get("codec") != "aac":
        raise RuntimeError(f"tagged file is not a readable AAC stream: {target.name}")
    src_dur = float((src_info or {}).get("duration") or 0.0)
    if src_dur > 0 and abs(float(final.get("duration") or 0.0) - src_dur) > max(1.5, src_dur * 0.02):
        raise RuntimeError(f"duration changed while tagging {target.name}")
    return info


def _vorbis_comments(path: Path) -> dict:
    """Return a FLAC file's Vorbis comments as {lowercase key: [values]}."""
    out = {}
    try:
        audio = FLAC(str(path))
    except Exception:
        return out
    for k, vals in (audio.tags or {}).items():
        if isinstance(vals, str):
            vals = [vals]
        out[str(k).lower()] = [str(v) for v in vals]
    return out


def _convert_flacs_to_m4a(meta: dict, src_dir: Path, dest: Path, workdir: Path) -> list:
    """Convert position-prefixed FLACs in `src_dir` (YouTube fallback output) to .m4a in `dest`.

    Used by --format aac after the opt-in lossy fallback; `src_dir` is a
    scratch directory, so no FLAC is ever written to the archive. Each source
    FLAC is removed only after its .m4a passed codec and duration checks.
    Returns the list of positions that could not be converted; those FLACs are
    copied to `workdir/failed_flac` (the scratch dir is removed by the caller).
    """
    flacs = []
    for p in sorted(src_dir.glob("*.flac")):
        m = re.match(r"^(\d+)\s+-", p.name)
        if m and p.is_file():
            flacs.append((int(m.group(1)), p))
    if not flacs:
        return []
    tracks_by_pos = {
        int(t["position"]): t for t in meta.get("tracks") or [] if not t.get("skip")
    }
    try:
        fallback_cover = (workdir / "pl_cover.jpg").read_bytes()
    except OSError:
        fallback_cover = None
    tmp_dir = workdir / "m4a_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    print(
        f"  Converting {len(flacs)} FLAC file(s) to AAC {AAC_BITRATE} .m4a ...",
        flush=True,
    )
    failed = []
    converted = 0
    for pos, flac_path in flacs:
        track = tracks_by_pos.get(pos) or {}
        target = dest / (flac_path.stem + ".m4a")
        tmp = tmp_dir / target.name
        comments = _vorbis_comments(flac_path)
        tag_track = dict(track)
        # Keep what spotdl wrote into the FLAC (YouTube source URL in comment).
        for key in ("comment", "title", "album", "genre", "date", "copyright", "composer", "lyrics"):
            vals = comments.get(key)
            if key == "comment" and not (vals and vals[0]):
                # ffmpeg's FLAC muxer stores -metadata comment= as DESCRIPTION.
                vals = comments.get("description")
            if vals and vals[0]:
                tag_track[key] = vals[0]
        if comments.get("artist") and not tag_track.get("artists"):
            tag_track["artists"] = comments["artist"]
        if comments.get("albumartist"):
            tag_track["album_artist"] = comments["albumartist"][0]
        cover = _download_track_cover(track) or fallback_cover
        try:
            _flac_to_m4a(flac_path, tmp, tag_track, cover)
        except Exception as exc:
            failed.append(pos)
            keep_dir = workdir / "failed_flac"
            try:
                keep_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(flac_path, keep_dir / flac_path.name)
                kept = f"FLAC kept in {keep_dir / flac_path.name}"
            except OSError:
                kept = "FLAC could not be kept"
            print(
                f"    pos {pos}: FLAC → M4A conversion failed ({exc}); {kept}",
                flush=True,
            )
            try:
                tmp.unlink()
            except OSError:
                pass
            continue
        os.replace(tmp, target)
        converted += 1
        try:
            flac_path.unlink()
        except OSError as exc:
            print(
                f"    pos {pos}: converted to {target.name}, but could not remove "
                f"{flac_path.name}: {exc}",
                flush=True,
            )
    if converted:
        print(
            f"  Converted {converted} FLAC file(s) to AAC {AAC_BITRATE} .m4a",
            flush=True,
        )
    return failed


def _flacora_track_filename(position: int, digits: int, artist: str, title: str, ext: str = "flac") -> str:
    artist = sanitize_component(artist or "Unknown Artist", 140)
    title = sanitize_component(title or "Untitled", 140)
    prefix = f"{int(position):0{digits}d} - "
    suffix = f".{ext.lstrip('.')}"
    max_bytes = 240 - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8"))
    stem = f"{artist} - {title}"
    while len(stem.encode("utf-8")) > max_bytes and len(title) > 1:
        title = title[:-1].rstrip()
        stem = f"{artist} - {title}" if title else artist
    while len(stem.encode("utf-8")) > max_bytes and len(artist) > 1:
        artist = artist[:-1].rstrip()
        stem = f"{artist} - {title}" if title else artist
    return f"{prefix}{stem}{suffix}"


FLACORA_PROVIDER_LABELS = {
    "nereus": "Nereus (Tidal)",
    "triton": "Triton (Tidal)",
    "hades": "Hades (Deezer)",
}


def _forget_tidal_cache_entry(
    spotify_url: str,
    cache: dict,
    cache_lock: threading.Lock,
    cache_path: Path,
):
    if not spotify_url:
        return
    with cache_lock:
        removed = cache.pop(spotify_url, None) is not None
    if removed:
        _save_flacora_link_cache(cache_path, cache, cache_lock)


def _is_not_found_error(output: str) -> bool:
    low = (output or "").casefold()
    return any(
        marker in low
        for marker in (
            "not found",
            "404",
            "no longer available",
            "track unavailable",
            "not available",
        )
    )


def _deezer_track_url(track: dict, log_chunks: list):
    dz = track.get("deezer")
    did = dz.get("id") if isinstance(dz, dict) else None
    if not did:
        try:
            matched = match_deezer(track)
        except Exception as exc:
            log_chunks.append(f"Deezer search failed: {exc}")
            matched = None
        if isinstance(matched, dict) and matched.get("id"):
            did = matched["id"]
            log_chunks.append(
                f"Deezer search matched: {matched.get('title')} — "
                f"{matched.get('artist')} (id {did})"
            )
    if not did:
        return None
    return f"https://www.deezer.com/track/{did}"


def _flacora_download_one(
    track: dict,
    dest: Path,
    workdir: Path,
    digits: int,
    cache: dict,
    cache_lock: threading.Lock,
    cache_path: Path,
    quality: str,
    fallback: str,
    nereus: Path | None,
    out_fmt: str = "flac",
):
    pos = int(track["position"])
    title = track.get("title") or "Untitled"
    artist = track.get("primary_artist") or (
        (track.get("artists") or ["Unknown Artist"])[0]
    )
    spotify_url = track.get("spotify_url") or track.get("url") or ""
    log_chunks = [f"=== pos {pos}: {title} — {artist} ({spotify_url}) ==="]
    staging = None
    try:
        if not spotify_url:
            raise RuntimeError("track has no Spotify URL")
        staging = Path(tempfile.mkdtemp(prefix=".spotify-save-flacora-", dir=str(dest)))
        tidal_url = None
        try:
            tidal_url = _resolve_tidal_url(
                track, spotify_url, workdir, cache, cache_lock, cache_path, log_chunks
            )
        except Exception as exc:
            log_chunks.append(f"Tidal link resolution failed: {exc}")
        deezer_url = _deezer_track_url(track, log_chunks)
        if not tidal_url and not deezer_url:
            raise RuntimeError("could not resolve a Tidal or Deezer track URL")

        attempts = []
        if tidal_url:
            if nereus is not None:
                attempts.append(
                    (
                        "nereus",
                        nereus,
                        [
                            tidal_url,
                            "--quality",
                            quality,
                            "--fallback",
                            fallback,
                        ],
                        tidal_url,
                    )
                )
            triton = _flacora_extension_executable("triton")
            if triton is not None:
                attempts.append(("triton", triton, [tidal_url], tidal_url))
        if deezer_url:
            hades = _flacora_extension_executable("hades")
            if hades is not None:
                attempts.append(("hades", hades, [deezer_url], deezer_url))
        if not attempts:
            raise RuntimeError(
                "no lossless Flacora downloader is installed "
                "(need Nereus, Triton or Hades)"
            )

        chosen = None
        errors = []
        for provider, executable, provider_args, source_url in attempts:
            label = FLACORA_PROVIDER_LABELS.get(provider, provider)
            outdir = staging / provider
            outdir.mkdir(parents=True, exist_ok=True)
            cmd_args = [*provider_args, "--output", str(outdir)]
            log_chunks.append(f"$ {executable} {' '.join(cmd_args)}")
            rc, output = _run_flacora_extension(
                executable, cmd_args, workdir, timeout=FLACORA_EXT_TIMEOUT
            )
            if output:
                log_chunks.append(output.rstrip())
            if rc != 0:
                msg = _flacora_last_message(output)
                errors.append(f"{label}: {msg}")
                log_chunks.append(f"{label} failed (rc={rc}): {msg}")
                if (
                    provider in ("nereus", "triton")
                    and _is_not_found_error(output)
                    and spotify_url
                ):
                    _forget_tidal_cache_entry(
                        spotify_url, cache, cache_lock, cache_path
                    )
                continue
            flacs = [
                p
                for p in outdir.glob("*.flac")
                if p.is_file() and p.stat().st_size > 0
            ]
            if not flacs:
                msg = "did not save a FLAC file"
                errors.append(f"{label}: {msg}")
                log_chunks.append(f"{label} failed: {msg}")
                continue
            src = max(flacs, key=lambda p: p.stat().st_size)
            try:
                audio = FLAC(str(src))
                if not audio.info or int(audio.info.sample_rate) <= 0:
                    raise RuntimeError("invalid FLAC stream")
            except Exception as exc:
                errors.append(f"{label}: invalid FLAC ({exc})")
                log_chunks.append(f"{label} produced an invalid FLAC: {exc}")
                continue
            chosen = (provider, label, source_url, src, output)
            break

        if chosen is None:
            raise RuntimeError(
                "all lossless providers failed: " + "; ".join(errors)
            )
        provider, label, source_url, src, output = chosen

        cover = _download_track_cover(track)
        if not cover:
            try:
                embedded = FLAC(str(src))
                if embedded.pictures:
                    cover = embedded.pictures[0].data
            except Exception:
                pass
        if not cover:
            try:
                cover = (workdir / "pl_cover.jpg").read_bytes()
            except Exception:
                cover = None
        tag_track = dict(track)
        tag_track["comment"] = source_url
        tag_track["youtube_url"] = None
        tag_track["download_url"] = None
        if out_fmt == "aac":
            # Transcode the tagged lossless FLAC in staging and only move the
            # AAC .m4a into the archive: a FLAC never lands in an aac archive.
            target = dest / _flacora_track_filename(pos, digits, artist, title, "m4a")
            converted = staging / "m4a" / target.name
            converted.parent.mkdir(parents=True, exist_ok=True)
            _flac_to_m4a(src, converted, tag_track, cover)
            os.replace(converted, target)
        else:
            _write_audio_metadata(src, tag_track, "flac", cover)
            target = dest / _flacora_track_filename(pos, digits, artist, title)
            os.replace(src, target)
        quality_text = ""
        for ev in _flacora_events(output):
            if ev.get("event") == "quality" and ev.get("text"):
                quality_text = str(ev["text"])
        return {
            "position": pos,
            "ok": True,
            "path": target,
            "provider": provider,
            "provider_label": label,
            "source_url": source_url,
            "tidal_url": tidal_url if provider in ("nereus", "triton") else None,
            "quality": quality_text,
            "log": "\n".join(log_chunks),
        }
    except Exception as exc:
        log_chunks.append(f"Error: {exc}")
        return {
            "position": pos,
            "ok": False,
            "error": str(exc),
            "log": "\n".join(log_chunks),
        }
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)


def _flacora_download_batch(
    meta: dict,
    tracks: list,
    dest: Path,
    workdir: Path,
    tag: str,
    threads: int,
    verbose: bool,
    cache: dict,
    cache_lock: threading.Lock,
    cache_path: Path,
    out_fmt: str = "flac",
):
    if not tracks:
        return None
    logs_dir = workdir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    log_file = logs_dir / f"{tag}_{stamp}_flacora.log"
    nereus = _flacora_extension_executable("nereus")
    available_providers = [
        name
        for name in ("nereus", "triton", "hades")
        if _flacora_extension_executable(name) is not None
    ]
    if not available_providers:
        raise RuntimeError(
            "no Flacora lossless downloader extension is installed "
            f"(looked in {_flacora_root() / 'extensions'} for nereus, triton, hades)"
        )
    quality, fallback = _flacora_quality_options()
    digits = max(2, len(str(meta["total_items"])))
    workers = max(1, min(int(threads), len(tracks)))
    chain = " -> ".join(
        FLACORA_PROVIDER_LABELS.get(name, name) for name in available_providers
    )
    fmt_note = (
        f", transcoding FLAC -> AAC {AAC_BITRATE} .m4a" if out_fmt == "aac" else ""
    )
    print(
        f"  Flacora true lossless ({chain}; Nereus quality={quality}, fallback={fallback})"
        f"{fmt_note} downloading {len(tracks)} track(s) with threads={workers} ...",
        flush=True,
    )
    with log_file.open("w", encoding="utf-8") as lf, ThreadPoolExecutor(
        max_workers=workers
    ) as ex:
        futs = {
            ex.submit(
                _flacora_download_one,
                t,
                dest,
                workdir,
                digits,
                cache,
                cache_lock,
                cache_path,
                quality,
                fallback,
                nereus,
                out_fmt,
            ): t
            for t in tracks
        }
        for fut in as_completed(futs):
            t = futs[fut]
            pos = int(t["position"])
            try:
                res = fut.result()
            except Exception as exc:
                res = {
                    "position": pos,
                    "ok": False,
                    "error": str(exc),
                    "log": f"=== pos {pos}: unexpected error ===\n{exc}",
                }
            lf.write(res.get("log") or "")
            lf.write("\n\n")
            lf.flush()
            if verbose and res.get("log"):
                for line in (res.get("log") or "").splitlines():
                    print(f"    [{pos:0{digits}d}] {line}", flush=True)
            if res.get("ok"):
                q = res.get("quality") or "FLAC"
                if out_fmt == "aac":
                    q = f"{q} -> AAC {AAC_BITRATE}"
                provider_label = res.get("provider_label") or "Flacora"
                source_url = res.get("source_url") or res.get("tidal_url") or ""
                print(
                    f"    pos {pos}: saved {res['path'].name} — {provider_label} {source_url} ({q})",
                    flush=True,
                )
            else:
                print(f"    pos {pos}: FAILED — {res.get('error')}", flush=True)
    return log_file


def _download_all_flacora(
    meta: dict,
    songs: list,
    dest: Path,
    workdir: Path,
    threads: int,
    verbose: bool,
    retries: bool,
    allow_lossy_fallback: bool = False,
    fmt: str = "flac",
):
    """Lossless pipeline. fmt="flac" keeps the FLAC; fmt="aac" transcodes each
    downloaded FLAC to AAC in .m4a (streamed through staging) so only .m4a
    files ever reach the archive."""
    cache_path = workdir / "flacora_tidal_links.json"
    cache = {}
    try:
        loaded = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cache = {str(k): str(v) for k, v in loaded.items() if isinstance(v, str)}
    except Exception:
        cache = {}
    cache_lock = threading.Lock()
    by_pos = {
        int(t["position"]): t for t in meta.get("tracks", []) if not t.get("skip")
    }
    by_song = {int(s["list_position"]): s for s in songs}
    missing = get_missing(meta, dest, fmt)

    if missing:
        print(f"  Downloading {len(missing)} track(s) with threads={threads} ...", flush=True)
        sub = [
            by_pos[int(t["position"])]
            for t in missing
            if int(t["position"]) in by_pos
        ]
        log_file = _flacora_download_batch(
            meta, sub, dest, workdir, "initial", threads, verbose, cache, cache_lock, cache_path,
            out_fmt=fmt,
        )
        if log_file:
            print(f"  initial pass log: {log_file}", flush=True)
        missing = _progress(meta, dest, "initial pass", fmt)
    else:
        print("  All tracks already present; nothing to download.", flush=True)

    if missing and retries:
        retry_threads = [2, 1, 1] if threads >= 3 else [1, 1, 1]
        no_progress = 0
        for idx, th in enumerate(retry_threads, 1):
            if not missing:
                break
            before = len(missing)
            print(
                f"  Retry pass {idx}/{len(retry_threads)}: {before} missing track(s), threads={th} ...",
                flush=True,
            )
            time.sleep(min(3 * idx, 6))
            current_missing = get_missing(meta, dest, fmt)
            sub = [
                by_pos[int(t["position"])]
                for t in current_missing
                if int(t["position"]) in by_pos
            ]
            log_file = _flacora_download_batch(
                meta, sub, dest, workdir, f"retry{idx}", th, verbose, cache, cache_lock, cache_path,
                out_fmt=fmt,
            )
            if log_file:
                print(f"  retry{idx} pass log: {log_file}", flush=True)
            missing = _progress(meta, dest, f"retry pass {idx}", fmt)
            if len(missing) == before:
                no_progress += 1
            else:
                no_progress = 0
            if no_progress >= 2 and idx >= 2:
                print("  Retry passes are not making progress; stopping lossless retries.", flush=True)
                break

    # ------------------------------------------------------------------
    # Opt-in fallback: tracks no lossless provider could deliver -> YouTube
    # Music via spotdl (lossy-sourced, re-encoded to FLAC). Disabled by
    # default so lossless archives are never silently degraded to lossy audio.
    # spotdl always writes FLAC first. For --format aac it writes into a
    # scratch directory (fallback_dir) and those FLACs are converted to AAC
    # .m4a in dest below, so no FLAC ever lands in (or touches) an aac archive.
    # ------------------------------------------------------------------
    fallback_dir = dest if fmt == "flac" else (workdir / "fallback_flac")
    missing = get_missing(meta, dest, fmt)
    if missing and retries and not allow_lossy_fallback:
        print(
            f"  Leaving {len(missing)} track(s) missing: no lossless provider could "
            "deliver them (re-run later, or pass --allow-youtube-fallback to opt "
            "into lossy-sourced YouTube Music FLAC).",
            flush=True,
        )
    if missing and retries and allow_lossy_fallback:
        single = meta.get("kind") == "track"
        print(
            f"  Falling back to YouTube Music for {len(missing)} remaining track(s) "
            "(--allow-youtube-fallback) ...",
            flush=True,
        )
        sub = [by_song[int(t["position"])] for t in missing if int(t["position"]) in by_song]
        if fallback_dir != dest:
            shutil.rmtree(fallback_dir, ignore_errors=True)
            fallback_dir.mkdir(parents=True, exist_ok=True)

        def _fallback_missing():
            # Tracks with neither an archive file in dest nor a fallback FLAC.
            # (In flac mode fallback_dir is dest, so this is get_missing(dest).)
            have_fallback = saved_positions(fallback_dir, "flac")
            return [
                t
                for t in get_missing(meta, dest, fmt)
                if int(t["position"]) not in have_fallback
            ]

        if sub:
            rc, log_file = run_spotdl(
                sub,
                fallback_dir,
                workdir,
                "fallback_ytm",
                max(1, min(2, threads)),
                verbose,
                single_archive=single,
                fmt="flac",
            )
            if log_file:
                print(f"  fallback pass log: {log_file}", flush=True)
            if fmt == "flac":
                missing = _progress(meta, dest, "YouTube Music fallback", "flac")
            else:
                missing = _fallback_missing()
                sub_pos = {int(s["list_position"]) for s in sub}
                got = sum(1 for t in missing if int(t["position"]) in sub_pos)
                print(
                    f"  YouTube Music fallback: {len(sub) - got}/{len(sub)} FLAC "
                    f"downloaded (converted to AAC {AAC_BITRATE} .m4a below); missing "
                    f"positions {[int(t['position']) for t in missing]}",
                    flush=True,
                )

        # Direct YTM matching for anything still missing (same logic as Opus path)
        missing = _fallback_missing()
        if missing:
            print(
                f"  Direct YouTube Music matching for {len(missing)} remaining track(s) ...",
                flush=True,
            )
            try:
                yt = YTMusic()
            except Exception as e:
                print(
                    f"  WARN: could not initialize YTMusic ({e}); skipping direct matching",
                    flush=True,
                )
                yt = None
            if yt is not None:
                for t in missing:
                    pos = int(t["position"])
                    if pos not in by_song:
                        continue
                    song = dict(by_song[pos])
                    print(
                        f"    pos {pos}: resolving {t['title']} — {t['primary_artist']} "
                        f"({t.get('duration_sec')}s) ...",
                        flush=True,
                    )
                    chosen = None
                    for attempt in range(3):
                        chosen = resolve_video(yt, t)
                        if chosen:
                            break
                        time.sleep(2)
                    if not chosen:
                        print(
                            f"    pos {pos}: NO MATCH on YouTube Music",
                            flush=True,
                        )
                        continue
                    print(
                        f"    pos {pos}: chosen {chosen['url']} | {chosen['title']} — "
                        f"{', '.join(chosen['artists'])} | score {chosen['score']}",
                        flush=True,
                    )
                    song["download_url"] = chosen["url"]
                    ok = False
                    for attempt in range(1, 6):
                        rc, log_file = run_spotdl(
                            [song],
                            fallback_dir,
                            workdir,
                            f"fallback_direct_{pos:03d}_{attempt}",
                            1,
                            verbose,
                            single_archive=single,
                            fmt="flac",
                        )
                        if pos in saved_positions(fallback_dir, "flac"):
                            print(f"    pos {pos}: downloaded on attempt {attempt}", flush=True)
                            ok = True
                            break
                        print(
                            f"    pos {pos}: attempt {attempt} failed (rc={rc}); retrying ...",
                            flush=True,
                        )
                        time.sleep(6 * attempt)
                    if not ok:
                        print(f"    pos {pos}: FAILED after 5 attempts", flush=True)

    if fmt == "aac":
        # Fallback output is FLAC in the scratch dir; turn it into .m4a in dest
        # and drop the scratch FLAC only after the .m4a passed verification.
        if _convert_flacs_to_m4a(meta, fallback_dir, dest, workdir):
            _progress(meta, dest, "lossless fallback converted to AAC", fmt)
        if fallback_dir != dest:
            shutil.rmtree(fallback_dir, ignore_errors=True)

    return get_missing(meta, dest, fmt)


def run_spotdl(
    songs,
    dest: Path,
    workdir: Path,
    tag: str,
    threads: int,
    verbose=False,
    single_archive=False,
    fmt: str = "opus",
):
    if not songs:
        return 0, None
    logs_dir = workdir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    sp_file = workdir / f"{tag}_{stamp}.spotdl"
    sp_file.write_text(json.dumps(songs, ensure_ascii=False, indent=1), encoding="utf-8")
    log_file = logs_dir / f"{tag}_{stamp}.log"
    output_tpl = (
        f"{dest}/01 - {{artist}} - {{title}}.{{output-ext}}"
        if single_archive
        else f"{dest}/{{list-position}} - {{artist}} - {{title}}.{{output-ext}}"
    )
    cmd = [
        sys.executable,
        "-m",
        "spotdl",
        "download",
        str(sp_file),
        "--format",
        fmt,
        "--threads",
        str(threads),
        "--output",
        output_tpl,
        "--simple-tui",
        "--log-level",
        "INFO",
        "--print-errors",
        "--overwrite",
        "skip",
    ]
    if fmt == "opus":
        # Keep the YouTube Music Opus stream as-is (stream copy from webm),
        # never re-encode it to spotdl's config default bitrate.
        cmd.extend(["--bitrate", "disable"])
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    if verbose:
        with log_file.open("w", encoding="utf-8") as lf:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                env=env,
                bufsize=1,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                lf.write(line)
                lf.flush()
                sys.stdout.write(line)
                sys.stdout.flush()
            rc = proc.wait()
    else:
        with log_file.open("w", encoding="utf-8") as lf:
            rc = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, env=env).returncode
    return rc, log_file


def _progress(meta, dest: Path, prefix: str, fmt: str = "flac"):
    expected = [t for t in meta["tracks"] if not t.get("skip")]
    have = saved_positions(dest, fmt)
    missing = [t for t in expected if int(t["position"]) not in have]
    saved_n = len(expected) - len(missing)
    if missing:
        print(
            f"  {prefix}: {saved_n}/{len(expected)} saved; missing positions "
            f"{[int(t['position']) for t in missing]}",
            flush=True,
        )
    else:
        print(f"  {prefix}: {saved_n}/{len(expected)} saved; all complete", flush=True)
    return missing


def parse_dur(d):
    if not d:
        return None
    try:
        sec = 0
        for x in str(d).split(":"):
            sec = sec * 60 + int(x)
        return sec
    except Exception:
        return None


def resolve_video(yt: YTMusic, track):
    title = track["title"]
    artist = track["primary_artist"]
    sp_artists = track.get("artists") or [artist]
    target_dur = int(track.get("duration_ms", 0) / 1000)
    queries = []
    clean = re.sub(
        r"\s*[\(\[][^\)\]]*(?:feat|ft|with)[^\)\]]*[\)\]]", "", title, flags=re.I
    ).strip()
    for q in (
        f"{title} {artist}",
        f"{clean} {artist}",
        f"{title} {artist} {track.get('album') or ''}",
    ):
        q = q.strip()
        if q and q not in queries:
            queries.append(q)
    seen = {}
    for q in queries:
        for filt in ("songs", "videos"):
            try:
                res = yt.search(q, filter=filt, limit=15)
            except Exception as e:
                print(f"    YTM search error for {q!r}: {e}")
                res = []
            for r in res or []:
                vid = r.get("videoId")
                if not vid or vid in seen:
                    continue
                cand_artists = [
                    a.get("name", "") for a in (r.get("artists") or []) if isinstance(a, dict)
                ]
                cand_title = r.get("title") or ""
                dur = parse_dur(r.get("duration"))
                best_artist = 0.0
                for sp_a in sp_artists:
                    for ca in cand_artists:
                        best_artist = max(
                            best_artist, fuzz.token_set_ratio(norm_text(sp_a), norm_text(ca))
                        )
                if best_artist < 85:
                    continue
                t_sim = max(
                    fuzz.ratio(norm_text(title), norm_text(cand_title)),
                    fuzz.token_set_ratio(norm_text(title), norm_text(cand_title)),
                )
                if t_sim < 70:
                    continue
                dd = abs((dur or 0) - target_dur) if dur else 999
                if dur and dd > 12:
                    continue
                score = t_sim * 0.55 + best_artist * 0.30 + max(0.0, 100.0 - dd * 10) * 0.15
                if r.get("resultType") == "song":
                    score += 4
                seen[vid] = {
                    "score": round(score, 2),
                    "videoId": vid,
                    "title": cand_title,
                    "artists": cand_artists,
                    "duration": dur,
                    "resultType": r.get("resultType"),
                    "url": f"https://music.youtube.com/watch?v={vid}",
                }
        if seen:
            best = max(seen.values(), key=lambda x: x["score"])
            if best["score"] >= 75:
                break
    if not seen:
        return None
    return max(seen.values(), key=lambda x: x["score"])


def download_all(
    meta,
    songs,
    dest: Path,
    workdir: Path,
    threads: int,
    verbose=False,
    retries=True,
    fmt: str = "flac",
    allow_lossy_fallback: bool = False,
):
    dest.mkdir(parents=True, exist_ok=True)
    if fmt in ("flac", "aac"):
        # aac uses the same true-lossless Flacora pipeline and transcodes each
        # downloaded FLAC to AAC (AAC_BITRATE) in an .m4a container.
        return _download_all_flacora(
            meta,
            songs,
            dest,
            workdir,
            threads,
            verbose,
            retries,
            allow_lossy_fallback=allow_lossy_fallback,
            fmt=fmt,
        )
    single = meta.get("kind") == "track"
    by_pos = {int(s["list_position"]): s for s in songs}
    missing = get_missing(meta, dest, fmt)

    if missing:
        print(f"  Downloading {len(missing)} track(s) with threads={threads} ...", flush=True)
        sub = [by_pos[int(t["position"])] for t in missing]
        rc, log_file = run_spotdl(
            sub, dest, workdir, "initial", threads, verbose, single_archive=single, fmt=fmt
        )
        if log_file:
            print(f"  initial pass log: {log_file}", flush=True)
        missing = _progress(meta, dest, "initial pass", fmt)
    else:
        print("  All tracks already present; nothing to download.", flush=True)

    if missing and retries:
        retry_threads = [2, 1, 1] if threads >= 3 else [1, 1, 1]
        no_progress = 0
        for idx, th in enumerate(retry_threads, 1):
            if not missing:
                break
            before = len(missing)
            print(
                f"  Retry pass {idx}/{len(retry_threads)}: {before} missing track(s), threads={th} ...",
                flush=True,
            )
            sub = [by_pos[int(t["position"])] for t in missing]
            rc, log_file = run_spotdl(
                sub, dest, workdir, f"retry{idx}", th, verbose, single_archive=single, fmt=fmt
            )
            missing = _progress(meta, dest, f"retry pass {idx}", fmt)
            if len(missing) == before:
                no_progress += 1
            else:
                no_progress = 0
            if no_progress >= 2 and idx >= 2:
                print("  Retry passes are not making progress; switching to direct YouTube Music matching.", flush=True)
                break

    if missing and retries:
        print(
            f"  Direct YouTube Music matching for {len(missing)} remaining track(s) ...",
            flush=True,
        )
        try:
            yt = YTMusic()
        except Exception as e:
            print(f"  WARN: could not initialize YTMusic ({e}); skipping direct matching", flush=True)
            yt = None
        if yt is not None:
            for t in missing:
                pos = int(t["position"])
                song = dict(by_pos[pos])
                print(
                    f"    pos {pos}: resolving {t['title']} — {t['primary_artist']} ({t['duration_sec']}s) ...",
                    flush=True,
                )
                chosen = None
                for attempt in range(3):
                    chosen = resolve_video(yt, t)
                    if chosen:
                        break
                    time.sleep(2)
                if not chosen:
                    print(
                        f"    pos {pos}: NO MATCH on YouTube Music (could not find a confident match)",
                        flush=True,
                    )
                    continue
                print(
                    f"    pos {pos}: chosen {chosen['url']} | {chosen['title']} — "
                    f"{', '.join(chosen['artists'])} | {chosen['duration']}s | score {chosen['score']}",
                    flush=True,
                )
                song["download_url"] = chosen["url"]
                ok = False
                for attempt in range(1, 6):
                    rc, log_file = run_spotdl(
                        [song],
                        dest,
                        workdir,
                        f"direct_{pos:03d}_{attempt}",
                        1,
                        verbose,
                        single_archive=single,
                        fmt=fmt,
                    )
                    if pos in saved_positions(dest, fmt):
                        print(f"    pos {pos}: downloaded on attempt {attempt}", flush=True)
                        ok = True
                        break
                    print(
                        f"    pos {pos}: attempt {attempt} failed (rc={rc}); retrying ...",
                        flush=True,
                    )
                    time.sleep(6 * attempt)
                if not ok:
                    print(f"    pos {pos}: FAILED after 5 attempts", flush=True)

    missing = get_missing(meta, dest, fmt)
    return missing


# ---------------------------------------------------------------------------
# Export library metadata (JSON / CSV / M3U8 / README)
# ---------------------------------------------------------------------------

def compact_itunes(it):
    if not it:
        return None
    return {
        "match": it.get("match"),
        "margin": it.get("margin"),
        "country": it.get("country"),
        "track_id": it.get("track_id"),
        "track_name": it.get("track_name"),
        "artist_name": it.get("artist_name"),
        "collection_name": it.get("collection_name"),
        "collection_id": it.get("collection_id"),
        "track_number": it.get("track_number"),
        "track_count": it.get("track_count"),
        "disc_number": it.get("disc_number"),
        "disc_count": it.get("disc_count"),
        "genre": it.get("genre"),
        "release_date": it.get("release_date"),
        "duration_ms": it.get("duration_ms"),
        "artwork_url": it.get("artwork_url"),
        "explicit": it.get("explicit"),
    }


def compact_deezer(dz):
    if not dz:
        return None
    return {
        "match": dz.get("match"),
        "margin": dz.get("margin"),
        "id": dz.get("id"),
        "title": dz.get("title"),
        "artist": dz.get("artist"),
        "contributors": dz.get("contributors"),
        "album": dz.get("album"),
        "album_id": dz.get("album_id"),
        "duration": dz.get("duration"),
        "isrc": dz.get("isrc"),
        "track_position": dz.get("track_position"),
        "disk_number": dz.get("disk_number"),
        "release_date": dz.get("release_date"),
        "explicit": dz.get("explicit"),
        "bpm": dz.get("bpm"),
        "label": dz.get("label"),
        "genres": dz.get("genres"),
        "nb_tracks": dz.get("nb_tracks"),
        "record_type": dz.get("record_type"),
        "cover_xl": dz.get("cover_xl"),
    }


def normalize_opus_tags(dest: Path):
    """Drop ffmpeg's incidental `language` tag so Opus tags match FLAC exactly."""
    if not dest.exists():
        return
    for p in sorted(dest.glob("*.opus")):
        try:
            audio = OggOpus(str(p))
            if audio.tags and "language" in audio.tags:
                del audio.tags["language"]
                audio.save()
        except Exception:
            pass


def normalize_position_filenames(dest: Path, digits: int, fmt: str = "flac"):
    """Rename position-prefixed files to a consistent zero-padded width."""
    if not dest.exists():
        return
    for p in sorted(dest.glob(f"*.{audio_ext(fmt)}")):
        m = re.match(r"^(\d+)\s+-(.*)$", p.name)
        if not m:
            continue
        want = f"{int(m.group(1)):0{digits}d} -{m.group(2)}"
        if p.name == want:
            continue
        target = dest / want
        if not target.exists():
            try:
                p.rename(target)
            except OSError:
                pass


def _has_essential_audio_tags(audio) -> bool:
    try:
        keys = {str(k).lower() for k in audio.keys()}
    except Exception:
        return False
    has_title = bool(keys & {"title", "©nam"})
    has_artist = bool(keys & {"artist", "©art"})
    has_album = bool(keys & {"album", "©alb"})
    return has_title and has_artist and has_album


def _image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _download_track_cover(track):
    urls = [
        track.get("cover_url"),
        track.get("artwork_url"),
        track.get("cover_spotify"),
        track.get("spotify_album_cover_url"),
    ]
    seen = set()
    for url in urls:
        if not url or url in seen:
            continue
        seen.add(url)
        try:
            r = requests.get(url, timeout=15, headers={"User-Agent": UA})
            if r.status_code == 200 and len(r.content) > 100:
                return r.content
        except Exception:
            continue
    return None


def _mode_label(mode) -> str:
    text = str(mode or "").strip().lower()
    if "min" in text:
        return "minor"
    if "maj" in text:
        return "major"
    return ""


def _initial_key(key, mode) -> str:
    """Short musical key tag: e.g. C major -> C, C minor -> Cm."""
    key = str(key or "").strip()
    if not key:
        return ""
    return f"{key}m" if _mode_label(mode) == "minor" else key


def _fmt_bpm(value) -> str:
    if value in (None, ""):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _build_audio_tags(track: dict) -> dict:
    """Canonical tag dict (Vorbis-style names) shared by FLAC/Opus and M4A."""
    date = str(track.get("date") or track.get("release_date") or "")
    if len(date) == 4:
        date = f"{date}-01-01"
    elif len(date) == 7:
        date = f"{date}-01"
    artists = [str(a) for a in (track.get("artists") or []) if a]
    primary = track.get("primary_artist") or (artists[0] if artists else "")
    if not artists and primary:
        artists = [str(primary)]
    genres = [str(g) for g in (track.get("genres") or []) if g]
    comment = (
        track.get("youtube_url")
        or track.get("download_url")
        or track.get("comment")
        or ""
    )
    tags = {
        "artist": artists,
        "albumartist": [str(track.get("album_artist") or primary)],
        "title": [str(track.get("title") or "")],
        "date": [date],
        "encodedby": [str(track.get("publisher") or track.get("label") or "")],
        "album": [str(track.get("album") or "")],
        "genre": [str(genres[0]).title() if genres else ""],
        "discnumber": [str(track.get("disc_number") or track.get("disc") or 1)],
        "disctotal": [str(track.get("disc_count") or 1)],
        "tracknumber": [str(track.get("track_number") or 1)],
        "tracktotal": [
            str(track.get("tracks_count") or track.get("track_number") or 1)
        ],
        "woas": [str(track.get("spotify_url") or "")],
        "isrc": [str(track.get("isrc") or "")],
    }
    if comment:
        tags["comment"] = [str(comment)]

    # Richer fields collected by spotify-save (BPM/key/label/playlist stats etc.).
    extra = {
        "genres": "; ".join(genres),
        "bpm": _fmt_bpm(
            track.get("bpm") if track.get("bpm") is not None else track.get("bpm_spotify")
        ),
        "initialkey": _initial_key(
            track.get("key") or track.get("key_spotify"),
            track.get("key_mode") or track.get("key_mode_spotify"),
        ),
        "camelot": str(track.get("camelot") or track.get("camelot_spotify") or ""),
        "album_type": str(
            track.get("album_type") or track.get("album_type_spotify") or ""
        ).lower(),
        "playcount": str(track.get("playcount") or ""),
        "added_at": str(track.get("added_at") or ""),
        "added_by": str(track.get("added_by") or ""),
        "copyright": str(track.get("copyright") or ""),
        "composer": str(track.get("composer") or ""),
        "upc": str(track.get("upc") or ""),
    }
    explicit = track.get("explicit")
    if isinstance(explicit, bool):
        extra["explicit"] = "true" if explicit else "false"
    elif explicit not in (None, ""):
        extra["explicit"] = str(explicit)

    spotify_id = str(track.get("spotify_id") or "")
    if not spotify_id:
        uri = str(track.get("uri") or track.get("spotify_uri") or "")
        if uri.startswith("spotify:track:"):
            spotify_id = uri.split(":")[-1]
    album_id = str(track.get("album_id") or track.get("spotify_album_id") or "")
    if not album_id:
        album_uri = str(track.get("album_uri") or "")
        if album_uri.startswith("spotify:album:"):
            album_id = album_uri.split(":")[-1]
    album_url = str(track.get("spotify_album_url") or "")
    if not album_url and album_id:
        album_url = f"https://open.spotify.com/album/{album_id}"
    extra.update(
        {
            "spotify_id": spotify_id,
            "spotify_album_id": album_id,
            "spotify_album_url": album_url,
            "source_provider": _source_provider(comment) if comment else "",
        }
    )
    for key, value in extra.items():
        if value:
            tags[key] = [value]
    return tags


def _write_audio_metadata(path: Path, track: dict, fmt: str, cover_data: bytes | None):
    tags = _build_audio_tags(track)
    picture = None
    if cover_data:
        picture = Picture()
        picture.type = 3
        picture.desc = "Cover"
        picture.mime = _image_mime(cover_data)
        picture.data = cover_data
    if fmt == "opus":
        audio = OggOpus(str(path))
        encoder = audio.tags.get("encoder") if audio.tags else None
        old_pictures = list(audio.tags.get("metadata_block_picture") or []) if audio.tags else []
        if audio.tags is None:
            audio.add_tags()
        audio.clear()
        if audio.tags is None:
            audio.add_tags()
        if encoder:
            audio.tags["encoder"] = encoder
        for key, values in tags.items():
            audio.tags[key] = values
        if picture is not None:
            audio.tags["metadata_block_picture"] = [
                base64.b64encode(picture.write()).decode("ascii")
            ]
        elif old_pictures:
            audio.tags["metadata_block_picture"] = old_pictures
        audio.save()
    elif fmt in ("aac", "m4a", "mp4"):
        audio = MP4(str(path))
        old = audio.tags
        old_encoder = list(old.get("©too") or []) if old else []
        old_lyrics = list(old.get("©lyr") or []) if old else []
        old_cover = list(old.get("covr") or []) if old else []
        if audio.tags is not None:
            audio.delete()
        if audio.tags is None:
            audio.add_tags()
        mt = audio.tags

        def first(key):
            vals = tags.get(key) or []
            return str(vals[0]) if vals else ""

        def multi(key):
            return [str(v) for v in (tags.get(key) or []) if str(v)]

        title = first("title")
        if title:
            mt["©nam"] = [title]
        artists = multi("artist")
        if artists:
            mt["©ART"] = ["; ".join(artists)]
        album_artist = first("albumartist")
        if album_artist:
            mt["aART"] = [album_artist]
        album = first("album")
        if album:
            mt["©alb"] = [album]
        date = first("date")
        if date:
            mt["©day"] = [date]
        genre = first("genre")
        if genre:
            mt["©gen"] = [genre]
        comment = first("comment")
        if comment:
            mt["©cmt"] = [comment]
        try:
            track_no = int(first("tracknumber") or 1)
        except ValueError:
            track_no = 1
        try:
            track_total = int(first("tracktotal") or 0)
        except ValueError:
            track_total = 0
        mt["trkn"] = [(track_no, track_total)]
        try:
            disc_no = int(first("discnumber") or 1)
        except ValueError:
            disc_no = 1
        try:
            disc_total = int(first("disctotal") or 0)
        except ValueError:
            disc_total = 0
        mt["disk"] = [(disc_no, disc_total)]
        bpm_text = first("bpm")
        if bpm_text:
            try:
                mt["tmpo"] = [max(0, min(65535, int(round(float(bpm_text)))))]
            except (TypeError, ValueError):
                pass
        explicit_text = first("explicit").lower()
        if explicit_text in ("true", "1", "yes"):
            mt["rtng"] = [1]
        elif explicit_text in ("false", "0", "no"):
            mt["rtng"] = [0]
        copyright_text = first("copyright")
        if copyright_text:
            mt["cprt"] = [copyright_text]
        if old_encoder:
            mt["©too"] = old_encoder
        lyrics_text = first("lyrics")
        if lyrics_text:
            mt["©lyr"] = [lyrics_text]
        elif old_lyrics:
            mt["©lyr"] = old_lyrics
        composer = first("composer")
        if composer:
            mt["©wrt"] = [composer]
        if cover_data:
            cover_fmt = (
                MP4Cover.FORMAT_PNG
                if _image_mime(cover_data) == "image/png"
                else MP4Cover.FORMAT_JPEG
            )
            mt["covr"] = [MP4Cover(cover_data, imageformat=cover_fmt)]
        elif old_cover:
            mt["covr"] = old_cover
        for source_key, atom_name in M4A_FREEFORM_MAP.items():
            value = "; ".join(multi(source_key)).strip()
            if value:
                mt[f"----:com.apple.iTunes:{atom_name}"] = [
                    MP4FreeForm(value.encode("utf-8"))
                ]
        audio.save()
    else:
        audio = FLAC(str(path))
        encoder = audio.tags.get("encoder") if audio.tags else None
        audio.clear()
        if picture is not None:
            audio.clear_pictures()
        if encoder:
            audio["encoder"] = encoder
        for key, values in tags.items():
            audio[key] = values
        audio.save()
        if picture is not None:
            audio.add_picture(picture)
            audio.save()


def _backfill_missing_audio_metadata(
    meta: dict, dest: Path, fmt: str, fallback_cover: bytes | None = None
):
    """Re-embed tags/cover for files spotdl downloaded but failed to tag.

    spotdl 4.4.4 raises MetadataError after writing the audio file when a track
    has no ISRC (e.g. unmatched Deezer metadata), leaving raw ffmpeg output
    with no tags or cover. Repair those files from the archive metadata.
    """
    files_by_pos = {}
    for p in sorted(dest.glob(f"*.{audio_ext(fmt)}")):
        m = re.match(r"^(\d+)\s+-", p.name)
        if m:
            files_by_pos[int(m.group(1))] = p
    repaired = []
    for t in meta.get("tracks") or []:
        if t.get("skip"):
            continue
        p = files_by_pos.get(int(t["position"]))
        if not p:
            continue
        try:
            if fmt == "opus":
                audio = OggOpus(str(p))
            elif fmt in ("aac", "m4a", "mp4"):
                audio = MP4(str(p))
            else:
                audio = FLAC(str(p))
            if _has_essential_audio_tags(audio):
                continue
        except Exception:
            continue
        cover = _download_track_cover(t) or fallback_cover
        _write_audio_metadata(p, t, fmt, cover)
        repaired.append(int(t["position"]))
    if repaired:
        print(
            f"  Tag backfill: repaired {len(repaired)} file(s) missing embedded metadata "
            f"(positions {repaired})",
            flush=True,
        )
    return repaired


SOURCE_PROVIDER_LABELS = {
    "tidal": "Tidal",
    "deezer": "Deezer",
    "youtube": "YouTube Music",
    "other": "other source",
    "unknown": "unknown source",
}


def _source_provider(url) -> str:
    if not url:
        return "unknown"
    low = str(url).lower()
    if "tidal.com/" in low:
        return "tidal"
    if "deezer.com/" in low:
        return "deezer"
    if "youtube.com/" in low or "youtu.be/" in low:
        return "youtube"
    return "other"


def _source_downloaded_label(url) -> str:
    provider = _source_provider(url)
    if provider in ("tidal", "deezer"):
        return f"{SOURCE_PROVIDER_LABELS[provider]} via Flacora"
    return SOURCE_PROVIDER_LABELS.get(provider, "Flacora")


def export_archive(meta: dict, dest: Path, workdir: Path):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    kind = meta.get("kind", "playlist")
    stem = {"playlist": "playlist", "album": "album", "artist": "artist"}.get(kind, "track")
    digits = max(2, len(str(meta["total_items"])))
    fmt = meta.get("audio_format") or detect_archive_format(dest) or "flac"
    fmt_label = FORMAT_LABEL.get(fmt, fmt)
    if fmt == "opus":
        normalize_opus_tags(dest)
    normalize_position_filenames(dest, digits, fmt)

    # ---- archive cover ----
    cover_src = workdir / "pl_cover.jpg"
    cover_dest = dest / "cover.jpg"
    if cover_src.exists() and cover_src.stat().st_size > 0:
        shutil.copyfile(cover_src, cover_dest)
    cover_data = cover_dest.read_bytes() if cover_dest.exists() else None
    _backfill_missing_audio_metadata(meta, dest, fmt, fallback_cover=cover_data)
    if cover_data:
        cover_w, cover_h = image_dimensions(cover_data)
        cover_sha = hashlib.sha256(cover_data).hexdigest()
    else:
        cover_w = cover_h = None
        cover_sha = None
    cover_sources_urls = meta.get("cover_sources") or []
    playlist_cover_url = cover_sources_urls[0].get("url", "") if cover_sources_urls else ""
    cover_source_label = meta.get("cover_source") or ""

    audio_files = sorted(dest.glob(f"*.{audio_ext(fmt)}"))
    files_by_pos = {}
    for p in audio_files:
        m = re.match(r"^(\d+)\s+-", p.name)
        if m:
            files_by_pos[int(m.group(1))] = p

    tracks_out = []
    missing = []
    mismatches = []
    sample_rates = Counter()
    bit_depths = Counter()
    channels_c = Counter()
    cover_sources = Counter()
    cover_dims = Counter()
    cover_dims_by_source = {}
    source_providers = Counter()
    total_dur = 0.0
    total_bytes = 0

    for t in meta["tracks"]:
        pos = int(t["position"])
        base = {
            "position": pos,
            "spotify_id": t.get("spotify_id"),
            "spotify_uri": t.get("uri"),
            "spotify_url": t.get("spotify_url"),
            "available_on_spotify": t.get("available"),
            "added_at": t.get("added_at"),
            "added_by": t.get("added_by"),
        }
        if t.get("skip"):
            entry = dict(base)
            entry.update(
                {
                    "title": None,
                    "artists": [],
                    "album": None,
                    "skipped": True,
                    "skip_reason": t.get("skip_reason")
                    or t.get("reason")
                    or "unavailable placeholder in playlist",
                    "spotify_playability_reason": t.get("reason"),
                    "file": None,
                }
            )
            tracks_out.append(entry)
            continue

        entry = dict(base)
        entry.update(
            {
                "title": t["title"],
                "artists": t["artists"],
                "primary_artist": t["primary_artist"],
                "album": t["album"],
                "album_id": t.get("album_id"),
                "album_uri": t.get("album_uri"),
                "album_artist": t.get("album_artist"),
                "album_type": t.get("album_type"),
                "release_date": t.get("date"),
                "year": t.get("year"),
                "track_number": t.get("track_number"),
                "tracks_count": t.get("tracks_count"),
                "disc_number": t.get("disc_number"),
                "disc_count": t.get("disc_count"),
                "duration_ms": t.get("duration_ms"),
                "duration_sec": t.get("duration_sec"),
                "explicit": t.get("explicit"),
                "playability_reason": t.get("playability_reason"),
                "isrc": t.get("isrc"),
                "label": t.get("label"),
                "genres": t.get("genres"),
                "playcount": t.get("playcount"),
                "bpm_spotify": t.get("bpm"),
                "key_spotify": t.get("key"),
                "key_mode_spotify": t.get("key_mode"),
                "camelot_spotify": t.get("camelot"),
                "spotify_album_cover_url": t.get("cover_spotify"),
                "artwork_source": t.get("cover_source"),
                "artwork_url": t.get("cover_url"),
                "enrichment": {
                    "itunes": compact_itunes(t.get("itunes")),
                    "deezer": compact_deezer(t.get("deezer")),
                },
                "skipped": False,
            }
        )
        cover_sources[t.get("cover_source") or "unknown"] += 1

        p = files_by_pos.get(pos)
        if not p:
            missing.append(
                {"position": pos, "title": t["title"], "artist": t["primary_artist"]}
            )
            entry["file"] = None
            tracks_out.append(entry)
            continue

        fl = read_audio(p)
        source_provider = _source_provider(fl.get("source_url"))
        source_providers[source_provider] += 1
        info = fl["info"]
        dur = float(info["length"])
        total_dur += dur
        total_bytes += fl["size_bytes"]
        sample_rates[int(info["sample_rate"])] += 1
        if info.get("bits_per_sample"):
            bit_depths[int(info["bits_per_sample"])] += 1
        channels_c[int(info["channels"])] += 1
        if fl.get("picture"):
            picd = f"{fl['picture']['width']}x{fl['picture']['height']}"
            cover_dims[picd] += 1
            cover_dims_by_source.setdefault(t.get("cover_source") or "unknown", Counter())[picd] += 1
        tags = fl["tags"]
        woas = tags.get("woas")
        if woas and t.get("spotify_url") and woas != t["spotify_url"]:
            mismatches.append(
                {
                    "position": pos,
                    "field": "woas",
                    "expected": t["spotify_url"],
                    "got": woas,
                }
            )
        tag_title = tags.get("title")
        if tag_title and tag_title.strip().lower() != t["title"].strip().lower():
            mismatches.append(
                {
                    "position": pos,
                    "field": "title",
                    "expected": t["title"],
                    "got": tag_title,
                }
            )

        entry["file"] = {
            "filename": p.name,
            "size_bytes": fl["size_bytes"],
            "sha256": fl["sha256"],
            "md5": fl["md5"],
            "audio_md5": fl["audio_md5_hex"],
            "format": fmt_label,
            "duration_sec": round(dur, 3),
            "sample_rate_hz": int(info["sample_rate"]),
            "channels": int(info["channels"]),
            "bits_per_sample": info.get("bits_per_sample"),
            "bitrate_kbps": round(fl["size_bytes"] * 8 / dur / 1000, 1) if dur else None,
            "embedded_cover": fl["picture"],
            "source_url": fl.get("source_url"),
            "source_provider": source_provider,
            "tidal_url": fl.get("tidal_url"),
            "youtube_url": fl.get("youtube_url"),
            "youtube_video_id": fl.get("youtube_video_id"),
        }
        entry["embedded_tags"] = tags
        tracks_out.append(entry)

    matched_positions = {int(e["position"]) for e in tracks_out if e.get("file")}
    orphan_files = [
        p.name for pos, p in sorted(files_by_pos.items()) if pos not in matched_positions
    ]

    generated_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    skipped_items = [
        {
            "position": e["position"],
            "spotify_id": e["spotify_id"],
            "spotify_uri": e["spotify_uri"],
            "reason": e.get("skip_reason"),
            "spotify_playability_reason": e.get("spotify_playability_reason"),
        }
        for e in tracks_out
        if e.get("skipped")
    ]
    skipped_positions = [e["position"] for e in tracks_out if e.get("skipped")]
    saved_count = sum(1 for e in tracks_out if e.get("file"))

    if cover_data:
        if kind == "playlist":
            if cover_source_label == "spotify_playlist":
                cover_note = (
                    f"Official Spotify playlist cover; {cover_w}x{cover_h} is the "
                    "highest resolution served at this URL."
                )
                cover_source_desc = "Official Spotify playlist cover"
            else:
                cover_note = (
                    f"Playlist cover artwork; {cover_w}x{cover_h} is the highest-resolution "
                    "artwork available."
                )
                cover_source_desc = cover_source_label or "artwork"
            cover_block = {
                "filename": cover_dest.name,
                "width": cover_w,
                "height": cover_h,
                "size_bytes": len(cover_data),
                "sha256": cover_sha,
                "source_url": playlist_cover_url,
                "source": cover_source_label,
                "note": cover_note,
            }
        elif kind == "artist":
            if cover_source_label == "spotify_artist":
                cover_source_desc = "Spotify artist portrait"
                cover_note = (
                    f"Artist portrait from Spotify; {cover_w}x{cover_h} is the "
                    "highest resolution served at this URL."
                )
            else:
                label = {
                    "itunes_3000": "iTunes",
                    "deezer_1000": "Deezer",
                    "spotify_640": "Spotify",
                }.get(cover_source_label, cover_source_label or "artwork")
                cover_source_desc = label
                cover_note = (
                    f"Artist archive artwork from {label}; {cover_w}x{cover_h} is the "
                    "highest-resolution artwork available."
                )
            cover_block = {
                "filename": cover_dest.name,
                "width": cover_w,
                "height": cover_h,
                "size_bytes": len(cover_data),
                "sha256": cover_sha,
                "source_url": playlist_cover_url,
                "source": cover_source_label,
                "note": cover_note,
            }
        else:
            label = {
                "itunes_3000": "iTunes",
                "deezer_1000": "Deezer",
                "spotify_640": "Spotify",
                "spotify_album": "Spotify",
            }.get(cover_source_label, cover_source_label or "artwork")
            cover_source_desc = label
            if kind == "album":
                if cover_source_label in ("spotify_album", "spotify_640"):
                    cover_note = (
                        f"Official Spotify album cover; {cover_w}x{cover_h} is the "
                        "highest resolution served at this URL."
                    )
                    cover_source_desc = "Official Spotify album cover"
                else:
                    cover_note = (
                        f"Album artwork from {label}; {cover_w}x{cover_h} is the "
                        "highest-resolution artwork available."
                    )
            else:
                cover_note = (
                    f"Track artwork from {label}; {cover_w}x{cover_h} is the "
                    "highest-resolution artwork available."
                )
            cover_block = {
                "filename": cover_dest.name,
                "width": cover_w,
                "height": cover_h,
                "size_bytes": len(cover_data),
                "sha256": cover_sha,
                "source_url": playlist_cover_url,
                "source": cover_source_label,
                "note": cover_note,
            }
    else:
        cover_block = None

    provider_counts = {
        key: source_providers.get(key, 0)
        for key in ("tidal", "deezer", "youtube", "other", "unknown")
        if source_providers.get(key, 0)
    }
    lossy_tracks = provider_counts.get("youtube", 0)
    unknown_tracks = provider_counts.get("other", 0) + provider_counts.get("unknown", 0)
    lossless_tracks = provider_counts.get("tidal", 0) + provider_counts.get("deezer", 0)
    all_true_lossless = fmt == "flac" and lossy_tracks == 0 and unknown_tracks == 0

    def _count_phrase(count, noun="track"):
        return f"{count} {noun}{'' if count == 1 else 's'}"

    if fmt == "opus":
        audio_block = {
            "output_format": "Opus",
            "container": "Ogg",
            "sample_rate_hz": sample_rates.most_common(1)[0][0] if sample_rates else None,
            "bits_per_sample": None,
            "channels": channels_c.most_common(1)[0][0] if channels_c else None,
            "source": (
                "YouTube Music — best available non-Premium audio stream (Opus, "
                "~130–160 kbps VBR, 48 kHz stereo), stream-copied into Ogg Opus "
                "without re-encoding"
            ),
            "note": (
                "Opus stores the YouTube Music source stream directly, so there is no "
                "second-generation lossy encode. The underlying stream is lossy "
                "(~130–160 kbps VBR). Higher-bitrate YouTube Premium audio "
                "(Opus ~981 kbps) and Spotify Premium 256 kbps AAC streams require "
                "authenticated account cookies, which were not available."
            ),
            "source_providers": dict(provider_counts),
            "all_true_lossless": False,
        }
    elif fmt == "aac":
        m4a_parts = []
        if provider_counts.get("tidal"):
            m4a_parts.append(
                f"Tidal ({_count_phrase(provider_counts['tidal'])}) via Flacora "
                "Nereus/Triton"
            )
        if provider_counts.get("deezer"):
            m4a_parts.append(
                f"Deezer ({_count_phrase(provider_counts['deezer'])}) via Flacora Hades"
            )
        if lossy_tracks:
            m4a_parts.append(
                f"YouTube Music ({_count_phrase(lossy_tracks)}) via spotdl — "
                "lossy-sourced FLAC re-encode"
            )
        if unknown_tracks:
            m4a_parts.append(
                f"{_count_phrase(unknown_tracks)} with an unknown/unrecognised source URL"
            )
        m4a_source_summary = "; ".join(m4a_parts) or "no audio source URLs found"
        m4a_orig_true_lossless = lossy_tracks == 0 and unknown_tracks == 0
        m4a_source = f"Original audio source: {m4a_source_summary}"
        if m4a_orig_true_lossless:
            m4a_source += " — true lossless FLAC downloaded via Flacora"
        m4a_source += (
            "; converted from FLAC to AAC in an MP4/M4A container by spotify-save "
            f"(ffmpeg AAC encoder, {AAC_BITRATE} target bitrate)"
        )
        audio_block = {
            "output_format": "AAC (M4A)",
            "codec": "AAC",
            "container": "MP4",
            "sample_rate_hz": sample_rates.most_common(1)[0][0] if sample_rates else None,
            "bits_per_sample": None,
            "channels": channels_c.most_common(1)[0][0] if channels_c else None,
            "average_file_bitrate_kbps": (
                round(total_bytes * 8 / total_dur / 1000, 1) if total_dur else None
            ),
            "source": m4a_source,
            "note": (
                "The files in this archive are not FLAC: every track was downloaded as "
                "FLAC and transcoded to AAC at the 256 kbps target bitrate in an "
                "MP4/M4A container by spotify-save (--format aac, ffmpeg AAC encoder); "
                "each AAC file was verified (codec and duration) before its FLAC was "
                "removed. M4A carries decoded AAC frames, so bits_per_sample is null; "
                "sample rates above 48 kHz are resampled to 48 kHz and channels above "
                "stereo are downmixed to stereo. This is a lossy transcode of the "
                "original downloads."
            ),
            "source_providers": dict(provider_counts),
            "all_true_lossless": False,
            "conversion": {
                "from": "FLAC",
                "to": "AAC",
                "container": "M4A",
                "bitrate": AAC_BITRATE,
                "sample_rate_cap_hz": AAC_SAMPLE_RATE_CAP,
                "tool": "spotify-save (ffmpeg AAC encoder)",
            },
        }
    else:
        flac_parts = []
        if provider_counts.get("tidal"):
            flac_parts.append(
                f"Tidal ({_count_phrase(provider_counts['tidal'])}) via Flacora "
                "Nereus/Triton"
            )
        if provider_counts.get("deezer"):
            flac_parts.append(
                f"Deezer ({_count_phrase(provider_counts['deezer'])}) via Flacora Hades"
            )
        if lossy_tracks:
            flac_parts.append(
                f"YouTube Music ({_count_phrase(lossy_tracks)}) via spotdl — "
                "lossy-sourced FLAC re-encode"
            )
        if unknown_tracks:
            flac_parts.append(
                f"{_count_phrase(unknown_tracks)} with an unknown/unrecognised source URL"
            )
        flac_source_summary = "; ".join(flac_parts) or "no audio source URLs found"
        if all_true_lossless:
            flac_source = (
                f"{flac_source_summary} — true lossless FLAC downloaded via Flacora"
            )
            flac_note = (
                "No lossy source or lossy transcode is involved. Each file keeps the "
                "native bit depth and sample rate of the lossless stream returned by "
                "the provider (Hi-Res 24-bit when available, otherwise CD lossless "
                "16-bit/44.1 kHz for Tidal; CD lossless 16-bit/44.1 kHz for Deezer)."
            )
        elif lossy_tracks and not lossless_tracks and not unknown_tracks:
            flac_source = (
                "YouTube Music via spotdl — lossy-sourced, re-encoded to FLAC "
                "(not true lossless)"
            )
            flac_note = (
                "WARNING: every file is a lossy-sourced FLAC re-encode from YouTube "
                "Music; no true lossless source was used."
            )
        else:
            warnings = []
            if lossy_tracks:
                warnings.append(
                    f"{_count_phrase(lossy_tracks)} came from YouTube Music via "
                    "spotdl (lossy-sourced, re-encoded to FLAC) and are not true lossless"
                )
            if unknown_tracks:
                warnings.append(
                    f"{_count_phrase(unknown_tracks)} have an unknown/unrecognised "
                    "source URL"
                )
            tail = (
                f" The remaining {_count_phrase(lossless_tracks)} are true lossless "
                "FLAC from Tidal/Deezer via Flacora."
                if lossless_tracks
                else ""
            )
            flac_source = flac_source_summary
            flac_note = "WARNING: " + "; ".join(warnings) + "." + tail
        audio_block = {
            "output_format": "FLAC",
            "sample_rate_hz": sample_rates.most_common(1)[0][0] if sample_rates else None,
            "bits_per_sample": bit_depths.most_common(1)[0][0] if bit_depths else None,
            "channels": channels_c.most_common(1)[0][0] if channels_c else None,
            "source": flac_source,
            "note": flac_note,
            "source_providers": dict(provider_counts),
            "all_true_lossless": all_true_lossless,
        }
    if fmt in ("flac", "aac"):
        present_providers = [
            key
            for key in ("tidal", "deezer", "youtube", "other", "unknown")
            if provider_counts.get(key)
        ]
        if present_providers:
            source_url_label = (
                "/".join(SOURCE_PROVIDER_LABELS[key] for key in present_providers)
                + " source URL"
            )
        else:
            source_url_label = "source URL"
        if fmt == "aac":
            orig_desc = (
                "original true lossless FLAC downloads"
                if m4a_orig_true_lossless
                else "original FLAC downloads"
            )
            audio_source_desc = (
                f"Flacora lossless extensions ({m4a_source_summary}): {orig_desc}; "
                f"files transcoded to AAC {AAC_BITRATE} .m4a by spotify-save (ffmpeg) "
                "with metadata embedded as standard + freeform MP4/iTunes atoms "
                "(source URL embedded in comment tag)"
            )
        elif all_true_lossless:
            audio_source_desc = (
                f"Flacora lossless extensions ({flac_source_summary}): true lossless "
                "FLAC at the highest available quality, and source URL (embedded in "
                "comment tag)"
            )
        else:
            audio_source_desc = (
                f"Flacora lossless extensions plus fallback ({flac_source_summary}): "
                "audio source URL (embedded in comment tag); see audio.note for "
                "provenance"
            )
    else:
        audio_source_desc = (
            "YouTube Music (via spotdl/yt-dlp): audio stream and YouTube source URL "
            "(embedded in comment tag)"
        )
        source_url_label = "YouTube source URL"
    if kind == "playlist":
        metadata_sources = [
            "Spotify partner GraphQL API (public web-player token): playlist/track metadata, album, cover, track/disc numbers, dates, durations, explicit flags, added_at/by, playcount, audio attributes",
            "Deezer public API: ISRC, label, genres, album totals, 1000px cover artwork",
            "iTunes Search API: genre, high-resolution cover artwork where a match was available",
            audio_source_desc,
        ]
        collection = {
            "name": meta["name"],
            "local_folder": dest.name,
            "owner": meta.get("owner"),
            "owner_uri": meta.get("owner_uri"),
            "description": meta.get("description") or "",
            "spotify_url": meta["url"],
            "spotify_uri": meta.get("uri"),
            "share_url": meta.get("share_url"),
            "spotify_id": meta["id"],
            "followers": meta.get("followers"),
            "revision_id": meta.get("revision_id"),
            "retrieved_at": meta.get("retrieved_at"),
            "total_items_on_spotify": meta["total_items"],
            "saved_tracks": saved_count,
            "skipped_items": skipped_items,
            "cover": cover_block,
            "audio": audio_block,
            "metadata_sources": metadata_sources,
            "enrichment_artwork_counts": dict(cover_sources),
        }
        collection_key = "playlist"
    elif kind == "album":
        metadata_sources = [
            "Spotify partner GraphQL API (public web-player token): album metadata, cover, release date, label, copyright, track/disc numbers, durations, explicit flags, playcount",
            "Deezer public API: ISRC, label, genres, album totals, 1000px cover artwork",
            "iTunes Search API: genre, high-resolution cover artwork where a match was available",
            audio_source_desc,
        ]
        collection = {
            "name": meta["name"],
            "title": meta.get("album_name") or meta.get("title"),
            "artists": meta.get("artists") or [],
            "album_artist": meta.get("album_artist"),
            "album": meta.get("album_name") or meta.get("album"),
            "local_folder": dest.name,
            "spotify_url": meta["url"],
            "spotify_uri": meta.get("uri"),
            "share_url": meta.get("share_url"),
            "spotify_id": meta["id"],
            "release_date": meta.get("release_date"),
            "album_type": meta.get("album_type"),
            "label": meta.get("label"),
            "copyright": meta.get("copyright"),
            "retrieved_at": meta.get("retrieved_at"),
            "total_items_on_spotify": meta["total_items"],
            "saved_tracks": saved_count,
            "skipped_items": skipped_items,
            "cover": cover_block,
            "audio": audio_block,
            "metadata_sources": metadata_sources,
            "enrichment_artwork_counts": dict(cover_sources),
        }
        collection_key = "album"
    elif kind == "artist":
        metadata_sources = [
            "Spotify partner GraphQL API (public web-player token): artist profile, biography, external links, followers/monthly listeners, complete discography and per-release album/track metadata, release dates, labels, copyrights, durations, explicit flags, playcount",
            "Deezer public API: ISRC, label, genres, album totals, 1000px cover artwork",
            "iTunes Search API: genre, high-resolution cover artwork where a match was available",
            audio_source_desc,
        ]
        artist_genres = Counter()
        for e in tracks_out:
            if not e.get("skipped") and e.get("genres"):
                artist_genres[e["genres"][0]] += 1
        collection = {
            "name": meta["name"],
            "local_folder": dest.name,
            "description": meta.get("description") or "",
            "external_links": meta.get("external_links") or [],
            "spotify_url": meta["url"],
            "spotify_uri": meta.get("uri"),
            "share_url": meta.get("share_url"),
            "spotify_id": meta["id"],
            "followers": meta.get("followers"),
            "monthly_listeners": meta.get("monthly_listeners"),
            "genres": [g for g, _ in artist_genres.most_common(4)],
            "retrieved_at": meta.get("retrieved_at"),
            "releases_count": meta.get("release_count") or len(meta.get("releases") or []),
            "total_items_on_spotify": meta["total_items"],
            "saved_tracks": saved_count,
            "skipped_items": skipped_items,
            "release_errors": meta.get("release_errors") or [],
            "releases": meta.get("releases") or [],
            "tracks_before_dedupe": meta.get("tracks_before_dedupe"),
            "duplicates_removed": meta.get("duplicates_removed") or [],
            "cover": cover_block,
            "audio": audio_block,
            "metadata_sources": metadata_sources,
            "enrichment_artwork_counts": dict(cover_sources),
        }
        collection_key = "artist"
    else:
        t0 = next((e for e in tracks_out if not e.get("skipped")), {})
        metadata_sources = [
            "Spotify partner GraphQL API (public web-player token): track metadata, album, cover, track/disc numbers, release date, duration, explicit flag, playcount",
            "Deezer public API: ISRC, label, genres, album totals, 1000px cover artwork",
            "iTunes Search API: genre, high-resolution cover artwork where a match was available",
            audio_source_desc,
        ]
        collection = {
            "name": meta["name"],
            "title": meta.get("title") or t0.get("title"),
            "artists": meta.get("artists") or t0.get("artists"),
            "album": meta.get("album") or t0.get("album"),
            "local_folder": dest.name,
            "spotify_url": meta["url"],
            "spotify_uri": meta.get("uri"),
            "share_url": meta.get("share_url"),
            "spotify_id": meta["id"],
            "retrieved_at": meta.get("retrieved_at"),
            "total_items_on_spotify": meta["total_items"],
            "saved_tracks": saved_count,
            "cover": cover_block,
            "audio": audio_block,
            "metadata_sources": metadata_sources,
            "enrichment_artwork_counts": dict(cover_sources),
        }
        collection_key = "track"

    playlist_doc = {
        "schema": "spotify-archive/1",
        "generated_at": generated_at,
        "kind": kind,
        collection_key: collection,
        "summary": {
            "tracks_on_spotify": meta["total_items"],
            "tracks_saved": saved_count,
            "tracks_skipped": len(skipped_items),
            "tracks_missing_file": len(missing),
            "total_duration_sec": round(total_dur, 1),
            "total_duration_hms": time.strftime("%H:%M:%S", time.gmtime(total_dur)),
            "total_size_bytes": total_bytes,
            "total_size_gib": round(total_bytes / (1024 ** 3), 3),
            "audio_format": fmt_label,
            "audio_sample_rates_hz": {str(k): v for k, v in sample_rates.items()},
            "audio_bit_depths": {str(k): v for k, v in bit_depths.items()},
            "audio_channels": {str(k): v for k, v in channels_c.items()},
            "audio_source_providers": dict(provider_counts),
            "audio_all_true_lossless": all_true_lossless,
            "embedded_cover_dimensions": dict(cover_dims),
            "embedded_cover_dimensions_by_source": {
                k: dict(v) for k, v in cover_dims_by_source.items()
            },
        },
        "tracks": tracks_out,
    }
    if kind == "artist":
        playlist_doc["releases"] = meta.get("releases") or []
        playlist_doc["summary"]["tracks_before_dedupe"] = meta.get(
            "tracks_before_dedupe", playlist_doc["summary"]["tracks_on_spotify"]
        )
        playlist_doc["summary"]["duplicates_removed"] = len(
            meta.get("duplicates_removed") or []
        )
    if fmt == "flac":
        # Keep the older FLAC-specific summary keys for compatibility.
        summary = playlist_doc["summary"]
        summary["flac_sample_rates_hz"] = summary["audio_sample_rates_hz"]
        summary["flac_bit_depths"] = summary["audio_bit_depths"]
        summary["flac_channels"] = summary["audio_channels"]
    (dest / f"{stem}.json").write_text(
        json.dumps(playlist_doc, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # ---- CSV ----
    csv_cols = [
        "position", "title", "artists", "primary_artist", "album", "album_artist",
        "album_type", "release_date", "year", "track_number", "tracks_count",
        "disc_number", "disc_count", "duration_sec", "explicit", "isrc", "label",
        "genres", "spotify_id", "spotify_url", "source_url", "source_provider",
        "tidal_url", "youtube_url", "added_at", "added_by",
        "playcount", "bpm_spotify", "key_spotify", "camelot_spotify", "artwork_source",
        "artwork_url", "filename", "file_duration_sec", "sample_rate_hz",
        "bits_per_sample", "channels", "file_bitrate_kbps", "file_size_bytes",
        "file_sha256", "embedded_cover_mime", "embedded_cover_width",
        "embedded_cover_height", "available_on_spotify", "playability_reason", "skipped",
    ]
    with (dest / f"{stem}.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=csv_cols)
        w.writeheader()
        for e in tracks_out:
            fl = e.get("file") or {}
            pic = fl.get("embedded_cover") or {}
            row = {
                "position": e["position"],
                "title": e.get("title") or "",
                "artists": "; ".join(e.get("artists") or []),
                "primary_artist": e.get("primary_artist") or "",
                "album": e.get("album") or "",
                "album_artist": e.get("album_artist") or "",
                "album_type": e.get("album_type") or "",
                "release_date": e.get("release_date") or "",
                "year": e.get("year") or "",
                "track_number": e.get("track_number") or "",
                "tracks_count": e.get("tracks_count") or "",
                "disc_number": e.get("disc_number") or "",
                "disc_count": e.get("disc_count") or "",
                "duration_sec": e.get("duration_sec") or "",
                "explicit": e.get("explicit"),
                "isrc": e.get("isrc") or "",
                "label": e.get("label") or "",
                "genres": "; ".join(e.get("genres") or []),
                "spotify_id": e.get("spotify_id") or "",
                "spotify_url": e.get("spotify_url") or "",
                "source_url": fl.get("source_url") or "",
                "source_provider": fl.get("source_provider") or "",
                "tidal_url": fl.get("tidal_url") or "",
                "youtube_url": fl.get("youtube_url") or "",
                "added_at": e.get("added_at") or "",
                "added_by": e.get("added_by") or "",
                "playcount": e.get("playcount") or "",
                "bpm_spotify": e.get("bpm_spotify") if e.get("bpm_spotify") is not None else "",
                "key_spotify": e.get("key_spotify") or "",
                "camelot_spotify": e.get("camelot_spotify") or "",
                "artwork_source": e.get("artwork_source") or "",
                "artwork_url": e.get("artwork_url") or "",
                "filename": fl.get("filename") or "",
                "file_duration_sec": fl.get("duration_sec") or "",
                "sample_rate_hz": fl.get("sample_rate_hz") or "",
                "bits_per_sample": fl.get("bits_per_sample") or "",
                "channels": fl.get("channels") or "",
                "file_bitrate_kbps": fl.get("bitrate_kbps") or "",
                "file_size_bytes": fl.get("size_bytes") or "",
                "file_sha256": fl.get("sha256") or "",
                "embedded_cover_mime": pic.get("mime") or "",
                "embedded_cover_width": pic.get("width") or "",
                "embedded_cover_height": pic.get("height") or "",
                "available_on_spotify": e.get("available_on_spotify"),
                "playability_reason": e.get("playability_reason") or "",
                "skipped": e.get("skipped"),
            }
            w.writerow(row)

    # ---- M3U8 ----
    lines = ["#EXTM3U", f"#PLAYLIST:{meta['name']}"]
    for e in tracks_out:
        fl = e.get("file")
        if not fl:
            continue
        artist = e.get("primary_artist") or ""
        lines.append(f"#EXTINF:{int(round(fl['duration_sec']))},{artist} - {e['title']}")
        lines.append(fl["filename"])
    (dest / f"{stem}.m3u8").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---- README ----
    total_art = sum(cover_sources.values())
    sr_desc = ", ".join(
        f"{k / 1000:g} kHz ({v} file{'s' if v != 1 else ''})"
        for k, v in sorted(sample_rates.items(), reverse=True)
    ) or "n/a"
    bd_desc = ", ".join(f"{k}-bit" for k in sorted(bit_depths)) or "n/a"
    ch_desc = ", ".join(f"{k} ch" for k in sorted(channels_c)) or "n/a"
    cov_parts = []
    for src, cnt in sorted(
        cover_dims_by_source.items(), key=lambda kv: -sum(kv[1].values())
    ):
        dims = ", ".join(
            f"{d.replace('x', '×')} ({n})"
            for d, n in sorted(cnt.items(), key=lambda kv: -int(kv[0].split("x")[0]))
        )
        label = {"itunes_3000": "iTunes", "deezer_1000": "Deezer"}.get(src, src)
        cov_parts.append(f"{label}: {dims}")
    cov_desc = "; ".join(cov_parts) or "none"

    sanitized_name = sanitize_component(meta["name"])
    folder_label = {
        "playlist": "playlist name",
        "album": "album name",
        "artist": "artist name",
    }.get(kind, "track name")
    folder_note = ""
    if dest.name != meta["name"]:
        if "/" in meta["name"] and dest.name == meta["name"].replace("/", "_"):
            folder_note = (
                f"- Local folder name: `{dest.name}` — the {folder_label} contains `/`, "
                "which cannot appear in a folder name, so `/` was replaced with `_`.\n"
            )
        else:
            folder_note = (
                f"- Local folder name: `{dest.name}` — derived from the archive name "
                f"`{sanitized_name}` (adjusted to avoid a name collision or invalid characters).\n"
            )

    total_dur_txt = playlist_doc["summary"]["total_duration_hms"]
    if fmt == "opus":
        audio_section = f"""## Audio format & quality

- Files are **Ogg Opus** (lossy, {ch_desc}); decoded sample rate: {sr_desc}.
- Audio source: **YouTube Music** (legacy spotdl/yt-dlp path), best available stream without a Premium account — Opus VBR (~130–160 kbps stereo) — stream-copied into Ogg Opus without re-encoding.
- Opus stores the source stream directly, so there is no second-generation lossy encode and files are ~6–7× smaller than FLAC. The underlying YouTube Music stream itself remains lossy (~130–160 kbps).
- Higher-quality authenticated streams — YouTube Premium Opus (~981 kbps) or Spotify Premium 256 kbps AAC — require account cookies, which were not available.
"""
    elif fmt == "aac":
        avg_kbps = round(total_bytes * 8 / total_dur / 1000, 1) if total_dur else None
        avg_kbps_txt = f"{avg_kbps:g} kbps" if avg_kbps else "n/a"
        if m4a_orig_true_lossless:
            orig_desc = "original **true lossless FLAC** via Flacora"
        else:
            orig_desc = f"original FLAC downloads ({m4a_source_summary})"
        audio_section = f"""## Audio format & quality

- Files are **MP4 / M4A** containing **AAC LC** audio (lossy transcode, {ch_desc}); sample rates: {sr_desc}.
- Current encode: AAC stream at the {AAC_BITRATE} target bitrate (ffmpeg AAC encoder, run by spotify-save `--format aac`); observed average file bitrate including embedded artwork: {avg_kbps_txt}.
- Original source: {m4a_source_summary} — {orig_desc}. spotify-save downloaded the FLAC, transcoded it to M4A/AAC, and removed each FLAC only after its M4A passed codec/duration verification.
- This is a lossy transcode of the original downloads. M4A/AAC has no meaningful bit depth (`bits_per_sample` is null in `{stem}.json`); sample rates above {AAC_SAMPLE_RATE_CAP // 1000} kHz are resampled to {AAC_SAMPLE_RATE_CAP // 1000} kHz and channels above stereo are downmixed to stereo.
"""
    else:
        if all_true_lossless:
            if provider_counts.get("tidal") and provider_counts.get("deezer"):
                src_line = (
                    f"- Audio source: **Tidal** ({_count_phrase(provider_counts['tidal'])}) "
                    f"and **Deezer** ({_count_phrase(provider_counts['deezer'])}) — true "
                    "lossless FLAC downloaded via Flacora (Tidal via Nereus/Triton; "
                    "Deezer via Hades)."
                )
            elif provider_counts.get("deezer"):
                src_line = (
                    f"- Audio source: **Deezer** ({_count_phrase(provider_counts['deezer'])}) "
                    "— true lossless FLAC downloaded via Flacora Hades."
                )
            else:
                src_line = (
                    f"- Audio source: **Tidal** ({_count_phrase(provider_counts['tidal'])}) "
                    "— true lossless FLAC downloaded via Flacora (Nereus, with Triton "
                    "as fallback; Hi-Res 24-bit preferred, CD lossless 16-bit/44.1 kHz "
                    "fallback)."
                )
            note_line = (
                "- No lossy source or lossy transcode is involved; each file keeps the "
                "native bit depth and sample rate of the lossless stream returned by "
                "the provider."
            )
        else:
            src_line = f"- Audio source: {flac_source_summary}."
            note_line = f"- {flac_note}"
        audio_section = f"""## Audio format & quality

- Files are **FLAC** ({bd_desc}, {ch_desc}); sample rates: {sr_desc}.
{src_line}
{note_line}
"""
    if kind == "playlist":
        spotify_extra = ", added_at/by, playcount, BPM/key/Camelot"
        spotify_cover_desc = "Spotify album cover"
    elif kind == "artist":
        spotify_extra = ", playcount; artist profile, biography, followers, monthly listeners and complete discography"
        spotify_cover_desc = "Spotify artist portrait and per-release album covers"
    else:
        spotify_extra = ", playcount"
        spotify_cover_desc = "Spotify album cover"
    if fmt in ("flac", "opus"):
        label_tag_desc = "`encodedby` tag"
        embedded_tag_line = (
            f"- Embedded Vorbis tags per {fmt_label} file: `title`, `artist` (all artists), "
            "`albumartist`, `album`, `date`, `genre`, `genres` (all genres), `tracknumber`, "
            "`tracktotal`, `discnumber`, `disctotal`, `isrc`, `encodedby` (record label), "
            "`woas` (Spotify track URL), `bpm`, `initialkey` (e.g. `Cm`), `camelot`, "
            "`album_type`, `explicit`, `playcount`, `added_at`, `added_by`, `spotify_id`, "
            "`spotify_album_id`, `spotify_album_url`, `source_provider`, "
            f"`comment` ({source_url_label}), `copyright` (when available), plus embedded JPEG cover art."
        )
    else:
        label_tag_desc = "`LABEL` freeform atom"
        embedded_tag_line = (
            "- Embedded tags per M4A file: standard iTunes atoms `©nam` (title), `©ART` "
            "(all artists), `aART` (album artist), `©alb` (album), `©day` (release date), "
            "`©gen` (primary genre), `©cmt` (source URL), `trkn` (track number + total), "
            "`disk` (disc number + total), `tmpo` (BPM), `rtng` (explicit rating), `cprt` "
            "(copyright, when available), `©too` (encoder), `covr` (JPEG cover art); plus "
            "iTunes freeform atoms `----:com.apple.iTunes:*` for `ISRC`, `LABEL` (record "
            "label), `WOAS` (Spotify track URL), `BPM` (exact), `INITIALKEY` (e.g. `Cm`), "
            "`CAMELOT`, `GENRES` (all genres), `ALBUM_TYPE`, `EXPLICIT`, `PLAYCOUNT`, "
            "`ADDED_AT`, `ADDED_BY`, `SPOTIFY_ID`, `SPOTIFY_ALBUM_ID`, `SPOTIFY_ALBUM_URL`, "
            "`SOURCE_PROVIDER`."
        )
    metadata_section = f"""## Metadata

- **Spotify** (partner GraphQL API via public web-player token): title, artists, album, track/disc numbers, release date, duration, explicit flag{spotify_extra}, {spotify_cover_desc}.
- **Deezer API**: ISRC, record label ({label_tag_desc}), genre, album track totals, artwork.
- **iTunes Search API**: genre and high-resolution artwork where matched.
- Per-track embedded cover art: {total_art} track{'s' if total_art != 1 else ''} — {cov_desc}.
{embedded_tag_line}
- Exact per-file details (SHA-256, MD5, audio MD5 where available, durations, sample rate, cover dimensions, source URLs) are in `{stem}.json`.
"""

    if kind == "playlist":
        if skipped_items:
            notes = []
            for s in skipped_items:
                if (
                    s.get("spotify_id")
                    and s.get("reason")
                    and "placeholder" in str(s.get("reason"))
                ):
                    notes.append(
                        f"- **Position {s['position']} is skipped.** It is an unavailable/empty placeholder "
                        f"(`spotify:track:{s['spotify_id']}`, reason `{s.get('spotify_playability_reason') or 'unknown'}`) "
                        "with no title, artist, album or duration. Spotify exposes no metadata for it, so there is nothing "
                        "to identify or download. File numbering keeps the original playlist positions, so that number is absent."
                    )
                else:
                    notes.append(
                        f"- **Position {s['position']} is skipped.** {s.get('reason')} "
                        f"(`spotify:track:{s.get('spotify_id') or ''}`). File numbering keeps the original playlist positions."
                    )
        else:
            notes = ["- No playlist items were skipped."]
        for e in tracks_out:
            if e.get("file") and e.get("available_on_spotify") is False:
                notes.append(
                    f"- Track {e['position']} \"{e['title']}\" is region-restricted on Spotify (`playable=false`)"
                    + (
                        f", reason `{e.get('playability_reason')}`"
                        if e.get("playability_reason")
                        else ""
                    )
                    + f", but was found and downloaded from {_source_downloaded_label((e.get('file') or {}).get('source_url'))}."
                )
        notes.append(
            "- Duplicate track titles, if any, remain unique because of the playlist-position filename prefix."
        )
        gap_note = ""
        if skipped_positions:
            gap_note = (
                "; position"
                + ("s " if len(skipped_positions) > 1 else " ")
                + ", ".join(str(x) for x in skipped_positions)
                + " absent"
            )
        readme = f"""# {meta['name']} — Spotify playlist archive

Saved from Spotify playlist **{meta['name']}** (owner: {meta.get('owner')}).

- Spotify URL: {meta['url']}
- Playlist ID: `{meta['id']}`
- Playlist description: {meta.get('description') or '_(empty)_'}
{folder_note}- Items on Spotify: {meta['total_items']} — of which **{saved_count} tracks are saved** here as {fmt_label}.
- Total audio duration: {total_dur_txt} ({total_dur / 3600:.2f} h)
- Total size: {total_bytes / (1024 ** 3):.2f} GiB ({total_bytes:,} bytes)
- Generated: {generated_at}

## Contents

| File | Description |
| --- | --- |
| `{'N' * digits} - Artist - Title.{audio_ext(fmt)}` | {saved_count} {fmt_label} tracks. `{'N' * digits}` is the 1-based playlist position, zero-padded to {digits} digits (matches Spotify order{gap_note}). |
| `cover.jpg` | Official Spotify playlist cover ({cover_w}×{cover_h}; highest resolution served by Spotify for this playlist). |
| `playlist.json` | Full structured metadata: playlist + every track (Spotify, Deezer and iTunes enrichment, embedded tags, file hashes, {source_url_label}, cover details). |
| `playlist.csv` | Flat spreadsheet version of the track metadata (one row per playlist item). |
| `playlist.m3u8` | Extended M3U playlist referencing the {fmt_label} files in order. |
| `README.md` | This file. |

{audio_section}
{metadata_section}
## Notes

{chr(10).join(notes)}
- Skipped items: {len(skipped_items)}; missing files: {len(missing)}; orphan files: {len(orphan_files)}; tag mismatches: {len(mismatches)}.
"""
    elif kind == "album":
        notes = []
        for s in skipped_items:
            notes.append(
                f"- **Position {s['position']} is skipped.** {s.get('reason') or 'unavailable'} "
                f"(`spotify:track:{s.get('spotify_id') or ''}`). File numbering keeps the album track positions."
            )
        for e in tracks_out:
            if e.get("file") and e.get("available_on_spotify") is False:
                notes.append(
                    f"- Track {e['position']} \"{e['title']}\" is region-restricted on Spotify (`playable=false`)"
                    + (
                        f", reason `{e.get('playability_reason')}`"
                        if e.get("playability_reason")
                        else ""
                    )
                    + f", but was found and downloaded from {_source_downloaded_label((e.get('file') or {}).get('source_url'))}."
                )
        if not skipped_items:
            notes.append("- No album tracks were skipped.")
        album_artists_txt = ", ".join(meta.get("artists") or [])
        album_title = meta.get("album_name") or meta.get("title") or meta["name"]
        album_credit = album_artists_txt or meta.get("album_artist") or ""
        cover_line = (
            f"{cover_source_desc} ({cover_w}×{cover_h}; highest resolution available)."
            if cover_data
            else "No cover artwork could be downloaded."
        )
        meta_bits = []
        if meta.get("album_type"):
            meta_bits.append(f"type: {str(meta['album_type']).lower()}")
        if meta.get("label"):
            meta_bits.append(f"label: {meta['label']}")
        if meta.get("copyright"):
            meta_bits.append(f"copyright: {meta['copyright']}")
        album_meta_line = ("- " + "; ".join(meta_bits) + "\n") if meta_bits else ""
        readme = f"""# {album_credit} — {album_title} (Spotify album archive)

Saved from Spotify album **{album_title}** by {album_credit}.

- Spotify URL: {meta['url']}
- Album ID: `{meta['id']}`
- Release date: {meta.get('release_date') or 'unknown'}
{album_meta_line}{folder_note}- Tracks on Spotify: {meta['total_items']} — of which **{saved_count} tracks are saved** here as {fmt_label}.
- Total audio duration: {total_dur_txt} ({total_dur / 3600:.2f} h)
- Total size: {total_bytes / (1024 ** 3):.2f} GiB ({total_bytes:,} bytes)
- Generated: {generated_at}

## Contents

| File | Description |
| --- | --- |
| `NN - Artist - Title.{audio_ext(fmt)}` | {saved_count} {fmt_label} tracks. `NN` is the 1-based album position, zero-padded to {digits} digits (matches Spotify disc/track order). |
| `cover.jpg` | {cover_line} |
| `album.json` | Full structured metadata: album + every track (Spotify, Deezer and iTunes enrichment, embedded tags, file hashes, {source_url_label}, cover details). |
| `album.csv` | Flat spreadsheet version of the track metadata (one row per album track). |
| `album.m3u8` | Extended M3U playlist referencing the {fmt_label} files in order. |
| `README.md` | This file. |

{audio_section}
{metadata_section}
## Notes

{chr(10).join(notes)}
- Skipped items: {len(skipped_items)}; missing files: {len(missing)}; orphan files: {len(orphan_files)}; tag mismatches: {len(mismatches)}.
"""
    elif kind == "artist":
        notes = []
        rel_errors = meta.get("release_errors") or []
        for err in rel_errors:
            notes.append(
                f"- **Release `{err.get('id')}` ({err.get('name')}) could not be fetched.** {err.get('error')}"
            )
        for s in skipped_items:
            notes.append(
                f"- **Position {s['position']} is skipped.** {s.get('reason') or 'unavailable'} "
                f"(`spotify:track:{s.get('spotify_id') or ''}`). File numbering keeps the discography positions."
            )
        for e in tracks_out:
            if e.get("file") and e.get("available_on_spotify") is False:
                notes.append(
                    f"- Track {e['position']} \"{e['title']}\" is region-restricted on Spotify (`playable=false`)"
                    + (
                        f", reason `{e.get('playability_reason')}`"
                        if e.get("playability_reason")
                        else ""
                    )
                    + f", but was found and downloaded from {_source_downloaded_label((e.get('file') or {}).get('source_url'))}."
                )
        if not skipped_items and not rel_errors:
            notes.append("- No artist tracks were skipped.")
        notes.append(
            "- Includes the artist's own Spotify discography (albums, EPs and singles) in chronological order; appears-on credits and top-track shortcuts are not duplicated."
        )
        dups_removed = meta.get("duplicates_removed") or []
        if dups_removed:
            n_audio_dups = sum(
                1 for r in dups_removed if r.get("stage") == "post_download_audio_hash"
            )
            extra = (
                f" ({n_audio_dups} additional exact audio-stream duplicate"
                f"{'s' if n_audio_dups != 1 else ''} pruned after download)"
                if n_audio_dups
                else ""
            )
            notes.append(
                f"- Duplicate recordings released on multiple singles/albums were collapsed: "
                f"{len(dups_removed)} duplicate entries removed, one copy per recording kept"
                f"{extra} (details in `duplicates_removed` in `artist.json`). "
                f"Re-run with `--keep-duplicates` to keep every release track."
            )
        elif meta.get("dedupe_artist", True):
            notes.append(
                "- Duplicate recordings across releases are collapsed by default; none were found. Use `--keep-duplicates` to keep every release track."
            )
        else:
            notes.append("- Duplicate recordings across releases are kept (`--keep-duplicates`).")
        cover_line = (
            f"{cover_source_desc} ({cover_w}×{cover_h}; highest resolution available)."
            if cover_data
            else "No cover artwork could be downloaded."
        )
        rels = meta.get("releases") or []
        rel_counts = Counter(
            (r.get("type") or "release") for r in rels if not r.get("error")
        )
        rel_breakdown = ", ".join(
            f"{v} {k}{'s' if v != 1 else ''}"
            for k, v in sorted(rel_counts.items())
        )
        rel_type_txt = f" ({rel_breakdown})" if rel_breakdown else ""
        stats_bits = []
        if meta.get("followers") is not None:
            stats_bits.append(f"{int(meta['followers']):,} followers")
        if meta.get("monthly_listeners") is not None:
            stats_bits.append(f"{int(meta['monthly_listeners']):,} monthly listeners")
        stats_line = ("- " + "; ".join(stats_bits) + "\n") if stats_bits else ""
        links = meta.get("external_links") or []
        links_line = (
            "- External links: "
            + "; ".join(f"[{l.get('name')}]({l.get('url')})" for l in links)
            + "\n"
            if links
            else ""
        )
        bio_txt = meta.get("description") or ""
        bio_block = f"\n{bio_txt}\n" if bio_txt else ""
        before_dedupe = meta.get("tracks_before_dedupe", meta["total_items"])
        dups_removed = meta.get("duplicates_removed") or []
        if dups_removed:
            dedupe_summary = (
                f" — {before_dedupe} tracks listed on Spotify, deduplicated to "
                f"{meta['total_items']} unique recordings ({len(dups_removed)} duplicate entries collapsed)"
            )
        else:
            dedupe_summary = f" — {before_dedupe} tracks listed on Spotify"
        readme = f"""# {meta['name']} — Spotify artist archive

Saved from Spotify artist **{meta['name']}**.
{bio_block}
- Spotify URL: {meta['url']}
- Artist ID: `{meta['id']}`
{stats_line}{links_line}{folder_note}- Releases in discography: {len(rels)}{rel_type_txt}{dedupe_summary}, of which **{saved_count} tracks are saved** here as {fmt_label}.
- Total audio duration: {total_dur_txt} ({total_dur / 3600:.2f} h)
- Total size: {total_bytes / (1024 ** 3):.2f} GiB ({total_bytes:,} bytes)
- Generated: {generated_at}

## Contents

| File | Description |
| --- | --- |
| `{'N' * digits} - Artist - Title.{audio_ext(fmt)}` | {saved_count} {fmt_label} tracks. `{'N' * digits}` is the 1-based position in chronological discography order (oldest release first, then disc/track order), zero-padded to {digits} digits. |
| `cover.jpg` | {cover_line} |
| `artist.json` | Full structured metadata: artist profile, biography, external links and discography release list, plus every track (Spotify, Deezer and iTunes enrichment, embedded tags, file hashes, {source_url_label}, cover details). |
| `artist.csv` | Flat spreadsheet version of the track metadata (one row per artist discography track). |
| `artist.m3u8` | Extended M3U playlist referencing the {fmt_label} files in discography order. |
| `README.md` | This file. |

{audio_section}
{metadata_section}
## Notes

{chr(10).join(notes)}
- Skipped items: {len(skipped_items)}; missing files: {len(missing)}; orphan files: {len(orphan_files)}; tag mismatches: {len(mismatches)}.
"""
    else:
        t0 = next((e for e in tracks_out if not e.get("skipped")), {})
        artists_txt = ", ".join(t0.get("artists") or [])
        art_file = next(
            (e["file"]["filename"] for e in tracks_out if e.get("file")),
            f"01 - Artist - Title.{audio_ext(fmt)}",
        )
        cover_line = (
            f"Track artwork ({cover_source_desc}; {cover_w}×{cover_h}; highest resolution available)."
            if cover_data
            else "No cover artwork could be downloaded."
        )
        readme = f"""# {meta['name']} — Spotify track archive

Saved from Spotify track **{t0.get('title')}** by {artists_txt} (album: *{t0.get('album')}*).

- Spotify URL: {meta['url']}
- Track ID: `{meta['id']}`
- Release date: {t0.get('release_date') or 'unknown'}
- Local folder: `{dest.name}`
- Items on Spotify: {meta['total_items']} — of which **{saved_count} track is saved** here as {fmt_label}.
- Total audio duration: {total_dur_txt}
- Total size: {total_bytes / (1024 ** 3):.2f} GiB ({total_bytes:,} bytes)
- Generated: {generated_at}

## Contents

| File | Description |
| --- | --- |
| `{art_file}` | The track as {fmt_label}. |
| `cover.jpg` | {cover_line} |
| `track.json` | Full structured metadata: Spotify, Deezer and iTunes enrichment, embedded tags, file hashes, {source_url_label}, cover details. |
| `track.csv` | Flat spreadsheet version of the track metadata. |
| `track.m3u8` | Extended M3U playlist referencing the {fmt_label} file. |
| `README.md` | This file. |

{audio_section}
{metadata_section}
## Notes

- Missing files: {len(missing)}; orphan files: {len(orphan_files)}; tag mismatches: {len(mismatches)}.
"""
    (dest / "README.md").write_text(readme, encoding="utf-8")

    report = {
        "kind": kind,
        "dest": str(dest),
        "saved": saved_count,
        "missing": missing,
        "orphans": orphan_files,
        "mismatches": mismatches,
        "total_dur_sec": round(total_dur, 1),
        "total_gib": round(total_bytes / (1024 ** 3), 3),
        "cover_sources": dict(cover_sources),
        "sample_rates": dict(sample_rates),
        "bit_depths": dict(bit_depths),
        "channels": dict(channels_c),
        "cover_dims": dict(cover_dims),
        "skipped": skipped_items,
        "files_on_disk": len(audio_files),
    }
    return report


# ---------------------------------------------------------------------------
# Destination selection + CLI
# ---------------------------------------------------------------------------

def _dest_matches(cand: Path, kind: str, sid: str):
    marker = cand / ".spotify-save.json"
    if marker.exists():
        try:
            d = json.loads(marker.read_text(encoding="utf-8"))
            if d.get("id") == sid and d.get("kind") == kind:
                return True
        except Exception:
            pass
    meta_file = cand / {
        "playlist": "playlist.json",
        "album": "album.json",
        "artist": "artist.json",
    }.get(kind, "track.json")
    if meta_file.exists():
        try:
            d = json.loads(meta_file.read_text(encoding="utf-8"))
            block = d.get(kind) or d.get("playlist") or d.get("artist") or d.get("track") or {}
            if block.get("spotify_id") == sid:
                return True
        except Exception:
            pass
    return False


def choose_dest(root: Path, name: str, kind: str, sid: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    base = sanitize_component(name)
    cand = root / base
    if not cand.exists() or _dest_matches(cand, kind, sid):
        return cand
    try:
        if not any(cand.iterdir()):
            return cand
    except Exception:
        pass
    for n in range(2, 1000):
        alt = root / f"{base} ({n})"
        if not alt.exists() or _dest_matches(alt, kind, sid):
            return alt
    return root / f"{base} [{sid[:8]}]"


ESTIMATE_KBPS = {"opus": 150, "flac": 970, "aac": 256}  # empirical/typical bitrates


def format_hms(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}"


def format_size(nbytes: float) -> str:
    """Human-readable size: MiB below 0.10 GiB (a single track is ~5 MiB), GiB above."""
    gib = float(nbytes) / (1024 ** 3)
    if gib >= 0.1:
        return f"{gib:.2f} GiB"
    return f"{float(nbytes) / (1024 ** 2):.1f} MiB"


def estimate_download(tracks, fmt: str = "flac"):
    """Estimate missing download size from track durations (approx.)."""
    total_sec = 0.0
    for t in tracks:
        if t.get("duration_ms"):
            total_sec += float(t["duration_ms"]) / 1000.0
        else:
            total_sec += float(t.get("duration_sec") or 0)
    est_bytes = total_sec * ESTIMATE_KBPS.get(fmt, 150) * 1000.0 / 8.0
    return total_sec, est_bytes


def ask_download_confirmation() -> bool | None:
    """Return True for yes, False for no, None when stdin is unavailable."""
    try:
        ans = input("  Proceed with download? [y/N]: ").strip().lower()
    except EOFError:
        print()
        return None
    return ans in ("y", "yes")


def process_url(url: str, dest_root: Path, args):
    kind, sid = parse_spotify_ref(url)
    workdir = DATA_DIR / "work" / kind / sid
    workdir.mkdir(parents=True, exist_ok=True)
    if kind == "playlist":
        print(f"=== Spotify playlist {sid} ===", flush=True)
        subject, raw = fetch_playlist(sid, workdir)
        print(f"  Playlist: {subject['name']} — {subject['total_items']} item(s)", flush=True)
    elif kind == "album":
        print(f"=== Spotify album {sid} ===", flush=True)
        subject, raw = fetch_album(sid, workdir)
        print(f"  Album: {subject['name']} — {subject['total_items']} track(s)", flush=True)
    elif kind == "artist":
        print(f"=== Spotify artist {sid} ===", flush=True)
        subject, raw = fetch_artist(sid, workdir)
        print(
            f"  Artist: {subject['name']} — {subject['release_count']}/{len(subject.get('releases') or [])} release(s), "
            f"{subject['total_items']} track(s)",
            flush=True,
        )
    else:
        print(f"=== Spotify track {sid} ===", flush=True)
        subject, raw = fetch_track(sid, workdir)
        print(f"  Track: {subject['name']}", flush=True)

    meta, songs = build_archive(
        kind,
        sid,
        workdir,
        subject,
        raw,
        dedupe_artist=not getattr(args, "keep_duplicates", False),
    )
    requested_fmt = getattr(args, "format", None)
    if args.metadata_only:
        if requested_fmt:
            fmt = requested_fmt
        else:
            md_dest = choose_dest(dest_root, meta["name"], kind, sid)
            fmt = detect_archive_format(md_dest) or "flac"
        meta["audio_format"] = fmt
        fmt_label = FORMAT_LABEL[fmt]
        est_tracks = [t for t in meta["tracks"] if not t.get("skip")]
        est_sec, est_bytes = estimate_download(est_tracks, fmt)
        print(
            f"  Estimated download size: ~{format_size(est_bytes)} "
            f"({len(est_tracks)} track(s), {format_hms(est_sec)} audio; approximate "
            f"{fmt_label} audio estimate, artwork excluded)",
            flush=True,
        )
        print(f"  Metadata-only run: stopping before download (work dir: {workdir})", flush=True)
        return True

    dest = choose_dest(dest_root, meta["name"], kind, sid)
    existing_fmt = detect_archive_format(dest)
    fmt = requested_fmt or "flac"
    meta["audio_format"] = fmt
    fmt_label = FORMAT_LABEL[fmt]
    if existing_fmt == fmt and not requested_fmt:
        print(f"  Audio format: {fmt_label} (existing archive format)", flush=True)
    else:
        print(f"  Audio format: {fmt_label}", flush=True)
    if existing_fmt and existing_fmt != fmt:
        print(
            f"  WARNING: this archive already contains {FORMAT_LABEL[existing_fmt]} files; "
            f"only {fmt_label} files will be managed/exported, leaving the existing "
            f"{FORMAT_LABEL[existing_fmt]} files untouched "
            f"(use --format {existing_fmt} to resume them).",
            flush=True,
        )
    missing_preview = get_missing(meta, dest, fmt)
    est_sec, est_bytes = estimate_download(missing_preview, fmt)
    if missing_preview:
        print(
            f"  Estimated download size: ~{format_size(est_bytes)} "
            f"({len(missing_preview)} track(s) to download, {format_hms(est_sec)} audio; approximate "
            f"{fmt_label} audio estimate, artwork excluded)",
            flush=True,
        )
        if not getattr(args, "yes", False):
            confirmed = ask_download_confirmation()
            if confirmed is None:
                print(
                    "  No confirmation input available; download cancelled "
                    "(use --yes for non-interactive runs).",
                    flush=True,
                )
                return True
            if not confirmed:
                print("  Download cancelled; nothing downloaded.", flush=True)
                return True
    else:
        print("  Estimated download size: 0 MiB (all tracks already present)", flush=True)

    dest.mkdir(parents=True, exist_ok=True)
    marker = dest / ".spotify-save.json"
    marker.write_text(
        json.dumps(
            {"kind": kind, "id": sid, "name": meta["name"], "format": fmt},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    if get_missing(meta, dest, fmt):
        print(f"  Destination: {dest}", flush=True)
    else:
        print(f"  Destination: {dest} (all tracks already present)", flush=True)
    missing = download_all(
        meta,
        songs,
        dest,
        workdir,
        threads=args.threads,
        verbose=args.verbose,
        retries=not args.no_retries,
        fmt=fmt,
        allow_lossy_fallback=bool(getattr(args, "allow_youtube_fallback", False)),
    )
    pruned = _prune_exact_audio_duplicates(meta, dest, fmt)
    if pruned:
        try:
            (workdir / "archive_meta.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass

    report = export_archive(meta, dest, workdir)
    if missing:
        print(
            f"  WARNING: {len(missing)}/{meta['track_count_downloadable']} track(s) could not be downloaded:",
            flush=True,
        )
        for t in missing:
            print(
                f"    - position {t['position']}: {t['title']} — {t['primary_artist']}",
                flush=True,
            )
    else:
        print(
            f"  Done: {report['saved']}/{meta['total_items']} saved, "
            f"{report['total_gib']:.2f} GiB -> {dest}",
            flush=True,
        )
    if not missing:
        try:
            marker.unlink()
        except OSError:
            pass
    return not missing


def _format_arg(value: str) -> str:
    """argparse type for --format: accepts flac, opus, aac and the alias m4a."""
    fmt = canonical_format(value)
    if not fmt:
        raise argparse.ArgumentTypeError(
            f"invalid format {value!r} (choose from flac, aac, opus)"
        )
    return fmt


def build_arg_parser():
    ap = argparse.ArgumentParser(
        prog="spotify-save",
        description=(
            "Save Spotify playlists, albums, artists or single tracks as tagged FLAC "
            "(default, true lossless Tidal/Deezer via Flacora), AAC .m4a (lossless FLAC "
            "transcoded to AAC 256 kbps) or Opus archives with full metadata and cover art."
        ),
        epilog=(
            "Existing files are skipped, so re-running a URL resumes an interrupted job. "
            "First run sets up a private venv in ~/.local/share/spotify-save/venv."
        ),
    )
    ap.add_argument(
        "urls",
        nargs="*",
        metavar="URL",
        help="Spotify playlist, album, artist or track URL/URI",
    )
    ap.add_argument(
        "-d",
        "--dest",
        default=str(Path.home() / "Music"),
        help="Library root directory (default: ~/Music)",
    )
    ap.add_argument(
        "--data-dir",
        default=str(DATA_DIR),
        help="Cache and working directory (default: ~/.local/share/spotify-save)",
    )
    ap.add_argument(
        "-t",
        "--threads",
        type=int,
        default=3,
        help="Concurrent downloads for initial pass (default: 3)",
    )
    ap.add_argument(
        "--format",
        dest="format",
        type=_format_arg,
        default=None,
        metavar="FMT",
        help=(
            "Audio format: flac (default; true lossless Tidal/Deezer via Flacora), "
            "aac (alias m4a; downloads the same true lossless FLAC and transcodes it "
            "to AAC 256 kbps in .m4a, then removes the FLAC) or opus (legacy "
            "spotdl/yt-dlp YouTube Music). Existing files of the selected format "
            "are skipped on resume"
        ),
    )
    ap.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip the download-size confirmation prompt",
    )
    ap.add_argument(
        "--metadata-only",
        action="store_true",
        help="Fetch and enrich metadata only; do not download audio",
    )
    ap.add_argument(
        "--skip-itunes",
        action="store_true",
        help="Do not query the iTunes Search API",
    )
    ap.add_argument(
        "--keep-duplicates",
        action="store_true",
        help=(
            "Keep duplicate recordings across releases in artist archives "
            "(default: collapse them to one copy)"
        ),
    )
    ap.add_argument(
        "--no-retries",
        action="store_true",
        help="Skip retry passes after the initial download pass",
    )
    ap.add_argument(
        "--allow-youtube-fallback",
        action="store_true",
        help=(
            "In flac and aac modes, allow tracks no lossless provider can deliver to "
            "fall back to YouTube Music via spotdl (lossy-sourced FLAC, converted to "
            "AAC in aac mode; not true lossless)"
        ),
    )
    ap.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Stream full Flacora or spotdl download output",
    )
    ap.add_argument(
        "--server", action="store_true",
        help="Start a LAN web page to save Spotify links from another device (FLAC/AAC/Opus selectable)",
    )
    ap.add_argument("--host", default=None, help="Server bind address (default: 0.0.0.0 with --server)")
    ap.add_argument("--port", type=int, default=8765, help="Server port (default: 8765)")
    ap.add_argument("--version", action="version", version=f"spotify-save {VERSION}")
    return ap


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(
            exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
        ):
            return
        super().handle_error(request, client_address)


def main():
    global SKIP_ITUNES
    ap = build_arg_parser()
    args = ap.parse_args()
    if not args.server and not args.urls:
        ap.error("provide a Spotify URL or use --server")
    if args.port < 1 or args.port > 65535:
        ap.error("--port must be between 1 and 65535")
    if args.threads < 1:
        ap.error("--threads must be >= 1")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"spotify-save: warning: `{tool}` was not found on PATH; downloads may fail.", file=sys.stderr)
    configure_data_dir(Path(args.data_dir))
    SKIP_ITUNES = bool(
        args.skip_itunes or os.environ.get("SPOTIFY_SAVE_SKIP_ITUNES") == "1"
    )
    # Server submissions are intended to be quick one-off saves from another
    # device: keep them under /tmp and skip the interactive size prompt.
    if args.server:
        dest_root = Path("/tmp")
        args.yes = True
    else:
        dest_root = Path(args.dest).expanduser().resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    if args.server:
        host = args.host or "0.0.0.0"
        server_default_fmt = args.format or "flac"
        server_css = (
            "body{font:17px system-ui;max-width:560px;margin:12vh auto;padding:24px;color:#17221b}"
            "input,select,button{box-sizing:border-box;width:100%;padding:14px;margin:8px 0;font:inherit;border-radius:10px}"
            "input,select{border:1px solid #aaa;background:#fff;color:inherit}"
            "button{background:#1db954;color:#fff;border:0;font-weight:700}"
            "label{display:block;font-weight:700;margin-top:12px;font-size:15px}"
            ".hint{font-size:14px;color:#555;margin:0 0 10px}"
            "a.btn{background:#1db954;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none;display:inline-block;margin-top:8px}"
        )

        def format_select_html(selected: str) -> str:
            labels = {
                "flac": "FLAC · Tidal/Deezer lossless (highest quality)",
                "aac": "AAC 256 kbps · .m4a (lossless FLAC transcoded, smaller)",
                "opus": "Opus · YouTube Music (legacy, smaller)",
            }
            options = []
            for value in AUDIO_FORMATS:
                sel = " selected" if value == selected else ""
                options.append(
                    f"<option value='{value}'{sel}>"
                    f"{html_lib.escape(labels.get(value, value))}</option>"
                )
            return (
                "<label for='format'>Audio format</label>"
                "<select id='format' name='format'>"
                + "".join(options)
                + "</select>"
                "<p class='hint'>FLAC downloads true lossless Tidal/Deezer audio via "
                "Flacora at the highest available quality. AAC downloads the same "
                "lossless FLAC and transcodes it to AAC 256 kbps .m4a (about a quarter "
                "of the size). Opus uses the legacy YouTube Music path.</p>"
            )

        def save_page_html(selected_fmt: str, extra: str = "") -> str:
            return (
                "<!doctype html><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Spotify Save</title><style>"
                + server_css
                + "</style><h1>Save a Spotify link</h1>"
                "<p>Paste a Spotify track, playlist, album or artist link. It will be "
                "saved on the server computer and offered for download.</p>"
                "<form method='post'>"
                "<input name='url' type='url' "
                "placeholder='https://open.spotify.com/track/… or /playlist/…' required>"
                + format_select_html(selected_fmt)
                + "<button>Save</button></form>"
                + extra
            )

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                from urllib.parse import urlparse
                path = urlparse(self.path).path
                if path == "/favicon.ico":
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                m = re.match(r"^/status/([A-Za-z0-9_-]+)$", path)
                if m:
                    job_id = m.group(1)
                    with SAVE_JOBS_LOCK:
                        job = dict(SAVE_JOBS.get(job_id) or {})
                    if not job:
                        body = b'{"status":"unknown"}'
                        self.send_response(404)
                    else:
                        body = json.dumps(job).encode()
                        self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                m = re.match(r"^/file/([A-Za-z0-9_-]+)$", path)
                if m:
                    job_id = m.group(1)
                    with SAVE_JOBS_LOCK:
                        job = dict(SAVE_JOBS.get(job_id) or {})
                    if job.get("status") != "done" or not job.get("dest"):
                        body = b"<p>File not ready yet.</p><p><a href='/'>Back</a></p>"
                        self.send_response(409)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    try:
                        dest = Path(job["dest"]).resolve()
                        tmp_root = Path("/tmp").resolve()
                        if not str(dest).startswith(str(tmp_root) + os.sep):
                            raise ValueError("unsafe path")
                    except Exception:
                        body = b"<p>Invalid file path.</p><p><a href='/'>Back</a></p>"
                        self.send_response(403)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    kind = job.get("kind") or "track"
                    audio_name = job.get("file")
                    if kind == "track":
                        audio = (dest / audio_name).resolve() if audio_name else None
                        if (
                            audio is None
                            or not str(audio).startswith(str(dest) + os.sep)
                            or not audio.exists()
                        ):
                            body = b"<p>No audio file was saved.</p><p><a href='/'>Back</a></p>"
                            self.send_response(404)
                            self.send_header("Content-Type", "text/html; charset=utf-8")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                        file_path = audio
                        filename = audio.name
                        low_name = filename.lower()
                        if low_name.endswith(".flac"):
                            ctype = "audio/flac"
                        elif low_name.endswith(".m4a"):
                            ctype = "audio/mp4"
                        else:
                            ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
                    else:
                        if not dest.is_dir():
                            body = b"<p>Saved folder no longer on disk.</p><p><a href='/'>Back</a></p>"
                            self.send_response(404)
                            self.send_header("Content-Type", "text/html; charset=utf-8")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                        audio_files = [
                            p
                            for p in dest.rglob("*")
                            if p.is_file() and p.suffix.lower() in (".flac", ".opus", ".m4a")
                        ]
                        if not audio_files:
                            body = b"<p>No audio files were saved.</p><p><a href='/'>Back</a></p>"
                            self.send_response(404)
                            self.send_header("Content-Type", "text/html; charset=utf-8")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                        workdir = DATA_DIR / "work" / kind / str(job.get("sid") or "")
                        workdir.mkdir(parents=True, exist_ok=True)
                        zip_path = workdir / "download.zip"
                        tmp_zip = workdir / "download.zip.tmp"
                        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_STORED) as zf:
                            for p in sorted(dest.rglob("*")):
                                if p.is_file():
                                    zf.write(p, arcname=str(p.relative_to(dest)))
                        tmp_zip.replace(zip_path)
                        file_path = zip_path
                        filename = dest.name + ".zip"
                        ctype = "application/zip"
                    from urllib.parse import quote
                    ascii_name = filename.encode("ascii", "ignore").decode().replace('"', "_") or "download"
                    disp = (
                        'attachment; filename="' + ascii_name + '"; filename*=UTF-8\'\''
                        + quote(filename)
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Disposition", disp)
                    self.send_header("Content-Length", str(file_path.stat().st_size))
                    self.end_headers()
                    with file_path.open("rb") as fh:
                        while True:
                            chunk = fh.read(1024 * 1024)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                    return
                page = save_page_html(server_default_fmt)
                body = page.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                from urllib.parse import parse_qs
                length = min(int(self.headers.get("Content-Length", "0")), 8192)
                form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
                url = form.get("url", [""])[0].strip()
                fmt = form.get("format", [server_default_fmt])[0].strip().lower()
                if fmt not in AUDIO_FORMATS:
                    fmt = server_default_fmt
                try:
                    parse_spotify_ref(url)
                except Exception as exc:
                    body = save_page_html(
                        fmt,
                        "<p style='color:#b00'>" + html_lib.escape(str(exc)) + "</p>",
                    ).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                job_id = hashlib.sha256((url + str(time.time())).encode()).hexdigest()[:24]
                job_args = argparse.Namespace(**vars(args))
                job_args.format = fmt
                with SAVE_JOBS_LOCK:
                    SAVE_JOBS[job_id] = {"status": "queued", "format": fmt}

                def save(job_id=job_id, url=url, fmt=fmt, job_args=job_args):
                    try:
                        print(
                            f"[server] Saving {url} as {FORMAT_LABEL[fmt]}",
                            flush=True,
                        )
                        ok = process_url(url, dest_root, job_args)
                        if not ok:
                            raise RuntimeError(
                                "download failed — no complete audio was saved "
                                "(see the server terminal for details)"
                            )
                        kind, sid = parse_spotify_ref(url)
                        workdir = DATA_DIR / "work" / kind / sid
                        name = None
                        try:
                            name = json.loads((workdir / "archive_meta.json").read_text(encoding="utf-8")).get("name")
                        except Exception:
                            pass
                        dest = None
                        if name:
                            dest = choose_dest(dest_root, name, kind, sid)
                        audio = None
                        if dest and kind == "track":
                            files = sorted(dest.glob(f"*.{audio_ext(fmt)}"))
                            if files:
                                audio = files[0]
                        if kind == "track" and audio is None:
                            raise RuntimeError(
                                f"no {FORMAT_LABEL[fmt]} file was saved"
                            )
                        with SAVE_JOBS_LOCK:
                            SAVE_JOBS[job_id] = {
                                "status": "done",
                                "format": fmt,
                                "kind": kind,
                                "sid": sid,
                                "dest": str(dest) if dest else None,
                                "file": audio.name if audio else None,
                            }
                    except Exception as exc:
                        print(f"[server] ERROR: {exc}", file=sys.stderr, flush=True)
                        with SAVE_JOBS_LOCK:
                            SAVE_JOBS[job_id] = {
                                "status": "error",
                                "format": fmt,
                                "error": str(exc),
                            }
                threading.Thread(target=save, daemon=True).start()
                esc = html_lib.escape
                page = save_page_html(
                    fmt,
                    "<div id='r'></div>"
                    "<script>const id='" + esc(job_id) + "';"
                    "async function poll(){try{const r=await fetch('/status/'+id);const j=await r.json();"
                    "const box=document.getElementById('r');"
                    "const fmt=j.format==='opus'?'Opus':'FLAC';"
                    "if(j.status==='done'){const label=j.kind==='track'?'Download file':'Download ZIP';"
                    "box.innerHTML='<p style=color:#1a7a1a>Saved on the server computer as '+fmt+'.</p>'"
                    "+'<p><a href=/file/'+id+' class=btn>'+label+'</a></p><p><a href=/>Save another</a></p>';"
                    "}else if(j.status==='error'){box.innerHTML='<p style=color:#b00>Save failed: '+String(j.error||'')+'</p><p><a href=/>Save another</a></p>';"
                    "}else{box.innerHTML='<p>Saving as '+fmt+'… please wait.</p>';setTimeout(poll,1500);}}catch(e){setTimeout(poll,1500);}}poll();</script>"
                ).encode()
                self.send_response(202)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, fmt, *values):
                print("[server] " + fmt % values, flush=True)

        server = _QuietThreadingHTTPServer((host, args.port), Handler)
        print(f"Spotify Save server listening on http://{host}:{args.port}", flush=True)
        print(
            f"Default audio format: {FORMAT_LABEL[server_default_fmt]} — "
            "each link can choose FLAC, AAC or Opus in the web page.",
            flush=True,
        )
        print("Server saves go to /tmp; download confirmation is disabled.", flush=True)
        if host in ("0.0.0.0", ""):
            # A UDP connect only selects a local route; it sends no packet.
            lan_ip = None
            try:
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                probe.connect(("192.0.2.1", 80))
                lan_ip = probe.getsockname()[0]
                probe.close()
            except OSError:
                pass
            if lan_ip:
                print(f"On iOS, open http://{lan_ip}:{args.port} in Safari (same Wi-Fi/LAN).", flush=True)
            else:
                print(f"On iOS, open http://<computer-LAN-IP>:{args.port} in Safari (same Wi-Fi/LAN).", flush=True)
        else:
            print(f"On iOS, open http://{host}:{args.port} in Safari (same Wi-Fi/LAN).", flush=True)
        print("Keep this process running; press Ctrl-C to stop it.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\\nServer stopped.", flush=True)
        finally:
            server.server_close()
        return

    ok_all = True
    for url in args.urls:
        try:
            ok = process_url(url, dest_root, args)
            if not ok:
                ok_all = False
        except KeyboardInterrupt:
            print("\nInterrupted.", file=sys.stderr)
            raise SystemExit(130)
        except Exception as e:
            ok_all = False
            print(f"ERROR: {url}: {e}", file=sys.stderr)
    raise SystemExit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
