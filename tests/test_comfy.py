import json
from pathlib import Path

import pytest
import requests

from mvgen.comfyui.client import ComfyClient, ComfyError, output_refs
from mvgen.comfyui.workflows import WorkflowError, WorkflowLibrary
from mvgen.config import ComfyUIConfig

REPO = Path(__file__).resolve().parents[1]


def test_workflows_load_and_build():
    lib = WorkflowLibrary(REPO / "workflows")
    wf = lib.load("image_to_video_wan22_5b")
    g = wf.build(positive="she turns", start_image="k.png", seed=5, frames=33)
    node = next(n for n in g.values() if n["class_type"] == "Wan22ImageToVideoLatent")
    assert node["inputs"]["length"] == 33
    assert node["inputs"]["start_image"] == ["7", 0]
    load = next(n for n in g.values() if n["class_type"] == "LoadImage")
    assert load["inputs"]["image"] == "k.png"
    with pytest.raises(WorkflowError):
        wf.build(positive="x", seed=1)  # start_image missing
    with pytest.raises(WorkflowError):
        wf.build(positive="x", seed=1, start_image="a", bogus=1)


def test_ui_format_is_refused(tmp_path):
    (tmp_path / "w.json").write_text(json.dumps({"nodes": [], "links": []}))
    (tmp_path / "w.inputs.yaml").write_text("inputs: {}\n")
    with pytest.raises(WorkflowError, match="API"):
        WorkflowLibrary(tmp_path).load("w")


def test_output_refs_collects_all_files():
    entry = {"outputs": {"7": {"images": [{"filename": "b.png", "subfolder": "", "type": "output"},
                                          {"filename": "t.png", "subfolder": "", "type": "temp"}]},
                         "9": {"gifs": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}}
    assert [r["filename"] for r in output_refs(entry)] == ["a.png", "b.png"]


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}
        self.text = json.dumps(self._data)

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class FlakySession:
    """First submit hits a dead server; after 'restart' the job succeeds."""

    def __init__(self):
        self.posts = 0
        self.up = False

    def post(self, url, json=None, **kw):
        if url.endswith("/prompt"):
            self.posts += 1
            if self.posts == 1:
                raise requests.ConnectionError("refused")
            return Resp(200, {"prompt_id": "p2"})
        return Resp(200, {})

    def get(self, url, **kw):
        if url.endswith("/system_stats"):
            return Resp(200, {})
        return Resp(200, {"p2": {"status": {"status_str": "success", "completed": True},
                                 "outputs": {"1": {"images": [{"filename": "x.png", "subfolder": "", "type": "output"}]}}}})


def test_run_recovers_after_crash():
    c = ComfyClient(ComfyUIConfig(poll_seconds=0.01, restart_wait=1, job_retries=1), session=FlakySession())
    assert c.run({}, timeout=5)[0]["filename"] == "x.png"


def test_rejected_workflow_reports_node_errors():
    class S:
        def post(self, url, **kw):
            return Resp(400, {"error": {"message": "Prompt outputs failed validation"},
                              "node_errors": {"1": {"class_type": "CheckpointLoaderSimple",
                                                    "errors": [{"message": "Value not in list", "details": "ckpt_name: x"}]}}})

    with pytest.raises(ComfyError, match="Value not in list"):
        ComfyClient(ComfyUIConfig(), session=S()).run({}, timeout=1)


def test_execution_error_is_reported():
    class S:
        def post(self, url, **kw):
            return Resp(200, {"prompt_id": "p"})

        def get(self, url, **kw):
            return Resp(200, {"p": {"status": {"status_str": "error", "completed": False, "messages": [
                ["execution_error", {"node_type": "KSampler", "exception_message": "CUDA out of memory"}]]}}})

    c = ComfyClient(ComfyUIConfig(poll_seconds=0.01, job_retries=0), session=S())
    with pytest.raises(ComfyError, match="CUDA out of memory"):
        c.run({}, timeout=1)


def test_check_reports_missing_nodes_and_models(settings):
    from mvgen.comfyui.check import check_comfy

    class C:
        def object_info(self):
            return {
                "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["juggernautXL.safetensors"]]}}},
                "UNETLoader": {"input": {"required": {"unet_name": ["COMBO", {"options": ["wan2.2_ti2v_5B_fp16.safetensors"]}]}}},
                **{k: {"input": {"required": {}}} for k in [
                    "CLIPTextEncode", "EmptyLatentImage", "KSampler", "VAEDecode", "SaveImage", "LoadImage",
                    "CLIPLoader", "VAELoader", "ModelSamplingSD3", "Wan22ImageToVideoLatent"]},
            }

    problems = check_comfy(settings, C(), WorkflowLibrary(REPO / "workflows"))
    assert any("IPAdapter" in p and "not installed" in p for p in problems)
    assert any("sd_xl_base_1.0.safetensors" in p for p in problems)
    assert not any("wan2.2_ti2v" in p for p in problems)
