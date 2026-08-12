"""Server-owned output/destination registry; specifications never supply paths."""

from __future__ import annotations

import re

from app.generation.output.types import OutputAdapter, OutputAdapterError, OutputPlan
from app.generation.specs.compiler import GenerationPlan

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")


class OutputAdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, OutputAdapter] = {}

    def register(self, destination_id: str, adapter: OutputAdapter) -> None:
        if not _IDENTIFIER.fullmatch(destination_id):
            raise ValueError("destination ID is invalid")
        if destination_id in self._adapters:
            raise ValueError("destination ID is already registered")
        self._adapters[destination_id] = adapter

    def plan(
        self,
        generation_plan: GenerationPlan,
        output_id: str,
        *,
        execution_id: str,
        effective_seed: int,
    ) -> tuple[OutputAdapter, OutputPlan]:
        output = next(
            (item for item in generation_plan.outputs if item.output_id == output_id),
            None,
        )
        if output is None:
            raise OutputAdapterError(
                "OUTPUT_DEFINITION_UNAVAILABLE",
                "The requested immutable output definition is unavailable.",
            )
        destination_id = "download" if output.output_type == "parquet" else output.destination_id
        if destination_id is None or destination_id not in self._adapters:
            raise OutputAdapterError(
                "OUTPUT_DESTINATION_UNREGISTERED",
                "The requested output destination is not registered.",
            )
        adapter = self._adapters[destination_id]
        return adapter, adapter.plan(
            generation_plan,
            output,
            execution_id=execution_id,
            effective_seed=effective_seed,
        )
