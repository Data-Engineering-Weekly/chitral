# SDV Deprecation — Comparison and Removal Record

**Status:** Adopted. SDV (dependency and code) is fully removed from the codebase.
**Replacement:** the profile-driven engine (`backend/app/generation/`), the default since it
shipped and the only synthesis path going forward.

---

## 1. Decision

Remove the SDV library and the `SDVSynthesizer` code path entirely — dependency, engine branch,
samplers' SDV-specific preprocessing, tests, and UI toggle. The `BaseSynthesizer` ABC
(`backend/app/connectors/base.py`) is retained as the seam for any future alternative engine.

Two independent reasons, either of which is sufficient:

1. **License** (the forcing one — see §2): SDV's BSL-1.1 grant explicitly excludes use in a
   "Synthetic Data Service", which is SynthLayer's product category.
2. **Redundancy**: the profile engine now meets or exceeds every multi-table guarantee SDV
   provided for our use cases, at scale SDV cannot reach (see §3).

## 2. License analysis

Verified from the installed package metadata (`sdv 1.32.1` dist-info):

| Package | Version | License |
|---|---|---|
| `sdv` | 1.32.1 | **BSL-1.1** (DataCebo) |
| `copulas` | 0.14.0 | **BSL-1.1** |
| `rdt` | 1.19.0 | **BSL-1.1** |
| `ctgan` | 0.12.1 | BSL family (pre-alpha classifier) |
| `sdmetrics` | 0.25.0 | MIT |
| `deepecho` | 0.8.1 | BSL family (pre-alpha classifier) |

The Business Source License 1.1 "Additional Use Grant" for SDV reads (verbatim):

> *"You may make use of the Licensed Work, and derivatives of the Licensed Work, provided that
> you do not use the Licensed Work, or derivatives of the Licensed Work, for a Synthetic Data
> Service. A 'Synthetic Data Service' is a commercial offering that allows third parties (other
> than your employees and contractors) to access the functionality of the Licensed Work so that
> such third parties directly benefit from the data specification, data transformation, machine
> learning, or synthetic data creation features of the Licensed Work."*
> — Licensor: DataCebo, Inc.

SynthLayer is a synthetic data service: a product whose users (third parties) directly benefit
from synthetic data creation. Routing that creation through SDV is exactly what the grant
prohibits without a commercial license from DataCebo. The BSL change-date (each release
converts to MIT four years after it ships) is not a viable path — we would be pinned to
4-year-old releases indefinitely. The MIT-licensed `sdmetrics` is unaffected but unused.

**Conclusion:** SDV cannot be part of a commercially offered SynthLayer. Removal, not
quarantine, is the correct posture — an optional "bring your own SDV" mode would still ship a
derivative integration and invite accidental use.

## 3. Capability comparison

| Capability | SDV (HMASynthesizer) | Profile engine | Verdict |
|---|---|---|---|
| Referential integrity | Statistical; orphans sampled then dropped | 100% by construction (children sample generated parent keys) | **Profile exceeds** |
| Cardinality / fan-out | Modeled implicitly per parent | Explicit children-per-parent quantile sketch + childless-parent ratio; opt-in rank-correlated hotness across sibling tables | **Profile exceeds** |
| Per-column marginals | Learned copula marginals | 21-point quantile sketches, top-N frequencies, true rates, string pattern classes | **Match** |
| Constraints (ordering, unique, composite, co-match) | Best-effort constraint system | Exact by construction (swap enforcement, mixed-radix tuples, parent-row copy); hard quality checks cap the score on violation | **Profile exceeds** |
| Within-table correlation | Learned automatically (Gaussian copula over all numeric columns) | Declared: one discriminator column buckets all other columns' distributions per group (row-coherent) | **SDV broader, profile targeted** |
| Cross-table conditioning | Joint: children conditioned on the parent's entire row (extended-table modeling) | Declared: children inherit one parent attribute's group via the sampled FK (`conditioning_column`) | **SDV broader, profile targeted** |
| Scale | In-memory pandas; practical ceiling ~100k rows / ~10 tables; training minutes | Linear; 1M+ rows in seconds; 100k-row batches streamed to Parquet; bounded memory | **Profile only** |
| Determinism | Not reproducible | Seeded sha256 streams; same seed ⇒ byte-identical output; batch-order independent | **Profile only** |
| Privacy | Trains on sampled real rows held in memory | Aggregate-only profiling; rows never leave the source (opt-in LLM few-shot excepted) | **Profile only** |
| Sequential / time-series (PAR) | Yes | No — timestamps from marginal distributions only | **SDV only** |
| Conditional sampling API | `sample_remaining_columns` style | No | **SDV only** |
| Deep-learning single-table (CTGAN/TVAE) | Yes | No | **SDV only** |
| JSON/VARIANT columns | Flatten → model virtual columns → reconstruct (strict-schema assumption) | Structural generation from discovered schema incl. type polymorphism; opt-in LLM template tier | **Profile exceeds for our data** |
| Quality reporting | SDV diagnostic score | Generated-vs-profile comparison + hard-constraint gates + per-group spot checks | **Different; ours actionable** |

## 4. What we lose, and the accepted residual gaps

1. **Zero-config pairwise correlation.** SDV's copula captured correlation between all numeric
   columns with no configuration. The profile engine is independent-by-default; correlation
   exists where declared (discriminator, cross-table conditioning, ordering rules, constraint
   pairs). *Mitigation:* declared conditioning covers the high-value cases today;
   auto-correlation profiling (one correlation-matrix query per table + Gaussian-copula
   sampling over the existing quantile sketches) is the natural future close and fits the
   engine's design.
2. **Joint parent-row conditioning.** F5 conditions on one declared parent attribute; HMA
   conditioned on the whole parent row. Accepted; extendable to multiple attributes if needed.
3. **Sequential data.** No autocorrelation/session modeling. Accepted; out of scope for
   load-test/demo data; would be a new engine feature, not an SDV restoration.
4. **Conditional sampling API.** "Generate N rows where col=value." Cheap to add on the
   discriminator machinery when a use case appears.
5. **CTGAN/TVAE fidelity** for pathological multimodal columns. The 21-point sketch handles
   ordinary multimodality; no current use case justifies a deep model.

## 5. Migration notes (breaking changes)

- `POST /api/synthetic/generate` with `engine: "sdv"` now returns **422** (the `engine` field
  accepts only `"profile"`). The field is retained for future engines.
- `TableSynthesisConfig.sample_rows` is removed (it only sized SDV training samples). Clients
  still sending it are unaffected — unknown fields are ignored. LLM few-shot sampling uses a
  fixed small cap server-side.
- Downloads are uniformly disk-backed: repeatable until TTL, `?format=csv|parquet`. The
  single-shot in-memory ZIP (SDV path) is gone.
- Every run is now reproducible via `seed` (echoed in job status); SDV runs never were.
- `OPENAI_API_KEY` is no longer required when JSON columns are present — the structural tier
  is the default; the LLM template tier remains opt-in per column.

## 6. Removal map

**Deleted**
- `backend/app/connectors/snowflake/synthesizer.py` (SDVSynthesizer + helpers, ~800 lines)
- `_run_sdv_engine`, `_build_zip`, legacy in-memory download branch (`app/api/synthetic.py`)
- `Job.result` bytes + `discard_result` (`app/core/jobs.py`)
- JSON flatten/reconstruct + virtual-column machinery (`json_flattener.py` is discovery-only)
- Sampler training-frame flattening (samplers now exist for LLM few-shot sampling)
- `tests/synthetic/test_synthesizer.py`, `test_synthesizer_llm.py`, the sdv MagicMock stub
- `sdv>=1.12` from `backend/pyproject.toml` (and its BSL transitive tree from the lockfile —
  including PyTorch, which SDV pulled in)
- Frontend engine toggle, SDV step list, Sample Rows input
- The SDV-era design documents (`spec/synthetic-data*.md`, `spec/llm-json-synthesis*.md`,
  `spec/semi-structured-json-synthesis*.md`) — they described the removed pipeline;
  recoverable from git history. This document is intentionally the only place in the
  repository that references SDV.

**Survives (SDV-adjacent but engine-agnostic)**
- `BaseSynthesizer` ABC + `SynthesisResult` — the extension seam
- Samplers (`TableSample.json_samples` feeds the LLM template tier's few-shot prompts)
- `discover_json_schema` + per-path stats (feeds structural JSON generation)
- `LLMJsonGenerator` (used by `TemplateJsonGenerator`)
- `app/generation/graph.py` (topological sort / join resolution — originally extracted from
  the SDV synthesizer, now owned by the profile engine)
