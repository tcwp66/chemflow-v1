"""Pinned RDKit 2D renderer for the visual-review stage.

The process is deliberately narrow: it renders an already-selected canonical
SMILES and returns PNG bytes.  It never changes the molecular graph or makes a
release decision.
"""

from __future__ import annotations

import base64
import io
import json
import sys
from typing import Any

from rdkit import Chem, rdBase
from rdkit.Chem import Draw, rdDepictor


def render_structure(request: dict[str, Any]) -> dict[str, object]:
    smiles = request.get("canonical_smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        return {"status": "FAILED", "error_code": "CANONICAL_SMILES_MISSING", "error_message": "canonical_smiles must be a non-empty string."}
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception as exc:
        return {"status": "FAILED", "error_code": "RDKIT_PARSE_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]}
    if mol is None:
        return {"status": "FAILED", "error_code": "RDKIT_PARSE_FAILED", "error_message": "RDKit could not parse canonical_smiles."}
    try:
        rdDepictor.Compute2DCoords(mol)
        image = Draw.MolToImage(mol, size=(int(request.get("width", 900)), int(request.get("height", 650))), kekulize=True)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return {
            "status": "SUCCESS",
            "png_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
            "width": image.width,
            "height": image.height,
        }
    except Exception as exc:
        return {"status": "FAILED", "error_code": "RDKIT_RENDER_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]}


def main() -> int:
    try:
        request = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_JSON", "error_message": str(exc)}))
        return 0
    if not isinstance(request, dict) or request.get("operation") != "render_structure":
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_REQUEST", "error_message": "operation must be render_structure."}))
        return 0
    response = render_structure(request)
    response["rdkit_version"] = rdBase.rdkitVersion
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
