# Reviewer and crop operator guardrails

Run `scripts/reviewer_crop_operator_preflight.py` before OCSR dispatch and
again before independent review.

The preflight has two independent purposes:

1. Prove that the reviewer path is real. A deterministic connectivity audit,
   an RDKit render, or a queue entry is not a Codex reviewer receipt.
2. Reject stale or contradictory crop release state. In particular, an outer
   `CROP_PASS` cannot hide an inner `RECROP_REQUIRED`, insufficient margin,
   low-resolution evidence, contamination, clipping, or a rectangular
   scene-plan crop.

Example:

```powershell
D:\ai4s\rdkit-demo-env\python.exe -X utf8 `
  D:\ai4s\数据提取\chem-literature-workflow\scripts\reviewer_crop_operator_preflight.py `
  --project-root D:\ai4s\数据提取\chem-literature-workflow `
  --reviewer-transport CODEX_APP_TOP_LEVEL_TASKS `
  --structure-segments <structure_segments.json> `
  --crop-qc <crop_qc.json> `
  --ocsr-candidates <ocsr_candidates.json> `
  --manual-crop-reviews <manual_crop_reviews.json> `
  --visual-review <visual_structure_review.json>
```

`status=BLOCKED` is a hard stop. Preserve the JSON report in the run directory,
repair the reported issue, and generate a fresh downstream artifact chain.

Reviewer transport is capability-based. `CODEX_APP_TOP_LEVEL_TASKS` does not
require a CLI or a fixed review-workspace path. Use `CLI_LAUNCHER` only when
the run is intentionally launched by a CLI, and use `--review-workspace-root`
only when that selected transport has a dedicated workspace. Never infer
reviewer unavailability from one missing executable or directory when another
independent transport is available.

For a crop failure, rerender from the declared source PDF. If the unified OCSR
artifact performed that rerender, pass it to the preflight and require
`OCSR_INPUT_ACCEPTED`, `OCSR_INPUT_READY`, a hash-matched selected image, and
final quality `SUITABLE` with no flags. Use that exact high-resolution image
for source recovery, Reviewer dispatch, and delivery screenshots. Do not
resize a damaged crop or manually trim a rectangular screenshot.

An `OCSR_INPUT_REVIEW_REQUIRED` image is accepted by this operator preflight
only when its exact `(segment_id, source_crop_sha256)` has a manual crop-review
receipt with `decision=PASS`; the final quality must still be `SUITABLE` with
no flags. This receipt is not a Universal Reviewer receipt and grants no
release authority.

For a reviewer failure, first fix the executable launcher or isolated review
workspace. Do not replace the missing independent review with a programmatic
audit, and do not relabel `REVIEWER_NOT_CONFIGURED` as a pass.
