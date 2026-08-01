"""Schema-limited OpenAI Responses API worker for blinded visual review.

The parent workflow invokes this process twice per structure: source-only
observation and source-vs-render comparison.  It receives only a blinded
bundle, reads the already-rendered local images, and returns the model's JSON
observation verbatim for the existing deterministic validator to assess.

This worker deliberately has no access to OCSR candidates, SMILES selection,
or release flags.  The caller rejects any response containing such authority.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def _error(code: str, message: str) -> None:
    print(json.dumps({"status": "FAILED", "error_code": code, "error_message": message}, ensure_ascii=False))


def _image_content(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    content: list[dict[str, Any]] = []
    for image in images:
        raw_path = image.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            continue
        path = Path(raw_path)
        if not path.is_file():
            raise ValueError(f"Blind-review image is unavailable: {path}")
        mime = mimetypes.guess_type(path.name)[0] or "image/png"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        content.append({"type": "input_image", "image_url": f"data:{mime};base64,{encoded}", "detail": "high"})
    return content


def _output_text(response: dict[str, Any]) -> str:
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
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object.")
        api_key = os.environ.get("CHEM_VISUAL_REVIEW_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if not api_key:
            _error("OPENAI_API_KEY_MISSING", "Set CHEM_VISUAL_REVIEW_OPENAI_API_KEY or OPENAI_API_KEY before enabling --openai-visual-reviewer.")
            return 2
        model = os.environ.get("CHEM_VISUAL_REVIEW_OPENAI_MODEL", "gpt-5.6-terra")
        base_url = (os.environ.get("CHEM_VISUAL_REVIEW_OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        prompt = (
            "You are an independent blinded chemical-figure visual reviewer. "
            "Follow the supplied instructions exactly. Return one JSON object only, without markdown. "
            "You must not generate, infer, copy, modify, select, or mention any SMILES, molecular graph, candidate identity, or release decision. "
            "Report only the requested visual observations and comparison checks.\n\n"
            + json.dumps(request, ensure_ascii=False)
        )
        content = [{"type": "input_text", "text": prompt}] + _image_content([item for item in request.get("images", []) if isinstance(item, dict)])
        body = json.dumps(
            {
                "model": model,
                "store": False,
                "input": [{"role": "user", "content": content}],
                "text": {"format": {"type": "json_object"}},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        remote = Request(
            f"{base_url}/responses",
            data=body,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(remote, timeout=int(os.environ.get("CHEM_VISUAL_REVIEW_HTTP_TIMEOUT", "150"))) as response:
            payload = json.loads(response.read().decode("utf-8"))
        result = json.loads(_output_text(payload))
        if not isinstance(result, dict):
            raise ValueError("Model output must be a JSON object.")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except HTTPError as exc:
        _error("OPENAI_HTTP_ERROR", f"OpenAI request failed with HTTP {exc.code}.")
    except URLError as exc:
        _error("OPENAI_NETWORK_ERROR", f"OpenAI request could not be completed: {exc.reason}")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        _error("OPENAI_VISUAL_REVIEWER_INVALID", str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
