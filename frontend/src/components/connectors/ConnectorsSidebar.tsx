import React, { useState } from 'react';
import { X, Database } from 'lucide-react';
import { SnowflakeForm } from './SnowflakeForm';
import { SchemaPreview } from './SchemaPreview';
import { ImportConfirmDialog } from './ImportConfirmDialog';
import {
    useSnowflakeIntrospect,
    type SnowflakeCredentials,
    type TableInfo,
} from '../../hooks/useSnowflakeIntrospect';

type Step = 'connect' | 'browse' | 'confirm';

interface ConnectorsSidebarProps {
    isOpen: boolean;
    onClose: () => void;
    onImportSuccess: (datasetIds: string[]) => void;
}

export function ConnectorsSidebar({ isOpen, onClose, onImportSuccess }: ConnectorsSidebarProps) {
    const [step, setStep] = useState<Step>('connect');
    const [activeCreds, setActiveCreds] = useState<SnowflakeCredentials | null>(null);
    const [activeDatabase, setActiveDatabase] = useState('');
    const [activeSchema, setActiveSchema] = useState('');
    const [tables, setTables] = useState<TableInfo[]>([]);
    const [selectedTables, setSelectedTables] = useState<Set<string>>(new Set());
    const [showConfirm, setShowConfirm] = useState(false);
    const [importWarnings, setImportWarnings] = useState<string[]>([]);

    const { testConnection, introspect, importTables, isLoading } = useSnowflakeIntrospect();

    const handleConnected = (creds: SnowflakeCredentials) => {
        setActiveCreds(creds);
    };

    const handleBrowseSchema = async (creds: SnowflakeCredentials, database: string, schema: string) => {
        setActiveCreds(creds);
        setActiveDatabase(database);
        setActiveSchema(schema);
        const result = await introspect(creds, database, schema);
        setTables(result);
        setSelectedTables(new Set());
        setStep('browse');
    };

    const handleImport = async () => {
        if (!activeCreds || selectedTables.size === 0) return;
        const result = await importTables(
            activeCreds,
            [{ database: activeDatabase, schema_name: activeSchema, tables: [...selectedTables] }]
        );
        if (result) {
            setShowConfirm(false);
            setImportWarnings(result.warnings);
            onImportSuccess(result.dataset_ids);
            // Reset state for next use
            setTimeout(() => {
                setStep('connect');
                setActiveCreds(null);
                setTables([]);
                setSelectedTables(new Set());
                setImportWarnings([]);
                onClose();
            }, 1500);
        }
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

                {/* Step indicator */}
                <div className="flex items-center gap-0 px-5 pt-4">
                    {(['connect', 'browse', 'import'] as const).map((s, i) => (
                        <React.Fragment key={s}>
                            <div className={`flex items-center gap-1.5 ${step === s || (s === 'import' && showConfirm) ? 'text-blue-400' : step === 'browse' && s === 'connect' ? 'text-emerald-400' : 'text-zinc-600'}`}>
                                <span className="text-xs font-medium capitalize">{s}</span>
                            </div>
                            {i < 2 && <span className="text-zinc-700 mx-2 text-xs">›</span>}
                        </React.Fragment>
                    ))}
                </div>

                {/* Content */}
                <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
                    {step === 'connect' && (
                        <SnowflakeForm
                            onConnected={handleConnected}
                            onBrowseSchema={handleBrowseSchema}
                            isLoading={isLoading}
                            onTest={testConnection}
                        />
                    )}

                    {step === 'browse' && (
                        <div className="space-y-4">
                            <button
                                onClick={() => setStep('connect')}
                                className="text-xs text-zinc-500 hover:text-zinc-300 transition-colors flex items-center gap-1"
                            >
                                ← Back to credentials
                            </button>

                            <SchemaPreview
                                database={activeDatabase}
                                schema={activeSchema}
                                tables={tables}
                                selectedTables={selectedTables}
                                onSelectionChange={setSelectedTables}
                            />

                            {/* Import warnings from previous run */}
                            {importWarnings.length > 0 && (
                                <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/20 text-xs text-amber-300 space-y-1">
                                    <p className="font-medium">Import completed with warnings:</p>
                                    {importWarnings.map((w, i) => <p key={i}>• {w}</p>)}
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
                            className="w-full py-2.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-semibold transition-colors"
                        >
                            Import {selectedTables.size > 0 ? `${selectedTables.size} Table${selectedTables.size !== 1 ? 's' : ''}` : 'Tables'} →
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
            />
        </>
    );
}
