from __future__ import annotations

from collections.abc import Iterable

from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.orchestration.dependency_graph import STAGE_ORDER


class StageRegistry:
    def __init__(self, modules: Iterable[BaseModule]) -> None:
        self._modules = {module.stage_id: module for module in modules}
        missing = set(STAGE_ORDER) - set(self._modules)
        extra = set(self._modules) - set(STAGE_ORDER)
        if missing or extra:
            raise ValueError(f"Invalid registry; missing={sorted(missing)}, extra={sorted(extra)}")

    def get(self, stage_id: str) -> BaseModule:
        return self._modules[stage_id]
