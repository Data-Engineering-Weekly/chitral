import { useState } from 'react';

const API_BASE = 'http://localhost:8000/api';

export interface SnowflakeCredentials {
    account: string;
    user: string;
    password: string;
    warehouse: string;
    role?: string;
    database?: string;
}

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
