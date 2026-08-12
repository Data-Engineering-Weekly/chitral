# Phase N Execution Evidence

- **Phase:**
- **Agent/owner:**
- **Branch/commit:**
- **Started:**
- **Completed:**
- **Result:** pass / conditional pass / fail

## Scope delivered

List requirement IDs and the files or migrations that implement them.

| Requirement | Implementation | Test/evidence |
|---|---|---|
| `P<N>-...` | | |

## Pre-check evidence

Record exact commands and results. Distinguish inherited failures from failures introduced by this phase. Do not omit skipped tests.

## Automated checks

```text
command
result, test counts, duration
```

Include backend tests, typing, lint, frontend tests/build where relevant, migrations, contract checks, and phase-specific performance checks.

## Manual/product checks

Record the scenario, inputs, observed output, screenshots or artifact locations, and acceptance result. Never place source data, credentials, or sensitive generated samples in this document.

## Performance and resource evidence

Record workload size, batch size, wall time, peak RSS, artifact size/file count, and environment. Compare with the baseline or the phase budget.

## Compatibility

Describe API, persisted-data, generated-artifact, and UI compatibility. Document deprecations and the removal date if applicable.

## Security and privacy review

State what untrusted inputs, sensitive metadata, destinations, and logs were examined. Record any remaining restrictions.

## Rollback

Describe how to disable the feature and how additive data remains readable after rollback. Include migration downgrade evidence when the repository supports downgrade testing.

## Open risks

List owner, severity, mitigation, and target phase. A P0/P1 correctness, privacy, or security risk prevents phase completion unless the PRD explicitly defers it behind an inaccessible feature flag.

## Exit-criteria attestation

Copy each phase exit criterion, mark pass/fail, and link the supporting evidence above.
