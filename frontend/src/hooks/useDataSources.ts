import { useCallback, useEffect, useState } from 'react';
import {
    API_BASE,
    type ConnectorCredentials,
    type DataSourceCreate,
    type DataSourceResponse,
    type DataSourceTestResponse,
} from '../types/api';
import type { TableInfo, ImportResult } from './useSnowflakeIntrospect';

/** Saved data sources: list + CRUD + server-side connection operations. */
export function useDataSources(autoLoad = true) {
    const [sources, setSources] = useState<DataSourceResponse[]>([]);
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const refresh = useCallback(async () => {
        setIsLoading(true);
        try {
            const res = await fetch(`${API_BASE}/datasources`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            setSources(await res.json());
            setError(null);
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Failed to load data sources');
        } finally {
            setIsLoading(false);
        }
    }, []);

    useEffect(() => {
        if (autoLoad) refresh();
    }, [autoLoad, refresh]);

    const createSource = async (
        name: string,
        credentials: ConnectorCredentials,
        database: string,
        schemaName: string,
        role: 'source' | 'sink' = 'source',
    ): Promise<{ ok: boolean; message: string }> => {
        const body: DataSourceCreate = {
            name,
            connector_type: credentials.connector_type,
            config: credentials,
            database,
            schema_name: schemaName,
            role,
        };
        try {
            const res = await fetch(`${API_BASE}/datasources`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            if (res.status === 409) {
                return { ok: false, message: 'A data source with that name already exists.' };
            }
            if (!res.ok) {
                const err = await res.json().catch(() => ({}));
                return { ok: false, message: err.detail ?? `HTTP ${res.status}` };
            }
            await refresh();
            return { ok: true, message: 'Data source saved.' };
        } catch (err) {
            return {
                ok: false,
                message: err instanceof Error ? err.message : 'Failed to save data source',
            };
        }
    };

    const deleteSource = async (id: string): Promise<boolean> => {
        const res = await fetch(`${API_BASE}/datasources/${id}`, { method: 'DELETE' });
        if (res.ok) await refresh();
        return res.ok;
    };

    const testSource = async (id: string): Promise<DataSourceTestResponse> => {
        const res = await fetch(`${API_BASE}/datasources/${id}/test`, { method: 'POST' });
        if (!res.ok) return { success: false, message: `HTTP ${res.status}` };
        return res.json();
    };

    const introspectSource = async (id: string): Promise<TableInfo[]> => {
        const res = await fetch(`${API_BASE}/datasources/${id}/introspect`, { method: 'POST' });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail ?? `HTTP ${res.status}`);
        }
        return res.json();
    };

    const importFromSource = async (
        id: string,
        tables: string[],
    ): Promise<ImportResult | null> => {
        const res = await fetch(`${API_BASE}/datasources/${id}/import`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tables }),
        });
        if (!res.ok) return null;
        return res.json();
    };

    return {
        sources, isLoading, error, refresh,
        createSource, deleteSource, testSource, introspectSource, importFromSource,
    };
}
