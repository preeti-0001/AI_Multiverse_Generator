"""Episode assembly with FFmpeg, on files.

Every segment is encoded with identical settings (size, fps, codec, silent stereo
AAC track) so the final concat is a lossless stream copy.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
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


def _encode_args(cfg: ExportConfig) -> list[str]:
    return [
        "-c:v", "libx264", "-preset", cfg.preset, "-crf", str(cfg.crf), "-pix_fmt", "yuv420p",
        "-r", str(cfg.fps), "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
    ]


def _silence() -> list[str]:
    return ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]


def frames_to_clip(cfg: ExportConfig, frames: list[Path], fps: int, out: Path) -> Path:
    """Numbered PNG frames -> an intermediate clip (no audio)."""
    if not frames:
        raise FFmpegError("no frames to encode")
    work = out.with_suffix("")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for i, f in enumerate(frames, start=1):
        shutil.copyfile(f, work / f"frame_{i:05d}.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([
        cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-framerate", str(fps),
        "-i", str(work / "frame_%05d.png"), "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(out),
    ])
    shutil.rmtree(work)
    return out


def _zoompan(camera_move: str, frames: int, w: int, h: int, fps: int) -> str:
    move = camera_move.lower()
    n = max(frames, 1)
    if "pan left" in move:
        z, x = "1.12", f"(iw-iw/zoom)*(1-on/{n})"
    elif "pan right" in move:
        z, x = "1.12", f"(iw-iw/zoom)*on/{n}"
    elif "out" in move:
        z, x = f"1.12-0.12*on/{n}", "iw/2-(iw/zoom/2)"
    elif "static" in move:
        z, x = "1.02", "iw/2-(iw/zoom/2)"
    else:  # push in / default
        z, x = f"1+0.12*on/{n}", "iw/2-(iw/zoom/2)"
    return (
        f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
        f"zoompan=z='{z}':x='{x}':y='ih/2-(ih/zoom/2)':d={n}:s={w}x{h}:fps={fps},setsar=1"
    )


def still_segment(cfg: ExportConfig, image: Path, seconds: float, camera_move: str, out: Path) -> Path:
    """A still keyframe with a slow camera move."""
    frames = round(seconds * cfg.fps)
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([
        cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(image), *_silence(),
        "-filter_complex", f"[0:v]{_zoompan(camera_move, frames, cfg.width, cfg.height, cfg.fps)}[v]",
        "-map", "[v]", "-map", "1:a", "-t", f"{seconds:.3f}", *_encode_args(cfg), str(out),
    ])
    return out


def video_segment(cfg: ExportConfig, clip: Path, seconds: float, out: Path) -> Path:
    """A generated clip, slowed down if needed to fill the shot, scaled to the export size."""
    clip_seconds = probe_duration(cfg, clip)
    factor = max(seconds / clip_seconds, 1.0) if clip_seconds > 0 else 1.0
    vf = (
        f"setpts={factor:.4f}*PTS,scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={cfg.width}:{cfg.height},fps={cfg.fps},setsar=1"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([
        cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(clip), *_silence(),
        "-filter_complex", f"[0:v]{vf}[v]", "-map", "[v]", "-map", "1:a",
        "-t", f"{seconds:.3f}", *_encode_args(cfg), str(out),
    ])
    return out


def concat(cfg: ExportConfig, segments: list[Path], out: Path, srt: Path | None) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    listing = out.parent / "segments.txt"
    listing.write_text(
        "".join(f"file '{s.resolve().as_posix()}'\n" for s in segments), encoding="utf-8"
    )
    joined = out.parent / "joined.mp4"
    _run([
        cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
        "-i", str(listing), "-c", "copy", str(joined),
    ])
    mode = cfg.subtitles if srt else "none"
    if mode == "soft":
        _run([
            cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(joined), "-i", str(srt),
            "-map", "0", "-map", "1", "-c", "copy", "-c:s", "mov_text",
            "-metadata:s:s:0", "language=eng", str(out),
        ])
        joined.unlink()
    elif mode == "burn":
        # Run inside the folder and use a bare file name: the subtitles filter
        # chokes on Windows drive letters in paths.
        _run([
            cfg.ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", joined.name,
            "-vf", f"subtitles={srt.name}", *_encode_args(cfg), out.name,
        ], cwd=out.parent)
        joined.unlink()
    else:
        joined.replace(out)
    listing.unlink()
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
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
