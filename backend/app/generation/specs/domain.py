"""Strict, dependency-light domain models for generation specifications."""

from __future__ import annotations

import math
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

MAX_IDENTIFIER_LENGTH = 128
MAX_NAME_LENGTH = 200
MAX_STRING_LENGTH = 4096
ABSOLUTE_COLLECTION_LIMIT = 1000
ABSOLUTE_OCCURRENCE_LIMIT = 1_000_000

type Identifier = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_IDENTIFIER_LENGTH,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$",
    ),
]
type BoundedString = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_STRING_LENGTH),
]


class StrictModel(BaseModel):
    """Base for immutable API/domain values with closed fields."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class GenerationMode(StrEnum):
    RELATIONAL_SNAPSHOT = "relational_snapshot"
    TEMPORAL_DATASET = "temporal_dataset"
    JOURNEY_SCENARIO = "journey_scenario"


class EventRepresentation(StrEnum):
    TABLE = "table"
    DISCRIMINATOR = "discriminator"


class NullBehavior(StrEnum):
    REJECT = "reject"
    PROPAGATE_NULL = "propagate_null"
    SKIP_WHEN_ANCHOR_NULL = "skip_when_anchor_null"


class TransitionSelection(StrEnum):
    INDEPENDENT = "independent"
    EXCLUSIVE = "exclusive"


class CorrelationAction(StrEnum):
    INHERIT = "inherit"
    REGENERATE = "regenerate"
    PROHIBIT = "prohibit"


class RelationalCycleStrategy(StrEnum):
    REJECT = "reject"
    LEGACY_INPUT_ORDER = "legacy_input_order"


class WritePolicy(StrEnum):
    CREATE = "create"
    APPEND = "append"
    REPLACE_SNAPSHOT = "replace_snapshot"


class ProfileReference(StrictModel):
    id: Identifier
    version: Identifier


class DatasetSelection(StrictModel):
    dataset_id: Identifier
    table_name: BoundedString
    output_rows: int | None = Field(default=None, ge=1, le=1_000_000_000)
    ordinal: int | None = Field(default=None, ge=0, le=ABSOLUTE_COLLECTION_LIMIT)


class RelationshipSelection(StrictModel):
    id: Identifier
    source_dataset_id: Identifier
    target_dataset_id: Identifier


class RelationshipPolicy(StrictModel):
    preserve: bool = True
    cycle_strategy: RelationalCycleStrategy = RelationalCycleStrategy.REJECT


class ActorMapping(StrictModel):
    entity_dataset_id: Identifier
    entity_key_columns: tuple[BoundedString, ...] = Field(min_length=1, max_length=100)
    event_key_columns: tuple[BoundedString, ...] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_key_mapping(self) -> ActorMapping:
        if len(self.entity_key_columns) != len(self.event_key_columns):
            raise ValueError("actor key mappings must contain the same number of columns")
        if len(set(self.entity_key_columns)) != len(self.entity_key_columns):
            raise ValueError("entity actor key columns must be unique")
        if len(set(self.event_key_columns)) != len(self.event_key_columns):
            raise ValueError("event actor key columns must be unique")
        return self


class EventDiscriminator(StrictModel):
    column: BoundedString
    value: str | int | float | bool

    @field_validator("value")
    @classmethod
    def discriminator_value_must_be_finite(
        cls,
        value: str | int | float | bool,
    ) -> str | int | float | bool:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("discriminator numeric values must be finite")
        return value


class OccurrenceBounds(StrictModel):
    min_occurrences: int = Field(default=0, ge=0, le=ABSOLUTE_OCCURRENCE_LIMIT)
    max_occurrences: int = Field(default=1, ge=0, le=ABSOLUTE_OCCURRENCE_LIMIT)

    @model_validator(mode="after")
    def validate_bounds(self) -> OccurrenceBounds:
        if self.min_occurrences > self.max_occurrences:
            raise ValueError("min_occurrences cannot exceed max_occurrences")
        return self


class EventDefinition(StrictModel):
    id: Identifier
    dataset_id: Identifier
    name: BoundedString
    representation: EventRepresentation = EventRepresentation.TABLE
    timestamp_column: BoundedString
    actor: ActorMapping
    correlation_columns: tuple[BoundedString, ...] = Field(default=(), max_length=100)
    discriminator: EventDiscriminator | None = None
    occurrence: OccurrenceBounds = Field(default_factory=OccurrenceBounds)

    @model_validator(mode="after")
    def validate_representation(self) -> EventDefinition:
        has_discriminator = self.discriminator is not None
        if self.representation is EventRepresentation.DISCRIMINATOR and not has_discriminator:
            raise ValueError("discriminator representation requires discriminator metadata")
        if self.representation is EventRepresentation.TABLE and has_discriminator:
            raise ValueError("table representation cannot include discriminator metadata")
        if len(set(self.correlation_columns)) != len(self.correlation_columns):
            raise ValueError("correlation columns must be unique")
        return self


class EventTimestampReference(StrictModel):
    kind: Literal["event"] = "event"
    event_id: Identifier


class FieldTimestampReference(StrictModel):
    kind: Literal["field"] = "field"
    dataset_id: Identifier
    column: BoundedString


type TimestampReference = Annotated[
    EventTimestampReference | FieldTimestampReference,
    Field(discriminator="kind"),
]


class _TemporalConstraintBase(StrictModel):
    id: Identifier
    anchor: TimestampReference
    target: TimestampReference
    null_behavior: NullBehavior = NullBehavior.REJECT


class NotBeforeConstraint(_TemporalConstraintBase):
    rule_type: Literal["not_before"] = "not_before"
    min_delay_ms: int = Field(default=0, ge=0)


class NotAfterConstraint(_TemporalConstraintBase):
    rule_type: Literal["not_after"] = "not_after"
    max_delay_ms: int = Field(ge=0)


class WithinConstraint(_TemporalConstraintBase):
    rule_type: Literal["within"] = "within"
    min_delay_ms: int = Field(default=0, ge=0)
    max_delay_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_delay_window(self) -> WithinConstraint:
        if self.min_delay_ms > self.max_delay_ms:
            raise ValueError("min_delay_ms cannot exceed max_delay_ms")
        return self


class SameOrAfterConstraint(_TemporalConstraintBase):
    rule_type: Literal["same_or_after"] = "same_or_after"


type TemporalConstraint = Annotated[
    NotBeforeConstraint | NotAfterConstraint | WithinConstraint | SameOrAfterConstraint,
    Field(discriminator="rule_type"),
]


class ConstantDelay(StrictModel):
    distribution_type: Literal["constant"] = "constant"
    value_ms: int = Field(ge=0)


class UniformDelay(StrictModel):
    distribution_type: Literal["uniform"] = "uniform"
    min_ms: int = Field(ge=0)
    max_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_delay_window(self) -> UniformDelay:
        if self.min_ms > self.max_ms:
            raise ValueError("min_ms cannot exceed max_ms")
        return self


class EmpiricalQuantile(StrictModel):
    quantile: Decimal = Field(ge=Decimal(0), le=Decimal(1))
    delay_ms: int = Field(ge=0)

    @field_validator("quantile")
    @classmethod
    def quantile_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("quantile must be finite")
        return value.normalize()


class EmpiricalDelay(StrictModel):
    distribution_type: Literal["empirical_quantiles"] = "empirical_quantiles"
    quantiles: tuple[EmpiricalQuantile, ...] = Field(min_length=2, max_length=101)
    min_ms: int = Field(ge=0)
    max_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_quantiles(self) -> EmpiricalDelay:
        if self.min_ms > self.max_ms:
            raise ValueError("min_ms cannot exceed max_ms")
        qs = [point.quantile for point in self.quantiles]
        delays = [point.delay_ms for point in self.quantiles]
        if qs != sorted(qs) or len(set(qs)) != len(qs):
            raise ValueError("empirical quantiles must be unique and increasing")
        if qs[0] != Decimal(0) or qs[-1] != Decimal(1):
            raise ValueError("empirical quantiles must include 0 and 1")
        if delays != sorted(delays):
            raise ValueError("empirical delays must be non-decreasing")
        if delays[0] < self.min_ms or delays[-1] > self.max_ms:
            raise ValueError("empirical delays must fit within min_ms and max_ms")
        return self


class BoundedLognormalDelay(StrictModel):
    distribution_type: Literal["bounded_lognormal"] = "bounded_lognormal"
    mu: float = Field(allow_inf_nan=False)
    sigma: float = Field(gt=0, allow_inf_nan=False)
    min_ms: int = Field(ge=0)
    max_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_delay_window(self) -> BoundedLognormalDelay:
        if self.min_ms > self.max_ms:
            raise ValueError("min_ms cannot exceed max_ms")
        return self


type DelayDistribution = Annotated[
    ConstantDelay | UniformDelay | EmpiricalDelay | BoundedLognormalDelay,
    Field(discriminator="distribution_type"),
]


class CorrelationRule(StrictModel):
    column: BoundedString
    action: CorrelationAction


class CorrelationPolicy(StrictModel):
    actor: CorrelationAction = CorrelationAction.INHERIT
    columns: tuple[CorrelationRule, ...] = Field(default=(), max_length=100)

    @model_validator(mode="after")
    def validate_columns(self) -> CorrelationPolicy:
        names = [rule.column for rule in self.columns]
        if len(names) != len(set(names)):
            raise ValueError("correlation policy columns must be unique")
        return self


class Transition(StrictModel):
    id: Identifier
    from_event_id: Identifier
    to_event_id: Identifier
    probability: Decimal = Field(ge=Decimal(0), le=Decimal(1))
    selection: TransitionSelection = TransitionSelection.INDEPENDENT
    group_id: Identifier | None = None
    delay_distribution: DelayDistribution
    occurrence: OccurrenceBounds | None = None
    correlation_policy: CorrelationPolicy = Field(default_factory=CorrelationPolicy)

    @field_validator("probability")
    @classmethod
    def probability_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("probability must be finite")
        return value.normalize()

    @model_validator(mode="after")
    def validate_group(self) -> Transition:
        if self.selection is TransitionSelection.EXCLUSIVE and self.group_id is None:
            raise ValueError("exclusive transitions require group_id")
        if self.selection is TransitionSelection.INDEPENDENT and self.group_id is not None:
            raise ValueError("independent transitions cannot declare group_id")
        return self


class OutputTableMapping(StrictModel):
    dataset_id: Identifier
    table_name: BoundedString
    partition_columns: tuple[BoundedString, ...] = Field(default=(), max_length=32)


class ParquetOutput(StrictModel):
    output_type: Literal["parquet"] = "parquet"
    id: Identifier
    tables: tuple[OutputTableMapping, ...] = Field(default=(), max_length=500)


class LakehouseOutput(StrictModel):
    output_type: Literal["lakehouse"] = "lakehouse"
    id: Identifier
    destination_id: Identifier
    namespace: BoundedString
    write_policy: WritePolicy
    tables: tuple[OutputTableMapping, ...] = Field(default=(), max_length=500)


type OutputDefinition = Annotated[
    ParquetOutput | LakehouseOutput,
    Field(discriminator="output_type"),
]


class SeedPolicy(StrictModel):
    explicit_seed: int | None = Field(default=None, ge=0, le=2**63 - 1)


class GenerationSpec(StrictModel):
    """Schema-versioned semantic input; contains no credentials or source rows."""

    schema_version: Literal[1] = 1
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    mode: GenerationMode
    profile_ref: ProfileReference
    datasets: tuple[DatasetSelection, ...] = Field(min_length=1, max_length=500)
    relationship_policy: RelationshipPolicy = Field(default_factory=RelationshipPolicy)
    relationships: tuple[RelationshipSelection, ...] = Field(default=(), max_length=1000)
    event_definitions: tuple[EventDefinition, ...] = Field(default=(), max_length=500)
    temporal_constraints: tuple[TemporalConstraint, ...] = Field(default=(), max_length=1000)
    transitions: tuple[Transition, ...] = Field(default=(), max_length=1000)
    outputs: tuple[OutputDefinition, ...] = Field(default=(), max_length=100)
    seed_policy: SeedPolicy = Field(default_factory=SeedPolicy)
    privacy_policy_ref: Identifier

    @model_validator(mode="after")
    def validate_identity_and_mode(self) -> GenerationSpec:
        collections: tuple[tuple[str, tuple[object, ...], str], ...] = (
            ("datasets", self.datasets, "dataset_id"),
            ("relationships", self.relationships, "id"),
            ("event_definitions", self.event_definitions, "id"),
            ("temporal_constraints", self.temporal_constraints, "id"),
            ("transitions", self.transitions, "id"),
            ("outputs", self.outputs, "id"),
        )
        for label, values, attribute in collections:
            ids = [str(getattr(item, attribute)) for item in values]
            if len(ids) != len(set(ids)):
                raise ValueError(f"{label} must use unique stable identifiers")

        event_names = [event.name for event in self.event_definitions]
        if len(event_names) != len(set(event_names)):
            raise ValueError("event names must be unique")

        if self.mode is GenerationMode.RELATIONAL_SNAPSHOT and (
            self.event_definitions or self.temporal_constraints or self.transitions
        ):
            raise ValueError("relational_snapshot cannot contain temporal or journey semantics")
        if self.mode is GenerationMode.TEMPORAL_DATASET:
            if not self.event_definitions:
                raise ValueError("temporal_dataset requires at least one event definition")
            if self.transitions:
                raise ValueError("temporal_dataset cannot contain journey transitions")
        if self.mode is GenerationMode.JOURNEY_SCENARIO and (
            len(self.event_definitions) < 2 or not self.transitions
        ):
            raise ValueError("journey_scenario requires at least two events and one transition")
        return self
