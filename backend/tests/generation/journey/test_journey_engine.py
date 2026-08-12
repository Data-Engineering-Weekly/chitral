from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest

from app.generation.journey.delays import sample_transition_delays
from app.generation.journey.engine import (
    JourneyExecutionError,
    JourneyScenarioEngine,
    materialize_physical_batches,
)
from app.generation.journey.types import JourneyEventBatch
from app.generation.specs.compiler import (
    ColumnPairSnapshot,
    CompiledDelayDistribution,
    CompilerContext,
    CompilerLimits,
    DatasetSnapshot,
    FieldSnapshot,
    GenerationPlan,
    RelationshipSnapshot,
    compile_spec,
)
from app.generation.specs.domain import GenerationSpec


class _Cancellation:
    deadline = None

    def __init__(self) -> None:
        self.checkpoints = 0

    def checkpoint(self) -> None:
        self.checkpoints += 1


def _context(*, discriminator: bool) -> CompilerContext:
    event_tables = ("events",) if discriminator else ("impressions", "clicks", "conversions")
    datasets = [
        DatasetSnapshot(
            "customers",
            "customers",
            (FieldSnapshot("customer_id", "INTEGER", True),),
        )
    ]
    relationships = []
    for table in event_tables:
        datasets.append(
            DatasetSnapshot(
                table,
                table,
                (
                    FieldSnapshot("event_id", "INTEGER", True),
                    FieldSnapshot("customer_id", "INTEGER"),
                    FieldSnapshot("event_at", "TIMESTAMP", temporal_profile_available=True),
                    FieldSnapshot("event_type", "VARCHAR"),
                    FieldSnapshot("session_id", "VARCHAR"),
                    FieldSnapshot("campaign_id", "VARCHAR"),
                ),
            )
        )
        relationships.append(
            RelationshipSnapshot(
                f"customer-{table}",
                "customers",
                table,
                (ColumnPairSnapshot("customer_id", "customer_id"),),
            )
        )
    return CompilerContext(tuple(datasets), tuple(relationships), frozenset({("p", "1")}))


def _campaign_payload(*, discriminator: bool = False, rows: int = 1_000) -> dict[str, object]:
    events = (
        ("events", "events", "events")
        if discriminator
        else (
            "impressions",
            "clicks",
            "conversions",
        )
    )
    actor = {
        "entity_dataset_id": "customers",
        "entity_key_columns": ["customer_id"],
        "event_key_columns": ["customer_id"],
    }
    definitions = []
    for event_id, dataset_id in zip(("impression", "click", "conversion"), events, strict=True):
        definition: dict[str, object] = {
            "id": event_id,
            "dataset_id": dataset_id,
            "name": event_id,
            "representation": "discriminator" if discriminator else "table",
            "timestamp_column": "event_at",
            "actor": actor,
            "correlation_columns": ["session_id", "campaign_id"],
        }
        if discriminator:
            definition["discriminator"] = {"column": "event_type", "value": event_id}
        definitions.append(definition)
    selected = [{"dataset_id": "customers", "table_name": "customers", "output_rows": rows}]
    for dataset_id in dict.fromkeys(events):
        selected.append({"dataset_id": dataset_id, "table_name": dataset_id, "output_rows": rows})
    relationships = [
        {
            "id": f"customer-{dataset_id}",
            "source_dataset_id": "customers",
            "target_dataset_id": dataset_id,
        }
        for dataset_id in dict.fromkeys(events)
    ]
    inherit = {
        "actor": "inherit",
        "columns": [
            {"column": "session_id", "action": "inherit"},
            {"column": "campaign_id", "action": "inherit"},
        ],
    }
    return {
        "schema_version": 1,
        "name": "campaign",
        "mode": "journey_scenario",
        "profile_ref": {"id": "p", "version": "1"},
        "datasets": selected,
        "relationship_policy": {"preserve": True, "cycle_strategy": "reject"},
        "relationships": relationships,
        "event_definitions": definitions,
        "temporal_constraints": [
            {
                "id": "impression-click-window",
                "rule_type": "within",
                "anchor": {"kind": "event", "event_id": "impression"},
                "target": {"kind": "event", "event_id": "click"},
                "min_delay_ms": 100,
                "max_delay_ms": 5_000,
            },
            {
                "id": "click-conversion-window",
                "rule_type": "within",
                "anchor": {"kind": "event", "event_id": "click"},
                "target": {"kind": "event", "event_id": "conversion"},
                "min_delay_ms": 1_000,
                "max_delay_ms": 20_000,
            },
        ],
        "transitions": [
            {
                "id": "impression-click",
                "from_event_id": "impression",
                "to_event_id": "click",
                "probability": "0.6",
                "delay_distribution": {
                    "distribution_type": "uniform",
                    "min_ms": 0,
                    "max_ms": 10_000,
                },
                "correlation_policy": inherit,
            },
            {
                "id": "click-conversion",
                "from_event_id": "click",
                "to_event_id": "conversion",
                "probability": "0.25",
                "delay_distribution": {
                    "distribution_type": "empirical_quantiles",
                    "quantiles": [
                        {"quantile": "0", "delay_ms": 1_000},
                        {"quantile": "0.5", "delay_ms": 4_000},
                        {"quantile": "1", "delay_ms": 20_000},
                    ],
                    "min_ms": 1_000,
                    "max_ms": 20_000,
                },
                "correlation_policy": inherit,
            },
        ],
        "outputs": [{"output_type": "parquet", "id": "download"}],
        "seed_policy": {"explicit_seed": 7},
        "privacy_policy_ref": "local",
    }


def _communication_payload(rows: int = 1_000) -> dict[str, object]:
    payload = _campaign_payload(discriminator=True, rows=rows)
    definitions = payload["event_definitions"]
    assert isinstance(definitions, list)
    actor = definitions[0]["actor"]
    payload["name"] = "communication"
    payload["event_definitions"] = [
        {
            "id": event_id,
            "dataset_id": "events",
            "name": event_id,
            "representation": "discriminator",
            "timestamp_column": "event_at",
            "actor": actor,
            "correlation_columns": ["session_id", "campaign_id"],
            "discriminator": {"column": "event_type", "value": event_id},
        }
        for event_id in ("send", "delivered", "open", "bounce", "unsubscribe")
    ]
    inherit = {
        "actor": "inherit",
        "columns": [
            {"column": "session_id", "action": "inherit"},
            {"column": "campaign_id", "action": "inherit"},
        ],
    }
    payload["temporal_constraints"] = []
    payload["transitions"] = [
        {
            "id": "send-delivered",
            "from_event_id": "send",
            "to_event_id": "delivered",
            "probability": "1",
            "delay_distribution": {"distribution_type": "constant", "value_ms": 100},
            "correlation_policy": inherit,
        },
        {
            "id": "delivered-open",
            "from_event_id": "delivered",
            "to_event_id": "open",
            "probability": "0.65",
            "selection": "exclusive",
            "group_id": "delivery-outcome",
            "delay_distribution": {
                "distribution_type": "bounded_lognormal",
                "mu": 7.0,
                "sigma": 0.8,
                "min_ms": 500,
                "max_ms": 20_000,
            },
            "correlation_policy": inherit,
        },
        {
            "id": "delivered-bounce",
            "from_event_id": "delivered",
            "to_event_id": "bounce",
            "probability": "0.08",
            "selection": "exclusive",
            "group_id": "delivery-outcome",
            "delay_distribution": {
                "distribution_type": "uniform",
                "min_ms": 1,
                "max_ms": 50,
            },
            "correlation_policy": inherit,
        },
        {
            "id": "open-unsubscribe",
            "from_event_id": "open",
            "to_event_id": "unsubscribe",
            "probability": "0.03",
            "delay_distribution": {
                "distribution_type": "uniform",
                "min_ms": 1_000,
                "max_ms": 30_000,
            },
            "correlation_policy": inherit,
        },
    ]
    return payload


def _compile(payload: dict[str, object], *, discriminator: bool = False) -> GenerationPlan:
    result = compile_spec(
        GenerationSpec.model_validate(payload), _context(discriminator=discriminator)
    )
    assert result.valid, result.diagnostics
    assert result.plan is not None
    return result.plan


def _root(size: int, *, start: int = 0) -> JourneyEventBatch:
    ids = np.arange(start + 1, start + size + 1, dtype=np.uint64)
    return JourneyEventBatch(
        event_id="impression",
        logical_ids=ids,
        predecessor_ids=np.zeros(size, dtype=np.uint64),
        timestamps_ms=np.arange(start, start + size, dtype=np.int64) * 1_000,
        occurrence_ordinals=np.zeros(size, dtype=np.int64),
        source_transition_ids=np.full(size, "root", dtype=object),
        actor_values={"customer_id": np.arange(start, start + size, dtype=np.int64)},
        correlation_values={
            "session_id": np.asarray([f"s{i}" for i in range(start, start + size)], dtype=object),
            "campaign_id": np.full(size, "campaign-a", dtype=object),
        },
    )


def _canonical_hash(result) -> str:
    rows = []
    for batch in result.events:
        for index in range(batch.row_count):
            rows.append(
                (
                    batch.event_id,
                    int(batch.logical_ids[index]),
                    int(batch.predecessor_ids[index]),
                    int(batch.timestamps_ms[index]),
                    tuple(
                        sorted(
                            (key, str(values[index])) for key, values in batch.actor_values.items()
                        )
                    ),
                    tuple(
                        sorted(
                            (key, str(values[index]))
                            for key, values in batch.correlation_values.items()
                        )
                    ),
                )
            )
    payload = json.dumps(sorted(rows), separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def test_campaign_golden_is_deterministic_temporal_and_correlated() -> None:
    plan = _compile(_campaign_payload())
    cancellation = _Cancellation()
    first = JourneyScenarioEngine(job_seed=7).execute(
        plan, {"impression": (_root(2_000),)}, cancellation=cancellation
    )
    second = JourneyScenarioEngine(job_seed=7).execute(
        plan, {"impression": (_root(2_000),)}, cancellation=_Cancellation()
    )
    assert _canonical_hash(first) == _canonical_hash(second)
    assert _canonical_hash(first) == (
        "5b93fe8b3b79701b5c915c4c2d0b84c8d826f8e0aefb0d02bd1baaa10ea889e7"
    )
    assert all(item.delay_violations == 0 for item in first.transitions)
    assert all(item.mismatches == 0 for item in first.correlations)
    events = {batch.event_id: batch for batch in first.events}
    for event_id in ("click", "conversion"):
        batch = events[event_id]
        assert np.array_equal(batch.actor_values["customer_id"], batch.actor_values["customer_id"])
        assert set(batch.correlation_values) == {"campaign_id", "session_id"}
    assert cancellation.checkpoints >= 4


def test_communication_golden_exclusive_outcome_and_optional_unsubscribe() -> None:
    plan = _compile(_communication_payload(rows=4_000), discriminator=True)
    root = replace(_root(4_000), event_id="send")
    result = JourneyScenarioEngine(job_seed=23).execute(
        plan, {"send": (root,)}, cancellation=_Cancellation()
    )
    events = {batch.event_id: batch for batch in result.events}
    assert set(events) == {"send", "delivered", "open", "bounce", "unsubscribe"}
    assert events["delivered"].row_count == 4_000
    assert set(events["open"].predecessor_ids).isdisjoint(set(events["bounce"].predecessor_ids))
    assert all(item.delay_violations == 0 for item in result.transitions)
    assert all(item.mismatches == 0 for item in result.correlations)
    assert _canonical_hash(result) == (
        "d6c617f3a4f077832a836ce6ec3a22f109f14b52a310ab1288dc050d5e83675b"
    )


def test_batch_scheduling_and_discriminator_output_are_logically_invariant() -> None:
    plan = _compile(_campaign_payload(discriminator=True), discriminator=True)
    one = JourneyScenarioEngine(job_seed=7).execute(
        plan, {"impression": (_root(2_000),)}, cancellation=_Cancellation()
    )
    split = JourneyScenarioEngine(job_seed=7).execute(
        plan,
        {"impression": (_root(800), _root(1_200, start=800))},
        cancellation=_Cancellation(),
    )
    reversed_chunks = JourneyScenarioEngine(job_seed=7).execute(
        plan,
        {"impression": (_root(1_200, start=800), _root(800))},
        cancellation=_Cancellation(),
    )
    assert _canonical_hash(one) == _canonical_hash(split) == _canonical_hash(reversed_chunks)
    physical = materialize_physical_batches(plan, one)
    assert len(physical) == 1
    assert set(physical[0].event_ids.tolist()) == {"impression", "click", "conversion"}
    assert np.all(physical[0].timestamps_ms[:-1] <= physical[0].timestamps_ms[1:])


@pytest.mark.parametrize(
    ("delay", "minimum", "maximum"),
    [
        (
            CompiledDelayDistribution(
                distribution_type="constant", minimum_delay_ms=5, maximum_delay_ms=5, constant_ms=5
            ),
            5,
            5,
        ),
        (
            CompiledDelayDistribution(
                distribution_type="uniform", minimum_delay_ms=3, maximum_delay_ms=9
            ),
            3,
            9,
        ),
        (
            CompiledDelayDistribution(
                distribution_type="empirical_quantiles",
                minimum_delay_ms=2,
                maximum_delay_ms=20,
                empirical_quantiles=((0.0, 2), (0.5, 5), (1.0, 20)),
            ),
            2,
            20,
        ),
        (
            CompiledDelayDistribution(
                distribution_type="bounded_lognormal",
                minimum_delay_ms=1,
                maximum_delay_ms=100,
                lognormal_mu=3.0,
                lognormal_sigma=0.7,
            ),
            1,
            100,
        ),
    ],
)
def test_all_delay_distributions_are_finite_bounded_and_deterministic(
    delay: CompiledDelayDistribution,
    minimum: int,
    maximum: int,
) -> None:
    ids = np.arange(1, 20_001, dtype=np.uint64)
    first = sample_transition_delays(delay, ids, job_seed=11, spec_hash="spec", transition_id="t")
    second = sample_transition_delays(delay, ids, job_seed=11, spec_hash="spec", transition_id="t")
    assert np.array_equal(first, second)
    assert int(first.min()) >= minimum
    assert int(first.max()) <= maximum


def test_delay_distribution_quantiles_meet_tolerance() -> None:
    ids = np.arange(1, 100_001, dtype=np.uint64)
    uniform = sample_transition_delays(
        CompiledDelayDistribution(
            distribution_type="uniform",
            minimum_delay_ms=0,
            maximum_delay_ms=100,
        ),
        ids,
        job_seed=31,
        spec_hash="spec",
        transition_id="uniform",
    )
    assert abs(float(np.quantile(uniform, 0.5)) - 50) <= 1
    assert abs(float(np.quantile(uniform, 0.9)) - 90) <= 1

    empirical = sample_transition_delays(
        CompiledDelayDistribution(
            distribution_type="empirical_quantiles",
            minimum_delay_ms=2,
            maximum_delay_ms=20,
            empirical_quantiles=((0.0, 2), (0.5, 5), (1.0, 20)),
        ),
        ids,
        job_seed=31,
        spec_hash="spec",
        transition_id="empirical",
    )
    assert abs(float(np.quantile(empirical, 0.5)) - 5) <= 1
    assert abs(float(np.quantile(empirical, 0.9)) - 17) <= 1


def test_independent_probability_rates_meet_statistical_tolerance() -> None:
    plan = _compile(_campaign_payload(rows=50_000))
    result = JourneyScenarioEngine(job_seed=7).execute(
        plan, {"impression": (_root(50_000),)}, cancellation=_Cancellation()
    )
    quality = {item.transition_id: item for item in result.transitions}
    for transition_id, expected in (("impression-click", 0.6), ("click-conversion", 0.25)):
        observed = quality[transition_id].selection_rate
        n = quality[transition_id].eligible
        tolerance = max(0.01, 3 * (expected * (1 - expected) / n) ** 0.5)
        assert abs(observed - expected) <= tolerance


def test_compiler_rejects_correlation_temporal_and_expansion_invalidity() -> None:
    mismatch = _campaign_payload()
    mismatch["transitions"][0]["correlation_policy"]["columns"].append(
        {"column": "missing", "action": "inherit"}
    )
    result = compile_spec(GenerationSpec.model_validate(mismatch), _context(discriminator=False))
    assert {item.code for item in result.diagnostics} >= {
        "CORRELATION_TARGET_MISMATCH",
        "CORRELATION_SOURCE_MISMATCH",
    }

    conflict = _campaign_payload()
    conflict["transitions"][0]["delay_distribution"] = {
        "distribution_type": "constant",
        "value_ms": 50_000,
    }
    result = compile_spec(GenerationSpec.model_validate(conflict), _context(discriminator=False))
    assert "TRANSITION_TEMPORAL_CONFLICT" in {item.code for item in result.diagnostics}

    expansion = _campaign_payload(rows=1_000)
    expansion["transitions"][0]["occurrence"] = {
        "min_occurrences": 10,
        "max_occurrences": 10,
    }
    result = compile_spec(
        GenerationSpec.model_validate(expansion),
        _context(discriminator=False),
        CompilerLimits(max_journey_expansion_rows=5_000),
    )
    assert "JOURNEY_EXPANSION_LIMIT_EXCEEDED" in {item.code for item in result.diagnostics}


def test_exclusive_branch_has_at_most_one_successor_and_termination_remainder() -> None:
    payload = _campaign_payload(discriminator=True, rows=10_000)
    payload["transitions"] = [
        {
            "id": "impression-click",
            "from_event_id": "impression",
            "to_event_id": "click",
            "probability": "0.6",
            "selection": "exclusive",
            "group_id": "engagement",
            "delay_distribution": {"distribution_type": "constant", "value_ms": 100},
        },
        {
            "id": "impression-conversion",
            "from_event_id": "impression",
            "to_event_id": "conversion",
            "probability": "0.2",
            "selection": "exclusive",
            "group_id": "engagement",
            "delay_distribution": {"distribution_type": "constant", "value_ms": 1_000},
        },
    ]
    payload["temporal_constraints"] = []
    plan = _compile(payload, discriminator=True)
    result = JourneyScenarioEngine(job_seed=9).execute(
        plan, {"impression": (_root(10_000),)}, cancellation=_Cancellation()
    )
    summary = result.exclusive_groups[0]
    assert sum(summary.selected_by_transition.values()) + summary.terminated == 10_000
    successor_predecessors = np.concatenate(
        [batch.predecessor_ids for batch in result.events if batch.event_id != "impression"]
    )
    assert len(np.unique(successor_predecessors)) == len(successor_predecessors)
    assert abs(summary.terminated / 10_000 - 0.2) < 0.02


@pytest.mark.parametrize(
    ("first_probability", "second_probability", "expected_termination"),
    [("0", "0", 2_000), ("0.4", "0.6", 0), ("0.4", "0.2", None)],
)
def test_exclusive_probability_sum_boundaries(
    first_probability: str,
    second_probability: str,
    expected_termination: int | None,
) -> None:
    payload = _campaign_payload(discriminator=True, rows=2_000)
    payload["temporal_constraints"] = []
    payload["transitions"] = [
        {
            "id": "impression-click",
            "from_event_id": "impression",
            "to_event_id": "click",
            "probability": first_probability,
            "selection": "exclusive",
            "group_id": "branch",
            "delay_distribution": {"distribution_type": "constant", "value_ms": 1},
        },
        {
            "id": "impression-conversion",
            "from_event_id": "impression",
            "to_event_id": "conversion",
            "probability": second_probability,
            "selection": "exclusive",
            "group_id": "branch",
            "delay_distribution": {"distribution_type": "constant", "value_ms": 1},
        },
    ]
    plan = _compile(payload, discriminator=True)
    result = JourneyScenarioEngine(job_seed=4).execute(
        plan, {"impression": (_root(2_000),)}, cancellation=_Cancellation()
    )
    terminated = result.exclusive_groups[0].terminated
    if expected_termination is None:
        assert 700 <= terminated <= 900
    else:
        assert terminated == expected_termination


def test_independent_probability_zero_and_one() -> None:
    payload = _campaign_payload(rows=1_000)
    payload["transitions"][0]["probability"] = "0"
    plan = _compile(payload)
    result = JourneyScenarioEngine(job_seed=5).execute(
        plan, {"impression": (_root(1_000),)}, cancellation=_Cancellation()
    )
    quality = {item.transition_id: item for item in result.transitions}
    assert quality["impression-click"].selected_predecessors == 0

    payload["transitions"][0]["probability"] = "1"
    plan = _compile(payload)
    result = JourneyScenarioEngine(job_seed=5).execute(
        plan, {"impression": (_root(1_000),)}, cancellation=_Cancellation()
    )
    quality = {item.transition_id: item for item in result.transitions}
    assert quality["impression-click"].selected_predecessors == 1_000


def test_regenerated_and_prohibited_correlation_policies() -> None:
    payload = _campaign_payload(rows=500)
    payload["transitions"][0]["probability"] = "1"
    payload["transitions"][0]["correlation_policy"] = {
        "actor": "regenerate",
        "columns": [
            {"column": "session_id", "action": "regenerate"},
            {"column": "campaign_id", "action": "prohibit"},
        ],
    }
    plan = _compile(payload)
    result = JourneyScenarioEngine(job_seed=19).execute(
        plan, {"impression": (_root(500),)}, cancellation=_Cancellation()
    )
    click = next(batch for batch in result.events if batch.event_id == "click")
    assert not np.array_equal(
        click.actor_values["customer_id"], click.predecessor_ids.astype(np.int64) - 1
    )
    assert all(str(value).startswith("jrn_") for value in click.correlation_values["session_id"])
    assert "campaign_id" in click.correlation_values
    assert not np.all(click.correlation_values["campaign_id"] == "campaign-a")
    actions = {(item.subject, item.action) for item in result.correlations}
    assert ("actor:customer_id", "regenerate") in actions
    assert ("correlation:campaign_id", "prohibit") in actions


def test_bounded_repetition_emits_declared_maximum_and_chains_predecessors() -> None:
    payload = _campaign_payload(discriminator=True, rows=100)
    payload["transitions"] = [
        {
            "id": "impression-repeat",
            "from_event_id": "impression",
            "to_event_id": "impression",
            "probability": "1",
            "occurrence": {"min_occurrences": 3, "max_occurrences": 3},
            "delay_distribution": {"distribution_type": "constant", "value_ms": 10},
        },
        deepcopy(payload["transitions"][0]),
    ]
    payload["temporal_constraints"] = []
    plan = _compile(payload, discriminator=True)
    result = JourneyScenarioEngine(job_seed=12).execute(
        plan, {"impression": (_root(100),)}, cancellation=_Cancellation()
    )
    impression = next(batch for batch in result.events if batch.event_id == "impression")
    assert impression.row_count == 400
    repeats = impression.source_transition_ids == "impression-repeat"
    assert int(repeats.sum()) == 300
    assert set(impression.occurrence_ordinals[repeats].tolist()) == {0, 1, 2}


@pytest.mark.parametrize(("count", "expected"), [(0, 100), (1, 200)])
def test_bounded_repetition_zero_and_one(count: int, expected: int) -> None:
    payload = _campaign_payload(discriminator=True, rows=100)
    payload["transitions"] = [
        {
            "id": "impression-repeat",
            "from_event_id": "impression",
            "to_event_id": "impression",
            "probability": "1",
            "occurrence": {"min_occurrences": count, "max_occurrences": count},
            "delay_distribution": {"distribution_type": "constant", "value_ms": 10},
        }
    ]
    payload["temporal_constraints"] = []
    plan = _compile(payload, discriminator=True)
    result = JourneyScenarioEngine(job_seed=12).execute(
        plan, {"impression": (_root(100),)}, cancellation=_Cancellation()
    )
    assert result.events[0].row_count == expected


def test_compiler_allows_occurrence_cap_and_rejects_maximum_plus_one() -> None:
    payload = _campaign_payload()
    payload["transitions"][0]["occurrence"] = {
        "min_occurrences": 0,
        "max_occurrences": 5,
    }
    assert compile_spec(
        GenerationSpec.model_validate(payload),
        _context(discriminator=False),
        CompilerLimits(max_occurrences=5),
    ).valid
    result = compile_spec(
        GenerationSpec.model_validate(payload),
        _context(discriminator=False),
        CompilerLimits(max_occurrences=4),
    )
    assert "OCCURRENCE_LIMIT_EXCEEDED" in {item.code for item in result.diagnostics}


def test_runtime_batch_expansion_is_rejected_before_successor_allocation() -> None:
    payload = _campaign_payload(rows=900)
    payload["transitions"][0]["probability"] = "1"
    plan = _compile(payload)
    with pytest.raises(JourneyExecutionError) as caught:
        JourneyScenarioEngine(job_seed=2, maximum_batch_rows=1_000).execute(
            plan,
            {"impression": (_root(900),)},
            cancellation=_Cancellation(),
        )
    assert caught.value.code == "JOURNEY_EXPANSION_LIMIT_EXCEEDED"
