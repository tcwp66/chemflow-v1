import sys

from chem_workflow.modules.semantic_parser.normalizer import ConditionNormalizer, display_references
from chem_workflow.modules.semantic_parser.openchemie_adapter import JsonCommandOpenChemIETextAdapter
from chem_workflow.modules.semantic_parser.relations import ReactionRelationExtractor


def test_explicit_relation_direction_rules() -> None:
    extractor = ReactionRelationExtractor()
    forward = extractor.extract("Compound 2a was hydrogenated to afford 3a.")
    reverse = extractor.extract("Compound 3a was obtained from 2a.")

    assert [(item.reactant_labels, item.product_labels) for item in forward] == [(("2a",), ("3a",))]
    assert [(item.reactant_labels, item.product_labels) for item in reverse] == [(("2a",), ("3a",))]


def test_condition_units_and_references_are_normalized() -> None:
    values = ConditionNormalizer().extract("80 \u00b0C, 70 bar, 60 min, 2.0 equiv, 3 mol%, 95% yield, 99% ee, 20:1 dr")
    refs = display_references("Scheme 1; Figure 2; Table 3; entry 4")

    assert values["temperature_c"] == 80.0
    assert round(values["pressure_atm"], 3) == round(70 / 1.01325, 3)
    assert values["time_h"] == 1.0
    assert values["equivalents"][0].value == 2.0
    assert values["mol_percent"][0].value == 3.0
    assert values["yield_percent"] == 95.0
    assert values["ee_percent"] == 99.0
    assert values["dr"] == "20:1"
    assert refs.figures == ("Figure 2", "Scheme 1")
    assert refs.tables == ("Table 3",)
    assert refs.entries == ("entry 4",)


def test_action_rule_does_not_cross_sentence_boundaries() -> None:
    relations = ReactionRelationExtractor().extract("Substrate 3o provided the desired products with high selectivity. Phenyl derivative 3p was tolerated.")

    assert relations == []


def test_openchemie_candidate_runner_failure_is_explicit() -> None:
    adapter = JsonCommandOpenChemIETextAdapter(
        (sys.executable, "-c", "import json; print(json.dumps({'status':'MODEL_INFERENCE_FAILED','runtime':{'message':'fixture'}}))")
    )

    result = adapter.extract(block_id="text-1", text="Compound 2a afforded 3a.")

    assert result.status == "MODEL_INFERENCE_FAILED"
    assert result.candidates == []
    assert result.issues[0]["code"] == "OPENCHEMIE_CANDIDATE_NO_RESULT"


def test_openchemie_candidate_types_are_normalized() -> None:
    adapter = JsonCommandOpenChemIETextAdapter(
        (sys.executable, "-c", "import json; print(json.dumps({'status':'CANDIDATES_AVAILABLE','entities':[{'text':'Copper'}],'relations':[{'reactants':['2a'],'products':['3a']}]}))")
    )

    result = adapter.extract(block_id="text-1", text="Copper catalyst converted 2a to 3a.")

    assert [candidate["candidate_type"] for candidate in result.candidates] == ["entity", "relation"]
