# Phase 5 Execution Evidence — Preview and Quality Gates

- **Phase:** 5
- **Agent/owner:** Codex / product owner review pending
- **Branch/base commit:** `more_features` / `f6b9f159c2b6e44a599edbac91902e4e158c1a96`
- **Started:** 2026-08-11
- **Completed:** 2026-08-11
- **Result:** pass

## Scope delivered

Phase 5 adds a deterministic, bounded, side-effect-free preview endpoint and a
versioned quality attestation contract. Preview loads one immutable published
specification and its matching compiled plan. Journey previews use the Phase-4
engine; relational previews use the production profile synthesizer; temporal
previews additionally use the Phase-3 temporal executor. The only temporal
artifacts are request-private files in an automatically deleted temporary
directory. No configured output adapter or destination can be supplied or
invoked by the preview API.

| Requirement | Implementation | Test/evidence |
|---|---|---|
| `P5-01` | Published-version lookup, content-hash verification, bounded generation, private sink, and no output field in the closed request schema | API journey/relational tests, OpenAPI contract test, temporal private-artifact test |
| `P5-02` | Default 100 rows/table; absolute maximum 500; configurable downward row, 10 MiB byte, 30-second deadline, histogram, and diagnostic caps | Default, hard/configured row, byte, deadline, diagnostics, cancellation, and benchmark assertions |
| `P5-03` | Sanitized rows, count/state projections, UTC timestamp histograms, transition/delay summaries, and bounded safe diagnostics | Campaign golden preview and API response tests |
| `P5-04` | Versioned checks for schema, row caps, uniqueness, FK orphans, ordering, temporal rules, transition rates, delays, correlation, and privacy | Ten independent quality-domain mappings plus campaign and temporal integration tests |
| `P5-05` | HMAC-bound quality attestation and stage/validate/publish controller; blocking or forged reports cannot stage, warnings remain explicit | Blocking, warning-only, wrong-execution, forgery, and publish-abort tests |
| `P5-06` | Shared compiler and production journey/profile/temporal generation components; preview differs through explicit caps and private sink | Relational FK API test, temporal executor integration test, campaign journey determinism test |

## Accepted semantics and pre-check evidence

1. Phase 4 passed exact journey goldens, temporal/correlation collectors,
   bounded expansion, full CI, and browser regression gates.
2. Preview is available only for an immutable published version. The service
   rejects a specification/plan content-hash mismatch before generation.
3. The request model is closed and contains only `rows_per_table`; output IDs,
   adapter settings, paths, URIs, and credentials are rejected by schema.
4. Direct identifiers are generated from synthetic-only aggregates and stable
   tokens. Secret/authentication-named columns are omitted and produce a
   blocking privacy result. Connector-like table names are replaced by safe
   preview names.
5. Quality reports and signatures bind schema version, spec hash, execution ID,
   results, severities, and acceptance. A report cannot be reused for another
   execution.
6. Quality-controlled publication is an internal contract in this phase. The
   concrete transactional output adapter and manifest are Phase 6 scope.

## API and output contract

```text
POST /api/generation-specs/{spec_id}/versions/{version}/preview
request:  {"rows_per_table": 1..500} (optional; default 100)
response: schema_version=1, immutable content hash, execution ID, effective
          seed, caps, projections, sanitized tables, UTC histograms,
          transition summaries, diagnostics, and signed quality report
```

The route requires both generation-specification and preview feature flags.
Preview can be disabled independently and remains absent from OpenAPI when
disabled. Unknown IDs/versions and generation failures return stable safe codes
without exposing filesystem paths, connector configuration, or credentials.

## Automated checks

Final consolidated gate:

```text
make ci
PASS
- backend: 688 collected; 600 passed and 88 explicitly skipped
- frontend unit tests: pass
- Ruff check/format: pass
- mypy: pass with no issues
- frontend ESLint and TypeScript/Vite production build: pass
- npm clean-install audit: 0 vulnerabilities
```

Focused Phase-5 gate:

```text
26 passed in 1.92 seconds
```

This covers stable campaign output, relational FK preservation, production
temporal-stage reuse, privacy/canary handling, every cap, external
cancellation, all ten quality domains, warning/block publication behavior,
signature forgery/replay rejection, endpoint flags, safe errors, OpenAPI, and
the preview benchmark.

```text
make test:e2e
29 passed, 2 skipped in 56.3 seconds; no retries or flaky tests
```

The 88 backend skips are the explicit container-backed live connector tests.
All connector-neutral generation, compiler, API, migration, preview, quality,
static, frontend, and browser paths ran.

## Performance and bounded-resource evidence

The benchmark compiles a campaign with one million projected actor roots and
previews the default 100 logical rows per physical table.

| Projected roots | Preview tables | Transitions | Histograms | Serialized response | Elapsed | Peak process RSS |
|---:|---:|---:|---:|---:|---:|---:|
| 1,000,000 | 2 | 2 | 1 | 23,675 bytes | 0.006721 s | 156,221,440 bytes |

All preview loops are bounded by admitted plan collections and the per-table
row cap. Responses are measured after final serialization and rejected above
the configured byte limit. Deadline and caller cancellation checkpoints run
before, during, and after generation. Histograms and diagnostics have separate
hard caps.

## Compatibility

- **Existing APIs:** Snapshot generation and the draft/publish APIs are
  unchanged; preview is a new endpoint behind an independent disabled-by-default
  feature flag.
- **Plans:** `field_types` and `primary_key_fields` are additive defaulted
  compiled-dataset fields, so previously serialized plans remain readable.
- **Persistence:** No migration or stored-data rewrite is added in Phase 5.
- **Engines:** Existing profile, temporal, and journey components are reused,
  not forked into preview-specific algorithms.
- **Outputs:** Preview has no dependency on Phase-6 output adapters.

## Security and privacy review

- The preview request cannot contain a destination, script, expression, path,
  connector URI, credential, or arbitrary predicate.
- Preview operates on compiled metadata and aggregate-only synthetic profiles;
  it does not fetch or replay source rows.
- Secret/authentication-shaped fields never enter the response. Direct
  identifiers are synthetic. Tests verify that canary secrets and URI material
  do not survive serialized output.
- Diagnostics expose stable codes, safe messages, counts, and thresholds only.
- Quality signatures use constant-time verification and are bound to execution
  identity; forged, modified, or replayed attestations never stage data.
- The application remains approved only for local/isolated use pending Phase 8
  authentication, authorization, audit, privacy, and platform acceptance.

## Rollback

1. Set `GENERATION_PREVIEW_ENABLED=false`; this independently removes the
   preview route and OpenAPI operation.
2. Keep quality attestation types readable while disconnecting their controller
   from future publication wiring.
3. No schema downgrade, data rewrite, external cleanup, or output rollback is
   required because preview publishes nothing.
4. Snapshot, temporal, and journey internals remain available under their own
   flags.

## Open risks

| Risk | Severity | Owner / mitigation | Target |
|---|---|---|---|
| Quality-controlled publication currently targets an abstract candidate, not a transactional Lakehouse adapter | P2 | Implement stage/validate/publish plus manifest and recovery | Phase 6 |
| Product-selected Lakehouse table format/catalog is not yet recorded in repository context | Product decision | Implement the Parquet reference adapter; require platform selection before vendor-specific adapter | Phase 6 |
| Preview UX is API-only | P2 | Add mapping, preview, quality, execution, and result workflow | Phase 7 |
| Shared-service auth/RBAC/audit and platform privacy approvals are absent | P1 if network-exposed; outside accepted local scope | Keep isolated and complete controlled-pilot controls | Phase 8 |
| Live connector containers were unavailable in the local mandatory gate | P2 | Execute connector matrix before pilot | Phase 8 |

No unresolved P0/P1 correctness, privacy, security, or data-loss defect exists
within the declared local/isolated Phase-5 boundary.

## Exit-criteria attestation

- **Pass — product can preview the campaign scenario with projected volume,
  samples, timestamp distribution, transition/delay summaries, and warnings.**
- **Pass — relational, temporal, and journey previews reuse production
  compiler/generation components and never invoke a destination adapter.**
- **Pass — stable spec/seed/caps produce stable preview responses.**
- **Pass — row, byte, time, histogram, diagnostic, and cancellation boundaries
  are enforced and covered.**
- **Pass — corrupt relationship/time/correlation/privacy conditions are
  classified by versioned quality policy and blocking results cannot publish.**
- **Pass — complete static/unit/integration/migration/browser and representative
  performance gates pass.**

