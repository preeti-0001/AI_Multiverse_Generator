"""JSON-file store: data/projects/<id>/project.json plus data/projects/<id>/uploads/.

One lock for the whole store: the app has one user and one background job, so this is plenty.
Saves are atomic (write a temp file, then replace).
"""
from __future__ import annotations

import re
import shutil
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .models import Project, Upload

IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
AUDIO = {".mp3", ".wav", ".ogg", ".m4a", ".flac"}
VIDEO = {".mp4", ".webm", ".mov"}
_ID = re.compile(r"^[a-f0-9]{8}$")
_SLOT = re.compile(r"^[a-z0-9_]{1,40}$")


class StoreError(ValueError):
    pass


def media_of(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in IMAGE:
        return "image"
    if ext in AUDIO:
        return "audio"
    if ext in VIDEO:
        return "video"
    raise StoreError(f"unsupported file type {ext or '(none)'}: use an image, audio or video file")


class Store:
    def __init__(self, data_dir: Path):
        self.root = data_dir / "projects"
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()

    def folder(self, pid: str) -> Path:
        if not _ID.match(pid):
            raise StoreError(f"bad project id {pid!r}")
        return self.root / pid

    # ---- projects ----------------------------------------------------------
    def list(self) -> list[Project]:
        out = []
        for f in sorted(self.root.glob("*/project.json")):
            try:
                out.append(Project.model_validate_json(f.read_text(encoding="utf-8")))
            except ValueError:
                continue
        return sorted(out, key=lambda p: p.created, reverse=True)

    def get(self, pid: str) -> Project:
        f = self.folder(pid) / "project.json"
        if not f.exists():
            raise KeyError(pid)
        with self.lock:
            return Project.model_validate_json(f.read_text(encoding="utf-8"))

    def save(self, project: Project) -> None:
        with self.lock:
            folder = self.folder(project.id)
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / "project.json.tmp"
            tmp.write_text(project.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(folder / "project.json")

    @contextmanager
    def edit(self, pid: str) -> Iterator[Project]:
        """Load, let the caller change, save. Holds the lock so a background job and a form post
        never overwrite each other's changes."""
        with self.lock:
            p = self.get(pid)
            yield p
            self.save(p)

    def delete(self, pid: str) -> None:
        with self.lock:
            shutil.rmtree(self.folder(pid), ignore_errors=True)

    # ---- uploads -----------------------------------------------------------
    def add_upload(self, pid: str, eid: str, slot: str, filename: str, data: bytes) -> Upload:
        if not _SLOT.match(slot):
            raise StoreError(f"bad slot {slot!r}")
        media = media_of(filename)
        ext = Path(filename).suffix.lower()
        with self.edit(pid) as p:
            ent = p.entity(eid)
            if ent is None:
                raise StoreError(f"nothing with id {eid} in this world")
            rel = Path("uploads") / eid / f"{slot}{ext}"
            dest = self.folder(pid) / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            self._remove_file(pid, ent.uploads.get(slot))
            dest.write_bytes(data)
            up = Upload(path=rel.as_posix(), name=Path(filename).name, media=media)
            ent.uploads[slot] = up
            return up

    def remove_upload(self, pid: str, eid: str, slot: str) -> None:
        with self.edit(pid) as p:
            ent = p.entity(eid)
            if ent is None:
                raise StoreError(f"nothing with id {eid} in this world")
            self._remove_file(pid, ent.uploads.pop(slot, None))

    def _remove_file(self, pid: str, up: Upload | None) -> None:
        if up:
            path = self.file_path(pid, up.path)
            if path:
                path.unlink(missing_ok=True)

    def file_path(self, pid: str, rel: str) -> Path | None:
        """The file for /files/<pid>/<rel>, or None if it is outside the project's uploads folder."""
        base = (self.folder(pid) / "uploads").resolve()
        target = (self.folder(pid) / rel).resolve()
        if base not in target.parents:
            return None
        return target if target.is_file() else None
