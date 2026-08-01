# Artifact routing and receipt rules

## Authority boundary

- The project CLI owns stage order, retry counters, state transitions, artifact envelopes, and release eligibility.
- MolScribe and the AI Generator produce candidates only.
- The Universal Reviewer returns a hash-bound opinion, delegated semantic
  adjudications, and optionally one repaired SMILES candidate with `REPAIR`.
- RDKit proves parseability and calculated properties, not correspondence to the source drawing.
- Missing textual or visual evidence is not a structure-generation trigger.

## Required public inputs

Use current, hash-compatible artifacts for:

- `crop_qc.json`;
- `ocsr_candidates.json`;
- `resolved_structures.json`;
- `validated_structures.json`;
- `visual_structure_review.json`;
- `stereo_evidence.json`;
- `structure_delta_validation.json`;
- `reaction_atom_mapping_validation.json`;
- confirmed structure identity evidence when available;
- candidate/paper evidence bundles when available.
- current `source_evidence_recovery.json` when a previous state-machine pass
  was blocked by missing typed source evidence.

Reject mixed document IDs, stale input hashes, mock artifacts, fixture artifacts, and historical checkpoints presented as current inference.

Use one unified OCSR artifact for the complete current Crop-QC-approved target
population. A bounded Scheme artifact is not a legal substitute for a
whole-paper artifact. When a smoke gate is desired, run it through
`ocsr-candidates --smoke-segment` inside the same run so its hash-compatible
segment checkpoint and final target remain part of the unified output.

## Generator request and response

Accept only `chem_workflow.ai_structure_generator_request/v1` requests emitted by the state machine.

Before dispatch, require a hash-matching source crop, either a unique printed
compound label or a hash-bound `EVENT_ROLE_COORDINATE` /
`FIGURE_OBJECT_COORDINATE` identity, retained MolScribe candidate/error
evidence, typed semantic context, and at least one objective program `FAIL` or
`CONFLICT`. `NOT_EVALUATED` is an evidence-recovery state and never a Generator
trigger. A source scheme that prints no compound number uses
`LABEL_NOT_APPLICABLE`; do not submit source recovery merely to invent one.

Return a response with:

```json
{
  "response_contract": "chem_workflow.ai_structure_generator_response/v1",
  "structure_id": "...",
  "request_sha256": "...",
  "smiles_candidates": ["..."],
  "core_scaffold": "...",
  "functional_groups": [],
  "substituents_and_positions": [],
  "stereo_claim": {},
  "expected_reaction_change": {},
  "uncertainties": []
}
```

Compute `request_sha256` with the project's canonical `chem_workflow.io.sha256_value(request)` implementation, not from path text or a pretty-printed file.

## Source Evidence Recovery request

When an `INSUFFICIENT_EVIDENCE` record lacks a unique label or typed semantic
facts, run `source-evidence-recovery-plan` against the current state-machine
artifact and the original main/SI files. Dispatch the resulting
`chem_workflow.ai_source_evidence_recovery_request/v1` without adding any
candidate structure or prior decision.

Use `source-evidence-recovery-contract.md` for the response. Bundle receipts
only with `source-evidence-recovery-receipt-bundle`; it validates the current
request hash, exact source file hashes, requested category set, source
locations, and the absence of SMILES/review/release content.

Rerun `structure-state-machine --source-evidence-recovery <bundle>`. Recovered
facts enrich the independent Reviewer evidence; they never set a program check
or release flag to PASS. A `SOURCE_CONFLICT` remains a field-level failure.
`NOT_FOUND` and `SOURCE_UNREADABLE` remain insufficient evidence. Historical
or migrated Codex decisions are not recovery receipts and do not count as a
current Universal Review.

## Universal Reviewer request

First preserve the canonical request emitted by the state machine. Run
`reviewer-request-preflight` to create a
`chem_workflow.ai_universal_structure_reviewer_dispatch_manifest/v1`. The
manifest binds the canonical request SHA-256 to an ASCII-safe dispatch request
SHA-256 and content-addressed copies of the source crop and RDKit render.

Pass only the fields explicitly present in the dispatch request, together with
its declared source crop and RDKit render. Do not supplement it from the
canonical request, dispatch manifest, orchestrator conversation, or other run
files.

The canonical request uses
`chem_workflow.ai_universal_structure_reviewer_request/v3`. Its
`program_preflight_checks` exist only so the program can block illegal
dispatch. Preflight must remove that field. The dispatch request supplies raw
`objective_facts` (computed structure features, extracted textual constraints,
atom mappings and bond-change facts) without PASS/FAIL conclusions or issue
codes.

Before dispatch, require a hash-matching source crop and RDKit render, a
non-empty candidate SMILES, either a unique printed compound label or a
hash-bound `EVENT_ROLE_COORDINATE` / `FIGURE_OBJECT_COORDINATE` identity, and
no program-owned `FAIL`/`CONFLICT`. Preserve delegated semantic states in the
blinded request.
The Reviewer must return all five semantic decisions. `PASS` and
`NOT_APPLICABLE` satisfy a delegated check; `FAIL` and
`INSUFFICIENT_EVIDENCE` block it.
The request is invalid when any nested field exposes model/checkpoint
metadata, raw output, candidate selection/ranking, confidence, prior review
results, repair history, release state, or an unsanitized general
context-bundle path. Regenerate such packages before dispatch.

## Autonomous Reviewer worker

Use an isolated subagent rather than a user-visible manual handoff. Use the
separate Reviewer Skill when installed; otherwise use
`embedded-universal-reviewer-contract.md` from this Skill. Create the worker
with no inherited conversation and give it a minimal task equivalent to:

```text
Use $chem-universal-structure-reviewer.
Review exactly one blinded dispatch request: <ASCII-safe absolute request path>.
Read only that request and files it explicitly declares.
Write the contract-valid receipt under: <absolute receipt directory>.
Return only the decision and receipt path.
```

Enforce these orchestration rules:

- use `fork_turns="none"` or the runtime's verified no-inheritance equivalent;
- assign one request to each fresh Reviewer context;
- never include a parent-task summary, Generator output, candidate origin, confidence, ranking, retry history, or release state;
- keep the main orchestrator active and use only spare worker capacity;
- maintain a sliding queue and start the next request as soon as one worker
  finishes; never wait for a whole wave before refilling capacity;
- import only the receipt file after schema and canonical request-hash validation;
- combine worker files only with `chem-workflow reviewer-receipt-bundle`,
  which rejects stale hashes, duplicate structure IDs, malformed audit
  entries, non-fresh isolation declarations, and release-authority claims;
- treat a missing receipt, contaminated-context refusal, or invalid receipt as an unresolved worker result, not as a review decision.

## Safe routing

- Genuine MolScribe candidate failure: Generator permitted.
- Program-valid candidate: independent Universal Reviewer required.
- Reviewer `REPAIR/SMILES_CANDIDATE`: accept exactly one `repaired_smiles` as
  a raw candidate and preserve the old candidate.
- Reviewer `REPAIR/STEREO_CIP_TARGETS`: require unique source locants, unique
  atom indices, R/S descriptors, and evidence refs; let the pinned RDKit
  executor generate `@/@@`. The Reviewer must not write literal stereo tags.
- For either repair, rerun `structure-state-machine` with `--rdkit-python`,
  import `LOCAL_REPAIR_REQUIRED` through `local-repair-candidate-import`, then
  rerun resolver, RDKit, back-render, stereo/CIP, identity, every check, and a
  fresh review.
- Reviewer `REJECT`: permit one new Generator batch, then rerun every check and review.
- Reviewer `INSUFFICIENT_EVIDENCE`: recover evidence or require manual review; do not generate from absence.
- Retry limit reached: `MANUAL_REVIEW_REQUIRED`.

Never import a receipt with a mismatched request hash, structure ID, response contract, decision vocabulary, or required audit table. A Reviewer PASS cannot override an objective field-level failure.
