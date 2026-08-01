"""Emit a pre-audited, geometry-only Figure scene plan.

This adapter is for a hash-bound Codex direct-delivery audit when a remote
scene-planning endpoint is intentionally unavailable.  It accepts the same
stdin contract as the normal scene planner, selects a plan only by Figure ID,
and never returns labels, structures, reaction roles, or release fields.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plans", type=Path, required=True)
    args = parser.parse_args()
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        figure = request.get("figure") if isinstance(request, dict) else None
        figure_id = figure.get("figure_id") if isinstance(figure, dict) else None
        plans = json.loads(args.plans.read_text(encoding="utf-8"))
        plan = plans.get(str(figure_id)) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            raise ValueError("no geometry-only plan exists for this Figure ID")
        if set(plan) != {"template_regions", "instance_regions", "excluded_regions"}:
            raise ValueError("stored plan does not match the geometry-only scene-plan contract")
        response = {
            "status": "SUCCESS",
            "planner_model": "Codex GPT-5.6 visual geometry audit",
            "prompt_version": "codex-direct-geometry-plan-v1",
            "plan": plan,
        }
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        response = {"status": "FAILED", "error_code": "STATIC_SCENE_PLAN_INVALID", "error_message": str(exc)}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8"))
    return 0 if response["status"] == "SUCCESS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
