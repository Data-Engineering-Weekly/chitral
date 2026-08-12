# Iceberg REST/S3 Output Architecture

## Scope

This is the selected Lakehouse architecture for Chitral journey bundles:

- Apache Iceberg tables;
- Amazon S3 object storage;
- an Iceberg REST catalog;
- REST SigV4 and the standard AWS workload credential provider chain; and
- one catalog-native multi-table transaction for accepting an existing-table
  bundle.

Kafka is not part of this output path. Generation specifications name only a
registered destination ID, namespace, table mappings, partition columns, and a
write policy. Catalog URLs, warehouses, object-store endpoints, and credentials
are server-owned.

## Open-source portability boundary

The implementation is organization-neutral. Runtime modules, persisted
contracts, environment-variable names, error codes, manifests, examples, and
test fixtures contain no adopter-specific identifier or proprietary service
contract. Deployment-specific destination names, namespaces, IAM roles,
catalog products, evidence references, and operational policies are injected
through server-owned registration.

The adapter depends only on Apache Iceberg/PyIceberg, the public Iceberg REST
protocol, Arrow/Parquet, and S3 semantics. The catalog boundary is a narrow
protocol so another conforming REST catalog can be selected without changing
the synthesis engine. The S3 endpoint is configurable for compatible local
fixtures, while production defaults retain TLS and workload identity.

## Publication flow

1. Pure planning validates the destination and namespace allowlists, exact
   table coverage, identifiers, collisions, partitions, estimated bytes, and
   part budgets.
2. Bounded record batches are staged as checksummed Parquet beneath an opaque
   local stage ID.
3. Finalization re-reads schemas, rows, sizes, part counts, and SHA-256 values.
4. Validation accepts only a signed Phase-5 quality attestation for the same
   execution and specification.
5. PyIceberg writes candidate data, manifest, and manifest-list files to S3 in
   uncommitted table transactions.
6. Chitral submits every table change in one
   `POST /v1/{prefix}/transactions/commit` request. The deterministic Chitral
   manifest ID is also the request idempotency key.
7. Chitral reloads every table, verifies the committed snapshot and table hash,
   then writes the same immutable acceptance receipt below each table's
   metadata location.
8. A retry finds the snapshots by manifest ID, reconstructs a missing receipt
   after an ambiguous response, and never appends the rows again.

## Registered destination policy

`IcebergRestDestination` is immutable and rejects unknown fields. A production
registration must provide:

- a stable destination and catalog name;
- an HTTPS REST catalog URI;
- a server-owned S3 warehouse URI;
- an explicit namespace allowlist;
- AWS region and REST signing service name;
- `auth_mode="sigv4"`; and
- `atomic_create_enabled=true` only after that exact catalog implementation
  passes the absent-table multi-table create gate; and
- a non-secret `atomic_create_capability_ref` identifying the catalog version
  and its passing evidence whenever atomic create is enabled.

The model intentionally has no access-key, secret-key, session-token, OAuth
token, or caller-supplied header fields. PyIceberg and the AWS SDK resolve
credentials from the runtime workload identity. Non-TLS REST or S3 endpoints
are accepted only for explicit localhost fixtures.

## Atomicity matrix

| Policy | Selected REST boundary | Repository evidence | Product status |
|---|---|---|---|
| Append to existing tables | One multi-table REST commit | Real REST/S3 fixture passes | Implemented |
| Replace snapshot on existing tables | One multi-table REST commit | Contract/failure-injection tests pass | Implemented; deployment catalog approval pending |
| Create absent tables | Requires a catalog extension that atomically accepts staged creates | Official fixture rejects and leaves all tables absent | Complete as disabled-by-default, evidence-gated capability |
| Sequential per-table create | Per-table REST commits | Would expose partial bundles | Forbidden |

The Iceberg REST OpenAPI description of `stage-create=true` directs the client
to the table commit route. The official Apache fixture consequently cannot
prove the PRD's absent multi-table visibility guarantee. Chitral does not turn
that limitation into a weaker implicit contract.

## Schema and partition policy

- `create`: exact planned schema, Iceberg format v2, identity partitions only.
- `append` and `replace_snapshot`: every table must already exist; normalized
  Arrow/Iceberg field names and types must match exactly.
- Schema add, drop, reorder, and type change are rejected. Chitral does not
  perform schema evolution during publication.
- Partition columns must be explicit, present in the table, bounded to three,
  and must not be identifier-shaped/high-cardinality fields.
- Existing-table partition specs must exactly match the immutable output plan.
- Part targets default to 256 MiB and 1,024 files per table, with an aggregate
  20,000-part manifest limit. All limits are checked before acceptance.

## Recovery and cleanup

- Definite conflict, permission, invalid-request, or unsupported-operation
  responses delete newly written S3 data/manifest objects and preserve no
  accepted receipt.
- Transport and unknown server errors are ambiguous. Chitral preserves the
  local validation stage, reloads every table, and searches snapshot summaries
  for the deterministic manifest ID.
- Finding none is retryable ambiguity. Finding every matching snapshot repairs
  the receipt. Finding only some tables raises
  `OUTPUT_PARTIAL_COMMIT_DETECTED` and requires operator investigation.
- Receipt snapshot IDs must exactly match the catalog snapshots; a forged,
  stale, or corrupt receipt fails closed.
- `abort` is idempotent and never deletes committed Iceberg snapshots or
  accepted receipts.

## Isolated verification

The repository fixture uses pinned Apache Iceberg REST and MinIO images. It
must never point to production infrastructure.

```bash
make test-iceberg
make test-iceberg-down
```

The integration gate provisions a unique namespace, creates empty target table
shells for the append path, verifies zero rows before acceptance, commits both
related tables atomically, validates S3 paths and receipts, retries without
duplicates, replaces both snapshots atomically without doubling rows, and
purges the namespace. A separate capability probe proves that absent
multi-table create fails without exposing either table.

## Production approval checklist

Before enabling `LAKEHOUSE_PUBLICATION_ENABLED`, the platform owner must approve:

1. the exact REST catalog product/version and its advertised transaction
   endpoint;
2. IAM roles, trust policy, credential rotation, S3/KMS permissions, and REST
   SigV4 service name;
3. destination, warehouse, namespace, and table allowlists;
4. an absent-table policy: proven atomic create, pre-provisioned shells with an
   explicit product exception, or no Lakehouse `create` in the MVP;
5. replace-snapshot retention/expiration and orphan-file maintenance;
6. partition and file-size cost policy;
7. production-like integration tests using a non-production account; and
8. dashboards and alerts for commit conflicts, unknown state, partial-commit
   detection, cleanup failures, file counts, and publication latency.
