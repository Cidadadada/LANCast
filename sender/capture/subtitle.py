"""External text subtitle loading for push mode.

Produces a plain cue list the Android receiver renders as text:

    [{"s": 12.3, "e": 15.6, "text": "..."}, ...]

Supported: .srt / .vtt / .ass / .ssa (text lines only). Graphic subtitles
(PGS), embedded MKV subtitle tracks and ASS karaoke/positioning effects are
out of scope for this first version.
"""
from __future__ import annotations

import re
from pathlib import Path

SUBTITLE_SUFFIXES = (".srt", ".vtt", ".ass", ".ssa")
MAX_CUES = 5000
MAX_TEXT = 500

_TIME = re.compile(
    r"(?P<h>\d{1,3}):(?P<m>\d{1,2}):(?P<s>\d{1,2})[.,](?P<ms>\d{1,3})"
)


def _decode_text(raw: bytes) -> str:
    """Chinese subtitles are often GBK; try common encodings before giving up."""
    for enc in ("utf-8-sig", "gb18030", "utf-8", "big5", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _seconds(match: re.Match) -> float:
    h = int(match.group("h"))
    m = int(match.group("m"))
    s = int(match.group("s"))
    frac = match.group("ms")
    # SRT/VTT use milliseconds (3 digits), ASS uses centiseconds (2 digits).
    divisor = 1000.0 if len(frac) >= 3 else (100.0 if len(frac) == 2 else 10.0)
    return h * 3600 + m * 60 + s + int(frac) / divisor


def _clean(text: str) -> str:
    text = re.sub(r"\{[^}]*\}", "", text)   # ASS override tags {\...}
    text = re.sub(r"<[^>]+>", "", text)     # html-ish tags
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return text.strip()[:MAX_TEXT]


def _cue(s: float, e: float, body: str) -> dict | None:
    if not body:
        return None
    return {"s": round(s, 3), "e": round(max(e, s + 0.2), 3), "text": body}


def _parse_timed_blocks(text: str) -> list[dict]:
    """SRT and WebVTT: blank-line separated blocks with a '-->' time line."""
    cues: list[dict] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for block in re.split(r"\n\s*\n", normalized):
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        time_line = None
        start_idx = 0
        for i, line in enumerate(lines[:3]):
            if "-->" in line and _TIME.search(line):
                time_line = line
                start_idx = i + 1
                break
        if time_line is None:
            continue
        found = list(_TIME.finditer(time_line))
        if len(found) < 2:
            continue
        body = _clean("\n".join(lines[start_idx:]))
        cue = _cue(_seconds(found[0]), _seconds(found[1]), body)
        if cue:
            cues.append(cue)
    return cues


def _parse_ass(text: str) -> list[dict]:
    """ASS/SSA: Dialogue: Layer,Start,End,Style,Name,ML,MR,MV,Effect,Text."""
    cues: list[dict] = []
    for line in text.splitlines():
        if not line.lower().startswith("dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        ms, me = _TIME.search(parts[1]), _TIME.search(parts[2])
        if not ms or not me:
            continue
        body = _clean(parts[9])
        cue = _cue(_seconds(ms), _seconds(me), body)
        if cue:
            cues.append(cue)
    return cues


def find_subtitle(video_path: str, manual: str | None = None) -> str | None:
    """Manual path wins; otherwise look for a same-stem file next to the video."""
    if manual:
        path = Path(manual).expanduser()
        if path.is_file() and path.suffix.lower() in SUBTITLE_SUFFIXES:
            return str(path)
    video = Path(video_path).expanduser()
    for suffix in SUBTITLE_SUFFIXES:
        candidate = video.with_name(video.stem + suffix)
        if candidate.is_file():
            return str(candidate)
    # Language variants such as movie.zh.srt / movie.chs.ass
    for candidate in sorted(video.parent.glob(video.stem + ".*")):
        if candidate.suffix.lower() in SUBTITLE_SUFFIXES and candidate.is_file():
            return str(candidate)
    return None


def load_cues(path: str | None) -> list[dict]:
    """Parse a subtitle file into a sorted, JSON-safe cue list."""
    if not path:
        return []
    file = Path(path).expanduser()
    if not file.is_file():
        return []
    try:
        text = _decode_text(file.read_bytes())
        cues = (
            _parse_ass(text)
            if file.suffix.lower() in (".ass", ".ssa")
            else _parse_timed_blocks(text)
        )
    except Exception as exc:
        print(f"[subtitle] 解析失败 {file.name}: {exc}")
        return []
    cues.sort(key=lambda cue: cue["s"])
    return cues[:MAX_CUES]
