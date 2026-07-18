from chem_workflow.schemas.chemical_semantics import CHEMICAL_SEMANTICS_SCHEMA
from chem_workflow.schemas.aho_export import AHO_CSV_EXPORT_SCHEMA
from chem_workflow.schemas.symbol_definitions import SYMBOL_DEFINITIONS_SCHEMA
from chem_workflow.schemas.symbol_observation import SYMBOL_OBSERVATIONS_SCHEMA
from chem_workflow.schemas.rdkit_validation import RDKIT_VALIDATION_SCHEMA
from chem_workflow.schemas.visual_structure_review import VISUAL_STRUCTURE_REVIEW_SCHEMA
from chem_workflow.schemas.crop_qc import CROP_QC_SCHEMA
from chem_workflow.schemas.document_layout import DOCUMENT_LAYOUT_SCHEMA
from chem_workflow.schemas.multimodal_mapping import MULTIMODAL_MAPPING_SCHEMA
from chem_workflow.schemas.ocsr_candidate import OCSR_CANDIDATE_SCHEMA
from chem_workflow.schemas.reaction_graph import DELIVERY_SCHEMA, REACTION_GRAPH_SCHEMA
from chem_workflow.schemas.reaction_topology import REACTION_TOPOLOGY_SCHEMA
from chem_workflow.schemas.structure_segment import STRUCTURE_SEGMENT_SCHEMA
from chem_workflow.schemas.structure_arbitration import STRUCTURE_ARBITRATION_SCHEMA
from chem_workflow.schemas.validation import STRUCTURE_RESOLUTION_SCHEMA, VALIDATION_SCHEMA

SCHEMA_REGISTRY = {
    schema["title"]: schema
    for schema in [
        DOCUMENT_LAYOUT_SCHEMA,
        CHEMICAL_SEMANTICS_SCHEMA,
        SYMBOL_DEFINITIONS_SCHEMA,
        SYMBOL_OBSERVATIONS_SCHEMA,
        RDKIT_VALIDATION_SCHEMA,
        VISUAL_STRUCTURE_REVIEW_SCHEMA,
        REACTION_TOPOLOGY_SCHEMA,
        MULTIMODAL_MAPPING_SCHEMA,
        STRUCTURE_SEGMENT_SCHEMA,
        CROP_QC_SCHEMA,
        OCSR_CANDIDATE_SCHEMA,
        STRUCTURE_ARBITRATION_SCHEMA,
        STRUCTURE_RESOLUTION_SCHEMA,
        VALIDATION_SCHEMA,
        REACTION_GRAPH_SCHEMA,
        DELIVERY_SCHEMA,
        AHO_CSV_EXPORT_SCHEMA,
    ]
}

__all__ = ["SCHEMA_REGISTRY"]
