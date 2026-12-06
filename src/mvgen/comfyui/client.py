"""ComfyUI HTTP client: upload inputs, submit an API-format workflow, wait, download outputs.

Polls /history instead of holding a websocket open, so a ComfyUI crash or restart
shows up as a connection error that we can wait out and recover from.
"""
from __future__ import annotations

import logging
import time
import uuid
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

    def free(self) -> None:
        try:
            self.http.post(f"{self._url}/free", json={"unload_models": True, "free_memory": True}, timeout=10)
        except requests.RequestException:
            pass

    # ---- files -------------------------------------------------------------
    def upload_image(self, path: Path, name: str | None = None) -> str:
        """Upload to ComfyUI's input folder. Returns the name to use in LoadImage."""
        name = name or path.name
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
        return f"{sub}/{data['name']}" if sub else data["name"]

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
                self.interrupt()
                raise ComfyError(f"job {prompt_id} timed out after {timeout:.0f}s")
            time.sleep(self.cfg.poll_seconds)

    def interrupt(self) -> None:
        try:
            self.http.post(f"{self._url}/interrupt", timeout=10)
        except requests.RequestException:
            pass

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
