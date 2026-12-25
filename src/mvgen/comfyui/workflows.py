"""API-format workflow templates with a sidecar mapping of logical inputs.

workflows/<category>/<name>.json         exported with "Save (API Format)"
workflows/<category>/<name>.inputs.yaml  logical name -> node title + input name

Mapping by node title (set in ComfyUI via right-click > Title) means a
re-exported workflow with renumbered nodes keeps working.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class WorkflowError(RuntimeError):
    pass


@dataclass
class Workflow:
    name: str
    path: Path
    graph: dict[str, Any]
    inputs: dict[str, dict[str, str]]
    required: list[str]
    _digest: str | None = field(default=None, repr=False, compare=False)

    def digest(self) -> str:
        if self._digest is None:
            h = hashlib.sha256(self.path.read_bytes())
            h.update(self.path.with_suffix(".inputs.yaml").read_bytes())
            self._digest = h.hexdigest()
        return self._digest

    def _node_by_title(self, title: str) -> tuple[str, dict]:
        matches = [(k, v) for k, v in self.graph.items() if v.get("_meta", {}).get("title") == title]
        if not matches:
            raise WorkflowError(f"{self.name}: no node titled '{title}'")
        if len(matches) > 1:
            raise WorkflowError(f"{self.name}: more than one node titled '{title}'")
        return matches[0]

    def check(self) -> None:
        for logical, target in self.inputs.items():
            _, node = self._node_by_title(target["node"])
            if target["input"] not in node.get("inputs", {}):
                raise WorkflowError(
                    f"{self.name}: node '{target['node']}' has no input '{target['input']}' (for {logical})"
                )

    def build(self, **values: Any) -> dict[str, Any]:
        missing = [r for r in self.required if r not in values]
        if missing:
            raise WorkflowError(f"{self.name}: missing inputs {missing}")
        unknown = [k for k in values if k not in self.inputs]
        if unknown:
            raise WorkflowError(f"{self.name}: unknown inputs {unknown}; known: {sorted(self.inputs)}")
        graph = copy.deepcopy(self.graph)
        for logical, value in values.items():
            target = self.inputs[logical]
            node_id, _ = self._node_by_title(target["node"])
            graph[node_id]["inputs"][target["input"]] = value
        return graph

    def class_types(self) -> set[str]:
        return {n["class_type"] for n in self.graph.values()}


class WorkflowLibrary:
    def __init__(self, folder: Path):
        self.folder = folder
        self._cache: dict[str, tuple[tuple, Workflow]] = {}

    def find(self, name: str) -> Path:
        hits = sorted(self.folder.rglob(f"{name}.json"))
        if not hits:
            raise WorkflowError(f"workflow '{name}' not found under {self.folder}")
        return hits[0]

    def load(self, name: str) -> Workflow:
        """Parsed once; loaded again only when the JSON or its sidecar changes on disk."""
        path = self.find(name)
        sidecar = path.with_suffix(".inputs.yaml")
        if not sidecar.exists():
            raise WorkflowError(f"{path.name} has no {sidecar.name}")
        stamp = (str(path), path.stat().st_mtime_ns, sidecar.stat().st_mtime_ns)
        hit = self._cache.get(name)
        if hit and hit[0] == stamp:
            return hit[1]
        wf = self._load(name, path, sidecar)
        self._cache[name] = (stamp, wf)
        return wf

    def _load(self, name: str, path: Path, sidecar: Path) -> Workflow:
        graph = json.loads(path.read_text(encoding="utf-8"))
        if "nodes" in graph and "links" in graph:
            raise WorkflowError(
                f"{path.name} is in UI format. In ComfyUI use Workflow > Export (API) to save the API format."
            )
        spec = yaml.safe_load(sidecar.read_text(encoding="utf-8")) or {}
        wf = Workflow(
            name=name,
            path=path,
            graph=graph,
            inputs=spec.get("inputs", {}),
            required=spec.get("required", []),
        )
        wf.check()
        return wf
