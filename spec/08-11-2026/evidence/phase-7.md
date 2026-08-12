# Phase 7 Execution Evidence — Canvas and Workflow UX

- **Phase:** 7
- **Agent/owner:** Codex / product acceptance owner pending
- **Branch/base commit:** working tree based on `more_features`
- **Started:** 2026-08-11
- **Recorded:** 2026-08-11
- **Result:** implementation pass; isolated-development product UAT remains pending

## Scope delivered

| Requirement | Status | Implementation and evidence |
|---|---|---|
| `P7-01` | Pass | `App.tsx` exposes Relational, Journey, and Combined canvas views when the server advertises generation specifications. |
| `P7-02` | Pass | `JourneyEdge.tsx` renders a labelled dashed journey transition with an arrow marker; relational edges retain their independent renderer and persistence path. |
| `P7-03` | Pass | `GenerationWorkspace.tsx` provides typed dataset, event/actor/discriminator/occurrence, temporal constraint, transition/probability/delay/correlation, and output forms. |
| `P7-04` | Pass | `generationSpecClient.ts` and `useGenerationSpecWorkspace.ts` implement revision/ETag draft saves, explicit `409` recovery, server validation, immutable publish, version reload, and clone-as-new-draft. |
| `P7-05` | Pass | The workspace renders server-authoritative compiled estimates, diagnostics, samples, histograms, quality results, and publication readiness. |
| `P7-06` | Pass | Immutable versions execute through the real synthesis pipeline; the UI polls stage/status, requests cancellation, reports quality/publication, and exposes a download only for accepted output. |
| `P7-07` | Pass | Existing canvas, context-menu, relationship, connector, and synthesis browser suites remain green. Journey configuration is capability-gated and optional. |

Backend execution was completed as part of this phase because the prior APIs
exposed preview contracts but did not yet connect immutable published plans to
the production synthesis worker. `generation_specs.py`, `synthetic.py`, and
`generation/journey/executor.py` now execute the exact stored compiled plan,
apply temporal and journey overlays to relationship-valid generated tables,
cooperatively cancel, and publish accepted downloadable Parquet output.
Historical databases that were stamped at migration `0002` without the
`compiled_plan` column are repaired by additive migration `0003`; historical
rows without a frozen plan fail with an explicit conflict and are never
silently recompiled.

## Pre-check evidence

1. Phase 1–6 schemas, compiler plans, preview results, quality reports, output
   adapters, and capability flags were treated as the frontend authority.
2. The existing React Flow nodes/edges, canvas search/filter, relationship
   dialog, synthesis panel, toast patterns, and Playwright helpers were audited.
3. Journey edges are projected for display and never written to relational
   relationship persistence.
4. Stale drafts, server validation errors, cancellation, immutable published
   versions, unavailable capabilities, and publication failure have explicit
   UI states.
5. The selected output remains portable Parquet by default. Iceberg REST/S3 is
   server-registered; absent-table create remains disabled without proven
   atomic multi-table-create capability evidence.

## Automated checks

```text
cd backend && source .venv/bin/activate && uv run pytest -q
662 passed, 90 skipped, 332 warnings in 33.80s

cd frontend && npm run lint
PASS

cd frontend && npm run test:unit
11 passed

cd frontend && npm run build
PASS (TypeScript and Vite production build)
Vite reports an approximately 2.09 MiB main chunk; tracked as a P2 scale risk.

cd frontend && npx playwright test e2e/generation-workspace.spec.ts \
  --project=chromium --retries=0
7 passed in 29.1s

cd frontend && npx playwright test e2e/canvas.spec.ts \
  --project=chromium --retries=0
6 passed in 18.4s

make test:e2e
36 passed, 2 connector-environment tests skipped in 1.3m
```

The seven required browser scenarios run against the real FastAPI backend and
disposable local metadata/artifact storage. The accepted journey scenario
produced a 97.9% quality score, two journey results, accepted publication, and
a downloadable output. No primary journey-path network response was mocked.

Backend coverage added for this phase includes exact-version execution,
dataset/compiled-plan compatibility, cancellation, worker state protection,
journey table/discriminator overlays, and the `0003` migration repair.
Frontend unit coverage includes API error narrowing, diagnostic-to-field
mapping, relational/journey selector separation, and conflict-safe behavior.

## Accessibility and interaction evidence

- The workspace is a named modal dialog with labelled controls and a focusable
  validation-error summary.
- Opening the workspace moves focus into it; Tab/Shift+Tab remain trapped;
  Escape closes it and restores focus to the opener.
- Journey edges include text and shape semantics rather than color alone.
- Search clear now has a stable accessible name, which is also the browser-test
  contract.
- A 50-node/200-edge selector fixture completes its graph projection in under
  the 100 ms unit-test budget. State updates are scoped through memoized React
  callbacks instead of recreating relational persistence.

A formal product/design review at native browser 200% zoom is still a human
UAT item; it is not represented as an automated accessibility certification.

## Compatibility

- Existing relational-only drafts, canvas interactions, and synthesis API
  remain available and require no journey configuration.
- Existing published version JSON is unchanged. The additive compiled-plan
  migration permits historical nullable records only so they can be read and
  diagnosed; new publications always persist a plan.
- Synthesis job responses only add optional stage, spec, cancellation, quality,
  and publication fields.
- The existing three-table legacy UI policy remains in the legacy synthesis
  endpoint. Generation specifications use bounded compiler admission up to the
  configured 50-table limit; Phase 8 owns unified resource admission.

## Security and privacy review

- Capabilities are server controlled; hiding a UI feature is never the
  authorization or publication boundary.
- Published plans contain logical metadata and policy references, not connector
  credentials. Execution resolves a server-owned saved source.
- Job diagnostics are sanitized messages; previews and accepted artifacts are
  synthetic output only.
- Lakehouse destinations cannot be supplied through a specification and create
  remains fail-closed unless a registered catalog/version carries atomic-create
  evidence.
- The service remains restricted to local or isolated development because it
  has no shared-service identity/authorization boundary yet.

## Rollback

Disable `GENERATION_SPECS_ENABLED`, `TEMPORAL_GENERATION_ENABLED`,
`JOURNEY_GENERATION_ENABLED`, and `GENERATION_PREVIEW_ENABLED` to remove the new
workflow while preserving existing relational synthesis. Additive specification
and version records remain readable. Migration `0003` only adds a nullable
column when needed; downgrade coverage proves the repository-supported schema
round trip without deleting semantic records. Accepted Parquet remains readable
without the UI. Lakehouse publication and create have independent server-side
switches.

## Open risks

| Risk | Severity | Mitigation/owner | Target |
|---|---|---|---|
| No shared-service identity/RBAC/tenant boundary | P1 if network exposed | Keep local/isolated and require deployment-owner boundary | Phase 8 / production hardening |
| Execution state is in-process and cannot reconcile after restart | P1 for a pilot | Persist transitions, cancellation, attempts, diagnostics, and manifest pointer | Phase 8 |
| Browser main bundle is about 2.09 MiB | P2 | Measure startup/interaction and code-split measured hot paths | Phase 8 |
| Live connector/container matrix was not part of the mandatory local run | P2 | Run opt-in matrix in pre-pilot CI | Phase 8 |
| Human product/design UAT and 200% zoom review are unsigned | Release gate | Product/design owner performs isolated-development acceptance | Phase 7 gate |

## Exit-criteria attestation

- **Pass — All seven required Playwright journeys use real backend behavior.**
- **Pass — Existing canvas/context-menu/connector/synthesis E2E coverage remains
  compatible: 36 passed and two environment-dependent connector flows skipped.**
- **Conditional pass — lint, unit, TypeScript build, focus/accessibility
  automation pass; human responsive/200% zoom review remains pending.**
- **Pass — the 50-node/200-edge graph projection meets the 100 ms interaction
  helper budget.**
- **Pass — journey behavior is capability-gated, discoverable, and optional.**
- **Pending — product owner acceptance of the complete campaign-engagement
  workflow.**

Phase 7 code and automated implementation evidence are complete. Phase 8
hardening may be developed behind the existing isolated-development boundary,
but no controlled pilot may start until the pending human gate is signed.
