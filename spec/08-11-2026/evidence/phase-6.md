# Phase 6 Execution Evidence — Lakehouse-First Output Contract

- **Phase:** 6
- **Agent/owner:** Codex / product and platform architecture
- **Branch/base commit:** `more_features` / `f6b9f159c2b6e44a599edbac91902e4e158c1a96`
- **Started:** 2026-08-11
- **Recorded:** 2026-08-11
- **Result:** complete; reference and organization-neutral Iceberg REST/S3
  adapters implemented, existing-table atomic commit proven, and absent-table
  create disabled unless catalog-specific evidence is registered

## Gate status

Apache Iceberg, Amazon S3, and the Iceberg REST catalog architecture were
selected on 2026-08-11. The implementation uses REST SigV4 and the
standard AWS workload credential chain, one multi-table transaction,
deterministic idempotency, snapshot reconciliation, and an isolated pinned
Apache REST/MinIO fixture. No static credential is accepted by the destination
model.

The real fixture proves atomic append and replace-snapshot across two
provisioned related tables, plus retry without duplicate rows. It also exposes
a narrower standards boundary:
the REST staged-create description completes creation through each table's
commit route, and the official fixture rejects staged absent tables at the
multi-table endpoint. Chitral fails this policy closed and never performs
sequential table creation. The product decision is to keep Lakehouse `create`
disabled unless an adopter registers a catalog/version with passing atomic
bundle-create evidence. Existing tables may be provisioned independently and
used through atomic append or replace-snapshot. This is a portable product
contract, not an adopter-specific exception.

| Requirement | Status | Implementation/evidence |
|---|---|---|
| `P6-01` | Pass | Typed `plan`, `stage_batch`, `finalize_stage`, `validate`, `publish`, and idempotent `abort` protocol |
| `P6-02` | Pass | Atomic downloadable-Parquet reference adapter retains one-file table names and existing CSV/Parquet ZIP compatibility |
| `P6-03` | Pass | Organization-neutral Iceberg REST/S3 adapter is implemented and real existing-table multi-commit passes |
| `P6-04` | Pass | Create/append/replace-snapshot, exact schema compatibility, identity partitions, collisions, and part limits are implemented. Append and replace pass the real REST/S3 gate; create defaults disabled and requires catalog-specific evidence before enablement |
| `P6-05` | Pass | Versioned immutable manifest/receipt is emitted only after physical and signed-quality validation plus catalog snapshot verification |
| `P6-06` | Pass for reference and existing-table REST | Deterministic idempotency key, snapshot reconciliation, post-commit response-loss recovery, receipt repair, partial-commit detection, and orphan cleanup are covered |
| `P6-07` | Pass | Configurable 256 MiB target, 1,024 absolute parts/table default, bounded rotation, pre-write part-budget failure, million-row evidence |
| `P6-08` | Pass | Server-owned frozen REST destination policy validates HTTPS, namespace allowlists, capability flags, and SigV4 settings; specifications cannot pass paths, URIs, clients, or credentials |

The implementation also satisfies `FR-044`: runtime modules, tests, default
identifiers, architecture documents, and examples are organization-neutral.
Deployment-specific catalog names and approval evidence are injected through
server-owned registration rather than source changes.

## Scope delivered

- Compiler output plans now freeze output type/ID, registered destination ID,
  namespace, write policy, exact table mappings, partition requests, privacy
  policy version, estimated bytes/parts, schema action, and collision policy.
- `generation/output/types.py` contains frozen plan, stage, validation, table,
  part, and manifest records plus the common adapter protocol. Manifest schema
  version 2 adds optional destination snapshot/file metadata without breaking
  version-1 readers at the model boundary.
- `OutputAdapterRegistry` accepts server-created adapters only and resolves an
  immutable compiled output ID to a registered destination.
- `ParquetOutputAdapter` writes opaque request-private staging objects,
  coalesces generation batches into bounded parts, and creates visible output
  only through one atomic directory commit.
- Finalization records actual Arrow schema, row/byte/part counts, and per-part
  SHA-256. Validation rechecks physical size, checksum, Parquet row metadata,
  planned rows where exact, schema, part limits, and the Phase-5 HMAC quality
  attestation.
- The manifest includes spec/profile/engine versions, effective seed,
  destination/namespace/write policy, logical and physical names, schemas,
  partitions, rows/bytes/parts/checksums, quality results, sanitized warnings,
  publication state, and UTC publication time.
- Retrying staging, validation, or publication after acceptance resolves the
  exact existing manifest and does not create a new stage, table, part, row, or
  manifest. Abort never deletes accepted output.
- `OutputPublisher` streams the caller's iterable through every adapter
  boundary and guarantees idempotent abort for staging, finalization,
  validation, publication, cancellation, and unexpected caller failures.
- Accepted manifest resolution and publication retries re-verify physical
  bytes, checksums, and Parquet row metadata; post-publication corruption is
  detected rather than silently returned.
- `IcebergOutputAdapter` reuses the pure plan and Parquet staging contract,
  converts validated Arrow schemas to Iceberg, writes uncommitted candidate
  files, and submits every table change through one REST transaction.
- `IcebergRestDestination` is a frozen server-owned allowlist. HTTPS is
  mandatory outside localhost, REST SigV4 is the production default, static
  credentials are structurally absent, and atomic create is opt-in only.
- Committed snapshots carry manifest/execution/spec/output/table hashes,
  receipt location, and acceptance time. A new process can reconstruct a
  missing receipt after response loss and prove that every table belongs to the
  same accepted bundle.
- Definite failures delete current and previously prepared S3 data/manifest
  objects. Ambiguous failures preserve reconciliation state; mismatched or
  partial snapshots and corrupt receipt snapshot IDs fail closed.

## Reference manifest golden

The deterministic two-table journey-plan reference fixture uses a fixed
execution, seed, publication time, schemas, synthetic rows, and accepted empty
quality result set. Its canonical manifest JSON SHA-256 is:

```text
2efbce44f055cba03c6b59df0187f17ea10d6df54c260b19c9b4403a86945224
```

The serialized manifest contains no registered filesystem root, temporary
path, credential, URI, or raw source value.

## Automated checks

Final consolidated gate:

```text
make ci
PASS
- backend: 745 collected; 655 passed and 90 explicitly skipped
- frontend unit tests: 4 passed
- Ruff check and format: pass across 192 Python files
- mypy: no issues across 192 Python source files
- frontend ESLint and TypeScript/Vite production build: pass
- npm clean-install audit: 0 vulnerabilities
```

Focused output-adapter gate after the REST/S3 implementation:

```text
54 passed, 2 integration tests skipped when the fixture is absent
Ruff: pass
mypy app/generation/output: pass, no issues in 8 source files
```

The adapter contract covers pure planning, complete table selection, frozen
Lakehouse policy metadata, registered/unknown destinations, identifier fuzzing,
mapping collisions, high-cardinality and unsupported partitions, create-only
reference policy, pure size/part/schema/collision planning, preflight and runtime
part-budget exhaustion, schema add/drop/type changes, multi-batch part rotation,
exact rows, checksums, corrupt staged and accepted parts, orphan reconciliation,
safe finalization/storage failures, signed/blocked quality,
publish-before-validation, streaming-coordinator cleanup, cancellation, abort,
atomic visibility, ambiguous-commit recovery, full retry, immutable manifest
golden, repeat ZIP downloads, REST request shape/status classification, no-secret
destination configuration, native create/append/replace transactions, snapshot
and receipt verification, current-table orphan cleanup, transport loss before
and after commit, exact schema/partition rejection, and real REST/S3 visibility.

```text
make test:e2e
29 passed, 2 skipped in 55.6 seconds; no retries or flaky tests
```

Real destination gate:

```text
make test-iceberg
2 passed
- atomic append of a two-table journey bundle through one REST transaction
- atomic replace-snapshot of the same bundle without doubled rows
- absent multi-table staged create rejected with neither table visible
```

The integration fixture uses pinned Apache Iceberg REST and MinIO image digests,
unique namespaces, local test-only credentials, and destructive cleanup limited
to those namespaces. The ordinary backend suite skips these two tests unless
the fixture variables are explicitly present.

## Performance and bounded-resource evidence

One million rows with two fixed-width columns were streamed as ten 100,000-row
batches through stage, physical validation, signed-quality validation, manifest
creation, and atomic publication.

| Rows | Input batches | Target part size | Published parts | Artifact bytes | Elapsed | Peak process RSS |
|---:|---:|---:|---:|---:|---:|---:|
| 1,000,000 | 10 | 8 MiB test target | 2 | 12,056,357 | 0.149360 s | 175,636,480 bytes |

The adapter retains only active Parquet writers and the caller's bounded batch.
Part rotation uses estimated uncompressed bytes and rejects the next part
before exceeding the immutable maximum. Default production planning targets
256 MiB and at most 1,024 parts per table; both are server-configured.

## Atomicity and recovery contract

1. Staging lives below `.staging/{opaque-stage-id}` and is not a published
   destination.
2. A stage summary is immutable after all writers close.
3. Signed-quality validation independently rechecks staged physical files and
   writes `validation.json` only for an accepted result.
4. Publication writes `manifest.json` into the complete stage and atomically
   renames the directory to `accepted/{deterministic-manifest-id}`.
5. Cancellation after rename may make the first caller uncertain, but a retry
   deterministically finds and verifies the accepted manifest.
6. An incomplete/corrupt stage is removable. `abort` is repeatable and leaves
   accepted directories untouched.

This is a same-filesystem reference protocol. Cross-object-store/catalog
atomicity is neither claimed nor simulated; the selected Lakehouse adapter must
document and test its native commit/reconciliation guarantees.

### Iceberg REST/S3 protocol

1. Validated Parquet remains local and private while PyIceberg prepares each
   table transaction and writes candidate objects to non-visible S3 locations.
2. Existing-table append or replace is accepted by one REST
   `transactions/commit` request containing all table changes. The manifest ID
   is the request idempotency key.
3. Each candidate snapshot contains the manifest ID and a deterministic hash of
   its validated table summary. Publication reloads and verifies every snapshot
   before writing identical immutable receipts under every table's metadata
   prefix.
4. A lost response is reconciled from catalog snapshots. All matching snapshots
   repair the receipt; none preserves retryable ambiguity; only some raises a
   partial-commit incident and never reports acceptance.
5. Definite failures remove candidate objects for the current and all prior
   tables. Receipt IDs are compared to actual catalog snapshot IDs on retry.
6. The official fixture accepts this protocol for existing tables. It rejects
   absent staged creates at the multi-table route, so `atomic_create_enabled`
   defaults to false, enabling it requires a catalog-specific non-secret
   capability evidence reference, and sequential per-table fallback is
   forbidden.

## Compatibility

- Existing legacy synthesis endpoints, artifact writer, job status, and
  downloads remain unchanged and passed the full regression suite.
- A one-part table is published as `{table}.parquet`; current ZIP conversion
  continues to produce `{table}.parquet` or `{table}.csv`.
- Compiled-plan `outputs` is additive and defaulted, so older stored plans
  deserialize. New plans retain the existing `output_ids` field.
- No database migration or stored-data rewrite is introduced.
- Kafka is absent from the registry and remains outside this program.

## Security and privacy review

- Only server-registered adapter objects own physical roots and future
  credentials. User specifications contain destination IDs and normalized
  table policy, never paths or secret material.
- Identifiers are strict and collision-checked before any directory is created.
  Staging filenames are opaque until safe physical table names are finalized.
- Public-safe adapter errors do not include roots or physical paths.
- Manifest content is aggregate metadata and the signed Phase-5 report; no
  sample/source rows are embedded.
- Invalid, replayed, different-spec, blocking, corrupt, over-part, incomplete,
  cancelled, or unreadable output cannot cross the accepted commit boundary.

## Rollback

1. Keep `LAKEHOUSE_PUBLICATION_ENABLED=false`; this is the current default.
2. Unregister a destination to prevent new plans from resolving it.
3. Abort/reconcile only unpublished stages. Never delete accepted manifests or
   bundles as a feature rollback.
4. The Parquet reference types and manifest reader remain versioned/readable;
   existing legacy download behavior is unaffected.

## Deployment registration package

The format, store, REST protocol, workload-identity architecture, transaction
and recovery design, and isolated fixture are resolved and implemented. These
are deployment prerequisites for an adopter and do not require source changes:

1. choose the exact production REST catalog product/version and verify that it
   advertises and correctly implements multi-table transactions;
2. keep absent-table create disabled, or register a catalog/version and evidence
   reference that passes the atomic staged-create integration contract;
3. approve the current exact-schema/no-evolution rule, identity partition
   limits, replace-snapshot semantics, retention, orphan maintenance, and cost
   policy;
4. assign the production catalog/S3/KMS/IAM and cleanup owner and supply a
   production-like non-production CI identity; and
5. obtain deployment-owner approval before enabling Lakehouse publication.

Native AWS Glue Catalog remains outside the selected architecture because its
per-table commit boundary cannot independently satisfy the no-partial-bundle
criterion.

## Exit-criteria attestation

- **Pass — the reference Parquet bundle is atomic, quality-gated, checksummed,
  bounded, idempotent, recoverable, and download-compatible.**
- **Pass — output plans and registry contain no caller-selected paths,
  credentials, or unvalidated identifiers.**
- **Pass — no injected reference failure exposes a partial accepted bundle.**
- **Pass — one accepted journey bundle is committed across two provisioned
  Iceberg tables through the real REST/S3 fixture, with matching snapshots,
  receipts, S3 data files, and an idempotent retry.**
- **Pass — the official fixture's absent-table create limitation fails closed
  and exposes neither table; no sequential fallback exists.**
- **Pass — Lakehouse `create` is disabled by default and cannot be enabled
  without an explicit non-secret catalog capability evidence reference.**
- **Pass — runtime contracts, identifiers, fixtures, and documentation contain
  no adopter-specific dependency or branding.**
- **Deployment note — each adopter must approve its production catalog,
  identity, retention, and operational policy before enabling publication.**
- **Therefore Phase 6 is complete and Phase 7 may begin.**
