# Journey and Temporal Generation User Guide

## Choose a mode

- **Relational snapshot** preserves selected table profiles and relationships.
- **Temporal dataset** adds timestamp constraints to relationship-valid tables.
- **Journey scenario** maps physical event tables/discriminators and applies
  actor correlation, occurrence, transition probability, and delay rules.

Journey configuration is optional. Existing relational synthesis remains
available, and Kafka is not required. All modes currently produce downloadable
Parquet; a deployment may register an Iceberg REST/S3 destination for existing
tables.

## Safe workflow

1. Import the existing tables and verify PK/FK relationships on the relational
   canvas.
2. Open **Journey**, create a draft, and select the mode.
3. Map physical events, actors, timestamps, discriminators, correlations,
   occurrence bounds, temporal rules, transitions, probabilities, and delays.
4. Save and resolve any revision conflict explicitly. Never overwrite a stale
   server draft.
5. Validate. Fix every error linked in the validation summary.
6. Publish the exact draft revision. Published versions are immutable.
7. Preview samples, UTC histograms, resource estimates, diagnostics, and quality.
8. Select a saved source, start the job, and watch its stage/deadline.
9. Download only when publication is `accepted`. Cancel if inputs or estimates
   are wrong; a cancelled run is never downloadable.

## Known limits

- The default execution envelope is 50 tables, 100 million logical rows,
  approximately 50 GiB, eight active jobs, and one hour. The server may advertise
  stricter limits and can reject unknown row counts after profiling.
- Journey expansion is bounded separately; occurrence and transition choices
  may make an apparently small profile exceed admission.
- A process restart marks interrupted embedded-worker jobs failed/unpublished.
  Resubmit the immutable version with the same seed for deterministic replay.
- Saved SQLite and Snowflake sinks are legacy conveniences. Pilot deployments
  should enforce a destination allowlist.
- Iceberg absent-table create is unavailable unless the exact registered
  catalog proves atomic multi-table creation. Provision tables independently or
  use append/replace-snapshot under the registered policy.
- The service has no built-in public multi-tenant identity boundary. Use only
  within the approved isolated environment.

Do not place credentials, source values, or sensitive generated samples in bug
reports. Provide the opaque job/spec/version ID, stage trace, sanitized error,
server capability response, and reproducible seed.
