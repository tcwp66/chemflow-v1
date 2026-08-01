---
name: chem-structure-state-machine
description: Autonomously extract one chemistry paper through the project ChemFlow pipeline with portable environment checks, MolScribe-first structure resolution, deterministic validation, source-only Codex evidence recovery, ASCII-safe Reviewer request preflight, bounded AI structure recovery, parallel fresh-context Universal Review, repair loops, and evidence-bound delivery. Use for end-to-end extraction, rerunning from OCSR, resuming a run, recovering missing labels or semantic evidence, importing review receipts, diagnosing review gates, or sharing the workflow with another Codex installation.
---

# Chem Structure State Machine

Operate the fixed program workflow. Treat AI output as evidence input only; never let the model schedule stages or set release flags.

## Default to autonomous completion

Interpret a plain request to extract one paper as an instruction to run every safe, reachable stage through an evidence-bound terminal result. Do not ask the user to copy Reviewer requests between tasks, approve ordinary retry transitions, locate files that are unambiguous within the supplied paper directory, or restate information already present in the paper.

Use the program's fixed scheduler and public artifacts. Autonomy changes who relays artifacts, not stage order, validation rules, retry limits, evidence requirements, or release authority.

For plain extraction, target the fullest permitted non-formal `CODEX_DIRECT_DELIVERY` output with `formal_release=false` when the active project authorization covers the paper. Do not enter Reaction Graph or formal AHO CSV unless the user explicitly requests that valid route and all independent gates permit it.

## Start safely

1. Run `scripts/check_environment.py` with `--project-root` when the project is
   not discoverable from the current directory. Stop on `BLOCKED`; do not
   improvise a legacy workflow. Require
   `structure_delta_validator_1_1_or_newer=true` and
   `accuracy_regression_smoke_pass=true`; an older runtime is not portable
   enough for this Skill.
2. Read the active project `AGENTS.md`, `PROJECT_CONTEXT.md`,
   `config/schema_freeze.yaml`, and `config/release_policy.yaml` completely.
3. Identify the exact paper, source PDF hash, current public artifacts, model
   executables, model weight hashes, and output directory.
4. Preserve a dirty worktree and existing runs. Create a new run ID for real
   inference.
5. Use only modules and CLI commands under `src/chem_workflow` for formal
   artifacts.

The Skill is portable, but the chemistry runtime, Python dependencies, and
model weights are external requirements. The environment checker must report
them explicitly instead of allowing a late partial run.

## Collect complete paper evidence

When starting from a PDF or paper directory, use the fixed project pipeline to create any missing document, semantic, evidence-index, reaction-scene, segmentation, and Crop-QC artifacts before structure resolution.

- Enumerate the intended records separately for schemes, scope examples, optimization tables, scale-up/derivatization events, and mechanistic or control experiments.
- Extract every supported condition field independently, including amounts, equivalents, catalyst loading, solvent volume, temperature, time, conversion, yield, dr, and ee. Missing one field must not suppress the others.
- Preserve the source wording as well as normalized fields and field-level provenance.
- Create one compact reviewed condition-observation manifest after reading the
  main article and SI. Do not write a paper-specific condition-enrichment
  script. Classify every reaction record, add optimization rows separately,
  and express every paper default, Figure/template condition, footnote subset,
  record override, and outcome as an explicit selector-bound observation.
- Run `condition-observations-import` to bind that manifest to the source PDF
  SHA-256 and each unchanged reaction-record SHA-256. Then run
  `condition-structure` to apply all selectors, materialize every supported
  field, preserve override history, retain main/SI disagreements, and produce
  separate optimization records.
- Use `PAPER_DEFAULT`, `FIGURE_TEMPLATE`, `RECORD_OVERRIDE`, or
  `OPTIMIZATION_ROW` as the observation layer. Use
  `applies_as_override=true` only when the source explicitly narrows or
  replaces an earlier condition. A footnote that applies to `3nb`, `3ob`, and
  `3pb` must list all three labels in one selector. Never encode such
  applicability in custom Python conditionals.
- Every populated observation must carry `value`, `EXPLICIT`, `CALCULATED`,
  `NOT_APPLICABLE`, or `PARTIAL_EVIDENCE`, the literal source excerpt, and a
  source reference. The compiler produces `INHERITED`, `NOT_FOUND`, and
  `SOURCE_CONFLICT`. Never create a catalyst/ligand SMILES from a name alone.
- Pass the resulting canonical artifact to `codex-direct-delivery` with
  `--condition-structuring`. The exporter must reject stale record hashes and
  may inject only `condition_details` and `result_details`; it must not replace
  structures, stereo, top-level results, or release flags.
- Emit a reaction row as soon as its nonformal reaction-event contract permits
  it. Missing condition fields add field statuses and warnings only; they do
  not suppress the row, trigger Structure Generator/Reviewer work, or delay
  the condition columns until structure release. Formal Graph/AHO gates remain
  unchanged.
- Export optimization-table entries as their own record class and condition
  table. Do not force them into substrate-scope reactions, and do not invent a
  missing table-entry label to make numbering consecutive.
- Read [condition-details-contract.md](references/condition-details-contract.md)
  before constructing the observation manifest, running the compiler, or
  exporting a condition CSV.
- Report coverage against each declared target population; do not use a scheme-only denominator as whole-paper coverage.
- Keep mechanistic/control experiments in their own record class unless the active schema explicitly routes them elsewhere.

## Run the structure path

Follow this order exactly:

1. Before segmentation, verify per-figure topology coverage rather than
   choosing an artifact by one document-level status. Preserve every
   hash-bound structure object and arrow/event participation supplied by the
   current public topology artifact, including useful `TOPOLOGY_PARTIAL`
   relations. For an unnumbered scheme, propagate `figure_object_id`,
   coordinates, and every `reaction_participation`; a shared intermediate may
   belong to several events and must not be forced into one arbitrary
   `reaction_id`.
2. Enumerate one complete, deduplicated set of every Crop-QC-approved structure crop across all eligible reaction and scope scenes. Record the expected segment IDs and count before inference.
3. Run one unified `ocsr-candidates` task and produce one complete `ocsr_candidates.json`. Use `--smoke-segment <segment-id>` to run a representative crop first inside that same task; on success the same loaded worker continues through the remaining crops. Do not create separate Scheme 1, Scheme 2, and combined OCSR artifacts for an ordinary paper extraction.
4. Preserve RGB, GRAY, DENOISE, raw model output, crop hash, source page, source coordinates, checkpoint path, and checkpoint SHA-256. On interruption, resume with the same run ID and unchanged inputs so hash-compatible per-segment checkpoints are reused.
5. Before downstream work, verify that the unified OCSR target set accounts for every expected Crop-QC-approved segment. Stop with an explicit coverage mismatch instead of combining bounded artifacts manually.
6. Run structure arbitration without legacy AI repair, then run the RDKit validator exactly once over the unified artifact.
7. Run the available program-owned RDKit and abbreviation checks exactly once.
   Then run `structure-delta-validate` over the selected candidates and
   `reaction-atom-mapping-validate` over the current reaction records. Preserve
   computed molecular formula, ring/chain/carbonyl features, aromatic
   attachment facts, scaffold fingerprint, atom mapping, bond changes,
   fragments, roles, and stereo lifecycle facts. Preserve the raw HRMS formula
   and adduct, normalize supported `[M+H]`, `[M+Na]`, and `[M+K]` formulas to
   the neutral molecular formula before comparison, and require source-named
   halogen fragments to exist in the candidate. Emit `FORMULA_MISMATCH` or
   `KEY_FRAGMENT_MISSING` as objective failures; do not delegate them away.
8. Build the current candidate-evidence bundles, then run
   `structure-state-machine` with `--structure-delta` and
   `--reaction-atom-mapping` when those artifacts apply. Inspect
   `program_checks`, all twelve `field_statuses`, and the state.
9. Do not invoke the Generator when the only blockers are delegated semantic
   checks or missing source evidence. If missing evidence prevents construction
   of a legal Reviewer request, run `source-evidence-recovery-plan` with the
   original main article and every available SI/source-context file. Dispatch
   every emitted request under the source-only contract, bundle the current
   hash-bound receipts with
   `source-evidence-recovery-receipt-bundle`, then rerun
   `structure-state-machine --source-evidence-recovery <bundle>`. Send the
   recovered facts to the Universal Reviewer only after program revalidation.
10. Invoke the AI Structure Generator only for a hash-bound request emitted after a genuine structure-candidate failure or a Universal Reviewer `REJECT` transition.
11. Archive every Generator response as raw evidence. Import it only through
    `generator-candidate-import`; insert its one to three candidates into the
    normal candidate store, then rerun resolver and every program check. Never
    select a candidate merely because the Generator ranked it first. Multiple
    distinct RDKit-valid graphs remain a conflict.
12. Export a canonical blinded Universal Reviewer request for every
    program-valid candidate, regardless of candidate source.
13. Run `scripts/run_reviewer_preflight.py` once over the complete canonical
    request directory. Dispatch nothing unless its manifest reports zero
    blocked requests. Use only the manifest's ASCII-safe dispatch paths.
14. Dispatch each request automatically to a fresh-context Reviewer subagent
    as specified below.
15. Bundle receipts against the dispatch request directory, then rerun the
    state machine with both `--reviewer-dispatch-manifest` and
    `--reviewer-receipts`. Pass the pinned `--rdkit-python` whenever a receipt
    may contain `STEREO_CIP_TARGETS`. Permit at most two local repairs and one
    complete regeneration.
16. For `LOCAL_REPAIR_REQUIRED`, run `local-repair-candidate-import`. Treat
    either a Reviewer SMILES repair or an RDKit-materialized CIP repair as a
    raw candidate, then rerun resolver, RDKit, back-render, stereo/CIP,
    identity, the state machine, preflight, and a fresh Universal Review.
17. Run `coverage-audit` against an evidence-bound target inventory. Report
    discovered, extracted, validated, and formally released counts separately
    for main-text scope, other successful reactions, optimization experiments,
    SI experiments, and mechanistic/control experiments.

Read [artifact-routing.md](references/artifact-routing.md) before running a real paper or constructing AI receipts.
Read [source-evidence-recovery-contract.md](references/source-evidence-recovery-contract.md)
whenever a structure is blocked by a missing compound label, name/formula,
stereo, protecting-group, reaction-context, abbreviation, or cross-page fact.
Read [accuracy-regression.md](references/accuracy-regression.md) when the
environment accuracy smoke fails, a crop truncates a terminal atom label, or
two labels appear to have inherited the same structure.

Treat `--segments` as a bounded diagnostic option, not the ordinary end-to-end extraction strategy. If a bounded diagnostic is necessary, never pass its incomplete OCSR artifact into whole-paper arbitration or the state machine.

## Preflight AI requests

Never dispatch a Generator or Universal Reviewer request merely because it appears in a queue file. For every request:

- verify that `source_crop` exists and its SHA-256 equals `source_crop_sha256`;
- reject a crop whose nested facts still contain `RECROP_REQUIRED`,
  `INSUFFICIENT_MARGIN`, `LOW_RESOLUTION`, or `REVIEW_REQUIRED`, even when a
  stale top-level field says `CROP_PASS`; rerender/recrop and rerun Crop-QC;
- verify either a unique non-empty printed compound label or a current
  hash-bound `EVENT_ROLE_COORDINATE`/`FIGURE_OBJECT_COORDINATE` identity;
  unnumbered schemes use `LABEL_NOT_APPLICABLE`, and internal abbreviations
  such as `Me`, `Ph`, or `OMe` are never promoted to compound labels;
- for Generator requests, verify the retained MolScribe raw outputs/error codes and the complete typed semantic context;
- for Reviewer requests, verify a non-empty candidate SMILES plus an existing RDKit render whose SHA-256 matches the request;
- verify that Generator requests contain a real `FAIL` or `CONFLICT`, not only `NOT_EVALUATED`;
- verify that Reviewer requests contain no program-owned `FAIL` or `CONFLICT`
  for RDKit chemistry, abbreviations, or reaction continuity;
- use the canonical request's `program_preflight_checks` only for deterministic
  dispatch eligibility. Confirm that the v3 dispatch request has removed this
  field and contains only `objective_facts`, never program PASS/FAIL,
  mismatch codes, or rankings;
- preserve raw formula/HRMS, name/scaffold/substitution, protecting-group
  lifecycle, stereochemistry, cross-page evidence, computed structure
  features, and atom-mapping facts for Reviewer adjudication. `PASS` and
  `NOT_APPLICABLE` satisfy a delegated check; `FAIL` and
  `INSUFFICIENT_EVIDENCE` block it.
- keep unresolved IUPAC locant numbering as delegated semantic evidence after
  objective formula and key-fragment checks pass. A Reviewer may adjudicate
  the visible position, but may never override an objective mismatch.
- recursively verify that Reviewer semantic evidence contains no model or
  checkpoint metadata, raw model output, candidate selection/ranking,
  confidence, prior review result, repair history, release state, or general
  context-bundle path. Regenerate the request with the current state machine
  when any such field is present.

For Source Evidence Recovery requests:

- expose only the source crop and hash-bound main/SI/context files, structure
  and segment IDs, and the requested missing evidence categories;
- never expose a candidate or repaired SMILES, MolScribe output, RDKit render,
  model/ranking/confidence, prior decision, repair history, or release state;
- require one of `FOUND`, `SOURCE_CONFLICT`, `NOT_FOUND`, or
  `SOURCE_UNREADABLE` per requested category;
- require every recovered fact to carry an exact requested source path/hash,
  page, optional bbox, and source excerpt;
- import only receipts bound to the current request hash. A historical
  decision, migrated decision file, or chat assertion is not a current
  recovery receipt or a Universal Reviewer receipt;
- preserve `SOURCE_CONFLICT`, `NOT_FOUND`, and `SOURCE_UNREADABLE` as blocking
  evidence. Do not force a guess merely to make the Reviewer request complete.

Run the bundled wrapper, not an ad hoc shell reader:

```text
python -X utf8 <skill>/scripts/run_reviewer_preflight.py \
  --project-root <chem-literature-workflow> \
  --request-dir <canonical-request-dir> \
  --output-manifest <dispatch-manifest.json>
```

The project CLI validates the v3 request contract, hashes, blindness, and
program-owned preflight checks; strips those verdicts from the Reviewer
dispatch, stages source/render bytes under content-addressed ASCII paths, and
binds each dispatch request to its canonical request hash. A candidate with
delegated `NOT_EVALUATED` evidence enters Universal Review. A top-level `PASS`
is invalid if any delegated check remains `FAIL` or
`INSUFFICIENT_EVIDENCE`.

## Keep the run live and efficient

- Use persistent MolScribe and OCR workers; never start one model process per crop or OCR region.
- Run label OCR only for the declared label regions needed by the current evidence plan.
- Give every external worker a bounded startup and inference timeout. Treat a dead child process or static parent process as an explicit worker failure, preserve its logs, and continue only through a declared no-OCR/unavailable-evidence route.
- Do not rerun arbitration, RDKit, visual review, stereo, or identity separately per Scheme and then again after merging.
- Record stage start/end times, target counts, checkpoint hits, model invocations, and worker restarts so repeated inference is visible immediately.
- Maintain a sliding Reviewer window equal to the currently available worker
  capacity minus the active orchestrator. Start the next request immediately
  when any worker finishes; do not wait for a fixed wave to drain.
- Keep one request per fresh context. Increase parallelism only by increasing
  independent workers, never by reviewing multiple structures in one context.

## Generator behavior

Use only the request's source crop, MolScribe failures, compound label, systematic name, formula/HRMS, abbreviation definitions, reaction context, stereo evidence, and cross-page evidence.

Return one to three raw SMILES candidates plus:

- core scaffold;
- functional groups;
- every substituent and position;
- stereochemical claim and evidence;
- expected reaction change;
- unresolved uncertainty.

Do not overwrite MolScribe output, claim correctness, or set any release field. A Generator response must re-enter complete program validation.

## Reviewer repair and semantic adjudication

Require the v3 Reviewer response for new work. With `REPAIR`, require exactly
one repair mode:

- `SMILES_CANDIDATE`: one complete `repaired_smiles` for a bounded
  connectivity/identity change and `stereo_cip_targets=null`;
- `STEREO_CIP_TARGETS`: `repaired_smiles=null` plus one or more exact
  `{source_locant, atom_index, descriptor, evidence_refs}` targets.

Preserve the original candidate unchanged. Materialize either repair only
through the state machine and `local-repair-candidate-import`; never patch an
upstream artifact in place. Response v2 remains readable only for historical
non-stereo SMILES receipts.

Require a separate structured decision for:

- formula/HRMS;
- systematic name, scaffold, and substituent positions;
- protecting-group lifecycle;
- stereochemistry;
- cross-page identity.

Use `NOT_APPLICABLE` only when the paper genuinely does not report or require
that evidence, not when evidence exists but is unreadable or conflicting.

Never ask the Reviewer to choose literal `@` or `@@`. For every multi-center
text claim such as `(1R,3R,5R)`, bind each source locant to one atom index using
the atom-indexed RDKit render. If that mapping is not unique, preserve
`STEREO_LOCANT_MAPPING_REQUIRED` and do not release an isomeric SMILES. When
the source supports exact targets, the state machine must call the
deterministic RDKit `set_stereo_from_cip` operation, archive its assignment
receipt and generated isomeric SMILES, and re-run the full stereo audit.
Preserve one of:
`X_RAY_CONFIRMED`, `TEXT_DIRECT_CONFIRMED`, `ANALOGY_SUPPORTED`,
`RELATIVE_STEREO_ONLY`, `STEREOGENIC_UNASSIGNED`, `INVALID_STEREO_TAG`,
`STEREO_CONFLICT`, `STEREO_LOCANT_MAPPING_REQUIRED`, or `NOT_APPLICABLE`.

Create one stereo-evidence record for every validated structure, including
connectivity-blocked structures. Never infer stereo coverage from the number
of connectivity-released rows.

For `CODEX_DIRECT_DELIVERY` v5, a product with unconfirmed atom
stereochemistry must be delivered connectivity-only: archive its original
isomeric SMILES and record `STEREOGENIC_UNASSIGNED`. Remove invalid atom
chirality tags from symmetric/prochiral reactants. This safe downgrade is not
a formal release.

## Independent Reviewer handoff

Do not perform the Universal Review in the orchestrator's own context. Automatically create a Reviewer subagent with no inherited conversation for each blinded request whenever the runtime supports subagents.

- Use `fork_turns="none"` or the exact runtime equivalent.
- Pass only the ASCII-safe dispatch request path, the receipt output
  directory, and either `$chem-universal-structure-reviewer` or the bundled
  [embedded Reviewer contract](references/embedded-universal-reviewer-contract.md)
  when that separate Skill is unavailable.
- Pass one request per fresh Reviewer context. Queue work when worker capacity is full.
- Wait for workers, verify the receipt file and request hash, import it, and continue the state machine without asking the user to relay it.
- Ignore chat-only decisions without a valid receipt artifact.
- Bundle worker files only through `chem-workflow reviewer-receipt-bundle`
  against the dispatch request directory;
  never concatenate or hand-edit Reviewer receipts.

Do not expose candidate origin, Generator reasoning, confidence, ranking, retry history, or release state to the Reviewer.

Use the same autonomous relay pattern for Source Evidence Recovery, but pass
the source-only request and
[source-evidence-recovery-contract.md](references/source-evidence-recovery-contract.md).
It is evidence retrieval, not Universal Review: it must not return SMILES,
PASS/REPAIR/REJECT, or any release judgment. After importing recovery receipts,
re-enter deterministic validation and then create a fresh independent
Universal Reviewer request.

If isolated subagent creation is unavailable, export the request package, record `INDEPENDENT_REVIEW_UNAVAILABLE`, finish every other safe stage, and report the exact blocker. Never replace the independent review with self-review.

## Completion

Continue until every in-scope record has either reached the requested permitted terminal output or has an explicit unresolved/manual-review state. Pause only for a genuine source ambiguity, inaccessible input, unavailable required model, new external authority, or irreducible evidence decision.

Report counts by state, coverage by record class, every unresolved evidence
category, request and receipt paths, source/model hashes, output paths, and
whether any record is programmatically eligible. Formal eligibility requires
every required `field_statuses` value to be `PASS` or `NOT_APPLICABLE` plus a
Reviewer `PASS`; an AI opinion cannot override an objective field `FAIL`.
Never describe `CODEX_DIRECT_DELIVERY`, a state-machine candidate, or a
Reviewer opinion as Reaction Graph or formal CSV release.
