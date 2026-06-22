import { useState } from 'react';
import { Loader2, CheckCircle2, XCircle, HardDrive } from 'lucide-react';
import type { SQLiteCredentials, TestResult, TableInfo } from '../../hooks/useSnowflakeIntrospect';
import type { ConnectorCredentials } from '../../types/api';
import { SaveSourceInline } from './SaveSourceInline';

interface SQLiteFormProps {
    onBrowseSchema: (creds: SQLiteCredentials, database: string, schema: string, tables: TableInfo[]) => void;
    isLoading: boolean;
    onTest: (creds: SQLiteCredentials) => Promise<TestResult>;
    onIntrospect: (creds: SQLiteCredentials, database: string, schema: string) => Promise<TableInfo[]>;
    onSaveSource?: (
        name: string,
        creds: ConnectorCredentials,
        database: string,
        schemaName: string,
    ) => Promise<{ ok: boolean; message: string }>;
}

export function SQLiteForm({ onBrowseSchema, isLoading, onTest, onIntrospect, onSaveSource }: SQLiteFormProps) {
    const [dbPath, setDbPath] = useState('');
    const [testResult, setTestResult] = useState<TestResult | null>(null);

    const creds: SQLiteCredentials = {
        connector_type: 'sqlite',
        db_path: dbPath,
        database: 'main',
        schema_name: 'main',
    };

    const handleTest = async () => {
        const result = await onTest(creds);
        setTestResult(result);
    };

    const handleBrowse = async () => {
        const tables = await onIntrospect(creds, 'main', 'main');
        if (tables.length > 0) {
            onBrowseSchema(creds, 'main', 'main', tables);
        }
    };

    return (
        <div className="space-y-4">
            <div className="flex items-center gap-3 p-3 rounded-lg bg-emerald-500/10 border border-emerald-500/20">
                <div className="w-8 h-8 rounded-lg bg-emerald-500/20 flex items-center justify-center">
                    <HardDrive size={16} className="text-emerald-400" />
                </div>
                <div>
                    <p className="text-sm font-semibold text-white">SQLite</p>
                    <p className="text-xs text-zinc-400">Local Database File</p>
                </div>
            </div>

            <div>
                <label className="block text-xs font-medium text-zinc-400 mb-1">Database File Path</label>
                <input
                    type="text"
                    value={dbPath}
                    onChange={(e) => { setDbPath(e.target.value); setTestResult(null); }}
                    placeholder="/path/to/database.db"
                    className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-emerald-500 transition-colors font-mono"
                />
                <p className="mt-1 text-xs text-zinc-500">Absolute path to the SQLite .db file on the server</p>
            </div>

            <button
                onClick={handleTest}
                disabled={isLoading || !dbPath.trim()}
                className="w-full py-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors flex items-center justify-center gap-2"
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
                            ? `Connected — ${testResult.tables?.length ?? 0} table(s) found`
                            : testResult.message}
                    </span>
                </div>
            )}

            {testResult?.success && onSaveSource && (
                <SaveSourceInline
                    credentials={creds}
                    database="main"
                    schemaName="main"
                    onSave={onSaveSource}
                />
            )}

            {testResult?.success && (
                <div className="pt-2 border-t border-zinc-800">
                    <button
                        onClick={handleBrowse}
                        disabled={isLoading}
                        className="w-full py-2.5 rounded-lg bg-zinc-700 hover:bg-zinc-600 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors"
                    >
                        Browse Tables →
                    </button>
                </div>
            )}
        </div>
    );
}
