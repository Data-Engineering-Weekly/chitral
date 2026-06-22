import React, { useState } from 'react';
import { X, Database } from 'lucide-react';
import { SnowflakeForm } from './SnowflakeForm';
import { SQLiteForm } from './SQLiteForm';
import { SchemaPreview } from './SchemaPreview';
import { ImportConfirmDialog } from './ImportConfirmDialog';
import { SavedSourcesList } from './SavedSourcesList';
import {
    useSnowflakeIntrospect,
    useSQLiteIntrospect,
    type SnowflakeCredentials,
    type SQLiteCredentials,
    type TableInfo,
} from '../../hooks/useSnowflakeIntrospect';
import { useDataSources } from '../../hooks/useDataSources';
import type { DataSourceResponse } from '../../types/api';

type ConnectorType = 'snowflake' | 'sqlite';
type Step = 'connect' | 'browse' | 'confirm';

interface ConnectorsSidebarProps {
    isOpen: boolean;
    onClose: () => void;
    onImportSuccess: (datasetIds: string[]) => void;
}

export function ConnectorsSidebar({ isOpen, onClose, onImportSuccess }: ConnectorsSidebarProps) {
    const [connectorType, setConnectorType] = useState<ConnectorType>('sqlite');
    const [step, setStep] = useState<Step>('connect');
    const [activeCreds, setActiveCreds] = useState<SnowflakeCredentials | SQLiteCredentials | null>(null);
    const [activeDatabase, setActiveDatabase] = useState('');
    const [activeSchema, setActiveSchema] = useState('');
    const [tables, setTables] = useState<TableInfo[]>([]);
    const [selectedTables, setSelectedTables] = useState<Set<string>>(new Set());
    const [showConfirm, setShowConfirm] = useState(false);
    const [importWarnings, setImportWarnings] = useState<string[]>([]);
    // when browsing via a saved source, import runs server-side by id
    const [usedSourceId, setUsedSourceId] = useState<string | null>(null);
    const [useSourceError, setUseSourceError] = useState<string | null>(null);

    const snowflake = useSnowflakeIntrospect();
    const sqlite = useSQLiteIntrospect();
    const dataSources = useDataSources(isOpen);

    const isLoading = snowflake.isLoading || sqlite.isLoading;

    // Snowflake flow
    const handleSnowflakeConnected = (creds: SnowflakeCredentials) => {
        setActiveCreds(creds);
    };

    const handleSnowflakeBrowseSchema = async (creds: SnowflakeCredentials, database: string, schema: string) => {
        setActiveCreds(creds);
        setActiveDatabase(database);
        setActiveSchema(schema);
        const result = await snowflake.introspect(creds, database, schema);
        setTables(result);
        setSelectedTables(new Set());
        setStep('browse');
    };

    // SQLite flow
    const handleSQLiteBrowseSchema = async (_creds: SQLiteCredentials, database: string, schema: string, introspectedTables: TableInfo[]) => {
        setActiveCreds(_creds);
        setActiveDatabase(database);
        setActiveSchema(schema);
        setTables(introspectedTables);
        setSelectedTables(new Set());
        setStep('browse');
    };

    // Saved data source flow — credentials stay server-side
    const handleUseSource = async (source: DataSourceResponse) => {
        setUseSourceError(null);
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

    return (
        <>
            {/* Backdrop */}
            <div className="fixed inset-0 z-30 bg-black/40 backdrop-blur-sm" onClick={onClose} />

            {/* Slide-in panel */}
            <div className="fixed left-0 top-0 bottom-0 z-40 w-[420px] bg-zinc-950 border-r border-zinc-800 flex flex-col shadow-2xl animate-in slide-in-from-left duration-200">
                {/* Header */}
                <div className="flex items-center justify-between px-5 py-4 border-b border-zinc-800">
                    <div className="flex items-center gap-2.5">
                        <Database size={16} className="text-blue-400" />
                        <span className="text-sm font-semibold text-white">Connect a Data Source</span>
                    </div>
                    <button onClick={onClose} className="text-zinc-500 hover:text-white transition-colors">
                        <X size={16} />
                    </button>
                </div>

                {/* Connector type tabs */}
                {step === 'connect' && (
                    <div className="flex px-5 pt-4 gap-2">
                        <button
                            onClick={() => handleConnectorTypeChange('snowflake')}
                            className={`flex-1 py-2 rounded-lg text-sm font-medium transition-colors ${connectorType === 'snowflake' ? 'bg-[#29B5E8]/15 text-[#29B5E8] border border-[#29B5E8]/30' : 'bg-zinc-800/50 text-zinc-400 border border-zinc-700/50 hover:text-zinc-300'}`}
                        >
                            Snowflake
                        </button>
                        <button
                            onClick={() => handleConnectorTypeChange('sqlite')}
                            className={`flex-1 py-2 rounded-lg text-sm font-medium transition-colors ${connectorType === 'sqlite' ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30' : 'bg-zinc-800/50 text-zinc-400 border border-zinc-700/50 hover:text-zinc-300'}`}
                        >
                            SQLite
                        </button>
                    </div>
                )}

                {/* Step indicator */}
                <div className="flex items-center gap-0 px-5 pt-4">
                    {(['connect', 'browse', 'import'] as const).map((s, i) => (
                        <React.Fragment key={s}>
                            <div className={`flex items-center gap-1.5 ${step === s || (s === 'import' && showConfirm) ? (connectorType === 'sqlite' ? 'text-emerald-400' : 'text-blue-400') : step === 'browse' && s === 'connect' ? 'text-emerald-400' : 'text-zinc-600'}`}>
                                <span className="text-xs font-medium capitalize">{s}</span>
                            </div>
                            {i < 2 && <span className="text-zinc-700 mx-2 text-xs">&rsaquo;</span>}
                        </React.Fragment>
                    ))}
                </div>

                {/* Content */}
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

                {/* Footer */}
                {step === 'browse' && (
                    <div className="px-5 py-4 border-t border-zinc-800">
                        <button
                            onClick={() => setShowConfirm(true)}
                            disabled={selectedTables.size === 0 || isLoading}
                            className={`w-full py-2.5 rounded-lg disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-semibold transition-colors ${connectorType === 'sqlite' ? 'bg-emerald-600 hover:bg-emerald-500' : 'bg-blue-600 hover:bg-blue-500'}`}
                        >
                            Import {selectedTables.size > 0 ? `${selectedTables.size} Table${selectedTables.size !== 1 ? 's' : ''}` : 'Tables'} &rarr;
                        </button>
                    </div>
                )}
            </div>

            {/* Confirm dialog */}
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
