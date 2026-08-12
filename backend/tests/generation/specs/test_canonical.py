from __future__ import annotations

import subprocess
import sys
from copy import deepcopy
from itertools import permutations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.generation.specs.canonical import canonical_bytes, content_hash
from app.generation.specs.domain import GenerationSpec


def test_mapping_and_nonsemantic_list_order_do_not_change_hash(journey_payload) -> None:
    first = GenerationSpec.model_validate(journey_payload)
    reordered = deepcopy(journey_payload)
    reordered["datasets"].reverse()
    reordered["event_definitions"].reverse()
    reordered["event_definitions"][0]["correlation_columns"] = ["session_id"]
    reordered = dict(reversed(list(reordered.items())))
    second = GenerationSpec.model_validate(reordered)

    assert canonical_bytes(first) == canonical_bytes(second)
    assert content_hash(first) == content_hash(second)


@given(st.permutations(["customers", "events"]))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_dataset_permutations_are_metamorphic(relational_spec_factory, order) -> None:
    specification = relational_spec_factory()
    by_id = {item.dataset_id: item for item in specification.datasets}
    permuted = specification.model_copy(update={"datasets": tuple(by_id[item] for item in order)})
    assert content_hash(permuted) == content_hash(specification)


def test_actor_mapping_pair_order_remains_semantic(journey_payload) -> None:
    payload = deepcopy(journey_payload)
    for event in payload["event_definitions"]:
        event["actor"] = {
            "entity_dataset_id": "customers",
            "entity_key_columns": ["customer_id", "created_at"],
            "event_key_columns": ["customer_id", "event_at"],
        }
    first = GenerationSpec.model_validate(payload)
    swapped = deepcopy(payload)
    for event in swapped["event_definitions"]:
        event["actor"]["event_key_columns"].reverse()
    second = GenerationSpec.model_validate(swapped)
    assert content_hash(first) != content_hash(second)


def test_golden_hash_is_stable(relational_spec_factory) -> None:
    specification = relational_spec_factory()
    assert content_hash(specification) == (
        "5ef877abc1aa3b970657f2c549dae1b7870c994be874f48e6bec333fd35753de"
    )


def test_golden_hash_is_stable_in_fresh_python_processes(relational_spec_factory) -> None:
    specification = relational_spec_factory()
    payload = specification.model_dump_json().encode()
    program = """
import sys
from app.generation.specs.canonical import content_hash
from app.generation.specs.domain import GenerationSpec
print(content_hash(GenerationSpec.model_validate_json(sys.stdin.buffer.read())))
"""

    observed = {
        subprocess.check_output([sys.executable, "-c", program], input=payload, text=False)
        .decode()
        .strip()
        for _ in range(2)
    }

    assert observed == {content_hash(specification)}


def test_all_explicit_dataset_permutations_match(relational_spec_factory) -> None:
    specification = relational_spec_factory()
    expected = canonical_bytes(specification)
    for order in permutations(specification.datasets):
        candidate = specification.model_copy(update={"datasets": order})
        assert canonical_bytes(candidate) == expected
