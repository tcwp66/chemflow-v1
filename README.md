# Chem Literature Workflow

Schema-first, deterministic reaction-extraction workflow. Models generate
auditable candidates only; the ordinary Python pipeline controls the fixed
stage order and preserves explicit failures and unresolved objects.

## Chemistry-first target workflow (incremental V2)

V2 is one chemistry-first processing path. The existing MinerU document-layout
artifact is its only parser input today: this upgrade deliberately does not
introduce a multi-parser merge or a second parser workflow. All downstream
stages read public, content-hashed artifacts rather than parser-private files.

```text
                         PDF main article + optional SI layout
                                          |
                                          v
                    MinerU document layout + chemical semantics
                                          |
                                          v
                         PaperEvidenceIndexer (public artifacts)
                    compound / reaction / abbreviation / condition registries
                                          |
             +----------------------------+----------------------------+
             |                                                         |
             v                                                         v
Reaction candidate + semantic scene -> scene-bound segments -> Crop QC -> OCSR
                                                               |
                                                               v
  CandidateEvidenceRetriever <----- existing RDKit, visual, and stereo evidence
             |
             v
 EvidenceArbitrator -> validated / supported / unresolved / contradicted sidecars

Existing formal branch (unchanged):
OCSR -> structure resolver -> RDKit -> visual + stereo gates -> Reaction Graph -> formal CSV
```

`Paddle` and `Marker` are intentionally out of scope for this V2 increment.
The optional SI input is another public layout artifact, not a parser-specific
branch, and its path and hash are retained in the evidence-index manifest.

`Reaction Candidate Detection` first enumerates bounded reaction hypotheses
from templates, text, topology, figures, tables, and SI. A relation such as
`1 + 4 -> 5` supplied by an approved template is recorded as
`TEMPLATE_ROLE_ASSOCIATED`: it is the confirmed template-role anchor for
candidate discovery and local evidence retrieval, not a generic
“template-side association unconfirmed” state. It is nevertheless
non-releasing. The V2 chemical-semantic relation from explicit body text,
table rows, captions, and cross-references establishes the reaction role;
physical arrow analysis is a separate provenance-bearing observation with the
statuses *supports*, *directly conflicts*, or *not available*. A curved,
decorative, missing, or OCR-obscured arrow never blocks an otherwise cited
semantic relation, nor may it choose between multiple semantic relations.

The `Canonical Document Contract` feeds a paper-level evidence index and
paper-local compound, reaction, abbreviation, and condition registries. Every
entry is addressable by `evidence_id`, input-document hash, page, bbox or text
span, parser provenance, and content hash. `Reaction Candidate Detection` and
the `Chemical Semantic Layer` use this index to retrieve only candidate-local
evidence rather than repeatedly processing the complete paper.

The `Chemical Semantic Layer` is responsible for extracting—not inventing—text
relations and conditions (`OpenChemIE`), resolving symbol and abbreviation
definitions (`SymbolResolver`), and retrieving label-bound stereo evidence
(`StereoResolver`). `Reaction Scene Builder` then combines only compatible
local evidence into a source-grounded scene. Its role evidence priority is:
explicit body/table relation, figure title/caption/cross-reference, confirmed
template/condition relation, then optional visual topology and OCR labels.
Visual topology can support or refute a semantic claim, but does not become a
collective hard prerequisite; a direct contradiction is review-required.
Its candidate-local evidence order for retrieval remains exact label, same
Figure/Scheme/Table, same scene, adjacent caption, local body text, paper-wide
label reference, SI record, symbol definition, template/conditions, then
stereo evidence.

`Adaptive Crop` receives only scene-bound structure targets, records its crop
QC decision, and supplies accepted crops to candidate-only `MolScribe` OCSR.
`RDKit Validation` checks those candidates without repairing or authoring a
SMILES. The required source-versus-backrender visual review and strict,
label-bound stereo gate remain part of the validation-to-graph handoff; the
diagram does not weaken or omit them. A deterministic evidence arbitrator
emits `VALIDATED`, `SUPPORTED_CANDIDATE`, `UNRESOLVED`, or `CONTRADICTED`.
Only a graph record that satisfies the frozen release policy and is
`READY_FOR_EXPORT` can reach the formal CSV; every other result remains in
the audit output with its provenance and blocking reason.

This increment implements the paper evidence index, candidate-local retrieval,
immutable candidate store, deterministic evidence arbitration, tiered sidecar
exports, optional SI-layout indexing, and a template-free semantic-scene
entrance as public CLI stages. A standalone scene requires a confirmed text
reaction event, exactly one explicitly cited Figure/Scheme, and one confirmed
visual label binding for every declared participant. It then follows the same
OCSR, RDKit, visual/stereo, Reaction Graph, and CSV gates as a template-backed
reaction. Text-only or table-only claims without a uniquely bound displayed
structure remain evidence/audit records rather than formal reactions. The
upgrade is additive, preserves frozen envelopes and release policy, and does
not modify the legacy article-first workflow.

## Existing implemented extraction core

```text
PDF -> MinerU -> document_layout.json
                  -> chemical_semantics.json
                  -> reaction_topology.json -> multimodal_mapping.json
document_layout + topology + mapping
  -> DECIMER-Image-Segmentation -> structure_segments.json
  -> deterministic crop gate    -> crop_qc.json
  -> MolScribe + DECIMER Image Transformer -> ocsr_candidates.json
chemical_semantics + structure_segments + ocsr_candidates
  -> symbol_observations.json -> symbol_definitions.json -> candidate arbitration
  -> RDKit validation -> validated_structures.json + validated_reactions.json
```

## V2 evidence-sidecar commands

These three commands form the additive paper-local evidence path. They consume
only public artifacts, preserve raw OCSR strings, and never write to the
formal reaction graph or formal CSV.

```powershell
python -m chem_workflow paper-evidence-index `
  --document-layout D:\runs\document_layout.json `
  --chemical-semantics D:\runs\chemical_semantics.json `
  --si-layout D:\runs\supporting_information_layout.json `
  --output-root D:\runs

python -m chem_workflow candidate-evidence-bundles `
  --paper-evidence-index D:\runs\<index-run>\artifacts\paper_evidence_index\paper_evidence_index.json `
  --crop-qc D:\runs\crop_qc.json `
  --ocsr-candidates D:\runs\ocsr_candidates.json `
  --validated-structures D:\runs\validated_structures.json `
  --visual-structure-review D:\runs\visual_structure_review.json `
  --stereo-evidence D:\runs\stereo_evidence.json `
  --output-root D:\runs

python -m chem_workflow evidence-arbitrate `
  --candidate-evidence D:\runs\<bundle-run>\artifacts\candidate_evidence\candidate_evidence_bundles.json `
  --output-root D:\runs
```

`evidence-arbitrate` writes `final_validated_dataset.csv`,
`supported_candidate_dataset.csv`, `unresolved_review_queue.csv`,
`contradicted_records.jsonl`, and `compound_candidates.jsonl`. These are
review/audit sidecars. Even a `VALIDATED` sidecar row can enter the formal CSV
only after the pre-existing graph record independently reaches
`READY_FOR_EXPORT`.

The `ocsr` stage is a strict candidate-only handoff:

- It reads only public `structure_segments.json`, `crop_qc.json`, and the
  `selected_crop_path` of a `CROP_PASS` record with `release_to_ocsr=true`.
- It never reads a PDF, Figure, context crop, review overlay, label, or
  reaction text.
- It stores raw model strings separately. It never validates, canonicalizes,
  repairs, chooses, or exports a SMILES value.
- `GENERIC_SCAFFOLD`, `OPEN_FRAGMENT`, rejected, and review-gated crops are
  recorded as explicit skips/rejections and never reach either model.

## OCSR candidate artifact

`artifacts/ocsr/ocsr_candidates.json` includes one target per crop-QC record.
Each accepted target retains the selected input image/hash and one independent
candidate for each declared model/preprocessing variant:

```json
{
  "segment_id": "figure-1:segment:001",
  "selected_crop_path": ".../expanded_structure_crop.png",
  "input_image_hash": "sha256...",
  "input_status": "OCSR_INPUT_ACCEPTED",
  "candidates": [
    {
      "model_name": "MolScribe",
      "preprocess_variant": "RGB",
      "raw_smiles": "...",
      "checkpoint_path": "...",
      "checkpoint_hash": "sha256...",
      "status": "SUCCESS"
    },
    {
      "model_name": "DECIMER_IMAGE_TRANSFORMER",
      "preprocess_variant": "RGB",
      "raw_smiles": "...",
      "status": "SUCCESS"
    }
  ],
  "output_comparison_status": "RAW_OUTPUT_DIFFERENT",
  "aggregate_status": "DUAL_CANDIDATES_AVAILABLE"
}
```

`RAW_OUTPUT_DIFFERENT` is only a literal-string observation, not a structural
conflict. RDKit comparison and candidate resolution remain later stages.

Per-segment checkpoints live in `artifacts/ocsr/segment_checkpoints/`.
Successful candidates are reused only when crop content hash, preprocessing
variants, model version, model checkpoint hash, and adapter configuration all
match. A changed crop or model asset invalidates the relevant checkpoint.

## Running OCSR

The production policy is `molscribe_only_with_human_review`: only MolScribe is
run for OCSR. Deterministic risk signals (including low confidence, invalid
output, symbol/stereo risk, and visual escalation facts) are retained for the
downstream RDKit and source-versus-backrender visual review. They cannot
trigger a DECIMER Image Transformer retry or bypass formal release gates.

```powershell
$env:PYTHONPATH = "$PWD/src"

python -m chem_workflow ocsr-candidates `
  --structure-segments D:\runs\structure_segments.json `
  --crop-qc D:\runs\crop_qc.json `
  --molscribe-worker-command-json '["C:\\Users\\Administrator\\Documents\\AI4S\\e\\oc\\python.exe","tools/local_molscribe_jsonl_worker.py"]' `
  --molscribe-checkpoint C:\models\MolScribe\swin_base_char_aux_1m.pth `
  --model-timeout 180 --max-workers 1
```

To carry only visual/arbitration escalation facts into a bounded MolScribe
rerun, retain the same run directory and supply the prior public review
artifact. This never schedules a second OCSR model:

```powershell
python -m chem_workflow ocsr-candidates `
  --structure-segments D:\runs\structure_segments.json `
  --crop-qc D:\runs\crop_qc.json `
  --molscribe-worker-command-json '["C:\\Users\\Administrator\\Documents\\AI4S\\e\\oc\\python.exe","tools/local_molscribe_jsonl_worker.py"]' `
  --molscribe-checkpoint C:\models\MolScribe\swin_base_char_aux_1m.pth `
  --escalation-from D:\runs\visual_structure_review.json
```

Production OCSR requires the persistent MolScribe JSONL worker. Historical
DECIMER Transformer diagnostics are not part of the production OCSR workflow
and cannot produce a candidate artifact or release decision.

## Candidate arbitration and multimodal review

`structure-arbitrate` consumes the public crop, segment, OCSR, topology, and
mapping JSON artifacts. It uses a pinned RDKit runtime to parse raw candidates,
compare canonical isomeric and no-stereo graphs, compare component counts,
charges, bonds, aromaticity and isotopes, and archive RDKit 2D backrenders.

When a Crop-QC-passed structure has no closed RDKit-valid OCSR candidate (for
example an OCSR wildcard/open fragment), it is automatically marked
`AI_AUDIT_REQUESTED`. The arbitration artifact writes a hash-bound,
non-releasing `ai_vision_proposal_requests.json`; it contains only the source
images, semantic label/role context, and the versioned visible-abbreviation
registry—not the failed OCSR SMILES. Export it for the CV review queue and
import the completed response only through the receipt protocol:

```powershell
python -m chem_workflow ai-vision-proposal-export `
  --review-queue D:\runs\structure_arbitration\review_queue.json `
  --package-root D:\CV\review_queue\paper-ai-proposals

python -m chem_workflow ai-vision-proposal-import `
  --package-dir D:\CV\review_queue\paper-ai-proposals\apr_<request> `
  --response D:\CV\review_queue\paper-ai-proposals\apr_<request>\ai_vision_proposal_response.json `
  --receipt D:\runs\file_review_exchange\receipts\apr_<request>.json `
  --registry D:\runs\file_review_exchange\ai_vision_proposal_import_registry.json
```

The later `structure-arbitrate --ai-review-receipt <receipt>` run rejects any
receipt whose request/crop hash does not match. A valid proposal then has the
same candidate position as a valid OCSR result: it enters the ordinary pinned
RDKit and independent blinded visual-review path. Its AI origin remains only
as provenance; stereo evidence remains mandatory before Graph or CSV.

```powershell
python -m chem_workflow structure-arbitrate `
  --crop-qc D:\runs\crop_qc.json `
  --structure-segments D:\runs\structure_segments.json `
  --ocsr-candidates D:\runs\ocsr_candidates.json `
  --reaction-topology D:\runs\reaction_topology.json `
  --multimodal-mapping D:\runs\multimodal_mapping.json `
  --symbol-definitions D:\runs\symbol_definitions.json `
  --symbol-observations D:\runs\symbol_observations.json `
  --rdkit-python D:\ai4s\rdkit-demo-env\python.exe
```

It writes `structure_arbitration.json`, `ai_structure_review.json`,
`backrender_review.json`, `resolved_structures.json`, `review_queue.json`,
candidate backrenders, and source/candidate side-by-side review images.

`DUAL_OCSR_EXACT_PASS` and `DUAL_OCSR_ISOMORPHIC_PASS` are the only automatic
candidate releases in this stage. `STEREO_CONFLICT`, one-valid-candidate,
parse failure, generic/wildcard/anomalous candidates, crop-gate failures, and
all unresolved evidence enter the review queue.

The Python workflow does not call a conversational Codex instance. Instead it
creates a blinded review evidence package with `Candidate A`/`Candidate B`
labels (model origins withheld), then optionally consumes an external,
auditable decision file. AI choices stay supplemental and
`used_for_release=false`; a proposed third SMILES is rejected. An independent
backrender decision has a mandatory check table, but it likewise cannot set
`release_to_final=true`.

## RDKit validation and normalization

`rdkit-validate` is a later, validation-only stage. It reads public
`resolved_structures.json`, topology, mapping, semantics, and optionally
symbol definitions. It does not re-run OCSR, choose a candidate, repair a
SMILES, remove `[*]`, delete a metal/counterion, or infer an omitted reaction
type.

```powershell
python -m chem_workflow rdkit-validate `
  --resolved-structures D:\runs\resolved_structures.json `
  --reaction-topology D:\runs\reaction_topology.json `
  --multimodal-mapping D:\runs\multimodal_mapping.json `
  --chemical-semantics D:\runs\chemical_semantics.json `
  --symbol-definitions D:\runs\symbol_definitions.json `
  --rdkit-python D:\ai4s\rdkit-demo-env\python.exe
```

It writes `validated_structures.json`, `validated_reactions.json`,
`rdkit_validation_report.json`, and `validation_review_queue.json`. Structure
records preserve original and canonical isomeric/connectivity SMILES, staged
sanitize results, formula, InChI/InChIKey when enabled, charge, components,
element counts, stereo status, and independent connectivity/stereo release
flags. Reaction records retain MCS mapping coverage plus added/removed atoms,
bond formation/cleavage/order changes, and a configurable text reaction-type
compatibility result.

The default rule configuration is [rdkit_validation.yaml](config/rdkit_validation.yaml).
For example, hydrogenation requires an observed bond-order decrease, while an
unmentioned reaction type remains `REACTION_TYPE_NOT_AVAILABLE` rather than
being inferred from the graph. Unresolved dummy/Markush symbols, unapproved
AI selections, unexpected fragments, and unexplained `[Pb]` are withheld;
metal complexes remain `CONNECTIVITY_PARTIAL_VALIDATION` for review.

## Final visual structure gate

`visual-structure-review` is the required gate between RDKit validation and
Reaction Graph construction. It reads only public JSON artifacts and archived
Figure/context/structure crops. For every RDKit connectivity-released
structure, it produces an RDKit 2D rendering and a minimal review bundle with
the source Figure, crops, label/role, neutral symbol-definition evidence, and
non-reasoning validation/arbitration summaries.

```powershell
python -m chem_workflow visual-structure-review `
  --validated-structures D:\runs\validated_structures.json `
  --resolved-structures D:\runs\resolved_structures.json `
  --structure-segments D:\runs\structure_segments.json `
  --crop-qc D:\runs\crop_qc.json `
  --symbol-definitions D:\runs\symbol_definitions.json `
  --rdkit-python D:\ai4s\rdkit-demo-env\python.exe `
  --visual-review-command-json '["<independent-multimodal-worker>"]'
```

The optional review command is an explicit JSON stdin/stdout boundary, not a
workflow controller. It receives a blinded bundle: no raw or canonical SMILES,
OCSR-model identity, candidate IDs, first arbitration decision, or its
reasoning. Its response may report only visual checks; any returned SMILES,
candidate selection, or `release_to_graph` field is rejected as a scope
violation. If no reviewer is configured, the stage deliberately writes
`REVIEWER_NOT_CONFIGURED` and withholds graph release rather than fabricating a
pass.

### File-based Codex multimodal handoff

For an independently run Codex multimodal review, first run the visual stage
without a reviewer command so it renders the evidence and writes its blinded
bundle. Export exactly that bundle; the export copies the four evidence images
into a portable package and removes machine-local image paths from the request.

```powershell
python -m chem_workflow visual-review-export `
  --review-bundle D:\runs\visual_structure_reviewer\review_bundles\structure-1.json `
  --package-root D:\review_handoffs
```

The reviewer fills only `visual_review_response.template.json`: visual check
booleans, differences, reviewer identity/model, and timestamp. It cannot
provide SMILES, candidate/arbitration content, or a release decision. Import
fails closed unless the request ID, blinded-bundle SHA-256, all four image
hashes, and prompt version match. The import registry rejects a duplicate or
substituted response.

```powershell
python -m chem_workflow visual-review-import `
  --package-dir D:\review_handoffs\vfr_<request-id> `
  --response D:\review_handoffs\vfr_<request-id>\completed_response.json `
  --receipt D:\review_handoffs\accepted\structure-1.receipt.json `
  --registry D:\review_handoffs\accepted\import_registry.json

python -m chem_workflow visual-structure-review `
  --validated-structures D:\runs\validated_structures.json `
  --resolved-structures D:\runs\resolved_structures.json `
  --structure-segments D:\runs\structure_segments.json `
  --crop-qc D:\runs\crop_qc.json `
  --rdkit-python D:\ai4s\rdkit-demo-env\python.exe `
  --file-review-receipt D:\review_handoffs\accepted\structure-1.receipt.json
```

The receipt only replays a validated observation response into the existing
visual gate. The Python release rule still calculates `release_to_graph` from
the visual checks plus RDKit connectivity/stereo status; an imported PASS never
has direct release authority.

Outputs are `visual_structure_review.json`, `visual_review_queue.json`,
`review_bundles/`, and `rendered_structures/`. The program—not the reviewer—
sets `release_to_graph`. It requires `VISUAL_REVIEW_PASS` and
`RDKIT_CONNECTIVITY_PASS`; structures with defined stereochemistry also require
both `VISUAL_STEREO_PASS` and `RDKIT_STEREO_PASS`. Symbols unresolved by the
definition layer, unavailable source imagery, a visual difference, or
unconfirmed stereo always route to review.

## Stereochemistry evidence gate

`stereo-evidence` is the formal gate between `visual-structure-review` and
`reaction-graph`. It writes one immutable record for every connectivity-released
structure: `STEREO_NOT_APPLICABLE` is a positive conclusion for structures with
no stereo risk, while stereo-risk structures are resolved only from the minimum
label-/alias-bound main or SI `document_layout.json` evidence window. It audits
the frozen selected SMILES with a pinned RDKit CIP/E/Z worker, but never edits
an OCSR candidate or an upstream release flag.

```powershell
python -m chem_workflow stereo-evidence `
  --document-layout D:\runs\document_layout.json `
  --chemical-semantics D:\runs\chemical_semantics.json `
  --multimodal-mapping D:\runs\multimodal_mapping.json `
  --resolved-structures D:\runs\resolved_structures.json `
  --validated-structures D:\runs\validated_structures.json `
  --visual-structure-review D:\runs\visual_structure_review.json `
  --reaction-topology D:\runs\reaction_topology.json `
  --scope-semantics D:\runs\scope_semantics.json `
  --si-layout D:\runs\si_document_layout.json `
  --rdkit-python D:\ai4s\rdkit-demo-env\python.exe
```

Only a uniquely label-bound explicit R/S, E/Z, or compatible visual/X-ray
evidence that agrees with RDKit's structural descriptor can set
`release_stereo=true`. `ee` and optical rotation without a documented reference
are non-releasing; axial `Ra/Sa` evidence remains blocked when the configured
SMILES representation cannot preserve it. The optional review package is
evidence-only and gives no reviewer authority to author SMILES or release a
structure. `release_to_graph` can retain a connectivity-only node only under
the declared policy; `release_to_csv` always remains false until the isomeric
SMILES is independently confirmed.

## Reaction Graph

`reaction-graph` consumes public validation, visual-review, **stereo-evidence**, topology, mapping,
semantic, and optional symbol-definition artifacts. It is deliberately the
last structure-consuming stage before the future CSV exporter; it never calls
OCSR/OCR/RDKit/AI and never changes a SMILES string.

```powershell
python -m chem_workflow reaction-graph `
  --validated-structures D:\runs\validated_structures.json `
  --validated-reactions D:\runs\validated_reactions.json `
  --visual-reviews D:\runs\visual_structure_review.json `
  --resolved-structures D:\runs\resolved_structures.json `
  --reaction-topology D:\runs\reaction_topology.json `
  --multimodal-mapping D:\runs\multimodal_mapping.json `
  --chemical-semantics D:\runs\chemical_semantics.json `
  --stereo-evidence D:\runs\stereo_evidence.json `
  --symbol-definitions D:\runs\symbol_definitions.json
```

It creates a bipartite `reaction_graph.json` (compound nodes, reaction-event
nodes, role relations, identity relations, and multi-step routes),
`graph_build_report.json`, and `graph_review_queue.json`. The graph builder
uses either three-way participant binding—topology object, multimodal mapping,
and validated reaction structure ID—or, for a standalone semantic scene,
text-confirmed participant roles plus unique visual-label and
validated-structure bindings. In the latter route the arrow is never a role
gate. A failed visual/symbol/stereo/identity gate becomes a
`PLACEHOLDER_UNRESOLVED` or `STEREO_UNRESOLVED` node and cannot be exported.
It never promotes a review object merely because it has a label.

## Non-formal field-level condition delivery

`CODEX_DIRECT_DELIVERY` records may carry a versioned `condition_details`
bundle. Shared Scheme captions/general procedures, Figure or table defaults,
footnotes, and record-specific SI procedures are merged field by field. The
CSV exposes independent columns for reactant amounts/equivalents, reagents,
catalyst/loading, ligand/loading, base, additives, solvent/ratio/volume,
concentration, temperature, time, atmosphere, pressure, vessel,
irradiation/electrochemical settings, and workup.

Each field retains its own evidence status and source references in the JSONL.
`NOT_FOUND` leaves the CSV value blank without removing the reaction row.
Conflicting main-text and SI values are recorded as `SOURCE_CONFLICT`
observations and summarized in `condition_conflicts`; the exporter never
chooses one silently. This path always remains
`delivery_mode=CODEX_DIRECT_DELIVERY` and `formal_release=false`; it does not
weaken Reaction Graph or AHO release requirements.

Condition collection has a deterministic two-stage path. A compact reviewed
manifest is bound to the source PDF and unchanged reaction-record hashes with
`condition-observations-import`; `condition-structure` then applies explicit
paper/Figure/footnote/record selectors, writes complete field-status matrices,
preserves override history and source conflicts, and routes optimization rows
separately. Pass its canonical artifact to
`codex-direct-delivery --condition-structuring`. A stale reaction-record hash
is rejected, and the integration cannot change structures, stereochemistry,
or release state.

Only exact InChIKey/isomeric identity is automatically merged. Equal
connectivity with divergent stereochemistry creates
`POSSIBLE_SAME_CONNECTIVITY` plus a review item, not an identity merge. The
condition resolver carries `EXPLICIT`, `INHERITED`, or `NOT_FOUND` provenance
per field, and records explicit-vs-inherited conflicts without overwriting the
inherited record. A Reaction Event is `READY_FOR_EXPORT` only when its required
reactants/products are formal nodes, its RDKit reaction validation and visual
gate pass, binding is unique, no blocking symbol/condition/provenance issue is
present, and it is not mechanistic or a catalytic cycle.

The command supports `--reactions R001,R002` for bounded rebuilds and reuses a
fingerprint-matching graph checkpoint within the same run directory. It emits
no CSV; the next exporter consumes only `READY_FOR_EXPORT` events.

## AHO Dataset CSV export

`aho-export` is a separate deterministic serialization stage after Reaction
Graph. It never reparses PDFs, runs a model, alters a SMILES string, derives a
scaffold, or changes the graph. It accepts a released reaction only when its
formal reactant/product structures and a printable DOI are present. A missing
or malformed DOI, invalid controlled value, failed numeric format, duplicate,
or graph-review object is written to `aho_blocked_records.json`, never to the
formal dataset.

```powershell
python -m chem_workflow aho-export `
  --reaction-graph D:\runs\reaction_graph.json `
  --graph-build-report D:\runs\graph_build_report.json `
  --graph-review-queue D:\runs\graph_review_queue.json
```

The output directory contains four immutable deliverables:

- `aho_dataset.csv` — exactly these 20 physical columns, in this frozen order:
  `Reactant SMILES`, `Product SMILES`, `Solvent SMILES`, `Additive SMILES`,
  `Metal`, `Ligand SMILES`, `Catalyst SMILES(RDKit)`, `Pressure/atm`,
  `Temperature/C`, `S/C`, `ddG`, `ee`, `Scaffold type`,
  `Multi-scaffold type`, `Dihedral Tag`, `Match Pattern`,
  `Match Pattern Back`, `Match Index`, `Olefin Type`, `DOI`. There is no
  implicit index column. The contract is stored in `config/output_schema.yaml`;
  `--reference-csv` is optional and, when supplied, can only validate that its
  header exactly matches the frozen contract.
- `aho_dataset_provenance.csv` — one evidence record for every output field,
  including explicit missing-field reasons.
- `aho_csv_export_report.json` — contract header, width, numerical/controlled
  value, DOI, provenance, UTF-8, CRLF and CSV re-read validation results.
- `aho_blocked_records.json` — every record withheld from the formal CSV with
  an explicit reason.

`ee_percent=98` from upstream text evidence is the only representation
conversion performed here: it becomes `0.98`, with
`EE_PERCENT_TO_FRACTION` preserved in provenance. Other values are only
formatted. `Multi-scaffold type` is serialized as `['P,N type']`, and no
unresolved empty value is filled with `others`.

## Symbol-definition evidence layer

`symbol-observations` is the preceding visual adapter. It accepts only public
`structure_segments.json` Figure/context-crop assets and a separately pinned
local OCR runner that returns words, bboxes, and confidence. It masks OCR
boxes, finds skeleton endpoints in the remaining ink, and writes
`symbol_observations.json` in `FIGURE_IMAGE_PX_TOP_LEFT` coordinates. It does
not generate SMILES, expand `Ar`, or modify OCSR candidates.

```powershell
python -m chem_workflow symbol-observations `
  --structure-segments D:\runs\structure_segments.json `
  --ocr-command-json '["<python.exe>", "<symbol_ocr_json_worker.py>"]' `
  --endpoint-threshold-px 12 `
  --endpoint-uniqueness-margin-px 4
```

Each OCR runner response is constrained to `words: [{text, bbox, confidence}]`.
Without `--ocr-command-json`, this stage deliberately reports
`SYMBOL_OCR_NOT_CONFIGURED` / `OCR_UNAVAILABLE`; it never fabricates text.
It prefers a segment context crop and falls back, once per Figure, to the
archived Figure asset only if that crop is unavailable. Any ambiguous geometry
is retained as `GEOMETRY_REQUIRED` for review. In particular, an asterisk is
classified as an `OPEN_CONNECTION_SYMBOL` only with a unique nearby visual
bond endpoint, structure containment, and no wedge/hash cue.

`symbol-definitions` then binds literal definitions from the public
`chemical_semantics.json` to supplied local OCR/geometry observations and raw
OCSR candidates. It never modifies a crop or a raw SMILES string.

```powershell
python -m chem_workflow symbol-definitions `
  --chemical-semantics D:\runs\chemical_semantics.json `
  --structure-segments D:\runs\structure_segments.json `
  --ocsr-candidates D:\runs\ocsr_candidates.json `
  --symbol-observations D:\runs\symbol_observations.json
```

The visual artifact carries `symbol_text`, `segment_id`, page/bbox, OCR
confidence, nearest structure/bond evidence, endpoint distance, and geometry
flags such as `is_at_bond_endpoint`, `near_stereocenter`, and
`possible_annotation`. `symbol-definitions` reads this public format directly
and maps it to its legacy internal field names. Raw images alone never
authorize a geometry guess. The resolver uses the following text precedence
when exactly binding a symbol: local annotation, figure/Scheme caption,
R-group table, body text, then SI.

`Ar`, `R`, `X`, and `LG` are placeholders. They receive a structure value only
when the paper explicitly supplies one; `Ar` never defaults to phenyl. A
stereocentre asterisk is always non-molecular. An OCSR `[*]` that conflicts
with it is preserved as an archived raw candidate and blocks release; no
automatic SMILES deletion occurs. Even a geometry-proven open attachment is
routed as a non-definite Markush/open-fragment record, not as a final
structure.

`structure-arbitrate` can also consume `symbol_observations.json` directly.
This direct route is deliberately more conservative: `GEOMETRY_REQUIRED` and
`OPEN_CONNECTION_SYMBOL` records block automatic release until the
SymbolDefinitionResolver has supplied explicit text evidence. It is therefore
safe to pass both files; the resolved definition provides the semantic binding
and the raw observation preserves the source geometry in the review package.

## Crop and segmentation boundary

`structure_segmenter` archives raw and expanded masks, all candidate crop
variants, coordinate systems, alignment candidates, and provenance. `crop_qc`
alone decides whether a crop is released. Original Figure assets and masks are
never overwritten by OCSR preprocessing.

## Tests

```powershell
$env:PYTHONPATH = "$PWD/src"
python -m pytest tests -q
python -m chem_workflow validate-artifact <checkpoint.json>
```

The OCSR tests cover raw equality/difference, a single-model result, dual
failure, timeout status, crop-gate skips, missing/mismatched input paths,
batch isolation, checkpoint replay, and cache invalidation after crop changes.
The symbol-observer tests cover an endpoint-bound `R/Ar/R1`, a stereocentre
asterisk, yield/legend footnotes, ambiguous symbols between structures, an
unconfigured OCR adapter, Figure fallback, and direct handoff to
`symbol-definitions` without a SMILES rewrite.

## Formal-test release gate

Before a real-paper test, run the release gate. It performs no extraction and
does not load a chemistry model for inference. Instead it verifies declared
interpreters and import availability, checkpoint readability and SHA-256,
space/memory/GPU inventory, input/output paths, required controlled libraries,
the independent multimodal-reviewer configuration, and the frozen public
schema registry. It never substitutes mock fixtures, another model, or an
empty artifact after a failure.

```powershell
python -m chem_workflow preflight `
  --config .\config\release_gate.yaml `
  --input D:\papers\candidate.pdf

python -m chem_workflow test-readiness `
  --config .\config\release_gate.yaml `
  --input D:\papers\candidate.pdf `
  --artifact document_layout=D:\run\checkpoints\document_parser.json `
  --artifact chemical_semantics=D:\run\checkpoints\semantic_parser.json
```

`config/schema_freeze.yaml` maps every public production artifact to its
schema, producer module, and version field. Unknown fields are rejected by the
underlying schema validator. `config/release_policy.yaml` is the single
release-matrix record: AI cannot write SMILES or release flags, failed visual
review cannot enter the Reaction Graph, and non-READY graph reactions cannot
enter the AHO CSV.

The frozen `2.0.0` envelope additionally records `producer_module` and
`producer_version`. For release readiness, bind the canonical checkpoint
envelope (`checkpoints/<stage>.json`), not an older bare projection under an
`artifacts/` directory. Bare projections remain usable for visual debugging,
but are deliberately classified as legacy and cannot be metadata-patched into
the current contract. Audit existing material without changing it:

```powershell
python -m chem_workflow schema-audit `
  --artifact document_layout=D:\old-run\artifacts\document_parser\document_layout.json `
  --output D:\old-run\schema_audit.json
```

Every incompatible record receives `RERUN_DECLARED_PRODUCER`; the audit never
rewrites, moves, or deletes historical evidence.

### Source-only evidence recovery

When missing labels or typed semantic evidence prevent a legal Generator or
Universal Reviewer request, create source-only requests instead of copying a
historical decision:

```powershell
chem-workflow source-evidence-recovery-plan `
  --structure-state-machine <structure_state_machine.json> `
  --main-article <paper.pdf> `
  --supporting-information <si.pdf>

chem-workflow source-evidence-recovery-receipt-bundle `
  --requests <request-directory> `
  --receipt-dir <receipt-directory> `
  --output <source_evidence_recovery.json>

chem-workflow structure-state-machine <normal required arguments> `
  --source-evidence-recovery <source_evidence_recovery.json>
```

Recovery requests contain no candidate SMILES, OCSR output, RDKit render,
prior review, repair history, or release state. Receipts return only
source-bound facts with `FOUND`, `SOURCE_CONFLICT`, `NOT_FOUND`, or
`SOURCE_UNREADABLE`. Imported facts re-enter deterministic validation and a
fresh independent Universal Review; they never release a structure.

## Global cache contract

`config/cache_policy.yaml` is the only declaration of cache-relevant inputs.
Each replay fingerprint includes the current source evidence hash, upstream
artifact hashes, stage code identity, the stage-scoped configuration projection,
controlled resource hashes, and declared model/runtime fingerprints. A changed
fingerprint retains the older checkpoint for audit but prohibits replay.

The identical contract is enforced by Pipeline, `run-stage`, and every
standalone module CLI. Standalone executions save the decision at
`artifacts/cache/<stage>.json`; Pipeline decisions are recorded in
`manifest.json`.

```powershell
python -m chem_workflow cache-plan --change pdf
python -m chem_workflow cache-plan --change csv_format_config
```

The first invalidates the complete downstream workflow. The second invalidates
only `exporter`; it cannot cause unnecessary MinerU, OCSR, or RDKit reruns.

`fixtures/golden/` contains the formal benchmark format and reserved cases for
scope, routes, crop pollution, dual-OCSR disagreements, Markush/open
fragments, salts, metal complexes, tetrahedral/E-Z/axial stereo, and MCS
ambiguity. Five evidence-hashed synthetic regression references provide the
minimum single-reaction smoke-test coverage: a clean reaction, contaminated
crop, dual-OCSR conflict, tetrahedral stereo, and generic R-group. They set
`minimum_golden_fixtures_ready=true` when their evidence hashes match, but they
are explicitly not paper-derived ground truth. The remaining placeholders keep
`ready_for_full_paper_test=false` and `ready_for_real_test=false` until they
contain manually adjudicated source evidence and hashes.

## DOI-bound ligand and catalyst registry

`knowledge_base/ligand_entity_registry.jsonl` and
`knowledge_base/catalyst_entity_registry.jsonl` are separate from the text
lexicon. They support exact alias recognition, but a familiar name is not a
structure release. The seeded entries are intentionally `NAME_ONLY` and have
no SMILES. A formal ligand/catalyst structure requires an externally evidenced
entity structure plus one uniquely matching, manually reviewed
`DOI_ENTITY_VERIFIED` record in `knowledge_base/doi_entity_bindings.jsonl`.

```powershell
python -m chem_workflow entity-registry-validate
python -m chem_workflow entity-registry-lookup `
  --name BINAP --doi 10.1002/chem.201200907 --entity-type LIGAND
```

The second command deliberately returns `DOI_ENTITY_BINDING_NOT_FOUND` and no
SMILES until the current paper has an evidence-bound record.
