# Embedded Universal Reviewer contract

Use this contract when the separate `$chem-universal-structure-reviewer` Skill
is not installed. Start exactly one fresh-context Reviewer for exactly one
dispatch request. Give it only the dispatch request path, this contract, and
the receipt output directory.

## Isolation and input

- Read the request JSON strictly as UTF-8.
- Read only the request and the source crop/RDKit render paths declared in it.
- Do not inspect the canonical request, dispatch manifest, parent conversation,
  candidate origin, model outputs, ranking, confidence, history, or release
  state.
- Verify the request contract is
  `chem_workflow.ai_universal_structure_reviewer_request/v3`.
- Reject a dispatch request that exposes `program_preflight_checks`, any
  program PASS/FAIL verdict, issue code, Generator history, confidence, or
  candidate ranking. Review only the raw `objective_facts`.
- Stop without a receipt if the context is not fresh or a declared file/hash
  cannot be read.

## Required review

Compare the source crop, candidate SMILES, RDKit render, and embedded semantic
evidence. Fill every exact key in `required_audit_dimensions` using:

```json
{
  "status": "PASS|FAIL|NOT_APPLICABLE|INSUFFICIENT_EVIDENCE",
  "observations": ["source-bound observation"],
  "evidence_refs": ["declared request evidence"]
}
```

Also fill every exact key in `required_semantic_checks` with the same object
shape. Decide formula/HRMS, name/scaffold/substitution, protecting-group
lifecycle, stereochemistry, and cross-page identity independently.

Return only `PASS`, `REPAIR`, `REJECT`, or `INSUFFICIENT_EVIDENCE`.
`PASS` is legal only when every audit dimension and semantic check is `PASS` or
`NOT_APPLICABLE`.

For `REPAIR`, return one bounded `repair_instructions` string and exactly one
repair mode:

- `SMILES_CANDIDATE`: use one complete `repaired_smiles` for a local
  connectivity/identity correction and set `stereo_cip_targets` to null.
- `STEREO_CIP_TARGETS`: set `repaired_smiles` to null and provide one or more
  exact `{source_locant, atom_index, descriptor, evidence_refs}` objects. Use
  the atom-indexed RDKit render to bind every locant. Descriptors are only
  `R` or `S`; atom indices and source locants must each be unique.

Never place literal `@` or `@@` in a stereo-only repair. The orchestrator's
pinned RDKit executor owns that encoding. For every non-REPAIR decision,
`repair_instructions`, `repair_mode`, `repaired_smiles`, and
`stereo_cip_targets` must all be null.

## Receipt

Write exactly:

```json
{
  "receipts": [
    {
      "response_contract": "chem_workflow.ai_universal_structure_reviewer_response/v3",
      "structure_id": "<request structure_id>",
      "request_sha256": "<chem_workflow.io.sha256_value(dispatch request)>",
      "decision": "PASS|REPAIR|REJECT|INSUFFICIENT_EVIDENCE",
      "audits": {},
      "semantic_checks": {},
      "repair_instructions": null,
      "repair_mode": null,
      "repaired_smiles": null,
      "stereo_cip_targets": null,
      "review_isolation": "FRESH_CONTEXT",
      "release_authority": "NONE"
    }
  ]
}
```

Use every requested audit and semantic key exactly once. Do not add fields.
