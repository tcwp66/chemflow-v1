from chem_workflow.schemas.common import artifact_schema

RESOLUTION_SCHEMA_NAME = "chem_workflow.structure_resolution"
VALIDATION_SCHEMA_NAME = "chem_workflow.validation"

STRUCTURE_RESOLUTION_SCHEMA = artifact_schema(
    RESOLUTION_SCHEMA_NAME,
    {
        "type": "object",
        "required": ["resolutions"],
        "properties": {
            "resolutions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": [
                        "target_id",
                        "resolution_status",
                        "selected_candidate_id",
                        "selected_smiles",
                        "provenance_ids",
                        "conflict_codes",
                    ],
                    "properties": {
                        "target_id": {"type": "string"},
                        "resolution_status": {
                            "enum": ["DUAL_OCSR_AGREEMENT", "SINGLE_CANDIDATE", "MODEL_CONFLICT", "UNRESOLVED", "NOT_RUN"]
                        },
                        "selected_candidate_id": {"type": ["string", "null"]},
                        "selected_smiles": {"type": ["string", "null"]},
                        "provenance_ids": {"type": "array", "items": {"type": "string"}},
                        "conflict_codes": {"type": "array", "items": {"type": "string"}},
                    },
                    "additionalProperties": False,
                },
            }
        },
        "additionalProperties": False,
    },
)

VALIDATION_SCHEMA = artifact_schema(
    VALIDATION_SCHEMA_NAME,
    {
        "type": "object",
        "required": ["structure_checks", "reaction_checks"],
        "properties": {
            "structure_checks": {"type": "array", "items": {"type": "object"}},
            "reaction_checks": {"type": "array", "items": {"type": "object"}},
        },
        "additionalProperties": False,
    },
)
