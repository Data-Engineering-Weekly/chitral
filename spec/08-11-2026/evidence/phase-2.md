# Phase 2 Execution Evidence — Event Mapping and Temporal Compilation

- **Phase:** 2
- **Agent/owner:** Codex / product owner review pending
- **Branch/base commit:** `more_features` / `f6b9f159c2b6e44a599edbac91902e4e158c1a96`
- **Started:** 2026-08-11
- **Completed:** 2026-08-11
- **Result:** pass

## Scope delivered

Phase 2 adds strict event mapping, actor-path resolution, temporal validation,
and separate dependency views to the immutable compiler plan. It does not add
execution: temporal generation remains disabled until Phase 3.

| Requirement | Implementation | Test/evidence |
|---|---|---|
| `P2-01` | Table-per-event and discriminator-table mappings compile to explicit `CompiledEventDefinition` records without duplicating physical datasets | Focused compiler and API fixtures cover both representations |
| `P2-02` | Immutable semantic symbol table resolves actor keys through selected relational edges and classifies same, unique, missing, ambiguous, and cyclic paths | Compound-key, multi-hop, missing, ambiguous, and endpoint-key tests |
| `P2-03` | Timestamp, discriminator, correlation, occurrence, and actor fields use canonical connector type predicates | Accepted date/timestamp variants and rejected string/JSON/scalar mismatch tests |
| `P2-04` | Every temporal rule normalizes to a typed lower/upper interval with explicit inclusivity and null policy | Boundary, null-policy, randomized DAG, long-chain, contradiction, and cycle tests |
| `P2-05` | Event meaning exists only in the generation specification; existing `Relationship` rows and API payloads are untouched | Before/after API equality assertion and relational regression suite |
| `P2-06` | Compiled plans expose independent relational and temporal nodes/edges plus stable temporal order | API/OpenAPI contract tests and exact persisted-plan round trip |
| `P2-07` | Direct and propagated interval contradictions and unsupported temporal cycles are blocking diagnostics | Multi-path contradiction, direct contradiction, and distinct cycle-diagnostic tests |

The compiler additionally emits a non-blocking
`TIMESTAMP_PROFILE_FALLBACK_REQUIRED` warning when mapped timestamp profile
statistics are unavailable. The documented Phase-3 policy is deterministic
feasible-interval sampling; required missing anchors never fall back silently.

## Pre-check evidence

1. Phase 1 evidence and frozen-plan compatibility tests were green before the
   compiler plan was extended with additive defaulted fields.
2. Dataset/field/relationship models, connector type mappings, published-plan
   persistence, and existing relationship API behavior were inspected.
3. The accepted fixtures cover customer, impression, click, and conversion
   mappings, including shared discriminator storage and table-per-event storage.
4. Existing relational edge meaning remained governed exclusively by the
   existing relationship domain and was not overloaded with journey semantics.
5. `TEMPORAL_CONSTRAINTS_ENABLED` remains false and no temporal execution API
   was introduced.

## Automated checks

Final consolidated gate:

```text
make ci
PASS
- backend: 529 passed, 88 skipped, 295 warnings in 25.09 seconds
- frontend unit: 1 file / 4 tests passed
- Ruff check/format: pass, 153 Python files
- mypy: 153 source files, no issues
- frontend ESLint: pass
- frontend TypeScript/Vite build: pass, 1,917 modules
- npm audit during clean install: 0 vulnerabilities
```

The 88 skips are the explicitly container-backed connector integration tests.
The connector-neutral type contract, SQLite path, API lifecycle, migration,
and all existing synthesis tests ran in the consolidated gate.

Focused Phase-2 checks cover deterministic compiler output, canonical date
types, actor-path classification, dependency views, interval propagation,
capacity, API persistence, and OpenAPI strictness. A Phase-1 serialized
`GenerationPlan` without Phase-2 fields still validates with empty additive
defaults.

```text
make test:e2e
29 passed, 2 skipped in 53.0 seconds; no retries or flaky tests

npx playwright test e2e/synthesis-config.spec.ts --repeat-each=8
32 passed

npx playwright test e2e/context-menu.spec.ts --grep Delete --repeat-each=8
8 passed
```

During the final browser gate, an inherited context-menu viewport defect was
reproduced: menus could extend below the viewport. The menu now measures its
rendered bounds, clamps both axes, and scrolls within a bounded height. The E2E
test asserts the entire menu is in the viewport before invoking Delete.

## Performance and resource evidence

The maximum Phase-2 fixture contains 50 event definitions and 200 temporal
edges. Twenty complete validations produced identical plans.

| Events | Temporal edges | Iterations | Elapsed | Throughput | Peak process RSS |
|---:|---:|---:|---:|---:|---:|
| 50 | 200 | 20 | 0.117106 s | 170.79 validations/s | 160,186,368 bytes |

Stable topological ordering is iterative and `O((V + E) log V)` because a heap
provides deterministic tie-breaking. Actor-path graph traversal is iterative
and linear in selected nodes/edges. Propagated interval intersection is bounded
by configured graph limits and documented as worst-case `O(VE)`; the maximum
accepted fixture remains well inside the compiler admission budget.

## Compatibility

- **API:** Phase-2 fields are additive in the generation-spec contracts. The
  existing synthesis and relationship APIs are unchanged.
- **Persistence:** No Phase-2 migration was required. Published versions store
  the exact extended frozen plan in the Phase-1 `compiled_plan` column.
- **Plans:** Older frozen plans deserialize with empty event, temporal, and
  dependency-view defaults.
- **Generation:** No execution path changed. The existing relational snapshot
  generator and its fixed-seed golden tests remain unchanged.
- **UI:** No journey controls were added. The viewport repair changes only
  placement/accessibility of an existing menu.

## Security and privacy review

- Mapping accepts only closed, declarative identifiers and scalar values; it
  contains no executable expressions, credentials, paths, or source rows.
- Diagnostics disclose stable metadata identifiers and rule locations, not
  connector secrets or sampled data.
- Collection, payload, graph, string, duration, and occurrence limits remain
  enforced before publication.
- Temporal execution stays server-disabled. The unauthenticated application
  remains restricted to the documented local/isolated boundary.

## Rollback

1. Keep `GENERATION_SPECS_ENABLED=false` and
   `TEMPORAL_CONSTRAINTS_ENABLED=false` to make Phase-2 contracts unreachable.
2. Previous code can ignore additive JSON fields in stored compiled plans; no
   schema downgrade is necessary.
3. Published spec content is immutable, so rollback never mutates or replaces
   accepted versions.
4. The existing relational generator requires no rollback because Phase 2 did
   not alter its execution path.

## Open risks

| Risk | Severity | Owner / mitigation | Target |
|---|---|---|---|
| Timestamp source profiles may be absent | P2 | Phase 3 must use the documented deterministic feasible-range fallback and independently report coverage/fidelity | Phase 3 |
| Application is unauthenticated and jobs are in-memory | P1 if network-exposed; outside accepted local scope | Keep isolated; complete durable/authenticated pilot boundary | Phase 8 |
| Live container connector suites were not run locally | P2 | Run opt-in connector matrix before pilot | Phase 8 |
| Frontend bundle remains about 2.05 MiB | P2 | Measure and code-split in the end-to-end UI/scale phases | Phase 7/8 |

No unresolved P0/P1 correctness, privacy, security, or data-loss defect exists
within the declared local/isolated Phase-2 boundary.

## Exit-criteria attestation

- **Pass — accepted table-per-event and discriminator mappings compile.**
- **Pass — actor paths are exact and ambiguity/missing paths block publish.**
- **Pass — temporal contradictions and cycles are detected before execution.**
- **Pass — relational and temporal dependencies remain independently visible.**
- **Pass — persisted plans and older Phase-1 plan payloads round-trip.**
- **Pass — consolidated static/unit/integration/migration/compatibility and
  retry-free browser gates pass.**

