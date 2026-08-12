# ADR-003: Deterministic, Bounded Generation Contracts

- **Status:** Accepted for the temporal/journey program
- **Date:** 2026-08-11

## Context

Chitral already derives random streams from stable SHA-256 namespaces and
generates bounded PyArrow/Parquet batches. Journey transitions introduce more
random choices and potential cross-batch state, creating risks of schedule-
dependent output and memory growth.

## Decision

Every future draw derives from the explicit job seed and a stable namespace
that includes engine/spec/rule identity and logical row or occurrence identity.
Batch scheduling, retries, output selection, and parallelism must not change
logical rows. Generation stages process bounded batches; retained state must be
estimated, capped, and partitioned or spilled when necessary. Cancellation and
deadlines are checked at bounded stage/batch boundaries.

`profile-v1` is the initial sanitized engine compatibility version. A change
that intentionally changes deterministic logical output requires an engine
version change and compatibility evidence.

## Consequences

- Golden tests compare canonical logical hashes, not only distributions.
- Per-row Python objects and unbounded in-memory state are prohibited in hot
  paths.
- Admission must consider worst-case journey expansion and anchor/key state.
- Performance optimizations cannot weaken deterministic or quality contracts.
