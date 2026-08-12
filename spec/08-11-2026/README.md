# Chitral Temporal and Journey Synthesis Program

- **Date:** 2026-08-11
- **Status:** Implementation-ready PRD; product acceptance remains required at phase gates
- **Primary document:** [Product requirements and execution plan](journey-temporal-synthesis-prd.md)
- **Mandatory engineering rules:** [Engineering and agent execution standard](engineering-and-agent-standard.md)
- **Deferred production program:** [Production readiness execution plan](production_readiness.md)

## Purpose

This package turns Chitral's existing profile-driven, relationship-aware table generator into a Lakehouse-first temporal and journey synthesis product. Coding agents must be able to implement it one phase at a time without inventing product behavior, persistence contracts, validation semantics, or completion criteria.

The work preserves the current product core:

- imported tables and statistical profiles remain the source of structural fidelity;
- relational edges continue to own primary/foreign-key integrity, fan-out, and cross-table conditioning;
- temporal and journey semantics are an optional, separately versioned overlay;
- the same generated rows can be materialized as Lakehouse tables and, later, projected as Kafka events;
- Kafka is not required for the MVP.

## Document precedence

When instructions conflict, apply them in this order:

1. The current user request and repository-level `agents.md`.
2. [Engineering and agent execution standard](engineering-and-agent-standard.md).
3. Phase requirements in [the PRD](journey-temporal-synthesis-prd.md).
4. Existing repository documentation and conventions.

Agents must stop and request a product decision when a conflict changes persisted data, API compatibility, privacy guarantees, or the meaning of generated output. They may make local implementation decisions that preserve all stated contracts.

## Execution order

| Phase | Name | Depends on | Product output |
|---|---|---|---|
| 0 | Baseline and safe foundation | None | Reproducible baseline, typed seams, migrations, feature flag |
| 1 | Versioned generation specification | 0 | Draft/publish/read lifecycle and immutable normalized specs |
| 2 | Event and temporal mapping | 1 | Typed event definitions and temporal-edge validation |
| 3 | Temporal dataset engine | 2 | Relationship-valid tables with cross-table time guarantees |
| 4 | Journey scenario engine | 3 | Deterministic transitions, probabilities, delays, and correlation |
| 5 | Preview and quality gates | 4 | Bounded preview and relational/temporal/journey validation report |
| 6 | Lakehouse-first output contract | 5 | Atomic Parquet/Lakehouse publication through output adapters |
| 7 | Canvas and workflow UX | 2–6 backend contracts | End-to-end specification, preview, execution, and results UX |
| 8 | Scale validation and controlled pilot | 0–7 | Evidence-backed release candidate for an isolated adopter pilot |

Execution evidence currently recorded:

- [Phase 0 — Baseline and safe foundation](evidence/phase-0.md): pass.
- [Phase 1 — Versioned generation specification](evidence/phase-1.md): implementation evidence; product-owner review pending.
- [Phase 2 — Event and temporal mapping](evidence/phase-2.md): implementation evidence; product-owner review pending.
- [Phase 3 — Temporal dataset engine](evidence/phase-3.md): implementation evidence; product-owner review pending.
- [Phase 4 — Journey scenario engine](evidence/phase-4.md): implementation evidence; product-owner review pending.
- [Phase 5 — Preview and quality gates](evidence/phase-5.md): implementation evidence; product-owner review pending.
- [Phase 6 — Lakehouse-first output contract](evidence/phase-6.md): pass; portable Parquet and Iceberg REST/S3 adapters, native append/replace, recovery, and evidence-gated disabled-by-default create.
- [Phase 7 — Canvas and workflow UX](evidence/phase-7.md): automated implementation pass; isolated-development product/design UAT remains pending.
- [Phase 8 — Scale validation and controlled pilot](evidence/phase-8.md): in progress; local durable execution/admission/observability/runbooks implemented, external pilot matrix and sign-offs pending.

Phases are sequential release gates. Backend work for a later phase may be prototyped behind a disabled feature flag, but no later phase is complete until all earlier exit criteria pass. Do not combine phases into a single unreviewable change.

## Required artifacts per phase

Every implementing agent must produce all of the following:

1. Code and additive migrations required by that phase.
2. Automated tests mapped to the phase requirement IDs.
3. API/schema documentation when a public contract changes.
4. Updated architecture documentation when module ownership or data flow changes.
5. An evidence file at `spec/08-11-2026/evidence/phase-<n>.md` using [the evidence template](execution-evidence-template.md).
6. A short compatibility and rollback statement in the evidence file.

An agent must not mark a phase complete based only on code review or passing unit tests. The phase-specific post-checks and exit criteria are mandatory.

## Release boundaries

- **After Phase 3:** internal engineering demonstration of temporally consistent tables.
- **After Phase 5:** product demonstration of a complete journey scenario with quality evidence.
- **After Phase 7:** local or isolated-development user acceptance testing.
- **After Phase 8:** controlled adopter pilot candidate, subject to security/privacy/platform approvals.

Until Phase 8 is accepted, Chitral remains a local or isolated development tool. It must not be exposed as an unauthenticated shared service.
