from chem_workflow.cli import build_parser


def test_scope_semantics_cli_requires_only_its_declared_public_inputs() -> None:
    args = build_parser().parse_args(
        [
            "scope-semantics",
            "--document-layout", "layout.json",
            "--chemical-semantics", "semantics.json",
            "--reaction-topology", "topology.json",
            "--figure-labels", "labels.json",
        ]
    )

    assert args.command == "scope-semantics"
    assert not hasattr(args, "stereo_evidence")
