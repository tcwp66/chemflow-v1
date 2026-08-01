# Source Evidence Recovery Contract

Use this contract only for
`chem_workflow.ai_source_evidence_recovery_request/v1`.

## Purpose

Recover source facts that are absent from structured artifacts so the program
can build a legal, evidence-rich Universal Reviewer request. Do not judge a
candidate structure and do not generate or repair SMILES.

## Inputs

Read only:

- `document_id`, `structure_id`, and `segment_id`;
- `missing_evidence_categories`;
- hash-bound `source_files`, including the source crop, main article, SI, and
  declared source context.

The request intentionally withholds every candidate structure, OCSR output,
RDKit render, prior decision, retry history, and release state.

## Required response

Write one receipt file containing exactly one receipt:

```json
{
  "receipts": [{
    "response_contract": "chem_workflow.ai_source_evidence_recovery_response/v1",
    "structure_id": "the request structure_id",
    "request_sha256": "SHA-256 of the exact request JSON value",
    "results": {
      "one_requested_category": {
        "status": "FOUND",
        "facts": {},
        "evidence": [{
          "source_path": "an exact request source path",
          "source_sha256": "its exact request hash",
          "page": 1,
          "bbox": null,
          "excerpt": "short exact source wording"
        }]
      }
    },
    "review_isolation": "SOURCE_ONLY_NO_CANDIDATE",
    "contains_candidate_smiles": false,
    "release_authority": "NONE"
  }]
}
```

Return exactly one result for every requested category. Use:

- `FOUND`: one unambiguous fact is present;
- `SOURCE_CONFLICT`: two or more source-bound facts conflict; preserve all;
- `NOT_FOUND`: readable sources were searched and the fact is absent;
- `SOURCE_UNREADABLE`: the relevant source cannot be read reliably.

For `FOUND` and `SOURCE_CONFLICT`, provide non-empty `facts` and at least one
source location. For `NOT_FOUND` and `SOURCE_UNREADABLE`, keep `facts` empty.

Useful fact keys include:

- `compound_label`, `systematic_name`, `molecular_formula`, `hrms_text`;
- `locants`, `substituents`, `ring_size`, `attachment_position`;
- `protecting_group_events`;
- `stereo_descriptor`, `stereo_evidence_type`, `xray_reference`;
- `reaction_participants`, `participant_roles`, `conditions`, `yield`, `ee`;
- `definitions`;
- `same_identity_labels` and `conflicting_identity_labels`.

## Prohibitions

Never return:

- any field whose name contains `smiles`, `candidate`, `molscribe`, `ocsr`,
  `model`, `ranking`, `confidence`, `review`, `repair`, or `release`;
- a proposed structure, a candidate comparison, or a correctness verdict;
- inferred facts without an exact requested source location;
- a copied historical decision as current evidence.

The program validates hashes and imports facts as evidence only. It then reruns
program checks and creates a separate blinded Universal Reviewer request.
