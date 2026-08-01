# Universal Reviewer contract

## Input requirements

Require these request fields:

- `request_contract = chem_workflow.ai_universal_structure_reviewer_request/v3`;
- `structure_id` and `segment_id`;
- `source_crop` and `source_crop_sha256`;
- `candidate_smiles`, `rdkit_render`, and its matching hash;
- systematic name, formula/HRMS, reaction context, and stereo evidence when available;
- raw objective structure, name/formula, and reaction-mapping facts without program conclusions;
- all five required delegated semantic checks;
- all ten required audit dimensions;
- blindness declarations;
- allowed decisions;
- `release_authority = NONE`.

Do not search neighboring run directories for omitted context. Parse the
request as UTF-8 before resolving declared paths. A path that becomes mojibake
only because a Windows shell used its legacy encoding is a reader error, not
missing evidence.

The dispatch request must not expose program PASS/FAIL conclusions, issue
codes, candidate origin, model/checkpoint metadata, raw model outputs,
candidate selection or ranking, prior review results, repair history,
confidence, release state, or a general context-bundle path. Only the source
crop, atom-indexed RDKit render, and origin-neutral evidence explicitly
declared by the request are admissible.

Accept exactly one request per fresh Reviewer context. Write the receipt to
the output directory supplied by the orchestrator. Do not ask the user to copy
the request or response between tasks.

## Audit entry format

Use each exact key from `required_audit_dimensions` and
`required_semantic_checks`. Give every key an object:

```json
{
  "status": "PASS|FAIL|NOT_APPLICABLE|INSUFFICIENT_EVIDENCE",
  "observations": ["source-bound observation"],
  "evidence_refs": ["source crop, text, or render reference"]
}
```

## Response format

```json
{
  "receipts": [
    {
      "response_contract": "chem_workflow.ai_universal_structure_reviewer_response/v3",
      "structure_id": "...",
      "request_sha256": "...",
      "decision": "PASS|REPAIR|REJECT|INSUFFICIENT_EVIDENCE",
      "audits": {
        "scaffold": {},
        "ring_connectivity": {},
        "functional_groups_and_bond_orders": {},
        "substituents_and_positions": {},
        "elements_abbreviations_protecting_groups": {},
        "reaction_pairing": {},
        "bond_changes_atom_sources_reaction_type": {},
        "condition_roles": {},
        "stereochemistry": {},
        "stereo_lifecycle": {}
      },
      "semantic_checks": {
        "formula_hrms": {},
        "name_scaffold_substitution": {},
        "protecting_group_lifecycle": {},
        "stereochemistry": {},
        "cross_page_identity": {}
      },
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

Compute `request_sha256` using
`chem_workflow.io.sha256_value(dispatch_request)`. Do not hash the path or a
noncanonical serialization.

For `REPAIR`, provide a bounded source-to-render difference and choose exactly
one mode:

- `SMILES_CANDIDATE`: return one complete `repaired_smiles` for a bounded
  connectivity/identity correction and set `stereo_cip_targets` to null.
- `STEREO_CIP_TARGETS`: set `repaired_smiles` to null and return one or more
  objects with the exact keys `source_locant`, `atom_index`, `descriptor`, and
  `evidence_refs`. Descriptors are `R` or `S`; source locants and atom indices
  must each be unique.

For a multi-center claim such as `(1R,3R,5R)`, bind every source locant to the
atom index shown in the atom-indexed RDKit render. Do not infer a match from an
unordered descriptor set. Never return literal `@` or `@@` for a stereo-only
repair; the pinned RDKit executor generates those tags.

For every non-REPAIR decision, `repair_instructions`, `repair_mode`,
`repaired_smiles`, and `stereo_cip_targets` must all be null. `PASS` is invalid
unless every audit and delegated semantic check is `PASS` or
`NOT_APPLICABLE`.

If the current context is not isolated, write no decision receipt. Report that
a fresh Reviewer task is required.
