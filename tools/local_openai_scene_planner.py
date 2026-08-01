"""Geometry-only OpenAI Responses worker for AI Figure scene planning.

It intentionally has no SMILES, OCSR candidate, reaction-role, or release
authority.  The workflow validates all returned Figure coordinates before it
materializes a crop.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def _error(code: str, message: str) -> None:
    print(json.dumps({"status": "FAILED", "error_code": code, "error_message": message}, ensure_ascii=False))


def _output_text(response: dict) -> str:
    direct = response.get("output_text")
    if isinstance(direct, str) and direct:
        return direct
    for item in response.get("output", []):
        if not isinstance(item, dict):
            continue
        for content in item.get("content", []):
            if isinstance(content, dict) and content.get("type") == "output_text" and isinstance(content.get("text"), str):
                return content["text"]
    raise ValueError("Responses API returned no output_text.")


def main() -> int:
    try:
        request = json.loads(sys.stdin.read())
        if not isinstance(request, dict) or request.get("operation") != "plan_figure_scene":
            raise ValueError("Request must be an operation=plan_figure_scene object.")
        figure = request.get("figure")
        if not isinstance(figure, dict) or not isinstance(figure.get("image_path"), str):
            raise ValueError("Scene-plan request requires figure.image_path.")
        image_path = Path(figure["image_path"])
        if not image_path.is_file():
            raise ValueError(f"Figure image is unavailable: {image_path}")
        api_key = os.environ.get("CHEM_SCENE_PLANNER_OPENAI_API_KEY") or os.environ.get("CHEM_VISUAL_REVIEW_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if not api_key:
            _error("OPENAI_API_KEY_MISSING", "Set CHEM_SCENE_PLANNER_OPENAI_API_KEY, CHEM_VISUAL_REVIEW_OPENAI_API_KEY, or OPENAI_API_KEY before enabling --openai-scene-planner.")
            return 2
        model = os.environ.get("CHEM_SCENE_PLANNER_OPENAI_MODEL", "gpt-5.6-terra")
        base_url = (os.environ.get("CHEM_SCENE_PLANNER_OPENAI_BASE_URL") or os.environ.get("CHEM_VISUAL_REVIEW_OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        mime = mimetypes.guess_type(image_path.name)[0] or "image/png"
        encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
        prompt = (
            "You are a bounded multimodal planner for chemical Figure crop geometry. "
            "Return one JSON object only. You have no authority to return chemical names, labels, SMILES, molecular graphs, reaction roles, candidate selections, or release decisions. "
            "Use only Figure-image coordinates, with x=0..image_width and y=0..image_height. "
            "Return exactly: {status:'SUCCESS', planner_model:string, prompt_version:string, plan:{template_regions:[{region_id,bbox,plan_confidence,markush_status}], instance_regions:[{region_id,card_bbox,structure_bbox,result_bbox,plan_confidence}], excluded_regions:[{region_id,bbox,reason}]}}. "
            "A template is a shared reaction depiction, while an instance is one repeated example card below/alongside it. "
            "If evidence is insufficient, return an empty list for that class rather than guessing.\n\n"
            + json.dumps(request, ensure_ascii=False)
        )
        body = json.dumps(
            {
                "model": model,
                "store": False,
                "input": [{"role": "user", "content": [{"type": "input_text", "text": prompt}, {"type": "input_image", "image_url": f"data:{mime};base64,{encoded}", "detail": "high"}]}],
                "text": {"format": {"type": "json_object"}},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        remote = Request(f"{base_url}/responses", data=body, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
        with urlopen(remote, timeout=int(os.environ.get("CHEM_SCENE_PLANNER_OPENAI_HTTP_TIMEOUT", "180"))) as response:
            payload = json.loads(response.read().decode("utf-8"))
        result = json.loads(_output_text(payload))
        if not isinstance(result, dict):
            raise ValueError("Responses API scene planner output was not a JSON object.")
        result.setdefault("status", "SUCCESS")
        result.setdefault("planner_model", model)
        result.setdefault("prompt_version", "ai-scene-plan-geometry-only-v1")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except HTTPError as exc:
        _error("OPENAI_HTTP_ERROR", f"OpenAI request failed with HTTP {exc.code}.")
    except URLError as exc:
        _error("OPENAI_NETWORK_ERROR", f"OpenAI request could not be completed: {exc.reason}")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        _error("OPENAI_SCENE_PLANNER_INVALID", str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
