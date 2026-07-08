import React, { useState } from 'react';
import { Loader2, CheckCircle2, XCircle, Server } from 'lucide-react';
import type { MySQLCredentials, TestResult } from '../../hooks/useSnowflakeIntrospect';
import type { ConnectorCredentials } from '../../types/api';
import { SaveSourceInline } from './SaveSourceInline';

interface MySQLFormProps {
    onConnected: (creds: MySQLCredentials, databases: string[]) => void;
    onBrowseSchema: (creds: MySQLCredentials, database: string, schema: string) => void;
    isLoading: boolean;
    onTest: (creds: MySQLCredentials) => Promise<TestResult>;
    onSaveSource?: (
        name: string,
        creds: ConnectorCredentials,
        database: string,
        schemaName: string,
    ) => Promise<{ ok: boolean; message: string }>;
}

export function MySQLForm({
    onConnected, onBrowseSchema, isLoading, onTest, onSaveSource,
}: MySQLFormProps) {
    const [creds, setCreds] = useState<MySQLCredentials>({
        connector_type: 'mysql',
        host: 'localhost',
        port: 3306,
        user: '',
        password: '',
        database: '',
        ssl: false,
    });
    const [testResult, setTestResult] = useState<TestResult | null>(null);
    const [selectedDatabase, setSelectedDatabase] = useState('');

    const handleChange = (field: keyof MySQLCredentials) => (
        e: React.ChangeEvent<HTMLInputElement>,
    ) => {
        const value = field === 'port'
            ? Number(e.target.value) || 3306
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

    const canBrowse = testResult?.success && selectedDatabase;

    return (
        <div className="space-y-4">
            <div className="flex items-center gap-3 p-3 rounded-lg bg-orange-500/10 border border-orange-500/20">
                <div className="w-8 h-8 rounded-lg bg-orange-500/20 flex items-center justify-center">
                    <Server size={16} className="text-orange-400" />
                </div>
                <div>
                    <p className="text-sm font-semibold text-white">MySQL</p>
                    <p className="text-xs text-zinc-400">Relational Database</p>
                </div>
            </div>

            {[
                { label: 'Host', field: 'host' as const, placeholder: 'localhost', type: 'text' },
                { label: 'Port', field: 'port' as const, placeholder: '3306', type: 'number' },
                { label: 'Username', field: 'user' as const, placeholder: 'root', type: 'text' },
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
                        className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-orange-500 transition-colors"
                    />
                </div>
            ))}

            <label className="flex items-center gap-2 text-xs text-zinc-400 cursor-pointer">
                <input
                    type="checkbox"
                    checked={creds.ssl ?? false}
                    onChange={e => {
                        setCreds(prev => ({ ...prev, ssl: e.target.checked }));
                        setTestResult(null);
                    }}
                    className="rounded border-zinc-600 bg-zinc-800 text-orange-500 focus:ring-orange-500"
                />
                Use SSL/TLS
            </label>

            <button
                onClick={handleTest}
                disabled={isLoading || !creds.host || !creds.user || !creds.password || !creds.database}
                className="w-full py-2.5 rounded-lg bg-orange-600 hover:bg-orange-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors flex items-center justify-center gap-2"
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
                            className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-orange-500 transition-colors"
                        >
                            {testResult.databases.map(db => (
                                <option key={db} value={db}>{db}</option>
                            ))}
                        </select>
                        <p className="mt-1 text-xs text-zinc-500">MySQL uses the database name as the schema namespace</p>
                    </div>
                    <button
                        onClick={() => canBrowse && onBrowseSchema(creds, selectedDatabase, selectedDatabase)}
                        disabled={!canBrowse || isLoading}
                        className="w-full py-2.5 rounded-lg bg-zinc-700 hover:bg-zinc-600 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                    >
                        Browse Schema →
                    </button>

                    {canBrowse && onSaveSource && (
                        <SaveSourceInline
                            credentials={creds}
                            database={selectedDatabase}
                            schemaName={selectedDatabase}
                            onSave={onSaveSource}
                        />
                    )}
                </div>
            )}
        </div>
    );
}
