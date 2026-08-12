from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.generation.specs.domain import GenerationSpec


@pytest.mark.parametrize(
    "rule",
    [
        {
            "id": "r1",
            "rule_type": "not_before",
            "anchor": {"kind": "event", "event_id": "impression"},
            "target": {"kind": "event", "event_id": "click"},
            "min_delay_ms": 0,
        },
        {
            "id": "r1",
            "rule_type": "not_after",
            "anchor": {"kind": "event", "event_id": "impression"},
            "target": {"kind": "event", "event_id": "click"},
            "max_delay_ms": 10,
        },
        {
            "id": "r1",
            "rule_type": "within",
            "anchor": {"kind": "field", "dataset_id": "customers", "column": "created_at"},
            "target": {"kind": "event", "event_id": "click"},
            "min_delay_ms": 0,
            "max_delay_ms": 10,
            "null_behavior": "propagate_null",
        },
        {
            "id": "r1",
            "rule_type": "same_or_after",
            "anchor": {"kind": "event", "event_id": "impression"},
            "target": {"kind": "event", "event_id": "click"},
            "null_behavior": "skip_when_anchor_null",
        },
    ],
)
def test_all_temporal_rule_variants_validate(journey_payload, rule) -> None:
    payload = deepcopy(journey_payload)
    payload["temporal_constraints"] = [rule]
    assert GenerationSpec.model_validate(payload).temporal_constraints[0].id == "r1"


@pytest.mark.parametrize(
    "delay",
    [
        {"distribution_type": "constant", "value_ms": 10},
        {"distribution_type": "uniform", "min_ms": 0, "max_ms": 10},
        {
            "distribution_type": "empirical_quantiles",
            "min_ms": 0,
            "max_ms": 10,
            "quantiles": [
                {"quantile": "0", "delay_ms": 0},
                {"quantile": "0.5", "delay_ms": 4},
                {"quantile": "1", "delay_ms": 10},
            ],
        },
        {
            "distribution_type": "bounded_lognormal",
            "mu": 1.0,
            "sigma": 0.5,
            "min_ms": 0,
            "max_ms": 10,
        },
    ],
)
def test_all_delay_distribution_variants_validate(journey_payload, delay) -> None:
    payload = deepcopy(journey_payload)
    payload["transitions"][0]["delay_distribution"] = delay
    assert GenerationSpec.model_validate(payload).transitions[0].id == "impression-to-click"


@pytest.mark.parametrize("probability", ["NaN", "Infinity", "-0.1", "1.1"])
def test_probability_rejects_non_finite_and_out_of_range(journey_payload, probability) -> None:
    payload = deepcopy(journey_payload)
    payload["transitions"][0]["probability"] = probability
    with pytest.raises(ValidationError):
        GenerationSpec.model_validate(payload)


def test_unknown_fields_and_schema_versions_are_rejected(relational_spec_factory) -> None:
    valid = relational_spec_factory().model_dump(mode="json")
    valid["unexpected"] = True
    with pytest.raises(ValidationError):
        GenerationSpec.model_validate(valid)
    valid.pop("unexpected")
    valid["schema_version"] = 2
    with pytest.raises(ValidationError):
        GenerationSpec.model_validate(valid)


def test_event_representation_is_unambiguous(journey_payload) -> None:
    payload = deepcopy(journey_payload)
    payload["event_definitions"][0]["representation"] = "table"
    with pytest.raises(ValidationError, match="table representation"):
        GenerationSpec.model_validate(payload)


def test_occurrence_and_duration_bounds_are_structural(journey_payload) -> None:
    payload = deepcopy(journey_payload)
    payload["event_definitions"][0]["occurrence"] = {
        "min_occurrences": 3,
        "max_occurrences": 2,
    }
    with pytest.raises(ValidationError, match="min_occurrences"):
        GenerationSpec.model_validate(payload)
