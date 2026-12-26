"""Background jobs: one AI call at a time on a worker thread, so a slow reply never times out the page."""
from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field

from .models import new_id

log = logging.getLogger("pstudio.jobs")


@dataclass
class Job:
    label: str
    pid: str
    fn: Callable[[], object]
    id: str = field(default_factory=new_id)
    status: str = "queued"        # queued | running | done | error
    error: str = ""
    queued_at: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0

    @property
    def seconds(self) -> int:
        end = self.finished or time.time()
        return int(end - (self.started or end))


class JobRunner:
    def __init__(self, sync: bool = False, keep: int = 30):
        self.sync = sync          # tests: run inline
        self.keep = keep
        self.jobs: list[Job] = []
        self.q: queue.Queue[Job] = queue.Queue()
        self.lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def submit(self, label: str, pid: str, fn: Callable[[], object]) -> Job:
        job = Job(label=label, pid=pid, fn=fn)
        with self.lock:
            self.jobs.append(job)
            self.jobs = self.jobs[-self.keep:]
        if self.sync:
            self._run(job)
        else:
            self._ensure_thread()
            self.q.put(job)
        return job

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="pstudio-jobs", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            self._run(self.q.get())

    def _run(self, job: Job) -> None:
        job.status, job.started = "running", time.time()
        try:
            job.fn()
            job.status = "done"
        except Exception as exc:  # noqa: BLE001 - every failure is shown on the page
            job.status, job.error = "error", str(exc) or exc.__class__.__name__
            log.error("job %s failed: %s", job.label, traceback.format_exc())
        job.finished = time.time()

    def for_project(self, pid: str) -> list[Job]:
        with self.lock:
            return [j for j in self.jobs if j.pid == pid]

    def active(self, pid: str) -> list[Job]:
        return [j for j in self.for_project(pid) if j.status in ("queued", "running")]
