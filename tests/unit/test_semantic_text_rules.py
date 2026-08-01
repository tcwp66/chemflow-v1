import sys

from chem_workflow.modules.semantic_parser.normalizer import ConditionNormalizer, compound_labels, display_references
from chem_workflow.modules.semantic_parser.openchemie_adapter import JsonCommandOpenChemIETextAdapter
from chem_workflow.modules.semantic_parser.relations import ReactionRelationExtractor


def test_explicit_relation_direction_rules() -> None:
    extractor = ReactionRelationExtractor()
    forward = extractor.extract("Compound 2a was hydrogenated to afford 3a.")
    reverse = extractor.extract("Compound 3a was obtained from 2a.")

    assert [(item.reactant_labels, item.product_labels) for item in forward] == [(("2a",), ("3a",))]
    assert [(item.reactant_labels, item.product_labels) for item in reverse] == [(("2a",), ("3a",))]


def test_stereo_prefixed_product_and_described_obtained_from_relation() -> None:
    relations = ReactionRelationExtractor().extract(
        "The heterocyclic compound (S)-4 containing silicon was obtained from 2 a."
    )

    assert [(item.reactant_labels, item.product_labels) for item in relations] == [(("2a",), ("4",))]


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


def test_tex_styled_compound_label_is_only_typographically_normalized() -> None:
    source = "A trimethoxybenzene dummy ligand $( 2 \\mathbf { e } )$ delivered similar reactivity."

    assert [label for label, _start, _end in compound_labels(source)] == ["2e"]


def test_numeric_and_adjacent_labels_do_not_consume_following_prose_or_units() -> None:
    source = (
        "Compound 11 or product 14 is compared with ketone 22 in the conversion "
        "of enal 27 to the next intermediate on a 200 mg scale. "
        "Adjacent series members 2a, 2aa and OCR-spaced 2 b were retained."
    )

    labels = [label for label, _start, _end in compound_labels(source)]

    assert labels == ["11", "14", "22", "27", "2a", "2aa", "2b"]
    assert not {"11or", "14is", "22in", "27to", "200mg"}.intersection(labels)


def test_numeric_labels_reject_page_year_reference_quantity_and_duration_tokens() -> None:
    source = "In 2025, page (27), Scheme 4 used 200 mg for 24 h; compound (6) furnished product 7."

    assert [label for label, _start, _end in compound_labels(source)] == ["6", "7"]


def test_paper05_action_relations_support_numeric_multi_reactants() -> None:
    extractor = ReactionRelationExtractor()
    fragment_connection = extractor.extract(
        "Fragment connection of silyl enol ether 3 and aldehyde 7 was realized via a "
        "Mukaiyama aldol reaction by treatment with TiCl, delivering the aldol product "
        "26 as a single diastereomer on a 200 mg scale in 59% yield (Scheme 4)."
    )
    cyclization = extractor.extract(
        "A radical cyclization cascade of epoxynitrile 5 upon treatment with titanocene "
        "(III) chloride produced tricyclic ketone 4."
    )

    assert [(item.reactant_labels, item.product_labels) for item in fragment_connection] == [
        (("3", "7"), ("26",)),
    ]
    assert [(item.reactant_labels, item.product_labels) for item in cyclization] == [
        (("5",), ("4",)),
    ]


def test_numeric_obtained_converted_and_arrow_relations_preserve_direction() -> None:
    extractor = ReactionRelationExtractor()

    obtained = extractor.extract("Product 26 was obtained from 3 and 7.")
    converted = extractor.extract("Compound 11 was converted to 12.")
    arrow = extractor.extract("3 + 7 -> 26.")

    assert [(item.reactant_labels, item.product_labels) for item in obtained] == [
        (("3", "7"), ("26",)),
    ]
    assert [(item.reactant_labels, item.product_labels) for item in converted] == [
        (("11",), ("12",)),
    ]
    assert [(item.reactant_labels, item.product_labels) for item in arrow] == [
        (("3", "7"), ("26",)),
    ]


def test_prospective_or_intermediate_ambiguous_prose_stays_fail_closed() -> None:
    extractor = ReactionRelationExtractor()

    prospective = extractor.extract(
        "We envisioned that sodagnitin E (2) could be obtained from core 3 and moiety 7."
    )
    unlabeled_intermediate = extractor.extract(
        "An aldol reaction of aldehyde 9 with ketone 8 delivered an inseparable mixture, "
        "which was oxidized to conjugated enol 24."
    )
    hypothetical = extractor.extract("Compounds 3 and 7 would produce 26, while 11 could be converted to 12.")

    assert prospective == []
    assert unlabeled_intermediate == []
    assert hypothetical == []


def test_negated_expected_and_mechanistic_relations_stay_fail_closed() -> None:
    extractor = ReactionRelationExtractor()

    for source in (
        "Compound 3 did not afford product 4.",
        "Compound 3 afforded no product 4.",
        "Compound 3 was not converted to product 4.",
        "Compound 3 was expected to be converted to product 4.",
        "In the proposed mechanism, compound 3 was converted to product 4.",
    ):
        assert extractor.extract(source) == []


def test_tex_formula_subscripts_are_not_promoted_to_numeric_reactants() -> None:
    source = (
        "A one-pot cleavage with $\\mathrm { N a } \\bar { \\mathrm { I O } } _ { 4 }$ "
        "delivered aldehyde 7."
    )

    assert [label for label, _start, _end in compound_labels(source)] == ["7"]
    assert ReactionRelationExtractor().extract(source) == []


def test_action_rule_does_not_cross_sentence_boundaries() -> None:
    relations = ReactionRelationExtractor().extract("Substrate 3o provided the desired products with high selectivity. Phenyl derivative 3p was tolerated.")

    assert relations == []


def test_paper04_yield_nouns_wavelengths_and_display_ids_do_not_create_relations() -> None:
    extractor = ReactionRelationExtractor()
    optimization = (
        "Initial experiments commenced with diethyl pyrocarbonate (1a) and cyclobutanol (2a). "
        "The desired 1,5-keto ester (3a) was isolated in 80% yield (87% NMR yield) "
        "after 4 h of 427 nm blue LEDs irradiation."
    )
    scope = (
        "The methyl ester (3u) was formed with an 80% yield with the isopropyl ester "
        "(3v) yielded 77%."
    )
    display = (
        "The desired coupling product (8) was obtained in 45% yield without further "
        "optimization (Scheme 1a). The desired product 3ac was provided in 65% yield "
        "and 91:9 er (Scheme 1d)."
    )

    assert extractor.extract(optimization) == []
    assert extractor.extract(scope) == []
    assert extractor.extract(display) == []
    assert [label for label, _start, _end in compound_labels("Scheme 1a; Figure 2b; Table 3c; compound 4d")] == ["4d"]


def test_verbal_yield_forms_remain_explicit_relation_pivots() -> None:
    extractor = ReactionRelationExtractor()

    assert [(item.reactant_labels, item.product_labels) for item in extractor.extract("Compound 2a yielded product 3a.")] == [
        (("2a",), ("3a",)),
    ]
    assert [(item.reactant_labels, item.product_labels) for item in extractor.extract("Compound 4a, yielding product 5a.")] == [
        (("4a",), ("5a",)),
    ]


def test_ordinals_spectroscopy_and_joined_units_never_become_compound_ids() -> None:
    source = "1st and 2nd trials used 1H, 13C, 19F, and 31P NMR at 5M for 5s."

    assert compound_labels(source) == []
    assert [label for label, _start, _end in compound_labels("compound 5m and (5s)")] == ["5m", "5s"]
    assert [label for label, _start, _end in compound_labels("scope products (6h-6j, 61-78%)")] == ["6h", "6j"]


def test_numeric_ranges_quantities_and_locants_stay_out_of_reaction_edges() -> None:
    extractor = ReactionRelationExtractor()

    assert extractor.extract("Compounds 3-5 afforded products 6-8.") == []
    assert extractor.extract("Heating compound 9 for 3-7 h produced product 26.")[0].reactant_labels == ("9",)
    assert extractor.extract("At 80 C, compound 3 afforded product 4.")[0].reactant_labels == ("3",)
    assert [label for label, _start, _end in compound_labels("The 3a,4,7,7a-tetrahydro derivative was isolated.")] == []


def test_relation_groups_are_clause_and_role_aware() -> None:
    extractor = ReactionRelationExtractor()

    clause = extractor.extract("Compound 1 was tested, and treatment of 2 afforded 3.")
    arrow = extractor.extract("1 + 2 -> 3 with ligand L1.")
    ligand_first = extractor.extract("Ligand L1 with compounds 1 + 2 -> product 3.")

    assert [(row.reactant_labels, row.product_labels) for row in clause] == [(("2",), ("3",))]
    assert [(row.reactant_labels, row.product_labels) for row in arrow] == [(("1", "2"), ("3",))]
    assert [(row.reactant_labels, row.product_labels) for row in ligand_first] == [(("1", "2"), ("3",))]


def test_extended_modal_negative_and_mechanistic_contexts_fail_closed() -> None:
    extractor = ReactionRelationExtractor()

    for source in (
        "Compound 3 could have afforded product 4.",
        "Compound 3 might potentially afford product 4.",
        "Could compound 3 afford product 4?",
        "No product 4 was obtained from compound 3.",
        "Neither compound 3 nor compound 7 afforded product 26.",
        "Compound 3 cannot afford product 4.",
        "Compound 3 was unable to be converted to product 4.",
        "If compound 3 is converted to product 4 then the signal should appear.",
        "Mechanistically, compound 3 is converted to intermediate 4.",
        "In our mechanistic proposal, compound 3 is converted to intermediate 4.",
    ):
        assert extractor.extract(source) == []

    observed = extractor.extract(
        "Contrary to the proposed mechanism, compound 3 was experimentally converted to product 4."
    )
    assert [(row.reactant_labels, row.product_labels) for row in observed] == [(("3",), ("4",))]


def test_action_vocabulary_is_shared_for_numeric_and_suffix_labels() -> None:
    extractor = ReactionRelationExtractor()

    for verb in ("affords", "gives", "gave", "provides", "delivered", "furnishes", "produced"):
        rows = extractor.extract(f"Compound 3 {verb} product 4.")
        assert [(row.reactant_labels, row.product_labels) for row in rows] == [(("3",), ("4",))]
    assert extractor.extract("Compound 3 gave 80% yield in Scheme 4.") == []


def test_paper04_bounded_cross_sentence_outcomes_are_recovered() -> None:
    extractor = ReactionRelationExtractor()
    model = (
        "Initial experiments commenced with an examination of the coupling reaction between "
        "diethyl pyrocarbonate (1a, 2 equiv.) with cyclobutanol (2a). "
        "Following condition screening, optimal conditions were identified. "
        "With these conditions, the desired 1,5-keto ester (3a) was isolated in 80% yield."
    )
    diketone = (
        "We examined the radical cross-coupling reaction between acyl imidazole (4) and alcohol (5). "
        "By modifying the conditions, we obtained the desired 1,4-diketone (6a) in 67% yield (Table 3)."
    )

    assert [(row.reactant_labels, row.product_labels, row.rule) for row in extractor.extract(model)] == [
        (("1a", "2a"), ("3a",), "CROSS_SENTENCE_REACTION_OUTCOME")
    ]
    assert [(row.reactant_labels, row.product_labels, row.rule) for row in extractor.extract(diketone)] == [
        (("4", "5"), ("6a",), "CROSS_SENTENCE_REACTION_OUTCOME")
    ]
    assert extractor.extract(
        "We examined the reaction between compounds 1 and 2. Separately, unrelated compound 9 was isolated."
    ) == []


def test_relation_evidence_spans_preserve_repeated_source_observations() -> None:
    rows = ReactionRelationExtractor().extract(
        "Compound 2 afforded product 3. Compound 2 afforded product 3."
    )

    assert len(rows) == 2
    assert rows[0].evidence_spans != rows[1].evidence_spans
    assert rows[0].evidence_spans == ((0, 30),)
    assert rows[1].evidence_spans[0][0] >= rows[0].evidence_spans[0][1]


def test_tex_superscript_suffix_is_typographically_normalized() -> None:
    source = r"Compound $2^{\mathrm{a}}$ was converted to product $3^{\mathrm{b}}$."

    assert [label for label, _start, _end in compound_labels(source)] == ["2a", "3b"]
    assert [(row.reactant_labels, row.product_labels) for row in ReactionRelationExtractor().extract(source)] == [
        (("2a",), ("3b",))
    ]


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
