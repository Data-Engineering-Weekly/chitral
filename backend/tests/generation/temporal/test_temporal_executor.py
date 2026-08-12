from __future__ import annotations

import hashlib
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.generation.specs.compiler import (
    CompiledDataset,
    CompiledEventDefinition,
    CompiledRelationship,
    CompiledTemporalConstraint,
    DependencyView,
    GenerationPlan,
    TemporalDependencyEdge,
)
from app.generation.specs.domain import (
    EventRepresentation,
    GenerationMode,
    RelationalCycleStrategy,
)
from app.generation.temporal.executor import execute_temporal_dataset
from app.generation.temporal.stage import TemporalStageError


class _FakeSynthesizer:
    def __init__(
        self,
        tables: dict[str, pa.Table],
        source_batch_size: int = 2,
        warnings: list[str] | None = None,
    ) -> None:
        self._tables = tables
        self._source_batch_size = source_batch_size
        self._warnings = warnings or []

    def generate_to_sink(self, sink, scale: float = 1.0):
        assert scale == 1.0
        for name, table in self._tables.items():
            batches = table.to_batches(max_chunksize=self._source_batch_size)
            if not batches:
                batches = [
                    pa.RecordBatch.from_arrays(
                        [pa.array([], type=field.type) for field in table.schema],
                        schema=table.schema,
                    )
                ]
            for batch in batches:
                sink(name, batch)
        return 100.0, self._warnings


class _CancelAfter:
    deadline = None

    def __init__(self, checkpoints: int) -> None:
        self._remaining = checkpoints

    def checkpoint(self) -> None:
        self._remaining -= 1
        if self._remaining <= 0:
            raise RuntimeError("cancelled")


def _event(
    event_id: str,
    dataset_id: str,
    timestamp_column: str,
    *,
    correlation_columns: tuple[str, ...] = (),
    discriminator: tuple[str, str] | None = None,
) -> CompiledEventDefinition:
    return CompiledEventDefinition(
        event_id=event_id,
        dataset_id=dataset_id,
        representation=(
            EventRepresentation.DISCRIMINATOR
            if discriminator is not None
            else EventRepresentation.TABLE
        ),
        timestamp_column=timestamp_column,
        timestamp_semantics="instant_utc",
        actor_dataset_id="customers",
        actor_key_pairs=(("customer_id", "customer_id"),),
        actor_relationship_path=(f"customers-{dataset_id}",),
        correlation_columns=correlation_columns,
        discriminator=discriminator,
        min_occurrences=0,
        max_occurrences=5,
    )


def _plan(
    *,
    datasets: tuple[CompiledDataset, ...],
    relationships: tuple[CompiledRelationship, ...],
    events: tuple[CompiledEventDefinition, ...],
    rules: tuple[CompiledTemporalConstraint, ...],
    temporal_order: tuple[str, ...],
) -> GenerationPlan:
    return GenerationPlan(
        spec_hash="a" * 64,
        mode=GenerationMode.TEMPORAL_DATASET,
        profile_id="fixture",
        profile_version="1",
        datasets=datasets,
        relationships=relationships,
        relational_order=tuple(item.dataset_id for item in datasets),
        events=events,
        temporal_constraints=rules,
        dependency_view=DependencyView(
            temporal_nodes=temporal_order,
            temporal_edges=tuple(
                TemporalDependencyEdge(
                    edge_id=rule.constraint_id,
                    source_node_id=rule.anchor_ref,
                    target_node_id=rule.target_ref,
                    rule_type=rule.rule_type,
                )
                for rule in rules
            ),
            temporal_order=temporal_order,
        ),
        event_ids=tuple(item.event_id for item in events),
        temporal_rule_ids=tuple(item.constraint_id for item in rules),
        transition_ids=(),
        output_ids=(),
        estimated_rows=sum(item.output_rows or 0 for item in datasets),
        graph_nodes=len(datasets) + len(events),
        graph_edges=len(relationships) + len(rules),
        cycle_strategy=RelationalCycleStrategy.REJECT,
    )


def _dataset(dataset_id: str, fields: tuple[str, ...], rows: int) -> CompiledDataset:
    return CompiledDataset(
        dataset_id=dataset_id,
        source_name=dataset_id,
        table_name=dataset_id,
        field_names=fields,
        output_rows=rows,
    )


def _relationship(target: str) -> CompiledRelationship:
    return CompiledRelationship(
        relationship_id=f"customers-{target}",
        source_dataset_id="customers",
        target_dataset_id=target,
        column_pairs=(("customer_id", "customer_id", "join_key"),),
    )


def _logical_hash(paths: dict[str, Path]) -> str:
    digest = hashlib.sha256()
    for name, path in sorted(paths.items()):
        table = pq.read_table(path)
        digest.update(name.encode())
        digest.update(str(table.to_pydict()).encode())
    return digest.hexdigest()


def test_parent_field_anchor_generates_zero_violations_and_spills(tmp_path: Path) -> None:
    tables = {
        "customers": pa.table(
            {
                "customer_id": [1, 2, 3],
                "created_at": [
                    "2024-01-01 00:00:00",
                    "2024-01-02 00:00:00",
                    "2024-01-03 00:00:00",
                ],
            }
        ),
        "orders": pa.table(
            {
                "order_id": [10, 11, 12, 13],
                "customer_id": [1, 2, 1, 3],
                "ordered_at": [
                    "2020-01-01 00:00:00",
                    "2020-01-01 00:00:00",
                    "2020-01-01 00:00:00",
                    "2020-01-01 00:00:00",
                ],
            }
        ),
    }
    order_event = _event("order", "orders", "ordered_at")
    rule = CompiledTemporalConstraint(
        constraint_id="customer-before-order",
        rule_type="within",
        anchor_ref="field:customers:created_at",
        target_ref="event:order",
        minimum_delay_ms=0,
        maximum_delay_ms=86_400_000,
        null_behavior="reject",
    )
    plan = _plan(
        datasets=(
            _dataset("customers", ("customer_id", "created_at"), 3),
            _dataset("orders", ("order_id", "customer_id", "ordered_at"), 4),
        ),
        relationships=(_relationship("orders"),),
        events=(order_event,),
        rules=(rule,),
        temporal_order=("field:customers:created_at", "event:order"),
    )

    result = execute_temporal_dataset(
        _FakeSynthesizer(tables),  # type: ignore[arg-type]
        plan,
        tmp_path / "accepted",
        seed=99,
        batch_size=1,
        anchor_memory_limit_bytes=1,
    )

    assert result.anchor_state_strategy == "sqlite_spill"
    assert result.temporal_quality[0]["violated"] == 0
    customers = pq.read_table(result.artifact_paths["customers"]).to_pydict()
    orders = pq.read_table(result.artifact_paths["orders"]).to_pydict()
    anchors = dict(zip(customers["customer_id"], customers["created_at"], strict=True))
    for customer_id, ordered_at in zip(orders["customer_id"], orders["ordered_at"], strict=True):
        assert anchors[customer_id] <= ordered_at


def test_predecessor_event_output_is_invariant_to_temporal_batch_size(tmp_path: Path) -> None:
    tables = {
        "customers": pa.table({"customer_id": [1, 2]}),
        "impressions": pa.table(
            {
                "customer_id": [1, 2, 1],
                "campaign_id": [7, 7, 8],
                "occurred_at": [
                    "2024-01-01 00:00:00",
                    "2024-01-02 00:00:00",
                    "2024-01-03 00:00:00",
                ],
            }
        ),
        "clicks": pa.table(
            {
                "customer_id": [1, 1, 2],
                "campaign_id": [7, 8, 7],
                "occurred_at": [
                    "2020-01-01 00:00:00",
                    "2020-01-01 00:00:00",
                    "2020-01-01 00:00:00",
                ],
            }
        ),
    }
    impression = _event(
        "impression", "impressions", "occurred_at", correlation_columns=("campaign_id",)
    )
    click = _event("click", "clicks", "occurred_at", correlation_columns=("campaign_id",))
    rule = CompiledTemporalConstraint(
        constraint_id="impression-before-click",
        rule_type="within",
        anchor_ref="event:impression",
        target_ref="event:click",
        minimum_delay_ms=1_000,
        maximum_delay_ms=86_400_000,
        null_behavior="reject",
    )
    plan = _plan(
        datasets=(
            _dataset("customers", ("customer_id",), 2),
            _dataset("impressions", ("customer_id", "campaign_id", "occurred_at"), 3),
            _dataset("clicks", ("customer_id", "campaign_id", "occurred_at"), 3),
        ),
        relationships=(_relationship("impressions"), _relationship("clicks")),
        events=(impression, click),
        rules=(rule,),
        temporal_order=("event:impression", "event:click"),
    )

    first = execute_temporal_dataset(
        _FakeSynthesizer(tables, source_batch_size=1),  # type: ignore[arg-type]
        plan,
        tmp_path / "batch-1",
        seed=77,
        batch_size=1,
    )
    second = execute_temporal_dataset(
        _FakeSynthesizer(tables, source_batch_size=3),  # type: ignore[arg-type]
        plan,
        tmp_path / "batch-3",
        seed=77,
        batch_size=3,
    )
    assert _logical_hash(first.artifact_paths) == _logical_hash(second.artifact_paths)
    assert first.temporal_quality == second.temporal_quality


def test_missing_required_anchor_aborts_without_published_directory(tmp_path: Path) -> None:
    tables = {
        "customers": pa.table({"customer_id": [1], "created_at": ["2024-01-01 00:00:00"]}),
        "orders": pa.table({"customer_id": [999], "ordered_at": ["2020-01-01 00:00:00"]}),
    }
    event = _event("order", "orders", "ordered_at")
    rule = CompiledTemporalConstraint(
        constraint_id="required",
        rule_type="not_before",
        anchor_ref="field:customers:created_at",
        target_ref="event:order",
        minimum_delay_ms=0,
        maximum_delay_ms=86_400_000,
        null_behavior="reject",
    )
    plan = _plan(
        datasets=(
            _dataset("customers", ("customer_id", "created_at"), 1),
            _dataset("orders", ("customer_id", "ordered_at"), 1),
        ),
        relationships=(_relationship("orders"),),
        events=(event,),
        rules=(rule,),
        temporal_order=("field:customers:created_at", "event:order"),
    )
    output = tmp_path / "must-not-exist"
    with pytest.raises(TemporalStageError) as exc:
        execute_temporal_dataset(
            _FakeSynthesizer(tables),  # type: ignore[arg-type]
            plan,
            output,
            seed=1,
        )
    assert exc.value.code == "TEMPORAL_ANCHOR_NULL_REJECTED"
    assert not output.exists()


def test_cancellation_cleans_staged_output(tmp_path: Path) -> None:
    tables = {"customers": pa.table({"customer_id": [1]})}
    plan = _plan(
        datasets=(_dataset("customers", ("customer_id",), 1),),
        relationships=(),
        events=(),
        rules=(),
        temporal_order=(),
    )
    output = tmp_path / "cancelled"
    with pytest.raises(RuntimeError, match="cancelled"):
        execute_temporal_dataset(
            _FakeSynthesizer(tables),  # type: ignore[arg-type]
            plan,
            output,
            seed=1,
            cancellation=_CancelAfter(2),
        )
    assert not output.exists()


def test_no_temporal_rules_preserves_exact_logical_rows(tmp_path: Path) -> None:
    tables = {"customers": pa.table({"customer_id": [1, 2], "name": ["a", "b"]})}
    plan = _plan(
        datasets=(_dataset("customers", ("customer_id", "name"), 2),),
        relationships=(),
        events=(),
        rules=(),
        temporal_order=(),
    )
    result = execute_temporal_dataset(
        _FakeSynthesizer(tables),  # type: ignore[arg-type]
        plan,
        tmp_path / "relational-exact",
        seed=1,
    )
    assert pq.read_table(result.artifact_paths["customers"]).equals(tables["customers"])
    assert result.anchor_state_strategy == "none"


def test_discriminator_event_chain_reuses_one_physical_table(tmp_path: Path) -> None:
    tables = {
        "customers": pa.table({"customer_id": [1, 2]}),
        "events": pa.table(
            {
                "customer_id": [1, 1, 1, 2, 2, 2],
                "session_id": [10, 10, 10, 20, 20, 20],
                "event_type": ["send", "delivery", "open", "send", "delivery", "open"],
                "event_at": ["2024-01-01 00:00:00"] * 6,
            }
        ),
    }
    events = tuple(
        _event(
            name,
            "events",
            "event_at",
            correlation_columns=("session_id",),
            discriminator=("event_type", name),
        )
        for name in ("send", "delivery", "open")
    )
    rules = (
        CompiledTemporalConstraint(
            constraint_id="send-delivery",
            rule_type="within",
            anchor_ref="event:send",
            target_ref="event:delivery",
            minimum_delay_ms=1_000,
            maximum_delay_ms=5_000,
            null_behavior="reject",
        ),
        CompiledTemporalConstraint(
            constraint_id="delivery-open",
            rule_type="within",
            anchor_ref="event:delivery",
            target_ref="event:open",
            minimum_delay_ms=1_000,
            maximum_delay_ms=5_000,
            null_behavior="reject",
        ),
    )
    plan = _plan(
        datasets=(
            _dataset("customers", ("customer_id",), 2),
            _dataset(
                "events",
                ("customer_id", "session_id", "event_type", "event_at"),
                6,
            ),
        ),
        relationships=(_relationship("events"),),
        events=events,
        rules=rules,
        temporal_order=("event:send", "event:delivery", "event:open"),
    )
    result = execute_temporal_dataset(
        _FakeSynthesizer(tables, source_batch_size=2),  # type: ignore[arg-type]
        plan,
        tmp_path / "discriminator",
        seed=5,
        batch_size=3,
    )
    output = pq.read_table(result.artifact_paths["events"]).to_pydict()
    per_session: dict[int, dict[str, str]] = {}
    for session, kind, stamp in zip(
        output["session_id"], output["event_type"], output["event_at"], strict=True
    ):
        per_session.setdefault(session, {})[kind] = stamp
    for event_times in per_session.values():
        assert event_times["send"] < event_times["delivery"] < event_times["open"]
    assert all(item["violated"] == 0 for item in result.temporal_quality)


def test_zero_row_artifact_is_supported(tmp_path: Path) -> None:
    empty = pa.table(
        {
            "customer_id": pa.array([], type=pa.int64()),
            "created_at": pa.array([], type=pa.string()),
        }
    )
    plan = _plan(
        datasets=(_dataset("customers", ("customer_id", "created_at"), 0),),
        relationships=(),
        events=(),
        rules=(),
        temporal_order=(),
    )
    result = execute_temporal_dataset(
        _FakeSynthesizer({"customers": empty}),  # type: ignore[arg-type]
        plan,
        tmp_path / "empty",
        seed=1,
    )
    assert pq.read_table(result.artifact_paths["customers"]).num_rows == 0


def test_corrupted_base_quality_blocks_publication(tmp_path: Path) -> None:
    tables = {"customers": pa.table({"customer_id": [1, 1]})}
    plan = _plan(
        datasets=(_dataset("customers", ("customer_id",), 2),),
        relationships=(),
        events=(),
        rules=(),
        temporal_order=(),
    )
    output = tmp_path / "blocked"
    with pytest.raises(TemporalStageError) as exc:
        execute_temporal_dataset(
            _FakeSynthesizer(tables, warnings=["customers.customer_id: uniqueness violated"]),  # type: ignore[arg-type]
            plan,
            output,
            seed=1,
        )
    assert exc.value.code == "RELATIONAL_QUALITY_BLOCKED"
    assert not output.exists()


def test_compound_actor_keys_resolve_parent_anchor(tmp_path: Path) -> None:
    tables = {
        "customers": pa.table(
            {
                "tenant_id": [1, 1, 2],
                "customer_id": [10, 11, 10],
                "created_at": [
                    "2024-01-01 00:00:00",
                    "2024-01-02 00:00:00",
                    "2024-01-03 00:00:00",
                ],
            }
        ),
        "events": pa.table(
            {
                "tenant_id": [2, 1, 1],
                "customer_id": [10, 10, 11],
                "event_at": ["2020-01-01 00:00:00"] * 3,
            }
        ),
    }
    event = CompiledEventDefinition(
        event_id="event",
        dataset_id="events",
        representation=EventRepresentation.TABLE,
        timestamp_column="event_at",
        timestamp_semantics="instant_utc",
        actor_dataset_id="customers",
        actor_key_pairs=(("tenant_id", "tenant_id"), ("customer_id", "customer_id")),
        actor_relationship_path=("customers-events",),
        correlation_columns=(),
        discriminator=None,
        min_occurrences=0,
        max_occurrences=1,
    )
    relationship = CompiledRelationship(
        relationship_id="customers-events",
        source_dataset_id="customers",
        target_dataset_id="events",
        column_pairs=(
            ("tenant_id", "tenant_id", "join_key"),
            ("customer_id", "customer_id", "join_key"),
        ),
    )
    rule = CompiledTemporalConstraint(
        constraint_id="compound-anchor",
        rule_type="within",
        anchor_ref="field:customers:created_at",
        target_ref="event:event",
        minimum_delay_ms=0,
        maximum_delay_ms=10_000,
        null_behavior="reject",
    )
    plan = _plan(
        datasets=(
            _dataset("customers", ("tenant_id", "customer_id", "created_at"), 3),
            _dataset("events", ("tenant_id", "customer_id", "event_at"), 3),
        ),
        relationships=(relationship,),
        events=(event,),
        rules=(rule,),
        temporal_order=("field:customers:created_at", "event:event"),
    )
    result = execute_temporal_dataset(
        _FakeSynthesizer(tables),  # type: ignore[arg-type]
        plan,
        tmp_path / "compound",
        seed=3,
    )
    assert result.temporal_quality[0]["evaluated"] == 3
    assert result.temporal_quality[0]["violated"] == 0
