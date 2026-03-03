import { useState } from 'react';
import { ChevronDown, ChevronRight, Table2 } from 'lucide-react';
import type { TableInfo } from '../../hooks/useSnowflakeIntrospect';

function formatRowCount(n: number | null): string {
    if (n === null) return '—';
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
    if (n >= 1_000) return `${(n / 1_000).toFixed(0)}K`;
    return n.toString();
}

interface SchemaPreviewProps {
    database: string;
    schema: string;
    tables: TableInfo[];
    selectedTables: Set<string>;
    onSelectionChange: (selected: Set<string>) => void;
}

export function SchemaPreview({ database, schema, tables, selectedTables, onSelectionChange }: SchemaPreviewProps) {
    const [expanded, setExpanded] = useState(true);

    const allSelected = tables.length > 0 && tables.every(t => selectedTables.has(t.name));

    const toggleAll = () => {
        if (allSelected) {
            const next = new Set(selectedTables);
            tables.forEach(t => next.delete(t.name));
            onSelectionChange(next);
        } else {
            const next = new Set(selectedTables);
            tables.forEach(t => next.add(t.name));
            onSelectionChange(next);
        }
    };

    const toggleTable = (name: string) => {
        const next = new Set(selectedTables);
        if (next.has(name)) next.delete(name);
        else next.add(name);
        onSelectionChange(next);
    };

    if (tables.length === 0) {
        return (
            <div className="text-center py-8 text-zinc-500 text-sm">
                No tables found in {database}.{schema}
            </div>
        );
    }

    return (
        <div className="space-y-2">
            {/* Header row */}
            <div className="flex items-center justify-between">
                <button
                    onClick={() => setExpanded(e => !e)}
                    className="flex items-center gap-2 text-sm font-medium text-zinc-300 hover:text-white transition-colors"
                >
                    {expanded ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    <span className="font-mono text-[#29B5E8]">{database}</span>
                    <span className="text-zinc-500">›</span>
                    <span className="font-mono text-zinc-300">{schema}</span>
                </button>
                <button
                    onClick={toggleAll}
                    className="text-xs text-blue-400 hover:text-blue-300 transition-colors"
                >
                    {allSelected ? 'Deselect All' : 'Select All'}
                </button>
            </div>

            {expanded && (
                <div className="space-y-0.5 ml-4">
                    {tables.map(table => (
                        <label
                            key={table.name}
                            className="flex items-center gap-3 px-3 py-2 rounded-lg hover:bg-zinc-800 cursor-pointer group transition-colors"
                        >
                            <input
                                type="checkbox"
                                checked={selectedTables.has(table.name)}
                                onChange={() => toggleTable(table.name)}
                                className="w-3.5 h-3.5 rounded border-zinc-600 bg-zinc-800 accent-blue-500"
                            />
                            <Table2 size={13} className="text-zinc-500 group-hover:text-zinc-400 shrink-0" />
                            <span className="flex-1 text-sm text-zinc-300 group-hover:text-white font-mono transition-colors">{table.name}</span>
                            <span className="text-xs text-zinc-500 tabular-nums">{formatRowCount(table.row_count)}</span>
                        </label>
                    ))}
                </div>
            )}

            <div className="pt-2 border-t border-zinc-800 text-xs text-zinc-500">
                {selectedTables.size} of {tables.length} table{tables.length !== 1 ? 's' : ''} selected
            </div>
        </div>
    );
}
