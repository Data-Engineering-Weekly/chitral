import React, { useState } from 'react';
import { Loader2, CheckCircle2, XCircle, Database } from 'lucide-react';
import type { PostgresCredentials, TestResult } from '../../hooks/useSnowflakeIntrospect';
import type { ConnectorCredentials } from '../../types/api';
import { SaveSourceInline } from './SaveSourceInline';

interface PostgresFormProps {
    onConnected: (creds: PostgresCredentials, databases: string[]) => void;
    onBrowseSchema: (creds: PostgresCredentials, database: string, schema: string) => void;
    isLoading: boolean;
    onTest: (creds: PostgresCredentials) => Promise<TestResult>;
    onSaveSource?: (
        name: string,
        creds: ConnectorCredentials,
        database: string,
        schemaName: string,
    ) => Promise<{ ok: boolean; message: string }>;
}

export function PostgresForm({
    onConnected, onBrowseSchema, isLoading, onTest, onSaveSource,
}: PostgresFormProps) {
    const [creds, setCreds] = useState<PostgresCredentials>({
        connector_type: 'postgres',
        host: 'localhost',
        port: 5432,
        user: '',
        password: '',
        database: '',
        sslmode: 'prefer',
    });
    const [testResult, setTestResult] = useState<TestResult | null>(null);
    const [selectedDatabase, setSelectedDatabase] = useState('');
    const [schema, setSchema] = useState('public');

    const handleChange = (field: keyof PostgresCredentials) => (
        e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>,
    ) => {
        const value = field === 'port'
            ? Number(e.target.value) || 5432
            : e.target.value;
        setCreds(prev => ({ ...prev, [field]: value }));
        setTestResult(null);
    };

    const handleTest = async () => {
        const result = await onTest(creds);
        setTestResult(result);
        if (result.success && result.databases?.length) {
            const defaultDb = result.databases.includes(creds.database)
                ? creds.database
                : result.databases[0];
            setSelectedDatabase(defaultDb);
            onConnected(creds, result.databases);
        }
    };

    const canBrowse = testResult?.success && selectedDatabase && schema;

    return (
        <div className="space-y-4">
            <div className="flex items-center gap-3 p-3 rounded-lg bg-sky-500/10 border border-sky-500/20">
                <div className="w-8 h-8 rounded-lg bg-sky-500/20 flex items-center justify-center">
                    <Database size={16} className="text-sky-400" />
                </div>
                <div>
                    <p className="text-sm font-semibold text-white">PostgreSQL</p>
                    <p className="text-xs text-zinc-400">Relational Database</p>
                </div>
            </div>

            {[
                { label: 'Host', field: 'host' as const, placeholder: 'localhost', type: 'text' },
                { label: 'Port', field: 'port' as const, placeholder: '5432', type: 'number' },
                { label: 'Username', field: 'user' as const, placeholder: 'postgres', type: 'text' },
                { label: 'Password', field: 'password' as const, placeholder: '••••••••', type: 'password' },
                { label: 'Database', field: 'database' as const, placeholder: 'mydb', type: 'text' },
            ].map(({ label, field, placeholder, type }) => (
                <div key={field}>
                    <label className="block text-xs font-medium text-zinc-400 mb-1">{label}</label>
                    <input
                        type={type}
                        value={String(creds[field] ?? '')}
                        onChange={handleChange(field)}
                        placeholder={placeholder}
                        className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-sky-500 transition-colors"
                    />
                </div>
            ))}

            <div>
                <label className="block text-xs font-medium text-zinc-400 mb-1">SSL Mode</label>
                <select
                    value={creds.sslmode ?? 'prefer'}
                    onChange={handleChange('sslmode')}
                    className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-sky-500 transition-colors"
                >
                    {['disable', 'allow', 'prefer', 'require'].map(mode => (
                        <option key={mode} value={mode}>{mode}</option>
                    ))}
                </select>
            </div>

            <button
                onClick={handleTest}
                disabled={isLoading || !creds.host || !creds.user || !creds.password || !creds.database}
                className="w-full py-2.5 rounded-lg bg-sky-600 hover:bg-sky-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors flex items-center justify-center gap-2"
            >
                {isLoading ? <Loader2 size={14} className="animate-spin" /> : null}
                Test Connection
            </button>

            {testResult && (
                <div className={`flex items-start gap-2 p-3 rounded-lg text-sm ${testResult.success ? 'bg-emerald-500/10 border border-emerald-500/20 text-emerald-400' : 'bg-red-500/10 border border-red-500/20 text-red-400'}`}>
                    {testResult.success
                        ? <CheckCircle2 size={14} className="mt-0.5 shrink-0" />
                        : <XCircle size={14} className="mt-0.5 shrink-0" />
                    }
                    <span>{testResult.success ? `Connected ✓ — ${testResult.databases?.length ?? 0} database(s) accessible` : testResult.message}</span>
                </div>
            )}

            {testResult?.success && testResult.databases && (
                <div className="space-y-3 pt-2 border-t border-zinc-800">
                    <div>
                        <label className="block text-xs font-medium text-zinc-400 mb-1">Database</label>
                        <select
                            value={selectedDatabase}
                            onChange={e => setSelectedDatabase(e.target.value)}
                            className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-sky-500 transition-colors"
                        >
                            {testResult.databases.map(db => (
                                <option key={db} value={db}>{db}</option>
                            ))}
                        </select>
                    </div>
                    <div>
                        <label className="block text-xs font-medium text-zinc-400 mb-1">Schema</label>
                        <input
                            type="text"
                            value={schema}
                            onChange={e => setSchema(e.target.value)}
                            placeholder="public"
                            className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-sky-500 transition-colors"
                        />
                    </div>
                    <button
                        onClick={() => canBrowse && onBrowseSchema(creds, selectedDatabase, schema)}
                        disabled={!canBrowse || isLoading}
                        className="w-full py-2.5 rounded-lg bg-zinc-700 hover:bg-zinc-600 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                    >
                        Browse Schema →
                    </button>

                    {canBrowse && onSaveSource && (
                        <SaveSourceInline
                            credentials={creds}
                            database={selectedDatabase}
                            schemaName={schema}
                            onSave={onSaveSource}
                        />
                    )}
                </div>
            )}
        </div>
    );
}
