# DOI-bound entity knowledge base

The two registry JSONL files deliberately contain **name-only** entries. They
are exact alias records for text-role recognition, not structural claims.
`doi_entity_bindings.jsonl` is empty until a paper-specific record cites a DOI,
page/figure or block, observed label, evidence references, a reviewed binding,
and the signature of a separately evidenced registry structure.

Only an `EXTERNAL_STRUCTURE_REFERENCE` entity combined with exactly one
`DOI_ENTITY_VERIFIED` binding may supply a ligand/catalyst SMILES downstream.
The resolver returns `null` for every other case.
