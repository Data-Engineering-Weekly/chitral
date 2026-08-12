// Shared API types mirroring backend/app/schemas/*. Single source of truth
// for request/response shapes used across hooks and components.

export const API_ROOT = 'http://localhost:8000';
export const API_BASE = `${API_ROOT}/api`;

// ---------------------------------------------------------------------------
// Connector credentials
// ---------------------------------------------------------------------------

export interface SnowflakeCredentials {
    connector_type: 'snowflake';
    account: string;
    user: string;
    password: string;
    warehouse: string;
    role?: string;
    database?: string;
}

export interface SQLiteCredentials {
    connector_type: 'sqlite';
    db_path: string;
    database?: string;
    schema_name?: string;
}

export interface PostgresCredentials {
    connector_type: 'postgres';
    host: string;
    port: number;
    user: string;
    password: string;
    database: string;
    sslmode?: string;
}

export interface MySQLCredentials {
    connector_type: 'mysql';
    host: string;
    port: number;
    user: string;
    password: string;
    database: string;
    ssl?: boolean;
}

export interface MongoDBCredentials {
    connector_type: 'mongodb';
    uri: string;
}

export type ConnectorCredentials =
    | SnowflakeCredentials
    | SQLiteCredentials
    | PostgresCredentials
    | MySQLCredentials
    | MongoDBCredentials;

export type ConnectorType = ConnectorCredentials['connector_type'];

// ---------------------------------------------------------------------------
// Saved data sources (predefined connections; credentials live server-side)
// ---------------------------------------------------------------------------

export type DataSourceRole = 'source' | 'sink';

export interface DataSourceResponse {
    id: string;
    name: string;
    connector_type: 'snowflake' | 'sqlite' | 'postgres' | 'mysql' | 'mongodb';
    database: string;
    schema_name: string;
    config_summary: string;   // never contains secrets
    role: DataSourceRole;
    created_at: string;
}

export interface DataSourceCreate {
    name: string;
    connector_type: 'snowflake' | 'sqlite' | 'postgres' | 'mysql' | 'mongodb';
    config: ConnectorCredentials;
    database: string;
    schema_name: string;
    role: DataSourceRole;
}

/** Callback used by Connect forms / post-import save UI. */
export type SaveSourceHandler = (
    name: string,
    creds: ConnectorCredentials,
    database: string,
    schemaName: string,
    role: DataSourceRole,
) => Promise<{ ok: boolean; message: string }>;

export interface DataSourceTestResponse {
    success: boolean;
    message: string;
    databases?: string[] | null;
    tables?: string[] | null;
}

// ---------------------------------------------------------------------------
// Datasets / fields / relationships
// ---------------------------------------------------------------------------

export interface FieldResponse {
    id: string;
    name: string;
    data_type: string;
    is_primary_key: boolean;
    ai_synonyms: string[];
    position: number;
}

export interface DatasetResponse {
    id: string;
    name: string;
    type: string;
    description: string | null;
    owner: string | null;
    ai_instructions?: string | null;
    fields: FieldResponse[];
    synthesis_config?: SynthesisConfig | null;
    /** Saved source this table was imported from; null for ad-hoc / legacy. */
    datasource_id?: string | null;
    datasource_name?: string | null;
    datasource_connector_type?: string | null;
}

export interface ColumnPairData {
    source_column: string;
    target_column: string;
    role: 'join_key' | 'constraint';
}

export interface RelationshipResponse {
    id: string;
    source_id: string;
    target_id: string;
    relationship_type: string | null;
    column_pairs: ColumnPairData[];
    correlated_fanout: boolean;
    conditioning_column: string | null;
}

// Per-dataset fidelity config for the profile engine (persisted on the
// Dataset model; columns referenced by name and re-validated at job time).
export interface OrderingRule {
    lower: string;
    higher: string;
}

export interface SynthesisConfig {
    discriminator_column?: string | null;
    ordering_rules?: OrderingRule[];
    composite_unique_keys?: string[][];
}

// Types eligible for ordering rules (comparable scalars).
const ORDERABLE_TYPES = new Set([
    'INTEGER', 'BIGINT', 'INT', 'FLOAT', 'DOUBLE', 'REAL', 'DECIMAL', 'NUMBER',
    'DATE', 'TIMESTAMP', 'DATETIME',
]);

export function isOrderableField(dataType: string): boolean {
    return ORDERABLE_TYPES.has(dataType.toUpperCase().split('(')[0].trim());
}

// Field data_types that the engine treats as JSON/semi-structured —
// eligible for the LLM template tier.
export const JSON_DATA_TYPES = new Set(['JSON', 'VARIANT', 'OBJECT', 'ARRAY']);

export function isJsonField(dataType: string): boolean {
    return JSON_DATA_TYPES.has(dataType.toUpperCase().split('(')[0].trim());
}

// ---------------------------------------------------------------------------
// Synthesis
// ---------------------------------------------------------------------------

// Single engine today; retained as a union for future engine additions.
export type SynthesisEngine = 'profile';

export interface TableSynthesisConfig {
    dataset_id: string;
    table_name: string;
    output_rows?: number | null;
    llm_json_columns?: string[];
}

export interface SynthesisRequest {
    // exactly one of credentials / datasource_id (server-validated)
    credentials?: ConnectorCredentials;
    datasource_id?: string;
    sink_id?: string;         // optional: materialize output into this sink
    database?: string;        // required only with inline credentials
    schema_name?: string;
    tables: TableSynthesisConfig[];   // bounded by server resource admission
    preserve_relationships: boolean;
    scale: number;
    engine: SynthesisEngine;
    seed?: number | null;
}

export interface SynthesisJob {
    job_id: string;
    status: 'pending' | 'running' | 'done' | 'failed';
    progress_message: string;
    progress_step: string | null;
    quality_score: number | null;
    diagnostic_warnings: string[];
    download_url: string | null;
    error: string | null;
    engine: SynthesisEngine | null;
    seed: number | null;
    sink_name: string | null;
}

// Step indicators in execution order. Keys match the backend's
// progress_step values; labels are what the UI renders.
export const ENGINE_STEPS: Record<SynthesisEngine, { key: string; label: string }[]> = {
    profile: [
        { key: 'profiling', label: 'Profiling tables' },
        { key: 'fanout', label: 'Profiling fan-out' },
        { key: 'generating', label: 'Generating data' },
        { key: 'scoring', label: 'Scoring quality' },
    ],
};

// Appended to the step list when the job writes into a sink.
export const SINK_WRITE_STEP = { key: 'writing', label: 'Writing to sink' };
