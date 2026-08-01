# Chem literature workflow project rules

This file adds project-specific structure-review rules to the workspace-level `AGENTS.md`. Read and obey both files.

Before development, real inference, repair, or export, read completely:

- `PROJECT_CONTEXT.md`;
- `config/schema_freeze.yaml`;
- `config/release_policy.yaml`.

Use only the fixed modules, CLI, public schemas, envelopes, checkpoints, fingerprints, and release policies under `src/chem_workflow` for formal workflow artifacts.

## Structure state machine

Use `$chem-structure-state-machine` for MolScribe reruns, program validation, bounded Generator recovery, Reviewer handoff, and state resumption.

- MolScribe is the only first-pass structure generator.
- Preserve RGB, GRAY, DENOISE, raw model outputs, crop hashes, source page/coordinates, runtime/config fingerprints, and model weight hashes.
- AI may not schedule stages, select a candidate by confidence/rank, or set
  release flags. The Universal Reviewer may adjudicate the five delegated
  semantic checks and may return either one repaired SMILES or structured
  source-locant/RDKit-atom CIP targets with `REPAIR`.
- The user-authorized AI Structure Generator exception permits one to three raw candidates only after a state-machine request caused by a genuine candidate failure, or after a Universal Reviewer `REJECT`. Every candidate must re-enter all program checks.
- Missing or `NOT_EVALUATED` source evidence alone is not permission to generate a structure. Recover evidence or leave the record unresolved.
- When missing evidence prevents a legal Generator or Reviewer request, run
  the source-only recovery planner against the current state machine and the
  original main/SI files. Recovery workers must not receive candidate SMILES,
  OCSR output, RDKit renders, prior decisions, repair history, or release
  state. Import only current request-hash/source-hash-bound receipts, rerun
  program validation, and then create a fresh independent Universal Reviewer
  request. Historical or migrated decisions are provenance only, never a
  current recovery or review receipt.
- Permit at most two local repairs and one full regeneration. The program owns these counters and transitions.
- Before Universal Review, run the objective StructureDelta and reaction
  atom-mapping validators when their source artifacts apply. Pass only raw
  calculated facts to the Reviewer; the canonical request's program verdicts
  must be removed by v3 preflight before dispatch.
- Save and enforce the twelve field gates emitted by the state machine. A
  Reviewer `PASS` cannot override an objective field `FAIL`.
- Resolve literal SMILES `@`/`@@` only by the pinned RDKit CIP executor from a
  source-supported atom-index plus R/S target; AI may identify evidence but may
  not encode the tag directly.
- Emit a stereo-evidence record for every validated structure, even when
  connectivity is not released. For multi-center claims, compare each source
  locant against a unique RDKit atom index; an aggregate R/S set is not proof.
- New Reviewer receipts use response v3. A stereo-only repair must use
  `repair_mode=STEREO_CIP_TARGETS`, `repaired_smiles=null`, and exact
  `{source_locant, atom_index, descriptor, evidence_refs}` entries.

## Autonomous paper-extraction orchestration

Treat a request such as “use `$chem-structure-state-machine` to extract this paper,” “run the complete workflow,” or “finish autonomously” as an instruction to execute every safe, reachable stage of the fixed program without asking the user to relay intermediate files.

- Discover unambiguous inputs, existing compatible artifacts, model paths, and output locations from the user-scoped paper directory before asking questions.
- Run document intake, semantic evidence collection, Crop QC, MolScribe, program validation, Generator recovery, independent review, retry loops, and the user-requested permitted delivery through the project CLI and public artifacts.
- Continue automatically across ordinary `PASS`, `REPAIR`, `REJECT`, and evidence-recovery transitions. Do not pause merely because a Reviewer request or receipt must cross an agent boundary.
- For plain “extract this paper” requests, produce the fullest evidence-bound non-formal delivery permitted by the existing `CODEX_DIRECT_DELIVERY` authorization, with `formal_release=false`, unless the user explicitly requests a different valid target. Do not silently enter the formal Reaction Graph/AHO CSV route.
- Ask the user only for a genuine authority, source-identity, inaccessible-file, unavailable-model, external-permission, or irreducible evidence decision that cannot be resolved from scoped inputs.
- Finish only after every in-scope record has either reached its permitted terminal output or carries an explicit unresolved/manual-review state and evidence reason.

For ordinary whole-paper extraction, enumerate the complete Crop-QC-approved
segment population once and run one unified `ocsr-candidates` task. Use
`--smoke-segment` inside that task so the smoke candidate remains in the same
artifact and the same per-segment checkpoint store. Do not run Scheme-specific
OCSR batches and then recompute a combined batch.

- Resume an interrupted unified OCSR task with the same run ID only when the
  source, configuration, crop hashes, and model weight hashes remain unchanged.
- Verify exact OCSR target coverage before downstream work.
- Run arbitration, RDKit, visual review, stereo, identity, and the state machine
  once over the unified population.
- Use persistent batch workers and bounded startup/inference timeouts for
  MolScribe and OCR. Preserve explicit worker-failure evidence instead of
  waiting indefinitely.
- Record stage elapsed time, target counts, checkpoint hits, model invocations,
  and worker restarts.

Before dispatching AI work, enforce the emitted request contract:

- Source Evidence Recovery requests may contain only structure/segment IDs,
  missing evidence categories, and hash-bound original sources. Require
  `FOUND`, `SOURCE_CONFLICT`, `NOT_FOUND`, or `SOURCE_UNREADABLE` per category
  with exact source locations. Preserve conflicts and unresolved results as
  blockers.
- Generator requests require a real program `FAIL` or `CONFLICT`, a
  hash-matching source crop, retained MolScribe raw outputs/errors, typed
  semantic context, and either a unique printed compound label or a
  hash-bound `EVENT_ROLE_COORDINATE`/`FIGURE_OBJECT_COORDINATE` identity.
  `NOT_EVALUATED` routes to evidence recovery or an unresolved state, never
  generation.
- Universal Reviewer requests require no program-owned `FAIL/CONFLICT`, a
  hash-matching source crop and RDKit render, a non-empty candidate SMILES, and
  the same label-or-source-identity binding. A missing printed number is
  `LABEL_NOT_APPLICABLE`, not missing evidence, when the structure object or
  event/role identity is unique. Raw OCR tokens such as `Me`, `Ph`, or `OMe`
  must never be promoted to compound labels. Formula/HRMS,
  name/scaffold/substitution, protecting-group lifecycle, stereochemistry, and
  cross-page identity are delegated to the Reviewer. `PASS` and
  `NOT_APPLICABLE` satisfy an individual delegated gate; `FAIL` and
  `INSUFFICIENT_EVIDENCE` block it.
- Never submit an incomplete request. Rerun the current state machine after
  recovering evidence; preserve its explicit blocker if recovery is impossible.
- Before dispatch, run `reviewer-request-preflight` over the complete canonical
  request directory. Use only `DISPATCH_READY` requests from its
  canonical-to-dispatch hash manifest and only its ASCII-safe evidence paths.
- The v3 dispatch request must not contain `program_preflight_checks`,
  objective PASS/FAIL conclusions, mismatch codes, or repair/selection
  history. It may contain only the original evidence and raw objective
  structure/mapping facts.

For independent review, automatically use fresh-context subagents when the runtime exposes them. This project instruction explicitly requests that delegation for the autonomous extraction cases above; do not require a separate per-request handoff confirmation.

- Create each Reviewer worker with no inherited conversation (`fork_turns="none"` or the runtime equivalent).
- Give a worker exactly one blinded dispatch request path, the
  `$chem-universal-structure-reviewer` instruction or the main Skill's embedded
  Reviewer contract, and the required receipt output location. Do not pass a
  summary of the parent task.
- Use a sliding window over the available worker capacity: refill a slot as
  soon as its worker finishes. Keep the orchestrator active and never place
  multiple structures in one Reviewer context.
- Validate receipt files through the program contract and canonical request hash. Do not trust a worker's chat summary as the receipt.
- Reviewer requests must recursively exclude candidate origin,
  model/checkpoint metadata, raw model output, candidate selection/ranking,
  confidence, prior review results, repair history, release state, and general
  context-bundle paths. Regenerate a contaminated request before dispatch.
- Combine isolated worker receipts only with
  `chem-workflow reviewer-receipt-bundle` against the dispatch request
  directory; do not concatenate or hand-edit receipts.
- Never use a full-history fork or the orchestrator itself as the independent Reviewer.
- If isolated workers are unavailable, record `INDEPENDENT_REVIEW_UNAVAILABLE` and continue every other safe stage before reporting the blocker.

## Independent Universal Reviewer

Use `$chem-universal-structure-reviewer` for every program-valid final candidate, regardless of whether the candidate came from MolScribe, the Generator, a template, or an allowed local repair.

- The orchestrator must not perform the independent Universal Review in its own conversation context.
- Start the Reviewer in a fresh task or agent with no inherited conversation whenever that capability is available. Pass only the blinded request package and explicitly referenced files.
- Do not disclose candidate origin, Generator reasoning, confidence, ranking, retry history, prior opinions, or release state.
- The Reviewer may return only `PASS`, `REPAIR`, `REJECT`, or `INSUFFICIENT_EVIDENCE` and must fill all ten audit dimensions.
- With `REPAIR`, the Reviewer must return either one bounded
  `SMILES_CANDIDATE` or exact `STEREO_CIP_TARGETS`. The latter must be
  materialized by the pinned RDKit executor; the Reviewer may not write
  literal `@`/`@@`. Import the materialized candidate through
  `local-repair-candidate-import`, then rerun resolver, RDKit, back-render,
  stereo/CIP, identity, and a fresh Universal Review.
- Import only receipts whose response contract, structure ID, canonical request hash, audit table, and decision vocabulary validate.
- If fresh-context review is unavailable, record `INDEPENDENT_REVIEW_UNAVAILABLE`; do not claim a blinded Universal Review.

## Authority and scope

- Skills are procedural adapters, not release authorities. The program decides state transitions and release eligibility.
- These structure-review skills do not change the `reaction-graph` CLI, Scope v2 entrance, AHO export contract, or CSV release rules.
- A state-machine `formal_release_eligible` value is not by itself Reaction Graph or CSV authorization.
- Do not write Generator or Reviewer output directly into Reaction Graph or formal CSV.
- Preserve existing dirty-worktree changes and unrelated user artifacts. Never use destructive reset or checkout operations.
