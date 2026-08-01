# Multi-session structure review pipeline

This layer is additive. It consumes current extraction/OCSR/RDKit evidence and
does not replace the existing segmenter, candidate generator, state machine,
Reaction Graph, or formal AHO release gates.

## Fixed program order

```text
ProgramAuditEngine
  -> ReviewRouter
  -> MultiSessionCodexReviewer
  -> ProgramPostValidator
  -> ReleaseArbiter
```

`ReviewPipelineConfig.mode` defaults to `FAST_DELIVERY`.

- `FAST_DELIVERY` writes `reactions.direct.csv` immediately after program
  audit. It never starts a review session and always remains non-formal.
- `RISK_REVIEW` reviews all high-risk records and a deterministic configured
  fraction of low-risk records.
- `FORMAL_RELEASE` reviews every program-valid record. The formal CSV remains
  empty unless all existing formal gates and every required frozen review
  receipt pass.

Scene Planner, OpenAI scene analysis, and MinerU CUDA repair are disabled by
default and are not dependencies of this layer.

## Isolation model

The Python scheduler starts a separate top-level Codex process for each job.
It does not use subagents, resume, fork, or multiple structures in one
context. Production jobs live in the dedicated Reviewer workspace:

```text
F:\CV2\
  AGENTS.md
  blind_review_jobs/<record_id>/
    dispatch.json
    source_crop.png
    rdkit_backrender.png
    minimal_evidence.json
    output/chemical_review_payload.json
```

Every job inherits `F:\CV2\AGENTS.md`; its path and program-owned SHA-256 are
recorded in the main run's `dispatch_manifest.json`. The Codex payload has no
hash, calculated formula/exact mass, risk, program verdict, release field, or
SMILES field. The program wrapper calculates all hashes with
`chem_workflow.io`. CSV, bundle, manifest, and release state remain in the
main run directory and are never writable by Reviewer sessions.

`max_active_sessions` defaults to `auto`. The external scheduler takes the
minimum of remaining jobs, CPU-derived capacity, and any supplied user,
window, rate, or resource limit. There is no fixed concurrency of three.

## Validation and recovery

Before parallel launch, the scheduler requires a no-AI mock bundle canary, a
normal structure canary, and a CIP-bearing canary. Two identical
infrastructure failures stop new launches. Chemical/schema/hash failures are
isolated to `invalid_receipts/` and do not stop unrelated records.

Every completed payload is immediately schema-checked, program-wrapped,
hash-bound, chemically regressed, imported into the incremental bundle, and
atomically frozen. A current frozen receipt is reused without another review.

Initial review decisions are limited to `PASS`, `REJECT`, `REVIEW`, and
`CROP_INCOMPLETE`. An initial payload cannot select or write a repair. If a
meaningful chemical change is required, one new fresh session may select one
of at most two program-generated candidates, or `NONE`. Canonical SMILES
spelling changes with the same isomeric molecular graph do not trigger a
second review.

## CLI

Prepare FAST output and program receipts:

```powershell
chem-workflow review-pipeline `
  --records current_structure_records.json `
  --output-root runs/<run-id>/review
```

Prepare or execute formal review:

```powershell
chem-workflow review-pipeline `
  --records current_structure_records.json `
  --output-root runs/<run-id>/review `
  --mode FORMAL_RELEASE `
  --review-workspace-root F:\CV2 `
  --max-active-sessions auto `
  --user-session-limit 6 `
  --session-arg <fresh-session-executable> `
  --session-arg <argument-with-{job_dir}-or-{payload_path}>
```

When no `--session-arg` is supplied, RISK/FORMAL mode writes the queue and
returns `READY_FOR_EXTERNAL_TOP_LEVEL_SESSIONS` without pretending that review
ran.
