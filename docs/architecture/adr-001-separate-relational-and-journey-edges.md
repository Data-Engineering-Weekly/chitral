# ADR-001: Separate Relational and Journey Edges

- **Status:** Accepted for the temporal/journey program
- **Date:** 2026-08-11

## Context

The existing `Relationship` model describes table linkage, join columns,
cardinality, fan-out, and cross-table conditioning. A customer journey adds a
different meaning: event eligibility, order, probability, delay, termination,
and correlation inheritance. A foreign key does not imply any of those causal
or temporal rules.

## Decision

Relational edges remain unchanged and continue to own key integrity and data
conditioning. Journey and temporal edges live only in versioned generation
specifications and compile into a separate dependency graph. The compiler may
combine both graphs into an immutable execution plan, but persistence, APIs,
diagnostics, engine stages, and UI renderers keep their types distinct.

## Consequences

- Existing relationship workflows and generated snapshots remain compatible.
- Journey semantics can evolve without changing the meaning of stored lineage.
- The compiler must validate both graphs and their combined dependencies.
- The canvas needs distinct interaction and accessibility semantics for both
  edge types.
