from __future__ import annotations

from app.generation.specs.compatibility import compile_legacy_request, legacy_request_to_spec
from app.models import Dataset, Field, Relationship
from app.schemas.synthetic import SynthesisRequest


def _legacy_request(**updates: object) -> SynthesisRequest:
    payload: dict[str, object] = {
        "credentials": {
            "connector_type": "snowflake",
            "account": "account",
            "user": "user",
            "password": "super-secret",
            "warehouse": "warehouse",
        },
        "database": "source_database",
        "schema_name": "source_schema",
        "sink_id": "secret-destination-reference",
        "tables": [
            {"dataset_id": "customers", "table_name": "customers", "output_rows": 10},
            {"dataset_id": "orders", "table_name": "orders", "output_rows": 20},
        ],
        "preserve_relationships": True,
        "seed": 42,
    }
    payload.update(updates)
    return SynthesisRequest.model_validate(payload)


def _metadata() -> tuple[list[Dataset], list[Relationship]]:
    customers = Dataset(id="customers", name="customers", type="dimension")
    customers.fields = [
        Field(name="customer_id", data_type="INTEGER", is_primary_key=True, position=0)
    ]
    orders = Dataset(id="orders", name="orders", type="fact")
    orders.fields = [
        Field(name="order_id", data_type="INTEGER", is_primary_key=True, position=0),
        Field(name="customer_id", data_type="INTEGER", is_primary_key=False, position=1),
    ]
    relationship = Relationship(
        id="customers-orders",
        source_id="customers",
        target_id="orders",
        column_pairs=[
            {
                "source_column": "customer_id",
                "target_column": "customer_id",
                "role": "join_key",
            }
        ],
    )
    return [customers, orders], [relationship]


def test_legacy_translation_preserves_relational_semantics_without_secrets() -> None:
    request = _legacy_request()
    datasets, relationships = _metadata()

    specification = legacy_request_to_spec(request, datasets, relationships)
    serialized = specification.model_dump_json()

    assert specification.mode == "relational_snapshot"
    assert [item.ordinal for item in specification.datasets] == [0, 1]
    assert [item.output_rows for item in specification.datasets] == [10, 20]
    assert specification.relationship_policy.preserve is True
    assert specification.seed_policy.explicit_seed == 42
    for forbidden in (
        "super-secret",
        "source_database",
        "source_schema",
        "secret-destination-reference",
        "credentials",
    ):
        assert forbidden not in serialized


def test_legacy_translation_compiles_to_an_ephemeral_frozen_plan() -> None:
    request = _legacy_request()
    datasets, relationships = _metadata()

    result = compile_legacy_request(request, datasets, relationships)

    assert result.valid is True
    assert result.plan is not None
    assert result.plan.mode == "relational_snapshot"
    assert result.plan.relational_order == ("customers", "orders")
    assert result.plan.estimated_rows == 30


def test_legacy_preserve_false_excludes_relationships() -> None:
    request = _legacy_request(preserve_relationships=False)
    datasets, relationships = _metadata()

    result = compile_legacy_request(request, datasets, relationships)

    assert result.valid is True
    assert result.plan is not None
    assert result.plan.relationships == ()
