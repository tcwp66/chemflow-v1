from pathlib import Path

import pytest

from chem_workflow.config import load_config


@pytest.fixture
def default_config() -> dict:
    project_root = Path(__file__).resolve().parents[1]
    return load_config(project_root / "config" / "default.yaml")
