"""Deterministic reaction-level checks for Codex direct delivery.

The direct route is deliberately non-formal, but it still must not turn a
product-side crop into an invented substrate.  This module validates the
audited reaction template, the substrate-to-product atom preservation claim,
and document-specific topology assertions before a CSV can be emitted.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any


REACTION_AUDIT_VERSION = "2.1.0"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ROLE_CONFIRMED = "CODEX_VISUALLY_CONFIRMED"
_AUDIT_PASS = "CODEX_REACTION_AUDIT_PASS"
CODEX_CONFIDENCE_STATUS = "NOT_CALIBRATED"
_TOPOLOGY_FIELDS = (
    "assertion_id",
    "kind",
    "anchor_smarts",
    "anchor_atom_index",
    "target_smarts",
    "target_atom_indices",
    "expected_min_bond_distance",
)
_DEPARTURE_FIELDS = (
    "departure_id",
    "anchor_smarts",
    "anchor_atom_index",
    "departing_atom_indices",
)
_GRAPH_ASSERTION_FIELDS = (
    "assertion_id",
    "kind",
    "expected_substrate_smiles",
)
_GRAPH_ASSERTION_EXACT = "EXACT_REACTANT_COMPONENT"
_GRAPH_ASSERTION_PHOSPHONIUM = "PHOSPHONIUM_DEPARTURE_TO_PRODUCT"
_BORANE_NONE = "NONE"
_BORANE_COMPLEX = "PHOSPHINE_BORANE"
_EXPLICIT_P_STEREO = re.compile(r"\[P(?:@@?|@)[^\]]*\]")
_P_IMAGE_CONFIRMED_UNASSIGNED = "P_STEREO_IMAGE_CONFIRMED_ABSOLUTE_LABEL_NOT_TEXT_ASSIGNED"


class ReactionAuditError(ValueError):
    """Raised when a direct-delivery reaction lacks auditable support."""


def canonical_smiles(smiles: str) -> str:
    """Return the strict RDKit graph identity used by direct-delivery audits.

    This intentionally normalizes the *graph*, rather than trusting the ring
    digits or branch spelling of a supplied SMILES.  It is public so a
    document-specific decision builder can archive its expected graph identity
    without implementing a second, string-based normalizer.
    """

    chem = _rdkit()
    return _canonical_molecule(_molecule(smiles, "smiles", chem), chem)


def build_phosphonium_substrate_smiles(
    neutral_product_smiles: str,
    departing_ligand_smiles: str,
    *,
    phosphorus_index: int = 1,
    ligand_attachment_atom_index: int = 0,
) -> str:
    """Construct a tetra-coordinate phosphonium salt by joining RDKit graphs.

    Never form this structure by embedding one SMILES string inside another:
    open ring labels in the two strings can otherwise collide while still
    producing a sanitizable, but chemically different, fused graph.
    """

    chem = _rdkit()
    product = _molecule(neutral_product_smiles, "neutral_product_smiles", chem)
    ligand = _molecule(departing_ligand_smiles, "departing_ligand_smiles", chem)
    if ligand.GetNumAtoms() == 0:
        raise ReactionAuditError("departing_ligand_smiles has no atoms")
    if (
        not isinstance(ligand_attachment_atom_index, int)
        or isinstance(ligand_attachment_atom_index, bool)
        or not 0 <= ligand_attachment_atom_index < ligand.GetNumAtoms()
    ):
        raise ReactionAuditError("departing_ligand_smiles ligand_attachment_atom_index is invalid")
    p_index = _select_phosphorus(product, phosphorus_index, "neutral_product_smiles")
    if product.GetAtomWithIdx(p_index).GetDegree() != 3:
        raise ReactionAuditError(
            "neutral_product_smiles selected phosphorus must be a neutral three-coordinate phosphine"
        )
    combined = chem.CombineMols(product, ligand)
    editable = chem.RWMol(combined)
    phosphorus = editable.GetAtomWithIdx(p_index)
    phosphorus.SetFormalCharge(1)
    phosphorus.SetNoImplicit(True)
    editable.AddBond(
        p_index,
        product.GetNumAtoms() + ligand_attachment_atom_index,
        chem.BondType.SINGLE,
    )
    return _canonical_molecule(_sanitize_editable(editable, "phosphonium graph assembly", chem), chem)


def build_phosphine_borane_smiles(
    neutral_product_smiles: str,
    *,
    phosphorus_index: int = 1,
) -> str:
    """Attach a source-declared BH3 fragment through an RDKit P--B bond."""

    chem = _rdkit()
    product = _molecule(neutral_product_smiles, "neutral_product_smiles", chem)
    p_index = _select_phosphorus(product, phosphorus_index, "neutral_product_smiles")
    if product.GetAtomWithIdx(p_index).GetDegree() != 3:
        raise ReactionAuditError(
            "neutral_product_smiles selected phosphorus must be a neutral three-coordinate phosphine"
        )
    editable = chem.RWMol(product)
    phosphorus = editable.GetAtomWithIdx(p_index)
    phosphorus.SetFormalCharge(1)
    phosphorus.SetNoImplicit(True)
    boron = chem.Atom(5)
    boron.SetFormalCharge(-1)
    boron.SetNoImplicit(True)
    boron.SetNumExplicitHs(3)
    boron_index = editable.AddAtom(boron)
    editable.AddBond(p_index, boron_index, chem.BondType.SINGLE)
    return _canonical_molecule(_sanitize_editable(editable, "phosphine-borane graph assembly", chem), chem)


def validate_template_audits(value: Any) -> dict[str, dict[str, Any]]:
    """Validate source-bound reactant/product template evidence.

    Every direct decision must carry separate source crops for both sides of
    a shared template.  A product crop alone is intentionally insufficient.
    """

    if not isinstance(value, list) or not value:
        raise ReactionAuditError("decision input must contain non-empty template_audits")

    templates: dict[str, dict[str, Any]] = {}
    required = {
        "template_id",
        "source_figure_id",
        "source_image_sha256",
        "reactant_template_crop_sha256",
        "product_template_crop_sha256",
        "reactant_role_status",
        "product_role_status",
        "reactant_core_smarts",
        "required_topology_assertions",
        "codex_review_note",
    }
    chem = _rdkit()
    for position, template in enumerate(value, start=1):
        if not isinstance(template, dict):
            raise ReactionAuditError(f"template_audits[{position}] is not an object")
        missing = sorted(field for field in required if field not in template)
        if missing:
            raise ReactionAuditError(
                f"template_audits[{position}] is missing: {', '.join(missing)}"
            )
        template_id = _string(template["template_id"], f"template_audits[{position}].template_id")
        if template_id in templates:
            raise ReactionAuditError(f"duplicate template_id: {template_id}")
        _string(template["source_figure_id"], f"template_audits[{position}].source_figure_id")
        for field in (
            "source_image_sha256",
            "reactant_template_crop_sha256",
            "product_template_crop_sha256",
        ):
            _sha256(template[field], f"template_audits[{position}].{field}")
        if template["reactant_role_status"] != _ROLE_CONFIRMED:
            raise ReactionAuditError(
                f"template_audits[{position}] reactant_role_status must be {_ROLE_CONFIRMED}"
            )
        if template["product_role_status"] != _ROLE_CONFIRMED:
            raise ReactionAuditError(
                f"template_audits[{position}] product_role_status must be {_ROLE_CONFIRMED}"
            )
        core = _string(template["reactant_core_smarts"], f"template_audits[{position}].reactant_core_smarts")
        if chem.MolFromSmarts(core) is None:
            raise ReactionAuditError(f"template_audits[{position}] has invalid reactant_core_smarts")
        _topology_signatures(
            template["required_topology_assertions"],
            f"template_audits[{position}].required_topology_assertions",
        )
        _string(template["codex_review_note"], f"template_audits[{position}].codex_review_note")
        templates[template_id] = template
    return templates


def validate_reaction_audit(
    *,
    record: dict[str, Any],
    position: int,
    templates: dict[str, dict[str, Any]],
) -> list[dict[str, str]]:
    """Validate one record's reactant provenance and reaction-level checks."""

    chem, rdmcs = _rdkit(with_mcs=True)
    prefix = f"record {position}"
    template_id = _string(record.get("template_id"), f"{prefix}.template_id")
    template = templates.get(template_id)
    if template is None:
        raise ReactionAuditError(f"{prefix} references unknown template_id: {template_id}")

    for field in (
        "reactant_source_candidate_smiles",
        "reactant_repair_reason",
        "reactant_review_note",
    ):
        _string(record.get(field), f"{prefix}.{field}")
    for field in ("reactant_source_image_sha256", "reactant_source_crop_sha256"):
        _sha256(record.get(field), f"{prefix}.{field}")
    if record["reactant_source_image_sha256"] != template["source_image_sha256"]:
        raise ReactionAuditError(f"{prefix} reactant_source_image_sha256 does not match its template")
    if record["reactant_source_crop_sha256"] != template["reactant_template_crop_sha256"]:
        raise ReactionAuditError(f"{prefix} reactant_source_crop_sha256 does not match its reactant template crop")

    audit = record.get("reaction_audit")
    if not isinstance(audit, dict):
        raise ReactionAuditError(f"{prefix}.reaction_audit must be an object")
    required = {
        "audit_status",
        "template_id",
        "substrate_reactant_index",
        "atom_conservation_rule",
        "minimum_product_heavy_atom_delta",
        "topology_assertions",
        "graph_assertion",
        "codex_review_note",
    }
    missing = sorted(field for field in required if field not in audit)
    if missing:
        raise ReactionAuditError(f"{prefix}.reaction_audit is missing: {', '.join(missing)}")
    if audit["audit_status"] != _AUDIT_PASS:
        raise ReactionAuditError(f"{prefix}.reaction_audit.audit_status must be {_AUDIT_PASS}")
    if audit["template_id"] != template_id:
        raise ReactionAuditError(f"{prefix}.reaction_audit.template_id must match record.template_id")
    if audit["atom_conservation_rule"] != "SUBSTRATE_HEAVY_ATOMS_PRESERVED":
        raise ReactionAuditError(
            f"{prefix}.reaction_audit.atom_conservation_rule must be SUBSTRATE_HEAVY_ATOMS_PRESERVED"
        )
    _string(audit["codex_review_note"], f"{prefix}.reaction_audit.codex_review_note")

    reactants = _molecules(record["reactant_smiles"], f"{prefix}.reactant_smiles", chem)
    product = _molecule(record["product_smiles"], f"{prefix}.product_smiles", chem)
    substrate_index = audit["substrate_reactant_index"]
    if not isinstance(substrate_index, int) or isinstance(substrate_index, bool) or not 0 <= substrate_index < len(reactants):
        raise ReactionAuditError(f"{prefix}.reaction_audit.substrate_reactant_index is out of range")
    substrate = reactants[substrate_index]

    core = chem.MolFromSmarts(template["reactant_core_smarts"])
    if core is None or not substrate.HasSubstructMatch(core):
        raise ReactionAuditError(
            f"{prefix} substrate does not match audited template reactant_core_smarts"
        )

    # Check the source spelling before graph normalization can silently strip
    # a chemically impossible P stereotag.
    _validate_explicit_p_stereo_tags(record=record, reactants=reactants, product=product, prefix=prefix, chem=chem)

    departure = _validate_departure_contract(
        template=template,
        audit=audit,
        substrate=substrate,
        chem=chem,
        prefix=prefix,
    )
    _validate_graph_assertion(
        value=audit["graph_assertion"],
        substrate=substrate,
        product=product,
        reactant_smiles=record["reactant_smiles"],
        substrate_index=substrate_index,
        prefix=prefix,
        chem=chem,
    )
    _validate_substrate_atom_conservation(
        substrate=substrate,
        product=product,
        minimum_product_heavy_atom_delta=audit["minimum_product_heavy_atom_delta"],
        prefix=prefix,
        rdmcs=rdmcs,
        permitted_departure_atom_indices=departure,
    )
    _validate_template_topology_contract(
        required_assertions=template["required_topology_assertions"],
        record_assertions=audit["topology_assertions"],
        prefix=prefix,
    )
    _validate_topology_assertions(
        assertions=audit["topology_assertions"], molecule=substrate, prefix=prefix, chem=chem
    )
    condition_warnings = _audit_conditions(
        audit.get("condition_requirements"), record=record, prefix=prefix
    )
    _validate_declared_stereo(record=record, product=product, prefix=prefix, chem=chem)
    _validate_field_evidence(record, prefix)
    return condition_warnings


def _validate_graph_assertion(
    *,
    value: Any,
    substrate: Any,
    product: Any,
    reactant_smiles: list[str],
    substrate_index: int,
    prefix: str,
    chem: Any,
) -> None:
    """Validate graph identity, not merely RDKit parseability.

    ``EXACT_REACTANT_COMPONENT`` makes the independently transcribed,
    source-bound reactant graph a required assertion.  The phosphonium variant
    additionally proves that the supplied cation can be graph-assembled from
    the declared product core plus exactly one departing ligand, and that
    deleting that ligand returns the declared product core.
    """

    field = f"{prefix}.reaction_audit.graph_assertion"
    if not isinstance(value, dict):
        raise ReactionAuditError(f"{field} must be an object")
    missing = sorted(key for key in _GRAPH_ASSERTION_FIELDS if key not in value)
    if missing:
        raise ReactionAuditError(f"{field} is missing: {', '.join(missing)}")
    _string(value["assertion_id"], f"{field}.assertion_id")
    kind = value["kind"]
    if kind not in {_GRAPH_ASSERTION_EXACT, _GRAPH_ASSERTION_PHOSPHONIUM}:
        raise ReactionAuditError(f"{field}.kind is unsupported: {kind}")
    expected_substrate = _molecule(value["expected_substrate_smiles"], f"{field}.expected_substrate_smiles", chem)
    if _canonical_molecule(substrate, chem) != _canonical_molecule(expected_substrate, chem):
        raise ReactionAuditError(
            f"{prefix} substrate graph differs from its independently asserted reactant graph"
        )
    if kind == _GRAPH_ASSERTION_EXACT:
        return

    required = {
        "expected_product_core_smiles",
        "expected_departing_ligand_smiles",
        "expected_counterion_smiles",
        "counterion_reactant_index",
        "product_derivatization",
        "phosphorus_index",
        "departing_ligand_attachment_atom_index",
    }
    missing = sorted(key for key in required if key not in value)
    if missing:
        raise ReactionAuditError(f"{field} is missing for {_GRAPH_ASSERTION_PHOSPHONIUM}: {', '.join(missing)}")
    phosphorus_index = value["phosphorus_index"]
    if not isinstance(phosphorus_index, int) or isinstance(phosphorus_index, bool) or phosphorus_index < 1:
        raise ReactionAuditError(f"{field}.phosphorus_index must be a positive integer")
    ligand_attachment_atom_index = value["departing_ligand_attachment_atom_index"]
    if (
        not isinstance(ligand_attachment_atom_index, int)
        or isinstance(ligand_attachment_atom_index, bool)
        or ligand_attachment_atom_index < 0
    ):
        raise ReactionAuditError(f"{field}.departing_ligand_attachment_atom_index must be a non-negative integer")
    expected_core = _molecule(value["expected_product_core_smiles"], f"{field}.expected_product_core_smiles", chem)
    expected_ligand = _molecule(value["expected_departing_ligand_smiles"], f"{field}.expected_departing_ligand_smiles", chem)
    expected_counterion = _molecule(value["expected_counterion_smiles"], f"{field}.expected_counterion_smiles", chem)
    derivatization = value["product_derivatization"]
    if derivatization not in {_BORANE_NONE, _BORANE_COMPLEX}:
        raise ReactionAuditError(f"{field}.product_derivatization is unsupported: {derivatization}")

    assembled = build_phosphonium_substrate_smiles(
        value["expected_product_core_smiles"],
        value["expected_departing_ligand_smiles"],
        phosphorus_index=phosphorus_index,
        ligand_attachment_atom_index=ligand_attachment_atom_index,
    )
    if _canonical_molecule(expected_substrate, chem) != canonical_smiles(assembled):
        raise ReactionAuditError(
            f"{prefix} asserted phosphonium graph is not the RDKit graph assembly of its product core and departing ligand"
        )

    counterion_index = value["counterion_reactant_index"]
    if (
        not isinstance(counterion_index, int)
        or isinstance(counterion_index, bool)
        or not 0 <= counterion_index < len(reactant_smiles)
        or counterion_index == substrate_index
    ):
        raise ReactionAuditError(f"{field}.counterion_reactant_index is invalid")
    actual_counterion = _molecule(
        reactant_smiles[counterion_index],
        f"{prefix}.reactant_smiles[{counterion_index + 1}]",
        chem,
    )
    if _canonical_molecule(actual_counterion, chem) != _canonical_molecule(expected_counterion, chem):
        raise ReactionAuditError(f"{prefix} counterion graph differs from its asserted source-bound counterion")

    phosphonium_centres = [
        atom for atom in substrate.GetAtoms()
        if atom.GetAtomicNum() == 15 and atom.GetFormalCharge() == 1 and atom.GetDegree() == 4
    ]
    if len(phosphonium_centres) != 1:
        raise ReactionAuditError(f"{prefix} substrate does not contain the asserted four-coordinate P+ centre")

    expected_core_smiles = _canonical_molecule(expected_core, chem)
    product_core = product
    if derivatization == _BORANE_COMPLEX:
        expected_borane = build_phosphine_borane_smiles(
            value["expected_product_core_smiles"], phosphorus_index=phosphorus_index
        )
        if _canonical_molecule(product, chem) != canonical_smiles(expected_borane):
            raise ReactionAuditError(f"{prefix} product does not match its asserted phosphine-borane graph")
        product_core = _strip_single_phosphine_borane(product, chem, f"{prefix}.product")
    elif _contains_phosphine_borane(product):
        raise ReactionAuditError(f"{prefix} product contains a P--BH3 adduct but graph assertion declares NONE")
    if _canonical_molecule(product_core, chem) != expected_core_smiles:
        raise ReactionAuditError(f"{prefix} product core differs from its asserted source-bound product graph")

    retained_core_connectivity = _canonical_connectivity(expected_core, chem)
    residues = _remove_departing_ligand_graphs(substrate, expected_ligand, chem)
    if retained_core_connectivity not in residues:
        raise ReactionAuditError(
            f"{prefix} deleting the asserted P-bound departing ligand does not recover the asserted product core"
        )
    if len(residues) != 1:
        raise ReactionAuditError(
            f"{prefix} asserted departing ligand has non-equivalent graph-removal outcomes"
        )


def _audit_conditions(value: Any, *, record: dict[str, Any], prefix: str) -> list[dict[str, str]]:
    """Audit condition completeness without withholding an otherwise valid reaction.

    Conditions are useful metadata, not structural identity evidence.  A
    source may disclose only a caption or refer to a general procedure, so a
    missing term must be visible in the audit trail rather than blocking CSV
    delivery.  Structural, graph, provenance and stereo gates remain hard.
    """

    field = f"{prefix}.reaction_audit.condition_requirements"
    warnings: list[dict[str, str]] = []
    if value is None:
        value = []
        warnings.append({
            "code": "CONDITION_REQUIREMENTS_NOT_DECLARED",
            "message": f"{field} was not declared; exported conditions are source-visible terms only",
        })
    if not isinstance(value, list):
        raise ReactionAuditError(f"{field} must be a list when supplied")
    conditions_value = record.get("conditions")
    conditions = "" if conditions_value is None else _string(conditions_value, f"{prefix}.conditions")
    if "standard conditions" in conditions.casefold():
        warnings.append({
            "code": "CONDITION_PLACEHOLDER_UNRESOLVED",
            "message": f"{prefix}.conditions retains an unresolved 'standard conditions' placeholder",
        })
    evidence = record.get("field_evidence")
    condition_sources = evidence.get("conditions", {}).get("sources", []) if isinstance(evidence, dict) else []
    excerpts = "\n".join(
        str(source.get("source_excerpt") or "")
        for source in condition_sources
        if isinstance(source, dict)
    ).casefold()
    for index, raw_term in enumerate(value, start=1):
        term = _string(raw_term, f"{field}[{index}]")
        normalized = term.casefold()
        if normalized not in conditions.casefold():
            warnings.append({
                "code": "CONDITION_TERM_NOT_EXPORTED",
                "message": f"{prefix}.conditions omits declared source term: {term}",
            })
        if normalized not in excerpts:
            warnings.append({
                "code": "CONDITION_TERM_NOT_EVIDENCED",
                "message": f"{prefix}.field_evidence.conditions does not cite declared source term: {term}",
            })
    return warnings


def _validate_declared_stereo(*, record: dict[str, Any], product: Any, prefix: str, chem: Any) -> None:
    status = _string(record.get("stereo_status"), f"{prefix}.stereo_status")
    if "P_STEREOCHEMISTRY_NOT_ENCODED" in status:
        raise ReactionAuditError(f"{prefix} declares source-assigned P stereochemistry but does not encode it")
    if "P_STEREOCHEMISTRY" not in status and _P_IMAGE_CONFIRMED_UNASSIGNED not in status:
        return
    phosphorus = [atom for atom in product.GetAtoms() if atom.GetAtomicNum() == 15]
    if not phosphorus or all(str(atom.GetChiralTag()) == "CHI_UNSPECIFIED" for atom in phosphorus):
        raise ReactionAuditError(f"{prefix} declares source-assigned P stereochemistry without a chiral P graph")


def _validate_explicit_p_stereo_tags(*, record: dict[str, Any], reactants: list[Any], product: Any, prefix: str, chem: Any) -> None:
    """Reject a syntactic P stereotag when the phosphorus is not stereogenic.

    RDKit can sanitize a phosphonium SMILES containing duplicate ligands and
    silently discard its ``@`` tag.  The audit must inspect the original
    spelling *and* the molecular graph: a three-coordinate P requires three
    distinct ligand graphs and a four-coordinate P requires four.
    """

    raw_items = [("product_smiles", record.get("product_smiles"), product)]
    raw_items.extend(
        (f"reactant_smiles[{index}]", raw, reactants[index])
        for index, raw in enumerate(record.get("reactant_smiles", []))
    )
    for field, raw, molecule in raw_items:
        if not isinstance(raw, str) or not _EXPLICIT_P_STEREO.search(raw):
            continue
        tagged = [atom for atom in molecule.GetAtoms() if atom.GetAtomicNum() == 15 and str(atom.GetChiralTag()) != "CHI_UNSPECIFIED"]
        if not tagged:
            raise ReactionAuditError(f"{prefix}.{field} uses a non-stereogenic P@/P@@ tag")
        if any(not _phosphorus_has_distinct_ligands(molecule, atom.GetIdx(), chem) for atom in tagged):
            raise ReactionAuditError(f"{prefix}.{field} uses a non-stereogenic P@/P@@ tag with duplicate ligand graphs")


def _phosphorus_has_distinct_ligands(molecule: Any, phosphorus_index: int, chem: Any) -> bool:
    phosphorus = molecule.GetAtomWithIdx(phosphorus_index)
    neighbors = [atom.GetIdx() for atom in phosphorus.GetNeighbors()]
    if len(neighbors) not in (3, 4):
        return False
    signatures: list[str] = []
    for neighbor in neighbors:
        visited: set[int] = set()
        frontier = [neighbor]
        while frontier:
            atom_index = frontier.pop()
            if atom_index == phosphorus_index or atom_index in visited:
                continue
            visited.add(atom_index)
            frontier.extend(
                adjacent.GetIdx() for adjacent in molecule.GetAtomWithIdx(atom_index).GetNeighbors()
                if adjacent.GetIdx() != phosphorus_index and adjacent.GetIdx() not in visited
            )
        signatures.append(
            chem.MolFragmentToSmiles(
                molecule,
                atomsToUse=sorted(visited),
                rootedAtAtom=neighbor,
                canonical=True,
                isomericSmiles=False,
            )
        )
    return len(signatures) == len(set(signatures))


def _departure_signature(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ReactionAuditError(f"{field} must be an object when supplied")
    missing = sorted(key for key in _DEPARTURE_FIELDS if key not in value)
    if missing:
        raise ReactionAuditError(f"{field} is missing: {', '.join(missing)}")
    _string(value["departure_id"], f"{field}.departure_id")
    _string(value["anchor_smarts"], f"{field}.anchor_smarts")
    anchor_index = value["anchor_atom_index"]
    departing_indices = value["departing_atom_indices"]
    if not isinstance(anchor_index, int) or isinstance(anchor_index, bool) or anchor_index < 0:
        raise ReactionAuditError(f"{field}.anchor_atom_index is invalid")
    if not isinstance(departing_indices, list) or not departing_indices or any(
        not isinstance(index, int) or isinstance(index, bool) or index < 0 for index in departing_indices
    ):
        raise ReactionAuditError(f"{field}.departing_atom_indices are invalid")
    if anchor_index in departing_indices:
        raise ReactionAuditError(f"{field} cannot designate its anchor atom as departing")
    return json.dumps({key: value[key] for key in _DEPARTURE_FIELDS}, sort_keys=True, separators=(",", ":"))


def _validate_departure_contract(*, template: dict[str, Any], audit: dict[str, Any], substrate: Any, chem: Any, prefix: str) -> set[int]:
    """Allow an explicitly drawn, template-bound leaving fragment.

    Some documented substitutions proceed through a quaternary phosphonium
    salt and deliberately expel one aryl/alkyl ligand.  That is not a hidden
    loss of the reported substrate core.  The template must therefore name a
    source-audited departure pattern and every record must reproduce it
    exactly; all other records retain the original strict atom inventory rule.
    """

    template_value = template.get("permitted_departure")
    audit_value = audit.get("permitted_departure")
    template_signature = _departure_signature(template_value, "template permitted_departure")
    audit_signature = _departure_signature(audit_value, f"{prefix}.reaction_audit.permitted_departure")
    if template_signature != audit_signature:
        raise ReactionAuditError(f"{prefix}.reaction_audit.permitted_departure must exactly match its template")
    if template_value is None:
        return set()
    assert isinstance(template_value, dict)
    pattern = chem.MolFromSmarts(str(template_value["anchor_smarts"]))
    if pattern is None:
        raise ReactionAuditError("template permitted_departure.anchor_smarts is invalid")
    anchor_index = int(template_value["anchor_atom_index"])
    departing_indices = [int(item) for item in template_value["departing_atom_indices"]]
    if anchor_index >= pattern.GetNumAtoms() or any(index >= pattern.GetNumAtoms() for index in departing_indices):
        raise ReactionAuditError("template permitted_departure atom index is out of range")
    matches = substrate.GetSubstructMatches(pattern)
    if not matches:
        raise ReactionAuditError(f"{prefix} substrate lacks the declared departing-fragment motif")
    # The template is deliberately written to select one visible P--ligand
    # bond.  Multiple matches would make atom conservation depend on a guess.
    candidate_sets = {
        tuple(sorted(match[index] for index in departing_indices))
        for match in matches
    }
    if len(candidate_sets) != 1:
        # Equivalent ligands (for example the three phenyl groups of a
        # phosphonium salt) are symmetry-equivalent for an element-inventory
        # audit.  We may accept them only when every possible match removes
        # the same elemental multiset; a non-equivalent set remains blocked.
        inventories = {
            tuple(sorted(substrate.GetAtomWithIdx(index).GetAtomicNum() for index in candidate))
            for candidate in candidate_sets
        }
        if len(inventories) != 1:
            raise ReactionAuditError(f"{prefix} has an ambiguous declared departing fragment")
    return set(next(iter(candidate_sets)))


def _validate_substrate_atom_conservation(*, substrate: Any, product: Any, minimum_product_heavy_atom_delta: Any, prefix: str, rdmcs: Any, permitted_departure_atom_indices: set[int]) -> None:
    if not isinstance(minimum_product_heavy_atom_delta, int) or isinstance(minimum_product_heavy_atom_delta, bool) or minimum_product_heavy_atom_delta < 0:
        raise ReactionAuditError(f"{prefix}.reaction_audit.minimum_product_heavy_atom_delta must be a non-negative integer")
    substrate_heavy_atoms = sum(1 for atom in substrate.GetAtoms() if atom.GetIdx() not in permitted_departure_atom_indices)
    product_heavy_atoms = product.GetNumHeavyAtoms()
    if product_heavy_atoms - substrate_heavy_atoms < minimum_product_heavy_atom_delta:
        raise ReactionAuditError(
            f"{prefix} product heavy-atom delta is {product_heavy_atoms - substrate_heavy_atoms}, "
            f"below declared minimum {minimum_product_heavy_atom_delta}"
        )
    # A reaction may deliberately break a ring bond (for example, the
    # deconstructive radical ring-opening reactions that this direct workflow
    # must audit).  Requiring a full bond-preserving MCS would then reject a
    # chemically correct atom-conserving transformation.  Verify the RDKit
    # element inventory instead; template-bound topology assertions constrain
    # the relevant substrate motif.  Keep the MCS calculation as a diagnostic
    # only, so its graph constraints never masquerade as atom loss.
    substrate_elements = Counter(
        atom.GetAtomicNum()
        for atom in substrate.GetAtoms()
        if atom.GetIdx() not in permitted_departure_atom_indices
    )
    product_elements = Counter(atom.GetAtomicNum() for atom in product.GetAtoms())
    missing = {
        atomic_number: count - product_elements.get(atomic_number, 0)
        for atomic_number, count in substrate_elements.items()
        if product_elements.get(atomic_number, 0) < count
    }
    if missing:
        raise ReactionAuditError(
            f"{prefix} substrate element inventory is not conserved in product: {missing}"
        )
    rdmcs.FindMCS(
        [substrate, product],
        timeout=10,
        atomCompare=rdmcs.AtomCompare.CompareElements,
        bondCompare=rdmcs.BondCompare.CompareAny,
        ringMatchesRingOnly=True,
        completeRingsOnly=True,
    )


def _validate_topology_assertions(*, assertions: Any, molecule: Any, prefix: str, chem: Any) -> None:
    if not isinstance(assertions, list) or not assertions:
        raise ReactionAuditError(f"{prefix}.reaction_audit.topology_assertions must be non-empty")
    seen: set[str] = set()
    for position, assertion in enumerate(assertions, start=1):
        item_prefix = f"{prefix}.reaction_audit.topology_assertions[{position}]"
        if not isinstance(assertion, dict):
            raise ReactionAuditError(f"{item_prefix} is not an object")
        required = set(_TOPOLOGY_FIELDS)
        missing = sorted(field for field in required if field not in assertion)
        if missing:
            raise ReactionAuditError(f"{item_prefix} is missing: {', '.join(missing)}")
        assertion_id = _string(assertion["assertion_id"], f"{item_prefix}.assertion_id")
        if assertion_id in seen:
            raise ReactionAuditError(f"{item_prefix}.assertion_id is duplicated: {assertion_id}")
        seen.add(assertion_id)
        if assertion["kind"] != "MIN_SHORTEST_PATH_BONDS":
            raise ReactionAuditError(f"{item_prefix}.kind must be MIN_SHORTEST_PATH_BONDS")
        anchor = chem.MolFromSmarts(_string(assertion["anchor_smarts"], f"{item_prefix}.anchor_smarts"))
        target = chem.MolFromSmarts(_string(assertion["target_smarts"], f"{item_prefix}.target_smarts"))
        if anchor is None or target is None:
            raise ReactionAuditError(f"{item_prefix} contains invalid SMARTS")
        anchor_index = assertion["anchor_atom_index"]
        target_indices = assertion["target_atom_indices"]
        expected = assertion["expected_min_bond_distance"]
        if not isinstance(anchor_index, int) or isinstance(anchor_index, bool) or not 0 <= anchor_index < anchor.GetNumAtoms():
            raise ReactionAuditError(f"{item_prefix}.anchor_atom_index is out of range")
        if not isinstance(target_indices, list) or not target_indices or any(
            not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < target.GetNumAtoms()
            for index in target_indices
        ):
            raise ReactionAuditError(f"{item_prefix}.target_atom_indices are invalid")
        if not isinstance(expected, int) or isinstance(expected, bool) or expected < 0:
            raise ReactionAuditError(f"{item_prefix}.expected_min_bond_distance must be a non-negative integer")
        anchor_atoms = [match[anchor_index] for match in molecule.GetSubstructMatches(anchor)]
        target_atoms = [match[index] for match in molecule.GetSubstructMatches(target) for index in target_indices]
        if not anchor_atoms or not target_atoms:
            raise ReactionAuditError(f"{item_prefix} motif is absent from the declared substrate")
        observed = min(
            len(chem.GetShortestPath(molecule, anchor_atom, target_atom)) - 1
            for anchor_atom in anchor_atoms
            for target_atom in target_atoms
        )
        if observed != expected:
            raise ReactionAuditError(
                f"{item_prefix} expected minimum path {expected} bonds but observed {observed}"
            )


def _validate_template_topology_contract(*, required_assertions: Any, record_assertions: Any, prefix: str) -> None:
    required = _topology_signatures(required_assertions, "template required_topology_assertions")
    actual = _topology_signatures(record_assertions, f"{prefix}.reaction_audit.topology_assertions")
    for assertion_id, signature in required.items():
        if actual.get(assertion_id) != signature:
            raise ReactionAuditError(
                f"{prefix}.reaction_audit.topology_assertions does not reproduce "
                f"template-required assertion {assertion_id}"
            )


def _topology_signatures(assertions: Any, field: str) -> dict[str, str]:
    if not isinstance(assertions, list) or not assertions:
        raise ReactionAuditError(f"{field} must be non-empty")
    output: dict[str, str] = {}
    for position, assertion in enumerate(assertions, start=1):
        item_field = f"{field}[{position}]"
        if not isinstance(assertion, dict):
            raise ReactionAuditError(f"{item_field} is not an object")
        missing = sorted(key for key in _TOPOLOGY_FIELDS if key not in assertion)
        if missing:
            raise ReactionAuditError(f"{item_field} is missing: {', '.join(missing)}")
        assertion_id = _string(assertion["assertion_id"], f"{item_field}.assertion_id")
        if assertion_id in output:
            raise ReactionAuditError(f"{item_field}.assertion_id is duplicated: {assertion_id}")
        output[assertion_id] = json.dumps(
            {key: assertion[key] for key in _TOPOLOGY_FIELDS}, sort_keys=True, separators=(",", ":")
        )
    return output


def _validate_field_evidence(record: dict[str, Any], prefix: str) -> None:
    evidence = record.get("field_evidence")
    if not isinstance(evidence, dict):
        raise ReactionAuditError(f"{prefix}.field_evidence must be an object")
    for field in ("yield", "ee", "dr", "er", "conditions"):
        value = str(record.get(field) or "")
        if not value:
            continue
        item = evidence.get(field)
        if not isinstance(item, dict):
            raise ReactionAuditError(f"{prefix}.field_evidence.{field} is required for a populated field")
        if item.get("value") != value:
            raise ReactionAuditError(f"{prefix}.field_evidence.{field}.value must equal record.{field}")
        sources = item.get("sources")
        if not isinstance(sources, list) or not sources:
            raise ReactionAuditError(f"{prefix}.field_evidence.{field}.sources must be non-empty")
        for source_position, source in enumerate(sources, start=1):
            source_prefix = f"{prefix}.field_evidence.{field}.sources[{source_position}]"
            if not isinstance(source, dict):
                raise ReactionAuditError(f"{source_prefix} is not an object")
            _string(source.get("source_ref"), f"{source_prefix}.source_ref")
            _sha256(source.get("source_image_sha256"), f"{source_prefix}.source_image_sha256")
            _string(source.get("source_excerpt"), f"{source_prefix}.source_excerpt")


def _molecules(value: Any, field: str, chem: Any) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise ReactionAuditError(f"{field} must be a non-empty list")
    return [_molecule(item, f"{field}[{position}]", chem) for position, item in enumerate(value, start=1)]


def _molecule(value: Any, field: str, chem: Any) -> Any:
    smiles = _string(value, field)
    molecule = chem.MolFromSmiles(smiles)
    if molecule is None:
        raise ReactionAuditError(f"{field} is not RDKit-parseable")
    try:
        chem.SanitizeMol(molecule)
    except Exception as exc:
        raise ReactionAuditError(f"{field} fails RDKit sanitization: {exc}") from exc
    return molecule


def _canonical_molecule(molecule: Any, chem: Any) -> str:
    copied = chem.Mol(molecule)
    chem.AssignStereochemistry(copied, cleanIt=True, force=True)
    return chem.MolToSmiles(copied, canonical=True, isomericSmiles=True)


def _canonical_connectivity(molecule: Any, chem: Any) -> str:
    """Canonical connectivity only; reaction-side removal need not retain CIP."""

    copied = chem.Mol(molecule)
    return chem.MolToSmiles(copied, canonical=True, isomericSmiles=False)


def _sanitize_editable(editable: Any, context: str, chem: Any) -> Any:
    molecule = editable.GetMol()
    try:
        chem.SanitizeMol(molecule)
    except Exception as exc:
        raise ReactionAuditError(f"{context} fails RDKit sanitization: {exc}") from exc
    return molecule


def _select_phosphorus(molecule: Any, phosphorus_index: int, field: str) -> int:
    if not isinstance(phosphorus_index, int) or isinstance(phosphorus_index, bool) or phosphorus_index < 1:
        raise ReactionAuditError(f"{field} phosphorus_index must be a positive integer")
    matches = [atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetAtomicNum() == 15]
    if phosphorus_index > len(matches):
        raise ReactionAuditError(f"{field} has no phosphorus at requested ordinal {phosphorus_index}")
    return matches[phosphorus_index - 1]


def _contains_phosphine_borane(molecule: Any) -> bool:
    return any(
        atom.GetAtomicNum() == 5
        and atom.GetFormalCharge() == -1
        and any(neighbor.GetAtomicNum() == 15 for neighbor in atom.GetNeighbors())
        for atom in molecule.GetAtoms()
    )


def _strip_single_phosphine_borane(molecule: Any, chem: Any, field: str) -> Any:
    boranes = [
        atom
        for atom in molecule.GetAtoms()
        if atom.GetAtomicNum() == 5
        and atom.GetFormalCharge() == -1
        and any(neighbor.GetAtomicNum() == 15 for neighbor in atom.GetNeighbors())
    ]
    if len(boranes) != 1:
        raise ReactionAuditError(f"{field} must contain exactly one source-declared P--BH3 adduct")
    boron = boranes[0]
    phosphorus = next(neighbor for neighbor in boron.GetNeighbors() if neighbor.GetAtomicNum() == 15)
    boron_index = boron.GetIdx()
    phosphorus_index = phosphorus.GetIdx()
    editable = chem.RWMol(molecule)
    editable.RemoveAtom(boron_index)
    if boron_index < phosphorus_index:
        phosphorus_index -= 1
    p_atom = editable.GetAtomWithIdx(phosphorus_index)
    p_atom.SetFormalCharge(0)
    p_atom.SetNoImplicit(False)
    return _sanitize_editable(editable, f"{field} P--BH3 removal", chem)


def _remove_departing_ligand_graphs(substrate: Any, ligand: Any, chem: Any) -> set[str]:
    """Remove each P-bound ligand match and return distinct retained graphs."""

    outcomes: set[str] = set()
    for match in substrate.GetSubstructMatches(ligand, uniquify=True):
        ligand_atoms = set(match)
        boundary = [
            (inside, neighbor.GetIdx())
            for inside in ligand_atoms
            for neighbor in substrate.GetAtomWithIdx(inside).GetNeighbors()
            if neighbor.GetIdx() not in ligand_atoms
        ]
        if len(boundary) != 1:
            continue
        _, phosphorus_index = boundary[0]
        phosphorus = substrate.GetAtomWithIdx(phosphorus_index)
        if phosphorus.GetAtomicNum() != 15 or phosphorus.GetFormalCharge() != 1:
            continue
        editable = chem.RWMol(substrate)
        for atom_index in sorted(ligand_atoms, reverse=True):
            editable.RemoveAtom(atom_index)
        shifted_phosphorus = phosphorus_index - sum(index < phosphorus_index for index in ligand_atoms)
        p_atom = editable.GetAtomWithIdx(shifted_phosphorus)
        p_atom.SetFormalCharge(0)
        p_atom.SetNoImplicit(False)
        try:
            retained = _sanitize_editable(editable, "departing-ligand graph removal", chem)
        except ReactionAuditError:
            continue
        outcomes.add(_canonical_connectivity(retained, chem))
    if not outcomes:
        raise ReactionAuditError("substrate lacks exactly removable P-bound asserted departing-ligand graph")
    return outcomes


def _string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReactionAuditError(f"{field} must be a non-empty string")
    return value


def _sha256(value: Any, field: str) -> str:
    text = _string(value, field)
    if not _SHA256.fullmatch(text):
        raise ReactionAuditError(f"{field} must be a lowercase SHA-256")
    return text


def _rdkit(*, with_mcs: bool = False) -> Any:
    try:
        from rdkit import Chem
        from rdkit.Chem import rdFMCS
    except ImportError as exc:
        raise ReactionAuditError("RDKit is required for Codex direct-delivery reaction auditing") from exc
    return (Chem, rdFMCS) if with_mcs else Chem
