import React, { useState } from 'react';
import { Loader2, CheckCircle2, XCircle, Leaf } from 'lucide-react';
import type { MongoDBCredentials, TestResult } from '../../hooks/useSnowflakeIntrospect';
import type { SaveSourceHandler } from '../../types/api';
import { SaveSourceInline } from './SaveSourceInline';

const DEFAULT_SCHEMA = 'default';

interface MongoDBFormProps {
    onConnected: (creds: MongoDBCredentials, databases: string[]) => void;
    onBrowseSchema: (creds: MongoDBCredentials, database: string, schema: string) => void;
    isLoading: boolean;
    onTest: (creds: MongoDBCredentials) => Promise<TestResult>;
    onSaveSource?: SaveSourceHandler;
}

/** Prefer a path DB in the URI (e.g. .../synthlayer_test?authSource=admin). */
function databaseFromUri(uri: string): string {
    try {
        const path = new URL(uri).pathname.replace(/^\//, '').split('/')[0] ?? '';
        if (path && !['admin', 'local', 'config'].includes(path)) return path;
    } catch {
        // Invalid URI — ignore; Test Connection will surface the real error.
    }
    return '';
}

export function MongoDBForm({
    onConnected, onBrowseSchema, isLoading, onTest, onSaveSource,
}: MongoDBFormProps) {
    const [creds, setCreds] = useState<MongoDBCredentials>({
        connector_type: 'mongodb',
        uri: '',
    });
    const [testResult, setTestResult] = useState<TestResult | null>(null);
    const [selectedDatabase, setSelectedDatabase] = useState('');

    const handleUriChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        setCreds({ connector_type: 'mongodb', uri: e.target.value });
        setTestResult(null);
    };

    const handleTest = async () => {
        const result = await onTest(creds);
        setTestResult(result);
        if (result.success) {
            const listed = result.databases ?? [];
            const initial = listed[0] || databaseFromUri(creds.uri) || 'synthlayer_test';
            setSelectedDatabase(initial);
            onConnected(creds, listed);
        }
    };

    const canBrowse = Boolean(testResult?.success && selectedDatabase.trim());
    const listedDatabases = testResult?.databases ?? [];

    return (
        <div className="space-y-4">
            <div className="flex items-center gap-3 p-3 rounded-lg bg-green-500/10 border border-green-500/20">
                <div className="w-8 h-8 rounded-lg bg-green-500/20 flex items-center justify-center">
                    <Leaf size={16} className="text-green-400" />
                </div>
                <div>
                    <p className="text-sm font-semibold text-white">MongoDB</p>
                    <p className="text-xs text-zinc-400">Document Database</p>
                </div>
            </div>

            <div>
                <label className="block text-xs font-medium text-zinc-400 mb-1">Connection URI</label>
                <input
                    type="password"
                    value={creds.uri}
                    onChange={handleUriChange}
                    placeholder="mongodb+srv://user:pass@cluster.mongodb.net/"
                    autoComplete="off"
                    className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-green-500 transition-colors font-mono"
                />
                <p className="mt-1 text-xs text-zinc-500">
                    Atlas or local URI. Credentials stay in-memory for this request only.
                </p>
            </div>

            <button
                onClick={handleTest}
                disabled={isLoading || !creds.uri.trim()}
                className="w-full py-2.5 rounded-lg bg-green-600 hover:bg-green-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors flex items-center justify-center gap-2"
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
                    <span>
                        {testResult.success
                            ? (listedDatabases.length > 0
                                ? `Connected ✓ — ${listedDatabases.length} database(s) accessible`
                                : (testResult.message || 'Connected ✓ — no application databases found'))
                            : testResult.message}
                    </span>
                </div>
            )}

            {testResult?.success && (
                <div className="space-y-3 pt-2 border-t border-zinc-800">
                    <div>
                        <label className="block text-xs font-medium text-zinc-400 mb-1">Database</label>
                        {listedDatabases.length > 0 ? (
                            <select
                                value={selectedDatabase}
                                onChange={e => setSelectedDatabase(e.target.value)}
                                className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-green-500 transition-colors"
                            >
                                {listedDatabases.map(db => (
                                    <option key={db} value={db}>{db}</option>
                                ))}
                            </select>
                        ) : (
                            <input
                                type="text"
                                data-testid="mongodb-database-input"
                                value={selectedDatabase}
                                onChange={e => setSelectedDatabase(e.target.value)}
                                placeholder="e.g. synthlayer_test"
                                className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-green-500 transition-colors font-mono"
                            />
                        )}
                        <p className="mt-1 text-xs text-zinc-500">
                            {listedDatabases.length > 0
                                ? `MongoDB has no schemas — collections are listed under the fixed schema "${DEFAULT_SCHEMA}".`
                                : 'System databases (admin / local / config) are hidden. For local Docker, run python scripts/seed_e2e_dbs.py, or type a database name above.'}
                        </p>
                    </div>
                    <button
                        onClick={() => canBrowse && onBrowseSchema(creds, selectedDatabase.trim(), DEFAULT_SCHEMA)}
                        disabled={!canBrowse || isLoading}
                        className="w-full py-2.5 rounded-lg bg-zinc-700 hover:bg-zinc-600 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                    >
                        Browse Collections →
                    </button>

                    {canBrowse && onSaveSource && (
                        <SaveSourceInline
                            credentials={creds}
                            database={selectedDatabase.trim()}
                            schemaName={DEFAULT_SCHEMA}
                            onSave={onSaveSource}
                        />
                    )}
                </div>
            )}
        </div>
    );
}
