"""Episode assembly with FFmpeg, on files.

Video segments are encoded without audio at identical settings, concatenated by
stream copy, then muxed with one mixed audio track (dialogue + music) and subtitles.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import textwrap
from dataclasses import dataclass
from pathlib import Path

from ..config import ExportConfig

log = logging.getLogger(__name__)


class FFmpegError(RuntimeError):
    pass


def _run(cmd: list[str], cwd: Path | None = None) -> str:
    log.debug("ffmpeg: %s", " ".join(cmd))
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError as exc:
        raise FFmpegError(
            f"'{cmd[0]}' not found. Install FFmpeg and put it on PATH, or set export.ffmpeg in settings.yaml"
        ) from exc
    if p.returncode != 0:
        raise FFmpegError(f"{Path(cmd[0]).name} failed ({p.returncode}): {p.stderr.strip()[-1500:]}")
    return p.stdout


def check(cfg: ExportConfig) -> str:
    out = _run([cfg.ffmpeg, "-hide_banner", "-version"])
    return out.splitlines()[0] if out else "ffmpeg"


def _video_args(cfg: ExportConfig) -> list[str]:
    return ["-an", "-c:v", "libx264", "-preset", cfg.preset, "-crf", str(cfg.crf), "-pix_fmt", "yuv420p",
            "-r", str(cfg.fps)]


def frames_to_clip(cfg: ExportConfig, frames: list[Path], fps: int, out: Path) -> Path:
    if not frames:
        raise FFmpegError("no frames to encode")
    work = out.with_suffix("")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for i, f in enumerate(frames, start=1):
        shutil.copyfile(f, work / f"frame_{i:05d}.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-framerate", str(fps),
          "-i", str(work / "frame_%05d.png"), "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(out)])
    shutil.rmtree(work)
    return out


def _zoompan(camera_move: str, frames: int, w: int, h: int, fps: int) -> str:
    move, n = camera_move.lower(), max(frames, 1)
    if "pan left" in move:
        z, x = "1.12", f"(iw-iw/zoom)*(1-on/{n})"
    elif "pan right" in move:
        z, x = "1.12", f"(iw-iw/zoom)*on/{n}"
    elif "out" in move:
        z, x = f"1.12-0.12*on/{n}", "iw/2-(iw/zoom/2)"
    elif "static" in move:
        z, x = f"1+0.03*on/{n}", "iw/2-(iw/zoom/2)"
    else:
        z, x = f"1+0.12*on/{n}", "iw/2-(iw/zoom/2)"
    return (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
            f"zoompan=z='{z}':x='{x}':y='ih/2-(ih/zoom/2)':d={n}:s={w}x{h}:fps={fps},setsar=1")


def still_segment(cfg: ExportConfig, image: Path, seconds: float, camera_move: str, out: Path) -> Path:
    frames = round(seconds * cfg.fps)
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(image),
          "-vf", _zoompan(camera_move, frames, cfg.width, cfg.height, cfg.fps),
          "-frames:v", str(frames), *_video_args(cfg), str(out)])
    return out


def video_segment(cfg: ExportConfig, clip: Path, seconds: float, out: Path) -> Path:
    """A generated clip, slowed (with frame blending) if needed to fill the shot, scaled to the export size."""
    clip_seconds = probe_duration(cfg, clip)
    factor = max(seconds / clip_seconds, 1.0) if clip_seconds > 0 else 1.0
    vf = f"setpts={factor:.4f}*PTS,"
    if factor > 1.15:
        vf += f"minterpolate=fps={cfg.fps}:mi_mode=blend,"
    vf += (f"scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase:flags=lanczos,"
           f"crop={cfg.width}:{cfg.height},fps={cfg.fps},setsar=1")
    out.parent.mkdir(parents=True, exist_ok=True)
    frames = round(seconds * cfg.fps)
    _run([cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(clip), "-vf", vf,
          "-frames:v", str(frames), *_video_args(cfg), str(out)])
    return out


def concat_video(cfg: ExportConfig, segments: list[Path], out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    listing = out.parent / "segments.txt"
    listing.write_text("".join(f"file '{s.resolve().as_posix()}'\n" for s in segments), encoding="utf-8")
    _run([cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
          "-i", str(listing), "-c", "copy", str(out)])
    listing.unlink()
    return out


@dataclass
class AudioCue:
    path: Path
    start: float          # seconds from the start of the episode
    volume: float = 1.0
    max_seconds: float | None = None   # trim (music) to this length with a fade-out


def mix_audio(cfg: ExportConfig, cues: list[AudioCue], total: float, out: Path) -> Path:
    """Place every cue at its start time and mix them into one stereo track of exactly `total` seconds."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if not cues:
        _run([cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
              "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{total:.3f}", "-c:a", "pcm_s16le", str(out)])
        return out
    inputs, filters, labels = [], [], []
    for i, cue in enumerate(cues):
        inputs += ["-i", str(cue.path)]
        chain = f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo"
        if cue.max_seconds:
            fade_start = max(cue.max_seconds - 1.5, 0)
            chain += f",atrim=0:{cue.max_seconds:.3f},afade=t=out:st={fade_start:.3f}:d=1.5"
        chain += f",volume={cue.volume:.3f},adelay={int(cue.start * 1000)}:all=1[a{i}]"
        filters.append(chain)
        labels.append(f"[a{i}]")
    filters.append(f"{''.join(labels)}amix=inputs={len(cues)}:normalize=0:dropout_transition=0,"
                   f"alimiter=limit=0.95,apad,atrim=0:{total:.3f}[mix]")
    _run([cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *inputs,
          "-filter_complex", ";".join(filters), "-map", "[mix]", "-c:a", "pcm_s16le", str(out)])
    return out


def mux(cfg: ExportConfig, video: Path, audio: Path, srt: Path | None, out: Path) -> Path:
    mode = cfg.subtitles if srt else "none"
    base = [cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    aac = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-shortest", "-movflags", "+faststart"]
    if mode == "burn":
        # Run inside the folder with bare file names: the subtitles filter chokes on Windows drive letters.
        style = "FontName=Arial,FontSize=20,Outline=2,Shadow=0,MarginV=28"
        _run([*base, "-i", video.name, "-i", audio.name, "-map", "0:v", "-map", "1:a",
              "-vf", f"subtitles={srt.name}:force_style='{style}'", "-c:v", "libx264", "-preset", cfg.preset,
              "-crf", str(cfg.crf), "-pix_fmt", "yuv420p", *aac, out.name], cwd=out.parent)
    elif mode == "soft":
        _run([*base, "-i", str(video), "-i", str(audio), "-i", str(srt), "-map", "0:v", "-map", "1:a", "-map", "2",
              "-c:v", "copy", "-c:s", "mov_text", "-metadata:s:s:0", "language=eng",
              "-disposition:s:0", "default", *aac, str(out)])
    else:
        _run([*base, "-i", str(video), "-i", str(audio), "-map", "0:v", "-map", "1:a", "-c:v", "copy", *aac, str(out)])
    return out


def probe_duration(cfg: ExportConfig, path: Path) -> float:
    out = _run([cfg.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)])
    try:
        return float(json.loads(out)["format"]["duration"])
    except (KeyError, ValueError) as exc:
        raise FFmpegError(f"could not read duration of {path.name}") from exc


def probe_streams(cfg: ExportConfig, path: Path) -> list[dict]:
    out = _run([cfg.ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height",
                "-of", "json", str(path)])
    return json.loads(out).get("streams", [])


def srt_time(seconds: float) -> str:
    ms = int(round(max(seconds, 0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


_DIRECTIONS = re.compile(r"\([^)]*\)|\[[^\]]*\]|\*[^*]*\*")


def clean_line(text: str) -> str:
    """Remove stage directions, quotes and extra spaces from a spoken line."""
    text = _DIRECTIONS.sub("", text)
    text = re.sub(r'["“”]', "", text)
    return re.sub(r"\s+", " ", text).strip()


def build_srt(entries: list[tuple[float, float, str]], width: int = 42) -> str:
    """Sorted, non-overlapping cues of at most two lines each."""
    entries = sorted((a, b, t) for a, b, t in entries if t.strip())
    blocks = []
    for i, (start, end, text) in enumerate(entries):
        end = max(end, start + 0.8)
        if i + 1 < len(entries):
            end = max(min(end, entries[i + 1][0] - 0.05), start + 0.1)  # never overlap the next cue
        lines = textwrap.wrap(text, width=width) or [text]
        if len(lines) > 2:
            lines = textwrap.wrap(text, width=max(width, len(text) // 2 + 6))[:2]
        blocks.append(f"{len(blocks) + 1}\n{srt_time(start)} --> {srt_time(end)}\n" + "\n".join(lines) + "\n")
    return "\n".join(blocks)
