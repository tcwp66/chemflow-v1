# Structure accuracy regression

Use this reference when the environment accuracy smoke is blocked or when a
candidate may have inherited a neighbouring structure.

## Required runtime baseline

- Require `structure-delta-validator-1.1.0` or newer.
- Preserve the raw HRMS formula and adduct.
- Normalize supported `[M+H]`, `[M+Na]`, and `[M+K]` ion formulas to the
  neutral formula before comparing them with RDKit.
- Extract explicit halogen identities from the source-bound systematic name.
  A missing named element is `KEY_FRAGMENT_MISSING`.
- Treat formula and key-fragment failures as objective. AI cannot override
  them.
- Leave a locant that cannot be mapped deterministically as
  `INSUFFICIENT_EVIDENCE`; provide the comparison facts to the blinded
  Universal Reviewer.

## Guan 2024 compound 2s fixture

Source-bound evidence:

- name: `(S)-(2-Bromo-4-fluorophenyl)(phenyl)methanol (2s)`;
- HRMS: `C13H10BrFNaO [M+Na]+`;
- neutral formula: `C13H10BrFO`;
- text and RDKit CIP target: `S`.

The historical wrong candidate
`Cc1ccc([C@@H](O)c2ccccc2)c(Br)c1` must fail with both
`FORMULA_MISMATCH` and `KEY_FRAGMENT_MISSING`.

The corrected candidate
`O[C@@H](c1ccccc1)c1ccc(F)cc1Br` must pass the objective formula and
key-fragment checks. Its 4-fluoro locant remains semantic evidence until a
blinded Reviewer compares the source crop and RDKit render.

## Crop contradiction fixture

A crop record containing all of:

- top-level `status=CROP_PASS`;
- `margin_status=INSUFFICIENT_MARGIN`;
- `native_resolution_status=LOW_RESOLUTION`;
- `ocsr_input_preflight.status=RECROP_REQUIRED`;

must produce `field_statuses.crop_status=FAIL`. Recrop or rerender, rerun
Crop-QC on the actual selected image, and only then resume OCSR.

Run:

```text
python -X utf8 <skill>/scripts/run_accuracy_smoke.py \
  --project-root <chem-literature-workflow>
```
