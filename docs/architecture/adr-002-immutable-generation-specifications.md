# ADR-002: Immutable Versioned Generation Specifications

- **Status:** Accepted for the temporal/journey program
- **Date:** 2026-08-11

## Context

The current synthesis request reads mutable dataset and relationship metadata
at submission time. Temporal and journey executions need reproducible business
semantics, validation, review, retry, and audit across longer-running jobs.

## Decision

Users edit a draft `GenerationSpec` and publish immutable, monotonically
versioned normalized payloads. Preview and execution reference an exact
published version or freeze a draft into an immutable execution snapshot. The
compiler resolves all mutable metadata before work begins, and the execution
uses only the resulting frozen plan.

Published payloads contain metadata and policy references only—never connector
credentials, secrets, source rows, or executable code. A deterministic
canonical representation produces the specification hash.

## Consequences

- Edits create a new draft/version rather than mutating a running job.
- Compatibility readers must understand explicit schema and engine versions.
- Persistence needs optimistic draft concurrency and database-enforced version
  uniqueness.
- Reproduction can identify the exact spec, profile, policy, engine, and seed.
