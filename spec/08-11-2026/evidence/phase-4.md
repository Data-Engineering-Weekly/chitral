# Phase 4 Execution Evidence — Journey Scenario Engine

- **Phase:** 4
- **Agent/owner:** Codex / product owner review pending
- **Branch/base commit:** `more_features` / `f6b9f159c2b6e44a599edbac91902e4e158c1a96`
- **Started:** 2026-08-11
- **Completed:** 2026-08-11
- **Result:** pass

## Scope delivered

Phase 4 adds a typed, internal, feature-disabled journey engine on top of the
Phase-3 time contracts. The compiler freezes complete transition, delay,
occurrence, correlation, order, collision, and admission plans. Execution is
array-oriented and deterministic by stable predecessor occurrence identity; it
does not create a Python state-machine object per entity.

| Requirement | Implementation | Test/evidence |
|---|---|---|
| `P4-01` | Independent transitions use separate stable namespaces; exclusive outbound groups use one ordered categorical draw plus termination remainder | Probability 0/1, sum 0/1/<1/>1, independent-rate, branch exclusivity, and termination tests |
| `P4-02` | Constant, inclusive uniform, piecewise empirical inverse-CDF, and bounded-lognormal delay samplers | Determinism, finite/bounded, quantile-tolerance, and both golden-scenario tests |
| `P4-03` | Conditional successor counts are drawn before expansion; explicit 0, 1, maximum, and bounded-repeat cases are supported | Occurrence boundary, cap+1 rejection, repeat-chain, and runtime capacity tests |
| `P4-04` | Actor and declared correlations support inherit, regenerate, and prohibit/de-correlate policies | Actor/session/campaign inheritance and regenerated/prohibited policy tests with independent collectors |
| `P4-05` | Compiler freezes a stable Kahn DAG order; the engine supports branch, merge, and termination without recursive traversal | Campaign and communication scenarios plus existing cycle tests |
| `P4-06` | One bounded self-transition per event is expanded once into explicit ordinals and predecessor links; all other cycles and unbounded/multiple self-transitions are rejected | Repeat 0/1/3, unbounded self, multiple self, and cycle tests |
| `P4-07` | Selection, count, event ID, and delay draws depend only on seed, immutable spec hash, transition namespace, predecessor ID, and ordinal | Exact goldens and equality across batch split/order, retry, and physical discriminator grouping |
| `P4-08` | Transition and delay collectors are independent; exclusive and correlation results use separate typed records | Statistical-rate, delay-quantile/bounds, termination, and propagation assertions |

## Accepted semantics and pre-check evidence

1. Phase 3 demonstrated zero violations, bounded anchor state, deterministic
   batch behavior, and atomic failure before publication.
2. Independent transitions evaluate every eligible predecessor in a separate
   transition namespace. Exclusive groups are scoped to one source event and
   group ID and use stable transition-ID ordering; unallocated probability is
   termination.
3. A selected transition without explicit occurrence bounds emits one
   successor. Explicit bounds draw a deterministic inclusive integer count;
   zero is valid. Self-repetition emits that bounded count as a finite expanded
   sequence.
4. Delay support is intersected at compilation with an explicit direct
   event-to-event temporal interval. An empty intersection is a blocking
   `TRANSITION_TEMPORAL_CONFLICT`, never a runtime clamp across incompatible
   contracts.
5. Table-per-event campaign engagement and discriminator-table communication
   scenarios were prepared together with probability overflow, cycle,
   correlation mismatch, temporal conflict, and expansion invalid fixtures.

## Golden scenarios

Canonical logical rows include event ID, stable logical/predecessor IDs,
timestamp, actor values, and correlation values. Exact SHA-256 goldens are:

| Scenario | Root rows | Representation | Canonical hash |
|---|---:|---|---|
| impression → click → conversion | 2,000 | table per event | `5b93fe8b3b79701b5c915c4c2d0b84c8d826f8e0aefb0d02bd1baaa10ea889e7` |
| send → delivered → open or bounce → optional unsubscribe | 4,000 | discriminator table | `d6c617f3a4f077832a836ce6ec3a22f109f14b52a310ab1288dc050d5e83675b` |

Both have zero delay violations and zero correlation mismatches. Open and
bounce never coexist for one delivered predecessor. Actor, session, and
campaign values inherit exactly where configured.

## Automated checks

Final consolidated gate:

```text
make ci
PASS
- backend: 574 passed, 88 skipped, 292 warnings in 27.02 seconds
- frontend unit: 1 file / 4 tests passed
- Ruff check/format: pass, 173 Python files
- mypy: 173 source files, no issues
- frontend ESLint: pass
- frontend TypeScript/Vite build: pass, 1,917 modules
- npm audit during clean install: 0 vulnerabilities
```

Focused Phase-4/temporal/compiler gate:

```text
101 passed in 4.44 seconds
```

It covers the two exact goldens, all four distributions, probability boundaries,
independent/exclusive behavior, termination, correlation policies, occurrence
bounds, self-repetition, batch/scheduling/output invariance, compiler admission,
temporal compatibility, and prior Phase-2/3 behavior.

```text
make test:e2e
29 passed, 2 skipped in 54.0 seconds; no retries or flaky tests
```

The 88 backend skips remain the explicitly container-backed live connector
integration tests. Connector-neutral paths, SQLite, generation, compiler, API,
migration, compatibility, and rollback coverage all ran.

## Performance and bounded-resource evidence

The representative campaign workload has two independent transitions with
actor plus session/campaign propagation. Engine time excludes root fixture
construction and measures compiled journey allocation, delays, propagation,
quality collection, and stable event merges.

| Root rows | Generated logical rows | Elapsed | Throughput | Peak process RSS |
|---:|---:|---:|---:|---:|
| 200,000 | 349,839 | 0.075359 s | 4,642,286.06 rows/s | 242,253,824 bytes |
| 1,000,000 | 1,750,536 | 0.563524 s | 3,106,408.27 rows/s | 668,024,832 bytes |

Normal engine calls are capped at one million expanded logical rows; callers
stream bounded root batches. The release-scale benchmark explicitly admits a
larger isolated batch to measure one million roots. Compiler known-size
estimates reject plans above `JOURNEY_MAXIMUM_EXPANSION_ROWS`; runtime count
arrays repeat the check before `np.repeat` allocates successor rows. Delay
reservoirs retain at most 50,000 values per transition.

## Compatibility

- **Existing modes:** Snapshot and temporal generation APIs and execution paths
  are unchanged and remained green in the full suite.
- **Plans:** `transitions` and `journey_state` are additive defaulted fields;
  older frozen plans continue to deserialize.
- **Persistence:** Phase 4 adds no table or migration.
- **Physical representation:** Logical event definitions remain independent.
  Table collisions are grouped only for materialization and sorted by timestamp,
  event ID, and logical row ID.
- **API/UI:** No public journey execution endpoint or canvas journey editor is
  enabled in this phase.

## Security and privacy review

- The engine accepts compiled metadata and synthetic arrays only; it adds no
  expressions, scripts, subprocesses, network calls, or arbitrary predicates.
- Stable IDs are opaque one-way synthetic values. Regenerated and prohibited
  policies derive new synthetic values rather than copy a source identifier.
- Diagnostics and quality records contain aggregate counts, bounded quantiles,
  stable metadata IDs, and safe codes only.
- Compile/runtime graph, occurrence, duration, expanded-row, and per-batch caps
  prevent unbounded loops and accidental allocation.
- `JOURNEY_GENERATION_ENABLED` remains false. The application remains limited
  to the documented local/isolated unauthenticated boundary.

## Rollback

1. Keep `JOURNEY_GENERATION_ENABLED=false`; this is the default and leaves the
   journey engine unreachable from public routes.
2. Remove internal `generation/journey/` execution wiring while retaining
   additive compiled-plan defaults so stored published specs remain readable.
3. No schema downgrade, stored-data rewrite, or output cleanup is required.
4. Snapshot and temporal feature flags operate independently.

## Open risks

| Risk | Severity | Owner / mitigation | Target |
|---|---|---|---|
| Journey execution is internal and not yet connected to a side-effect-free public preview | P2 | Add shared compiler/engine preview path with hard caps and privacy gates | Phase 5 |
| Logical rows are not yet committed through transactional Lakehouse adapters | P2 | Add stage/validate/publish adapter contract and manifest | Phase 6 |
| Application is unauthenticated and jobs are in-memory | P1 if network-exposed; outside accepted local scope | Keep isolated; implement controlled pilot boundary | Phase 8 |
| Live connector containers were not available in the local mandatory gate | P2 | Execute connector matrix before pilot | Phase 8 |

No unresolved P0/P1 correctness, privacy, security, or data-loss defect exists
within the declared internal/local Phase-4 boundary.

## Exit-criteria attestation

- **Pass — both accepted goldens have exact hashes, zero time/integrity
  violations, and accepted allocation/delay fidelity.**
- **Pass — event membership, IDs, timestamps, actor/correlation values, and
  logical rows are stable across batch split/order, retry, and representation.**
- **Pass — memory is bounded by admitted array batches and bounded collectors.**
- **Pass — invalid probability, cycle, repetition, correlation, temporal, and
  expansion cases fail during compilation or pre-allocation.**
- **Pass — snapshot and temporal modes remain compatible and feature flags are
  independent.**
- **Pass — complete static/unit/integration/migration/browser and representative
  scale gates pass.**
