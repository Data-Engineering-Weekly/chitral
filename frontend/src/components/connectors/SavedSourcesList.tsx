import { useState } from 'react';
import { Database, HardDrive, Leaf, Server, Snowflake, Trash2 } from 'lucide-react';
import type { ConnectorType, DataSourceResponse } from '../../types/api';

function SourceIcon({ type }: { type: ConnectorType }) {
    switch (type) {
        case 'sqlite':
            return <HardDrive size={14} className="text-emerald-400 shrink-0" />;
        case 'postgres':
            return <Database size={14} className="text-sky-400 shrink-0" />;
        case 'mysql':
            return <Server size={14} className="text-orange-400 shrink-0" />;
        case 'mongodb':
            return <Leaf size={14} className="text-green-400 shrink-0" />;
        default:
            return <Snowflake size={14} className="text-[#29B5E8] shrink-0" />;
    }
}

interface SavedSourcesListProps {
    sources: DataSourceResponse[];
    onUse: (source: DataSourceResponse) => void;
    onDelete: (id: string) => Promise<boolean>;
}

/** Saved data sources at the top of the Connect step: reuse or remove. */
export function SavedSourcesList({ sources, onUse, onDelete }: SavedSourcesListProps) {
    const [confirmingId, setConfirmingId] = useState<string | null>(null);

    if (sources.length === 0) return null;

    return (
        <div className="space-y-2" data-testid="saved-sources-list">
            <p className="text-xs font-medium text-zinc-400">Saved sources</p>
            <div className="rounded-lg border border-zinc-800 divide-y divide-zinc-800">
                {sources.map(source => (
                    <div
                        key={source.id}
                        data-testid={`saved-source-${source.name}`}
                        className="flex items-center gap-3 px-3 py-2.5"
                    >
                        <SourceIcon type={source.connector_type} />
                        <div className="flex-1 min-w-0">
                            <p className="text-sm text-white truncate flex items-center gap-1.5">
                                {source.name}
                                <span className={`px-1.5 py-0.5 rounded text-[9px] uppercase tracking-wide ${source.role === 'sink' ? 'bg-emerald-500/10 text-emerald-300' : 'bg-purple-500/10 text-purple-300'}`}>
                                    {source.role}
                                </span>
                            </p>
                            <p className="text-[11px] text-zinc-500 truncate font-mono">
                                {source.config_summary} · {source.database}.{source.schema_name}
                            </p>
                        </div>
                        {confirmingId === source.id ? (
                            <div className="flex items-center gap-1.5 shrink-0">
                                <button
                                    onClick={async () => {
                                        await onDelete(source.id);
                                        setConfirmingId(null);
                                    }}
                                    className="text-xs text-red-400 hover:text-red-300 px-2 py-1 rounded bg-red-500/10"
                                >
                                    Confirm
                                </button>
                                <button
                                    onClick={() => setConfirmingId(null)}
                                    className="text-xs text-zinc-500 hover:text-zinc-300 px-1.5 py-1"
                                >
                                    Cancel
                                </button>
                            </div>
                        ) : (
                            <div className="flex items-center gap-1.5 shrink-0">
                                {source.role === 'source' && (
                                <button
                                    data-testid={`saved-source-use-${source.name}`}
                                    onClick={() => onUse(source)}
                                    className="text-xs text-purple-300 hover:text-purple-200 px-2.5 py-1 rounded-lg bg-purple-500/10 border border-purple-500/20 transition-colors"
                                >
                                    Use
                                </button>
                                )}
                                <button
                                    data-testid={`saved-source-delete-${source.name}`}
                                    onClick={() => setConfirmingId(source.id)}
                                    title="Delete data source"
                                    className="p-1.5 text-zinc-600 hover:text-red-400 rounded transition-colors"
                                >
                                    <Trash2 size={13} />
                                </button>
                            </div>
                        )}
                    </div>
                ))}
            </div>
        </div>
    );
}
