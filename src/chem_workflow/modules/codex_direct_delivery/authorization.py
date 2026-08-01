"""Resolve user authorization for non-formal Codex direct delivery.

Direct delivery always records the supplied PDF hash and never grants formal
release.  The release policy can either retain a historical, document-specific
authorization or define one explicit user-approved authorization for all
documents.  Keeping the resolution in one module prevents the direct OCSR and
CSV paths from interpreting policy scope differently.
"""

from __future__ import annotations

from typing import Any


CODEX_DIRECT_DELIVERY_MODE = "CODEX_DIRECT_DELIVERY"
GLOBAL_AUTHORIZATION_KEY = "codex_direct_delivery_global_authorization"
GLOBAL_AUTHORIZATION_SCOPE = "ALL_DOCUMENTS"


def resolve_direct_delivery_authorization(
    policy: dict[str, Any], *, document_id: str, source_pdf_sha256: str
) -> dict[str, Any]:
    """Return the applicable direct-delivery authorization without weakening hash capture.

    A document-specific authorization remains supported for historical runs.
    Otherwise, an explicit user-approved ``ALL_DOCUMENTS`` authorization permits
    future PDFs without adding a SHA-256 entry to the policy first.  The caller
    must still bind the decision and final manifest to ``source_pdf_sha256``.
    """

    if not document_id:
        raise ValueError("document_id must be non-empty")
    if not source_pdf_sha256:
        raise ValueError("source_pdf_sha256 must be non-empty")

    for override in policy.get("codex_direct_delivery_overrides", []):
        if not isinstance(override, dict):
            continue
        if (
            override.get("authorized_by_user") is True
            and override.get("document_id") == document_id
            and override.get("source_pdf_sha256") == source_pdf_sha256
            and override.get("delivery_mode") == CODEX_DIRECT_DELIVERY_MODE
        ):
            return override

    global_authorization = policy.get(GLOBAL_AUTHORIZATION_KEY)
    if (
        isinstance(global_authorization, dict)
        and global_authorization.get("authorized_by_user") is True
        and global_authorization.get("delivery_mode") == CODEX_DIRECT_DELIVERY_MODE
        and global_authorization.get("scope") == GLOBAL_AUTHORIZATION_SCOPE
    ):
        return global_authorization

    raise ValueError(
        "No user-authorized CODEX_DIRECT_DELIVERY authorization applies to this document."
    )
