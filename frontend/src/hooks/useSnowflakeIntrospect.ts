import { useState } from 'react';

const API_BASE = 'http://localhost:8000/api';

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

export type ConnectorCredentials = SnowflakeCredentials | SQLiteCredentials;

export interface TableInfo {
    name: string;
    schema: string;
    database: string;
    row_count: number | null;
    comment: string | null;
}

export interface TableSelector {
    database: string;
    schema_name: string;
    tables: string[];
}

export interface TestResult {
    success: boolean;
    message: string;
    databases: string[] | null;
    tables?: string[] | null;
}

export interface InferredRelationship {
    source_table: string;
    source_column: string;
    target_table: string;
    target_column: string;
    confidence: number;
    sample_query_count: number;
}

export interface ImportResult {
    datasets_created: number;
    relationships_created: number;
    dataset_ids: string[];
    warnings: string[];
}

// ---------------------------------------------------------------------------
// Snowflake hook (original)
// ---------------------------------------------------------------------------

export function useSnowflakeIntrospect() {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const testConnection = async (creds: SnowflakeCredentials): Promise<TestResult> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/snowflake/test`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(creds),
            });
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            return await res.json();
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Connection test failed';
            setError(msg);
            return { success: false, message: msg, databases: null };
        } finally {
            setIsLoading(false);
        }
    };

    const introspect = async (
        creds: SnowflakeCredentials,
        database: string,
        schema_name: string
    ): Promise<TableInfo[]> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/snowflake/introspect`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ credentials: creds, database, schema_name }),
            });
            if (!res.ok) {
                const err = await res.json();
                throw new Error(err.detail ?? `HTTP ${res.status}`);
            }
            return await res.json();
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Introspection failed';
            setError(msg);
            return [];
        } finally {
            setIsLoading(false);
        }
    };

    const importTables = async (
        creds: SnowflakeCredentials,
        selections: TableSelector[],
        options: { infer_relationships?: boolean; min_confidence?: number; lookback_days?: number } = {}
    ): Promise<ImportResult | null> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/snowflake/import`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    credentials: creds,
                    selections,
                    infer_relationships: options.infer_relationships ?? true,
                    min_confidence: options.min_confidence ?? 0.1,
                    lookback_days: options.lookback_days ?? 30,
                }),
            });
            if (!res.ok) {
                const err = await res.json();
                throw new Error(err.detail ?? `HTTP ${res.status}`);
            }
            return await res.json();
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Import failed';
            setError(msg);
            return null;
        } finally {
            setIsLoading(false);
        }
    };

    return { testConnection, introspect, importTables, isLoading, error };
}

// ---------------------------------------------------------------------------
// SQLite hook
// ---------------------------------------------------------------------------

export function useSQLiteIntrospect() {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const testConnection = async (creds: SQLiteCredentials): Promise<TestResult> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/sqlite/test`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(creds),
            });
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            return {
                success: data.success,
                message: data.message,
                databases: null,
                tables: data.tables,
            };
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Connection test failed';
            setError(msg);
            return { success: false, message: msg, databases: null };
        } finally {
            setIsLoading(false);
        }
    };

    const introspect = async (
        creds: SQLiteCredentials,
        database: string,
        schema_name: string,
    ): Promise<TableInfo[]> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/sqlite/introspect`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ credentials: creds, database, schema_name }),
            });
            if (!res.ok) {
                const err = await res.json();
                throw new Error(err.detail ?? `HTTP ${res.status}`);
            }
            return await res.json();
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Introspection failed';
            setError(msg);
            return [];
        } finally {
            setIsLoading(false);
        }
    };

    const importTables = async (
        creds: SQLiteCredentials,
        tables: string[],
        database = 'main',
        schema_name = 'main',
    ): Promise<ImportResult | null> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/sqlite/import`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ credentials: creds, tables, database, schema_name }),
            });
            if (!res.ok) {
                const err = await res.json();
                throw new Error(err.detail ?? `HTTP ${res.status}`);
            }
            return await res.json();
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Import failed';
            setError(msg);
            return null;
        } finally {
            setIsLoading(false);
        }
    };

    return { testConnection, introspect, importTables, isLoading, error };
}

// ---------------------------------------------------------------------------
// Synthesis hook
// ---------------------------------------------------------------------------

export interface TableSynthesisConfig {
    dataset_id: string;
    table_name: string;
    sample_rows: number;
    output_rows?: number | null;
}

export interface SynthesisRequest {
    credentials: ConnectorCredentials;
    database: string;
    schema_name: string;
    tables: TableSynthesisConfig[];
    preserve_relationships: boolean;
    scale: number;
}

export interface SynthesisJob {
    job_id: string;
    status: 'pending' | 'running' | 'done' | 'failed';
    progress_message: string;
    quality_score: number | null;
    diagnostic_warnings: string[];
    download_url: string | null;
    error: string | null;
}

export function useSynthesis() {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [job, setJob] = useState<SynthesisJob | null>(null);

    const startGeneration = async (request: SynthesisRequest): Promise<string | null> => {
        setIsLoading(true);
        setError(null);
        setJob(null);
        try {
            const res = await fetch(`${API_BASE}/synthetic/generate`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(request),
            });
            if (!res.ok) {
                const err = await res.json();
                throw new Error(err.detail ?? `HTTP ${res.status}`);
            }
            const data = await res.json();
            setJob({ job_id: data.job_id, status: data.status, progress_message: '', quality_score: null, diagnostic_warnings: [], download_url: null, error: null });
            return data.job_id as string;
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Failed to start synthesis';
            setError(msg);
            return null;
        } finally {
            setIsLoading(false);
        }
    };

    const pollStatus = async (jobId: string): Promise<SynthesisJob | null> => {
        try {
            const res = await fetch(`${API_BASE}/synthetic/jobs/${jobId}`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data: SynthesisJob = await res.json();
            setJob(data);
            return data;
        } catch (err) {
            const msg = err instanceof Error ? err.message : 'Failed to poll job status';
            setError(msg);
            return null;
        }
    };

    const downloadUrl = (jobId: string) => `${API_BASE}/synthetic/jobs/${jobId}/download`;

    return { startGeneration, pollStatus, downloadUrl, job, isLoading, error, setJob };
}
