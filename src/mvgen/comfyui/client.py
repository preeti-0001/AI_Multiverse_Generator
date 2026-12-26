"""ComfyUI HTTP client: upload inputs, submit an API-format workflow, wait, download outputs.

Polls /history instead of holding a websocket open, so a ComfyUI crash or restart
shows up as a connection error that we can wait out and recover from.

`run_many` keeps a few jobs queued in ComfyUI, so the GPU starts the next job the
moment one ends instead of waiting for us to poll, download and submit.
"""
from __future__ import annotations

import logging
import time
import uuid
from collections import deque
from collections.abc import Hashable, Iterable, Iterator
from pathlib import Path

import requests

from ..config import ComfyUIConfig

log = logging.getLogger(__name__)


class ComfyError(RuntimeError):
    pass


class ComfyUnavailable(ComfyError):
    pass


class ComfyClient:
    def __init__(self, cfg: ComfyUIConfig, session: requests.Session | None = None):
        self.cfg = cfg
        self.http = session or requests.Session()
        self.client_id = uuid.uuid4().hex
        self._uploaded: dict[str, str] = {}

    @property
    def _url(self) -> str:
        return self.cfg.base_url.rstrip("/")

    # ---- server state ----------------------------------------------------
    def health(self) -> dict:
        try:
            r = self.http.get(f"{self._url}/system_stats", timeout=10)
            r.raise_for_status()
            return r.json()
        except requests.RequestException as exc:
            raise ComfyUnavailable(f"ComfyUI not reachable at {self._url}: {exc}") from exc

    def wait_until_up(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            try:
                self.health()
                return
            except ComfyUnavailable:
                if time.monotonic() > deadline:
                    raise
                time.sleep(min(5.0, max(self.cfg.poll_seconds, 0.01)))

    def object_info(self) -> dict:
        r = self.http.get(f"{self._url}/object_info", timeout=30)
        r.raise_for_status()
        return r.json()

    def list_models(self, folder: str) -> list[str] | None:
        """Files ComfyUI sees in models/<folder>, or None if this ComfyUI can't list them."""
        try:
            r = self.http.get(f"{self._url}/models/{folder}", timeout=10)
        except requests.RequestException:
            return None
        if r.status_code >= 400:
            return None
        data = r.json()
        return [str(x) for x in data] if isinstance(data, list) else None

    def free(self) -> None:
        try:
            self.http.post(f"{self._url}/free", json={"unload_models": True, "free_memory": True}, timeout=10)
        except requests.RequestException:
            pass

    # ---- files -------------------------------------------------------------
    def upload_image(self, path: Path, name: str | None = None) -> str:
        """Upload to ComfyUI's input folder. Returns the name to use in LoadImage.
        A name is uploaded once per session (callers put the content hash in the name)."""
        name = name or path.name
        if name in self._uploaded:
            return self._uploaded[name]
        with path.open("rb") as fh:
            r = self.http.post(
                f"{self._url}/upload/image",
                files={"image": (name, fh, "image/png")},
                data={"overwrite": "true", "type": "input"},
                timeout=60,
            )
        if r.status_code >= 400:
            raise ComfyError(f"upload of {path.name} failed: {r.status_code} {r.text[:300]}")
        data = r.json()
        sub = data.get("subfolder") or ""
        self._uploaded[name] = f"{sub}/{data['name']}" if sub else data["name"]
        return self._uploaded[name]

    def download(self, ref: dict, dest: Path) -> Path:
        r = self.http.get(
            f"{self._url}/view",
            params={"filename": ref["filename"], "subfolder": ref.get("subfolder", ""), "type": ref.get("type", "output")},
            timeout=120,
        )
        r.raise_for_status()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_bytes(r.content)
        tmp.replace(dest)
        return dest

    # ---- jobs ---------------------------------------------------------------
    def submit(self, workflow: dict) -> str:
        try:
            r = self.http.post(
                f"{self._url}/prompt", json={"prompt": workflow, "client_id": self.client_id}, timeout=30
            )
        except requests.RequestException as exc:
            raise ComfyUnavailable(f"could not submit to ComfyUI: {exc}") from exc
        if r.status_code >= 400:
            raise ComfyError(f"ComfyUI rejected the workflow: {_describe_rejection(r)}")
        return r.json()["prompt_id"]

    def wait(self, prompt_id: str, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            try:
                r = self.http.get(f"{self._url}/history/{prompt_id}", timeout=30)
                r.raise_for_status()
                entry = r.json().get(prompt_id)
            except requests.RequestException as exc:
                raise ComfyUnavailable(f"lost contact with ComfyUI while waiting: {exc}") from exc
            if entry:
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    raise ComfyError(f"workflow failed: {_describe_error(status)}")
                if status.get("completed", True):
                    return entry
            if time.monotonic() > deadline:
                self.drop(prompt_id)
                raise ComfyError(f"job {prompt_id} timed out after {timeout:.0f}s")
            time.sleep(self.cfg.poll_seconds)

    def cancel(self, prompt_ids: list[str]) -> None:
        """Drop queued jobs we no longer want."""
        if prompt_ids:
            try:
                self.http.post(f"{self._url}/queue", json={"delete": prompt_ids}, timeout=10)
            except requests.RequestException:
                pass

    def interrupt(self, prompt_id: str | None = None) -> None:
        """Stop the running job. With a prompt_id, ComfyUI stops it only if that job is the one running."""
        try:
            body = {"prompt_id": prompt_id} if prompt_id else None
            self.http.post(f"{self._url}/interrupt", json=body, timeout=10)
        except requests.RequestException:
            pass

    def drop(self, prompt_id: str) -> None:
        """Stop one job of ours, whether it is running or still queued, without touching any other job."""
        try:
            r = self.http.get(f"{self._url}/queue", timeout=10)
            r.raise_for_status()
            running = {q[1] for q in r.json().get("queue_running", [])}
        except (requests.RequestException, ValueError, LookupError, TypeError):
            running = set()  # unknown: only remove it from the queue, never interrupt blindly
        if prompt_id in running:
            self.interrupt(prompt_id)
        else:
            self.cancel([prompt_id])

    def run(self, workflow: dict, timeout: float) -> list[dict]:
        """Submit and wait, resubmitting after a crash. Returns output file refs."""
        attempts = self.cfg.job_retries + 1
        last: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                prompt_id = self.submit(workflow)
                entry = self.wait(prompt_id, timeout)
                return output_refs(entry)
            except ComfyUnavailable as exc:
                last = exc
                log.warning("ComfyUI unavailable (attempt %s/%s): %s", attempt, attempts, exc)
                if attempt < attempts:
                    self.wait_until_up(self.cfg.restart_wait)
            except ComfyError as exc:
                last = exc
                # Out-of-memory and similar runtime errors may pass on a retry after freeing memory.
                log.warning("ComfyUI job failed (attempt %s/%s): %s", attempt, attempts, exc)
                if "rejected the workflow" in str(exc) or attempt == attempts:
                    break
                self.free()
        raise last if last else ComfyError("job failed")


    def run_many(self, jobs: Iterable[tuple[Hashable, dict]], timeout: float, ahead: int = 3
                 ) -> Iterator[tuple[Hashable, list[dict]]]:
        """Run (key, workflow) jobs with up to `ahead` queued in ComfyUI; yields (key, refs) in order.
        A failed job is retried on its own with `run`; queued jobs are dropped if the caller stops."""
        source = iter(jobs)
        pending: deque[tuple[Hashable, dict, str]] = deque()

        def fill() -> None:
            while len(pending) < max(1, ahead):
                try:
                    key, graph = next(source)
                except StopIteration:
                    return
                pending.append((key, graph, self.submit(graph)))

        try:
            fill()
            while pending:
                key, graph, prompt_id = pending.popleft()
                try:
                    refs = output_refs(self.wait(prompt_id, timeout))
                except ComfyUnavailable:
                    raise
                except ComfyError as exc:
                    log.warning("queued job failed, retrying alone: %s", exc)
                    self.cancel([p for _, _, p in pending])
                    retry = [(k, g) for k, g, _ in pending]
                    pending.clear()
                    refs = self.run(graph, timeout)
                    source = iter([*retry, *source])
                fill()
                yield key, refs
        finally:
            self.cancel([p for _, _, p in pending])


def output_refs(entry: dict) -> list[dict]:
    """Every saved file in a history entry, from any output node and any output key."""
    refs = []
    for node_out in entry.get("outputs", {}).values():
        for value in node_out.values():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict) and "filename" in item and item.get("type", "output") == "output":
                        refs.append(item)
    return sorted(refs, key=lambda r: (r.get("subfolder", ""), r["filename"]))


def _describe_rejection(r: requests.Response) -> str:
    try:
        data = r.json()
    except ValueError:
        return f"{r.status_code} {r.text[:300]}"
    parts = [str(data.get("error", {}).get("message", ""))]
    for node_id, info in (data.get("node_errors") or {}).items():
        for err in info.get("errors", []):
            parts.append(f"node {node_id} ({info.get('class_type')}): {err.get('message')} {err.get('details', '')}")
    return "; ".join(p for p in parts if p)


def _describe_error(status: dict) -> str:
    for kind, data in status.get("messages", []):
        if kind == "execution_error":
            return f"{data.get('node_type')}: {data.get('exception_message', '').strip()}"
    return "unknown error"
