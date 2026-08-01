# Field-level condition contract

Use this contract for every `CODEX_DIRECT_DELIVERY` v5 reaction. It is
non-formal evidence metadata and never changes a structure or release state.

## Layering

`condition_details` may appear in:

1. `record_defaults` for a paper-wide general procedure;
2. `source_catalog[figure_id]` for a Scheme, table, or scope shared condition;
3. an individual record for a footnote or compound-specific SI procedure.

The exporter merges those layers field by field. A later populated value that
differs from an earlier value becomes `SOURCE_CONFLICT` unless the later field
is an explicit applicability override with `applies_as_override: true`.

## JSON shape

```json
{
  "condition_details": {
    "bundle_version": "condition-details-1.0.0",
    "fields": {
      "catalyst": {
        "value": "CPA5",
        "status": "EXPLICIT",
        "sources": [
          {
            "source_ref": "main page 3, Scheme 2 caption",
            "source_excerpt": "CPA5 (5 mol%)",
            "source_image_sha256": "<64 lowercase hex>",
            "source_pdf_sha256": "<64 lowercase hex>",
            "page": 3,
            "bbox": [0, 0, 100, 100]
          }
        ],
        "note": ""
      },
      "catalyst_loading_mol_percent": {
        "value": "5",
        "status": "EXPLICIT",
        "sources": [
          {
            "source_ref": "main page 3, Scheme 2 caption",
            "source_excerpt": "CPA5 (5 mol%)",
            "source_image_sha256": "<64 lowercase hex>"
          }
        ]
      },
      "temperature_C": {
        "value": "35",
        "status": "EXPLICIT",
        "applies_as_override": true,
        "sources": [
          {
            "source_ref": "Scheme 2 footnote a, applies to 3nb",
            "source_excerpt": "35 °C",
            "source_image_sha256": "<64 lowercase hex>"
          }
        ]
      },
      "pressure": {
        "value": "",
        "status": "NOT_FOUND",
        "sources": []
      }
    },
    "raw_source_texts": [
      {
        "text": "1 (0.05 mmol), 2 (1.25 equiv), CPA5 (5 mol%), ...",
        "sources": [
          {
            "source_ref": "main page 3, Scheme 2 caption",
            "source_image_sha256": "<64 lowercase hex>"
          }
        ]
      }
    ]
  }
}
```

For an unresolved main/SI conflict, do not choose a preferred value:

```json
{
  "reactant_2_equiv": {
    "value": "",
    "status": "SOURCE_CONFLICT",
    "observations": [
      {
        "value": "1.25",
        "sources": [
          {
            "source_ref": "main Scheme 2 caption",
            "source_excerpt": "2 (1.25 equiv)",
            "source_image_sha256": "<64 lowercase hex>"
          }
        ]
      },
      {
        "value": "1.2",
        "sources": [
          {
            "source_ref": "SI section 4.1",
            "source_excerpt": "2 (1.2 equiv)",
            "source_pdf_sha256": "<64 lowercase hex>"
          }
        ]
      }
    ]
  }
}
```

## Supported fields

- `reactant_1_amount_mmol`
- `reactant_1_equiv`
- `reactant_2_amount_mmol`
- `reactant_2_equiv`
- `reactant_stoichiometry`
- `reagents_and_equivalents`
- `catalyst`
- `catalyst_loading_mol_percent`
- `catalyst_smiles`
- `cocatalyst`
- `ligand`
- `ligand_loading_mol_percent`
- `base`
- `additives`
- `solvent`
- `solvent_ratio`
- `solvent_volume_mL`
- `concentration_M`
- `temperature_C`
- `time_h`
- `atmosphere`
- `pressure`
- `vessel`
- `irradiation`
- `current_or_potential`
- `workup_purification`
- `conditions_raw_source`

## Status meanings

- `EXPLICIT`: directly stated in the bound source.
- `CALCULATED`: arithmetic result from stated source quantities; include the
  calculation in `note`.
- `INHERITED`: inherited from an explicitly bound general/shared procedure.
- `NOT_FOUND`: actively sought in main text/SI but not found.
- `NOT_APPLICABLE`: genuinely irrelevant to this reaction.
- `SOURCE_CONFLICT`: two or more source-bound values disagree.
- `PARTIAL_EVIDENCE`: a value is visible but its role, applicability, or
  provenance is incomplete.

Every `EXPLICIT`, `CALCULATED`, `INHERITED`, or conflict observation needs a
source reference and a valid source image or PDF SHA-256. Never infer a missing
value from chemical convention, and never turn a catalyst, ligand, solvent, or
additive name into a SMILES without source/registry evidence.

## Required deterministic compilation path

Do not build conditions with a paper-specific Python script. Create a compact
reviewed manifest, bind it to immutable inputs, and compile it:

```powershell
python -m chem_workflow condition-observations-import `
  --manifest D:\run\condition_observation_manifest.json `
  --reaction-records D:\run\decisions_or_reaction_records.json `
  --source-pdf D:\paper\main.pdf `
  --output-root D:\run `
  --run-id paper-condition-observations

python -m chem_workflow condition-structure `
  --condition-observations D:\run\paper-condition-observations\artifacts\semantic_condition_observer\condition_observations.artifact.json `
  --output-root D:\run `
  --run-id paper-condition-structuring
```

The importer computes the PDF hash and the SHA-256 of every unchanged reaction
record. The compiler rejects duplicate IDs, unknown selector targets, empty
selectors, invalid optimization targeting, missing calculation receipts, and
unsupported fields. These errors remain visible and never delete a reaction
row.

Pass the compiled artifact into non-formal delivery:

```powershell
python -m chem_workflow codex-direct-delivery `
  --decisions D:\run\decisions.json `
  --source-pdf D:\paper\main.pdf `
  --condition-structuring D:\run\paper-condition-structuring\artifacts\condition_structuring\condition_structuring.artifact.json `
  --output-root D:\run `
  --run-id paper-delivery
```

The exporter requires exact `document_id`, `reaction_id`, and source-record
hash agreement. It may copy only `condition_details` and `result_details`; it
does not alter reactant/product SMILES, stereo, top-level results, structure
state, or release flags.

## Manifest shape

Every reaction record in the source file must be classified. Optimization
entries that are not ordinary reaction records belong in
`additional_records`.

```json
{
  "document_id": "paper-id",
  "records": [
    {"reaction_id": "scheme2-3nb", "record_class": "MAIN_SCOPE_PRODUCT"},
    {"reaction_id": "scheme2-3ob", "record_class": "MAIN_SCOPE_PRODUCT"},
    {"reaction_id": "scheme2-3pb", "record_class": "MAIN_SCOPE_PRODUCT"}
  ],
  "additional_records": [
    {
      "reaction_id": "table1-entry-1",
      "record_class": "OPTIMIZATION",
      "source_figure_id": "table-1",
      "product_label": "entry 1",
      "scheme": "Table 1"
    }
  ],
  "observations": [
    {
      "observation_id": "scheme2-temperature-default",
      "field": "temperature_C",
      "value": 24,
      "evidence_status": "EXPLICIT",
      "layer": "FIGURE_TEMPLATE",
      "applies_to": {
        "all_records": false,
        "reaction_ids": [],
        "product_labels": [],
        "figure_ids": ["scheme-2"],
        "record_classes": []
      },
      "excludes": {
        "all_records": false,
        "reaction_ids": [],
        "product_labels": [],
        "figure_ids": [],
        "record_classes": []
      },
      "applies_as_override": false,
      "sources": [
        {
          "source_ref": "main page 4, Scheme 2 caption",
          "source_excerpt": "24 °C",
          "page": 4,
          "bbox": [100, 100, 800, 180]
        }
      ],
      "raw_text": "Conditions: ... 24 °C ...",
      "note": "",
      "calculation": null
    },
    {
      "observation_id": "scheme2-nitrile-temperature",
      "field": "temperature_C",
      "value": 35,
      "evidence_status": "EXPLICIT",
      "layer": "FIGURE_TEMPLATE",
      "applies_to": {
        "all_records": false,
        "reaction_ids": [],
        "product_labels": ["3nb", "3ob", "3pb"],
        "figure_ids": ["scheme-2"],
        "record_classes": []
      },
      "excludes": {
        "all_records": false,
        "reaction_ids": [],
        "product_labels": [],
        "figure_ids": [],
        "record_classes": []
      },
      "applies_as_override": true,
      "sources": [
        {
          "source_ref": "main page 4, Scheme 2 footnote",
          "source_excerpt": "marked examples were run at 35 °C",
          "page": 4
        }
      ],
      "raw_text": "marked examples were run at 35 °C",
      "note": "Applies exactly to the three marked nitrile products.",
      "calculation": null
    }
  ]
}
```

Selectors use AND across populated dimensions and OR within a dimension. Thus
the second example means “the listed three labels within Scheme 2.” A source
without its own image/PDF hash inherits the exact PDF hash supplied to the
importer.

Use `PAPER_DEFAULT` only with an explicit whole-paper selector. Use
`OPTIMIZATION_ROW` only for `record_class=OPTIMIZATION`. Put conversion, yield,
ee, er, dr, and selectivity into result observations; the compiler keeps them
in `result_details` and optimization output rather than mixing optimization
rows into the substrate scope.
