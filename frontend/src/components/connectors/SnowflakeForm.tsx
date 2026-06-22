import React, { useState } from 'react';
import { Loader2, CheckCircle2, XCircle } from 'lucide-react';
import type { SnowflakeCredentials, TestResult } from '../../hooks/useSnowflakeIntrospect';
import type { ConnectorCredentials } from '../../types/api';
import { SaveSourceInline } from './SaveSourceInline';

interface SnowflakeFormProps {
    onConnected: (creds: SnowflakeCredentials, databases: string[]) => void;
    onBrowseSchema: (creds: SnowflakeCredentials, database: string, schema: string) => void;
    isLoading: boolean;
    onTest: (creds: SnowflakeCredentials) => Promise<TestResult>;
    onSaveSource?: (
        name: string,
        creds: ConnectorCredentials,
        database: string,
        schemaName: string,
    ) => Promise<{ ok: boolean; message: string }>;
}

export function SnowflakeForm({ onConnected, onBrowseSchema, isLoading, onTest, onSaveSource }: SnowflakeFormProps) {
    const [creds, setCreds] = useState<SnowflakeCredentials>({
        connector_type: 'snowflake',
        account: '',
        user: '',
        password: '',
        warehouse: '',
        role: '',
        database: '',
    });
    const [testResult, setTestResult] = useState<TestResult | null>(null);
    const [selectedDatabase, setSelectedDatabase] = useState('');
    const [schema, setSchema] = useState('');

    const handleChange = (field: keyof SnowflakeCredentials) => (e: React.ChangeEvent<HTMLInputElement>) => {
        setCreds(prev => ({ ...prev, [field]: e.target.value }));
        setTestResult(null); // reset on any change
    };

    const handleTest = async () => {
        const result = await onTest(creds);
        setTestResult(result);
        if (result.success && result.databases?.length) {
            setSelectedDatabase(result.databases[0]);
            onConnected(creds, result.databases);
        }
    };

    const canBrowse = testResult?.success && selectedDatabase && schema;

    return (
        <div className="space-y-4">
            {/* Snowflake branding */}
            <div className="flex items-center gap-3 p-3 rounded-lg bg-blue-500/10 border border-blue-500/20">
                <div className="w-8 h-8 rounded-lg bg-[#29B5E8]/20 flex items-center justify-center text-lg font-bold text-[#29B5E8]">❄</div>
                <div>
                    <p className="text-sm font-semibold text-white">Snowflake</p>
                    <p className="text-xs text-zinc-400">Cloud Data Platform</p>
                </div>
            </div>

            {[
                { label: 'Account Identifier', field: 'account' as const, placeholder: 'myorg-myaccount', type: 'text' },
                { label: 'Username', field: 'user' as const, placeholder: 'data_engineer', type: 'text' },
                { label: 'Password', field: 'password' as const, placeholder: '••••••••', type: 'password' },
                { label: 'Warehouse', field: 'warehouse' as const, placeholder: 'COMPUTE_WH', type: 'text' },
            ].map(({ label, field, placeholder, type }) => (
                <div key={field}>
                    <label className="block text-xs font-medium text-zinc-400 mb-1">{label}</label>
                    <input
                        type={type}
                        value={creds[field] ?? ''}
                        onChange={handleChange(field)}
                        placeholder={placeholder}
                        className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-blue-500 transition-colors"
                    />
                </div>
            ))}

            <div className="grid grid-cols-2 gap-3">
                <div>
                    <label className="block text-xs font-medium text-zinc-400 mb-1">Role <span className="text-zinc-600">(optional)</span></label>
                    <input
                        type="text"
                        value={creds.role ?? ''}
                        onChange={handleChange('role')}
                        placeholder="SYSADMIN"
                        className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-blue-500 transition-colors"
                    />
                </div>
                <div>
                    <label className="block text-xs font-medium text-zinc-400 mb-1">Database <span className="text-zinc-600">(optional)</span></label>
                    <input
                        type="text"
                        value={creds.database ?? ''}
                        onChange={handleChange('database')}
                        placeholder="ANALYTICS"
                        className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-blue-500 transition-colors"
                    />
                </div>
            </div>

            {/* Test connection */}
            <button
                onClick={handleTest}
                disabled={isLoading || !creds.account || !creds.user || !creds.password || !creds.warehouse}
                className="w-full py-2.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors flex items-center justify-center gap-2"
            >
                {isLoading ? <Loader2 size={14} className="animate-spin" /> : null}
                Test Connection
            </button>

            {/* Connection result */}
            {testResult && (
                <div className={`flex items-start gap-2 p-3 rounded-lg text-sm ${testResult.success ? 'bg-emerald-500/10 border border-emerald-500/20 text-emerald-400' : 'bg-red-500/10 border border-red-500/20 text-red-400'}`}>
                    {testResult.success
                        ? <CheckCircle2 size={14} className="mt-0.5 shrink-0" />
                        : <XCircle size={14} className="mt-0.5 shrink-0" />
                    }
                    <span>{testResult.success ? `Connected ✓ — ${testResult.databases?.length ?? 0} database(s) accessible` : testResult.message}</span>
                </div>
            )}

            {/* Database + schema picker (shown after successful test) */}
            {testResult?.success && testResult.databases && (
                <div className="space-y-3 pt-2 border-t border-zinc-800">
                    <div>
                        <label className="block text-xs font-medium text-zinc-400 mb-1">Database</label>
                        <select
                            value={selectedDatabase}
                            onChange={e => setSelectedDatabase(e.target.value)}
                            className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-blue-500 transition-colors"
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
                            placeholder="PUBLIC"
                            className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-blue-500 transition-colors"
                        />
                    </div>
                    <button
                        onClick={() => canBrowse && onBrowseSchema(creds, selectedDatabase, schema)}
                        disabled={!canBrowse || isLoading}
                        className="w-full py-2.5 rounded-lg bg-zinc-700 hover:bg-zinc-600 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                    >
                        Browse Schema →
                    </button>

                    {/* Saving requires database+schema so synthesis is zero-input */}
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
