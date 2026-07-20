import React, { useState } from 'react';
import { X, Database } from 'lucide-react';
import { SnowflakeForm } from './SnowflakeForm';
import { SQLiteForm } from './SQLiteForm';
import { PostgresForm } from './PostgresForm';
import { MySQLForm } from './MySQLForm';
import { SchemaPreview } from './SchemaPreview';
import { ImportConfirmDialog } from './ImportConfirmDialog';
import { SavedSourcesList } from './SavedSourcesList';
import {
    useSnowflakeIntrospect,
    useSQLiteIntrospect,
    usePostgresIntrospect,
    useMySQLIntrospect,
    type SnowflakeCredentials,
    type SQLiteCredentials,
    type PostgresCredentials,
    type MySQLCredentials,
    type TableInfo,
} from '../../hooks/useSnowflakeIntrospect';
import { useDataSources } from '../../hooks/useDataSources';
import type { ConnectorType, DataSourceResponse } from '../../types/api';

type Step = 'connect' | 'browse' | 'confirm';

const CONNECTOR_TABS: { id: ConnectorType; label: string; activeClass: string }[] = [
    { id: 'snowflake', label: 'Snowflake', activeClass: 'bg-[#29B5E8]/15 text-[#29B5E8] border border-[#29B5E8]/30' },
    { id: 'sqlite', label: 'SQLite', activeClass: 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30' },
    { id: 'postgres', label: 'Postgres', activeClass: 'bg-sky-500/15 text-sky-400 border border-sky-500/30' },
    { id: 'mysql', label: 'MySQL', activeClass: 'bg-orange-500/15 text-orange-400 border border-orange-500/30' },
];

const IMPORT_BUTTON_CLASS: Record<ConnectorType, string> = {
    snowflake: 'bg-blue-600 hover:bg-blue-500',
    sqlite: 'bg-emerald-600 hover:bg-emerald-500',
    postgres: 'bg-sky-600 hover:bg-sky-500',
    mysql: 'bg-orange-600 hover:bg-orange-500',
};

const STEP_ACCENT_CLASS: Record<ConnectorType, string> = {
    snowflake: 'text-blue-400',
    sqlite: 'text-emerald-400',
    postgres: 'text-sky-400',
    mysql: 'text-orange-400',
};

interface ConnectorsSidebarProps {
    isOpen: boolean;
    onClose: () => void;
    onImportSuccess: (datasetIds: string[]) => void;
}

export function ConnectorsSidebar({ isOpen, onClose, onImportSuccess }: ConnectorsSidebarProps) {
    const [connectorType, setConnectorType] = useState<ConnectorType>('sqlite');
    const [step, setStep] = useState<Step>('connect');
    const [activeCreds, setActiveCreds] = useState<
        SnowflakeCredentials | SQLiteCredentials | PostgresCredentials | MySQLCredentials | null
    >(null);
    const [activeDatabase, setActiveDatabase] = useState('');
    const [activeSchema, setActiveSchema] = useState('');
    const [tables, setTables] = useState<TableInfo[]>([]);
    const [selectedTables, setSelectedTables] = useState<Set<string>>(new Set());
    const [showConfirm, setShowConfirm] = useState(false);
    const [importWarnings, setImportWarnings] = useState<string[]>([]);
    const [usedSourceId, setUsedSourceId] = useState<string | null>(null);
    const [useSourceError, setUseSourceError] = useState<string | null>(null);

    const snowflake = useSnowflakeIntrospect();
    const sqlite = useSQLiteIntrospect();
    const postgres = usePostgresIntrospect();
    const mysql = useMySQLIntrospect();
    const dataSources = useDataSources(isOpen);

    const isLoading = snowflake.isLoading || sqlite.isLoading
        || postgres.isLoading || mysql.isLoading;

    const handleSnowflakeConnected = (creds: SnowflakeCredentials) => {
        setActiveCreds(creds);
    };

    const handleSnowflakeBrowseSchema = async (
        creds: SnowflakeCredentials, database: string, schema: string,
    ) => {
        setActiveCreds(creds);
        setActiveDatabase(database);
        setActiveSchema(schema);
        const result = await snowflake.introspect(creds, database, schema);
        setTables(result);
        setSelectedTables(new Set());
        setStep('browse');
    };

    const handleSQLiteBrowseSchema = async (
        _creds: SQLiteCredentials, database: string, schema: string, introspectedTables: TableInfo[],
    ) => {
        setActiveCreds(_creds);
        setActiveDatabase(database);
        setActiveSchema(schema);
        setTables(introspectedTables);
        setSelectedTables(new Set());
        setStep('browse');
    };

    const handlePostgresBrowseSchema = async (
        creds: PostgresCredentials, database: string, schema: string,
    ) => {
        setActiveCreds(creds);
        setActiveDatabase(database);
        setActiveSchema(schema);
        const result = await postgres.introspect(creds, database, schema);
        setTables(result);
        setSelectedTables(new Set());
        setStep('browse');
    };

    const handleMySQLBrowseSchema = async (
        creds: MySQLCredentials, database: string, schema: string,
    ) => {
        setActiveCreds(creds);
        setActiveDatabase(database);
        setActiveSchema(schema);
        const result = await mysql.introspect(creds, database, schema);
        setTables(result);
        setSelectedTables(new Set());
        setStep('browse');
    };

    const handleUseSource = async (source: DataSourceResponse) => {
        setUseSourceError(null);
        setConnectorType(source.connector_type);
        try {
            const result = await dataSources.introspectSource(source.id);
            setUsedSourceId(source.id);
            setActiveCreds(null);
            setActiveDatabase(source.database);
            setActiveSchema(source.schema_name);
            setTables(result);
            setSelectedTables(new Set());
            setStep('browse');
        } catch (err) {
            setUseSourceError(
                err instanceof Error ? err.message : 'Could not connect to the saved source',
            );
        }
    };

    const handleImport = async () => {
        if (selectedTables.size === 0) return;
        if (!usedSourceId && !activeCreds) return;

        let result;
        if (usedSourceId) {
            result = await dataSources.importFromSource(usedSourceId, [...selectedTables]);
        } else if (connectorType === 'sqlite') {
            result = await sqlite.importTables(
                activeCreds as SQLiteCredentials,
                [...selectedTables],
                activeDatabase,
                activeSchema,
            );
        } else if (connectorType === 'postgres') {
            result = await postgres.importTables(
                activeCreds as PostgresCredentials,
                [...selectedTables],
                activeDatabase,
                activeSchema,
            );
        } else if (connectorType === 'mysql') {
            result = await mysql.importTables(
                activeCreds as MySQLCredentials,
                [...selectedTables],
                activeDatabase,
                activeSchema,
            );
        } else {
            result = await snowflake.importTables(
                activeCreds as SnowflakeCredentials,
                [{ database: activeDatabase, schema_name: activeSchema, tables: [...selectedTables] }],
            );
        }

        if (result) {
            setShowConfirm(false);
            setImportWarnings(result.warnings);
            onImportSuccess(result.dataset_ids);
            setTimeout(() => {
                setStep('connect');
                setActiveCreds(null);
                setUsedSourceId(null);
                setTables([]);
                setSelectedTables(new Set());
                setImportWarnings([]);
                onClose();
            }, 1500);
        }
    };

    const handleConnectorTypeChange = (type: ConnectorType) => {
        setConnectorType(type);
        setStep('connect');
        setActiveCreds(null);
        setUsedSourceId(null);
        setTables([]);
        setSelectedTables(new Set());
        setImportWarnings([]);
    };

    if (!isOpen) return null;

    const stepAccent = STEP_ACCENT_CLASS[connectorType];

    return (
        <>
            <div className="fixed inset-0 z-30 bg-black/40 backdrop-blur-sm" onClick={onClose} />

            <div className="fixed left-0 top-0 bottom-0 z-40 w-[420px] bg-zinc-950 border-r border-zinc-800 flex flex-col shadow-2xl animate-in slide-in-from-left duration-200">
                <div className="flex items-center justify-between px-5 py-4 border-b border-zinc-800">
                    <div className="flex items-center gap-2.5">
                        <Database size={16} className="text-blue-400" />
                        <span className="text-sm font-semibold text-white">Connect a Data Source</span>
                    </div>
                    <button onClick={onClose} className="text-zinc-500 hover:text-white transition-colors">
                        <X size={16} />
                    </button>
                </div>

                {step === 'connect' && (
                    <div className="grid grid-cols-2 px-5 pt-4 gap-2">
                        {CONNECTOR_TABS.map(tab => (
                            <button
                                key={tab.id}
                                onClick={() => handleConnectorTypeChange(tab.id)}
                                className={`py-2 rounded-lg text-sm font-medium transition-colors ${connectorType === tab.id ? tab.activeClass : 'bg-zinc-800/50 text-zinc-400 border border-zinc-700/50 hover:text-zinc-300'}`}
                            >
                                {tab.label}
                            </button>
                        ))}
                    </div>
                )}

                <div className="flex items-center gap-0 px-5 pt-4">
                    {(['connect', 'browse', 'import'] as const).map((s, i) => (
                        <React.Fragment key={s}>
                            <div className={`flex items-center gap-1.5 ${step === s || (s === 'import' && showConfirm) ? stepAccent : step === 'browse' && s === 'connect' ? 'text-emerald-400' : 'text-zinc-600'}`}>
                                <span className="text-xs font-medium capitalize">{s}</span>
                            </div>
                            {i < 2 && <span className="text-zinc-700 mx-2 text-xs">&rsaquo;</span>}
                        </React.Fragment>
                    ))}
                </div>

                <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
                    {step === 'connect' && (
                        <>
                            <SavedSourcesList
                                sources={dataSources.sources}
                                onUse={handleUseSource}
                                onDelete={dataSources.deleteSource}
                            />
                            {useSourceError && (
                                <p className="text-xs text-red-400">{useSourceError}</p>
                            )}
                        </>
                    )}

                    {step === 'connect' && connectorType === 'snowflake' && (
                        <SnowflakeForm
                            onConnected={handleSnowflakeConnected}
                            onBrowseSchema={handleSnowflakeBrowseSchema}
                            isLoading={snowflake.isLoading}
                            onTest={snowflake.testConnection}
                            onSaveSource={dataSources.createSource}
                        />
                    )}

                    {step === 'connect' && connectorType === 'sqlite' && (
                        <SQLiteForm
                            onBrowseSchema={handleSQLiteBrowseSchema}
                            isLoading={sqlite.isLoading}
                            onTest={sqlite.testConnection}
                            onIntrospect={sqlite.introspect}
                            onSaveSource={dataSources.createSource}
                        />
                    )}

                    {step === 'connect' && connectorType === 'postgres' && (
                        <PostgresForm
                            onConnected={() => {}}
                            onBrowseSchema={handlePostgresBrowseSchema}
                            isLoading={postgres.isLoading}
                            onTest={postgres.testConnection}
                            onSaveSource={dataSources.createSource}
                        />
                    )}

                    {step === 'connect' && connectorType === 'mysql' && (
                        <MySQLForm
                            onConnected={() => {}}
                            onBrowseSchema={handleMySQLBrowseSchema}
                            isLoading={mysql.isLoading}
                            onTest={mysql.testConnection}
                            onSaveSource={dataSources.createSource}
                        />
                    )}

                    {step === 'browse' && (
                        <div className="space-y-4">
                            <button
                                onClick={() => { setStep('connect'); setUsedSourceId(null); }}
                                className="text-xs text-zinc-500 hover:text-zinc-300 transition-colors flex items-center gap-1"
                            >
                                &larr; Back
                            </button>

                            <SchemaPreview
                                database={activeDatabase}
                                schema={activeSchema}
                                tables={tables}
                                selectedTables={selectedTables}
                                onSelectionChange={setSelectedTables}
                            />

                            {importWarnings.length > 0 && (
                                <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/20 text-xs text-amber-300 space-y-1">
                                    <p className="font-medium">Import completed with warnings:</p>
                                    {importWarnings.map((w, i) => <p key={i}>&bull; {w}</p>)}
                                </div>
                            )}
                        </div>
                    )}
                </div>

                {step === 'browse' && (
                    <div className="px-5 py-4 border-t border-zinc-800">
                        <button
                            onClick={() => setShowConfirm(true)}
                            disabled={selectedTables.size === 0 || isLoading}
                            className={`w-full py-2.5 rounded-lg disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-semibold transition-colors ${IMPORT_BUTTON_CLASS[connectorType]}`}
                        >
                            Import {selectedTables.size > 0 ? `${selectedTables.size} Table${selectedTables.size !== 1 ? 's' : ''}` : 'Tables'} &rarr;
                        </button>
                    </div>
                )}
            </div>

            <ImportConfirmDialog
                isOpen={showConfirm}
                selectedTables={selectedTables}
                tables={tables}
                database={activeDatabase}
                schema={activeSchema}
                isLoading={isLoading}
                onConfirm={handleImport}
                onCancel={() => setShowConfirm(false)}
                connectorType={connectorType}
            />
        </>
    );
}
