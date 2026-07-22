import { useState } from 'react';
import {
    API_BASE,
    type ConnectorCredentials,
    type MongoDBCredentials,
    type MySQLCredentials,
    type PostgresCredentials,
    type SnowflakeCredentials,
    type SQLiteCredentials,
    type SynthesisJob,
    type SynthesisRequest,
    type TableSynthesisConfig,
} from '../types/api';

// Re-export for existing imports (types now live in src/types/api.ts)
export type {
    ConnectorCredentials,
    MongoDBCredentials,
    MySQLCredentials,
    PostgresCredentials,
    SnowflakeCredentials,
    SQLiteCredentials,
    SynthesisJob,
    SynthesisRequest,
    TableSynthesisConfig,
};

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
// PostgreSQL hook
// ---------------------------------------------------------------------------

export function usePostgresIntrospect() {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const testConnection = async (creds: PostgresCredentials): Promise<TestResult> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/postgres/test`, {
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
        creds: PostgresCredentials,
        database: string,
        schema_name: string,
    ): Promise<TableInfo[]> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/postgres/introspect`, {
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
        creds: PostgresCredentials,
        tables: string[],
        database: string,
        schema_name: string,
    ): Promise<ImportResult | null> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/postgres/import`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    credentials: creds,
                    tables,
                    database,
                    schema_name,
                    infer_relationships: true,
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
// MySQL hook
// ---------------------------------------------------------------------------

export function useMySQLIntrospect() {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const testConnection = async (creds: MySQLCredentials): Promise<TestResult> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/mysql/test`, {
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
        creds: MySQLCredentials,
        database: string,
        schema_name: string,
    ): Promise<TableInfo[]> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/mysql/introspect`, {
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
        creds: MySQLCredentials,
        tables: string[],
        database: string,
        schema_name: string,
    ): Promise<ImportResult | null> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/mysql/import`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    credentials: creds,
                    tables,
                    database,
                    schema_name,
                    infer_relationships: true,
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
// MongoDB hook
// ---------------------------------------------------------------------------

export function useMongoDBIntrospect() {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const testConnection = async (creds: MongoDBCredentials): Promise<TestResult> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/mongodb/test`, {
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
        creds: MongoDBCredentials,
        database: string,
        schema_name: string = 'default',
    ): Promise<TableInfo[]> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/mongodb/introspect`, {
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
        creds: MongoDBCredentials,
        tables: string[],
        database: string,
        schema_name: string = 'default',
    ): Promise<ImportResult | null> => {
        setIsLoading(true);
        setError(null);
        try {
            const res = await fetch(`${API_BASE}/connectors/mongodb/import`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    credentials: creds,
                    tables,
                    database,
                    schema_name,
                    infer_relationships: false,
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
// Synthesis hook (types in ../types/api)
// ---------------------------------------------------------------------------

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
            setJob({
                job_id: data.job_id, status: data.status, progress_message: '',
                progress_step: null, quality_score: null, diagnostic_warnings: [],
                download_url: null, error: null, engine: request.engine, seed: request.seed ?? null,
                sink_name: null,
            });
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
