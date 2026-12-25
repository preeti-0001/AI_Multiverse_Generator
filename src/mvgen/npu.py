"""Find an NPU and pick the LLM backend: Lemonade on the NPU when it can be used, else Ollama.

Nothing here can stop the app: every check that fails (no NPU, unsupported NPU, Lemonade not
running, no NPU model installed) quietly falls back to Ollama and logs why.

Lemonade's NPU models need an XDNA 2 NPU (Ryzen AI 300 / Strix, Krackan, Strix Halo).
XDNA 1 NPUs (Ryzen 7040/8040, Phoenix / Hawk Point) and Intel NPUs are found and reported,
but story writing stays on Ollama there.
"""
from __future__ import annotations

import functools
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import requests

from .config import Settings
from .llm.lemonade import LemonadeClient, is_npu_model
from .llm.ollama import LLMError, OllamaClient, ReplyCache

log = logging.getLogger(__name__)

# (vendor id, device id) -> (generation, name). Ids as the amdxdna / intel_vpu drivers list them.
KNOWN_NPUS: dict[tuple[str, str], tuple[str, str]] = {
    ("1022", "1502"): ("xdna1", "AMD XDNA NPU (Ryzen 7040/8040, Phoenix/Hawk Point)"),
    ("1022", "17f0"): ("xdna2", "AMD XDNA 2 NPU (Ryzen AI 300/Max, Strix/Krackan/Strix Halo)"),
    ("8086", "7d1d"): ("intel", "Intel NPU (Meteor Lake)"),
    ("8086", "ad1d"): ("intel", "Intel NPU (Arrow Lake)"),
    ("8086", "643e"): ("intel", "Intel NPU (Lunar Lake)"),
}
LEMONADE_NPU_GENERATIONS = {"xdna2"}


@dataclass(frozen=True)
class NpuDevice:
    generation: str
    name: str

    @property
    def lemonade_supported(self) -> bool:
        return self.generation in LEMONADE_NPU_GENERATIONS


def _pci_ids_windows() -> list[tuple[str, str]]:
    import winreg

    ids = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\PCI") as key:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(key, i)
            except OSError:
                break
            i += 1
            parts = dict(p.split("_", 1) for p in name.upper().split("&") if "_" in p)
            if "VEN" in parts and "DEV" in parts:
                ids.append((parts["VEN"].lower(), parts["DEV"].lower()))
    return ids


def _pci_ids_linux() -> list[tuple[str, str]]:
    ids = []
    for dev in Path("/sys/class/accel").glob("accel*/device"):
        try:
            ven = (dev / "vendor").read_text().strip().lower().removeprefix("0x")
            did = (dev / "device").read_text().strip().lower().removeprefix("0x")
        except OSError:
            continue
        ids.append((ven, did))
    return ids


def match_npu(pci_ids: list[tuple[str, str]]) -> NpuDevice | None:
    found = [NpuDevice(*KNOWN_NPUS[i]) for i in pci_ids if i in KNOWN_NPUS]
    found.sort(key=lambda d: not d.lemonade_supported)  # a usable one first
    return found[0] if found else None


@functools.lru_cache(maxsize=1)
def detect_npu() -> NpuDevice | None:
    """The machine's NPU, or None. Never raises."""
    try:
        if sys.platform == "win32":
            return match_npu(_pci_ids_windows())
        if sys.platform.startswith("linux"):
            return match_npu(_pci_ids_linux())
    except Exception as exc:  # detection must never break the app
        log.debug("NPU detection failed: %s", exc)
    return None


def _find_lemonade(settings: Settings, session: requests.Session, cache: ReplyCache | None) -> tuple[LemonadeClient | None, str]:
    npu = settings.npu
    tried = []
    for url in npu.server_urls:
        client = LemonadeClient(settings.llm, npu, url, npu.model, session=session, cache=cache)
        try:
            models = client.list_models(timeout=npu.probe_timeout)
        except LLMError:
            tried.append(url)
            continue
        if npu.model:
            if any(m.get("id") == npu.model for m in models):
                return client, f"Lemonade at {url}, model {npu.model}"
            return None, f"Lemonade at {url} has no model '{npu.model}' (npu.model); pull it in Lemonade"
        npu_models = [m.get("id", "") for m in models if is_npu_model(m)]
        if npu_models:
            client._model = npu_models[0]
            return client, f"Lemonade at {url}, model {npu_models[0]}"
        return None, f"Lemonade at {url} lists no NPU models; pull one (an NPU or Hybrid model) in Lemonade"
    return None, f"Lemonade Server not running (tried {', '.join(tried) or 'no URLs'})"


def choose_llm(settings: Settings, cache: ReplyCache | None = None,
               session: requests.Session | None = None) -> tuple[OllamaClient, str]:
    """The LLM client to use, and one line saying why."""
    ollama = OllamaClient(settings.llm, session=session, cache=cache)
    mode = settings.npu.enabled
    if mode is False:
        return ollama, "Ollama (npu.enabled is false)"
    if mode == "auto":
        dev = detect_npu()
        if dev is None:
            return ollama, "Ollama (no NPU found)"
        if not dev.lemonade_supported:
            return ollama, f"Ollama ({dev.name} found, but Lemonade's NPU models need an XDNA 2 NPU)"
    client, why = _find_lemonade(settings, session or requests.Session(), cache)
    if client is not None:
        return client, f"NPU: {why}"
    if mode is True:
        log.warning("npu.enabled is true but the NPU backend is unavailable: %s; using Ollama", why)
    return ollama, f"Ollama ({why})"
