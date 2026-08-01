"""Compatibility import for the isolated Scope Reaction Instance v2 preflight.

The v1 builder never calls this module.  Keeping this import-only shim avoids
two inconsistent preflight implementations during the migration.
"""

from chem_workflow.modules.reaction_instances_v2.preflight import CONTRACT_MISMATCH, audit_v1_pair_tasks, validate_v2_artifact

__all__ = ["CONTRACT_MISMATCH", "audit_v1_pair_tasks", "validate_v2_artifact"]
