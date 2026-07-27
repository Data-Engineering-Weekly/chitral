import { Loader2 } from 'lucide-react';
import type { TableInfo } from '../../hooks/useSnowflakeIntrospect';
import type { ConnectorType } from '../../types/api';

interface ImportConfirmDialogProps {
    isOpen: boolean;
    selectedTables: Set<string>;
    tables: TableInfo[];
    database: string;
    schema: string;
    isLoading: boolean;
    onConfirm: () => void;
    onCancel: () => void;
    connectorType?: ConnectorType;
}

const INFO_NOTE: Record<ConnectorType, { className: string; text: string }> = {
    snowflake: {
        className: 'bg-blue-500/10 border border-blue-500/20 text-blue-300',
        text: 'Relationships will be inferred from the last 30 days of query history (JOIN patterns).',
    },
    sqlite: {
        className: 'bg-emerald-500/10 border border-emerald-500/20 text-emerald-300',
        text: 'Tables will be imported from the local SQLite database. Column types are inferred from schema metadata.',
    },
    postgres: {
        className: 'bg-sky-500/10 border border-sky-500/20 text-sky-300',
        text: 'Relationships will be inferred from declared foreign key constraints in PostgreSQL.',
    },
    mysql: {
        className: 'bg-orange-500/10 border border-orange-500/20 text-orange-300',
        text: 'Relationships will be inferred from declared foreign key constraints in MySQL.',
    },
    mongodb: {
        className: 'bg-green-500/10 border border-green-500/20 text-green-300',
        text: 'Collections will be imported as datasets. Field types are inferred from sampled documents. No relationships — MongoDB has no foreign keys.',
    },
};

const CONFIRM_BUTTON: Record<ConnectorType, string> = {
    snowflake: 'bg-blue-600 hover:bg-blue-500',
    sqlite: 'bg-emerald-600 hover:bg-emerald-500',
    postgres: 'bg-sky-600 hover:bg-sky-500',
    mysql: 'bg-orange-600 hover:bg-orange-500',
    mongodb: 'bg-green-600 hover:bg-green-500',
};

export function ImportConfirmDialog({
    isOpen,
    selectedTables,
    tables,
    database,
    schema,
    isLoading,
    onConfirm,
    onCancel,
    connectorType = 'snowflake',
}: ImportConfirmDialogProps) {
    if (!isOpen) return null;

    const selected = tables.filter(t => selectedTables.has(t.name));
    const note = INFO_NOTE[connectorType];

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={onCancel} />
            <div className="relative bg-zinc-900 border border-zinc-700 rounded-2xl shadow-2xl w-full max-w-md p-6 space-y-5">
                <div>
                    <h3 className="text-base font-semibold text-white">Confirm Import</h3>
                    <p className="text-sm text-zinc-400 mt-1">
                        The following {selected.length} table{selected.length !== 1 ? 's' : ''} will be imported as Dataset nodes.
                    </p>
                </div>

                <div className="rounded-lg border border-zinc-800 divide-y divide-zinc-800 max-h-48 overflow-y-auto">
                    {selected.map(table => (
                        <div key={table.name} className="flex items-center justify-between px-3 py-2">
                            <span className="text-sm font-mono text-zinc-300">{table.name}</span>
                            <span className="text-xs text-zinc-500">{database}.{schema}</span>
                        </div>
                    ))}
                </div>

                <div className={`p-3 rounded-lg text-xs ${note.className}`}>
                    {note.text}
                </div>

                <div className="flex gap-3 pt-1">
                    <button
                        onClick={onCancel}
                        disabled={isLoading}
                        className="flex-1 py-2.5 rounded-lg border border-zinc-700 text-zinc-300 hover:bg-zinc-800 text-sm font-medium transition-colors disabled:opacity-40"
                    >
                        Cancel
                    </button>
                    <button
                        onClick={onConfirm}
                        disabled={isLoading || selected.length === 0}
                        className={`flex-1 py-2.5 rounded-lg disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors flex items-center justify-center gap-2 ${CONFIRM_BUTTON[connectorType]}`}
                    >
                        {isLoading ? <Loader2 size={14} className="animate-spin" /> : null}
                        Import to Canvas
                    </button>
                </div>
            </div>
        </div>
    );
}
