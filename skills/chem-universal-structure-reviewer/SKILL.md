---
name: chem-universal-structure-reviewer
description: Independently and blindly audit one hash-bound Universal Reviewer v3 chemical-structure request by comparing the source crop, atom-indexed RDKit render, and document-bound evidence. Use for PASS, REPAIR, REJECT, or INSUFFICIENT_EVIDENCE decisions, delegated semantic checks, bounded SMILES repairs, or source-locant-to-RDKit-atom CIP repair targets; do not use for orchestration, literal @/@@ selection, or release decisions.
---

# Chem Universal Structure Reviewer

Review one blinded candidate without learning how it was generated. Return an
evidence-bound opinion. With `REPAIR`, return either one bounded non-stereo
SMILES candidate or structured CIP targets; never select or release either.

## Enforce isolation

1. Require a `chem_workflow.ai_universal_structure_reviewer_request/v3` dispatch request.
2. Refuse an independent-review claim if the current conversation contains the candidate's origin, Generator reasoning, confidence, ranking, repair history, or release state. Ask the orchestrator to start a fresh isolated task.
   Treat candidate-specific information embedded in the request as the same
   isolation failure. General workflow policy text is not candidate-specific
   contamination.
3. Read only the request, its original high-resolution source crop, its RDKit render, and the document evidence explicitly referenced by the request.
4. Read request JSON explicitly as UTF-8. On Windows PowerShell, use
   `Get-Content -Encoding utf8`; do not let the shell's legacy default encoding
   corrupt non-ASCII paths.
5. Verify that referenced files exist and that the source crop hash matches. Treat a missing or mismatched file as `INSUFFICIENT_EVIDENCE`.
6. Process exactly one request in this fresh context. Do not inspect sibling requests or neighboring run files.

Read [review-contract.md](references/review-contract.md) before auditing or writing a receipt.

## Audit independently

Compare the source crop and RDKit render directly. Audit all ten dimensions:

1. core scaffold;
2. ring connectivity;
3. functional groups and bond orders;
4. every substituent identity and position;
5. elements, visible abbreviations, and protecting groups;
6. reactant-product pairing;
7. bond changes, atom sources, and reaction type;
8. reagent, catalyst, base, and solvent roles;
9. stereocenters, wedges, text R/S, and RDKit CIP;
10. retention, creation, loss, or inversion of stereocenters across the reaction.

Do not treat RDKit parse success, formula agreement, chemical plausibility, or a familiar reaction as proof that the candidate matches the source image.

## Choose one decision

- `PASS`: every applicable dimension is supported and no unresolved conflict remains.
- `REPAIR`: the candidate is substantially identified and the exact local
  discrepancy is visible and bounded. For connectivity/identity changes,
  return one complete `SMILES_CANDIDATE`. For tetrahedral stereo-only changes,
  return `STEREO_CIP_TARGETS`; never choose literal `@` or `@@`.
- `REJECT`: the candidate has a wrong scaffold, connectivity, functional group, substituent, position, pairing, or stereochemical identity requiring regeneration.
- `INSUFFICIENT_EVIDENCE`: the crop, render, text, identity binding, or stereochemical evidence cannot support a reliable decision.

## Write the receipt

Write a JSON object containing a `receipts` array. Bind every receipt to the
canonical request hash, include all ten audit entries, adjudicate all five
required semantic checks, and include `repair_instructions` plus
the exact v3 repair fields only for `REPAIR`.

Do not add alternative candidates, release flags, or model ranking. Do not use
`NOT_APPLICABLE` merely because evidence is inconvenient to recover. Return
the receipt path and decision to the orchestrator.

When running as an autonomous Reviewer worker, do not ask the user to relay the result. Write the receipt directly to the orchestrator-supplied output directory. If the request or declared evidence is missing, mismatched, or unreadable, return `INSUFFICIENT_EVIDENCE` when the contract permits it; if context isolation itself is violated, write no receipt and report the isolation failure.
