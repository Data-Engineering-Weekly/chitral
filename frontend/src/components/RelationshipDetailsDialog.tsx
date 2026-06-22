import { useEffect, useState } from 'react';
import { X, GitBranch, Trash2 } from 'lucide-react';
import type { Edge, Node } from '@xyflow/react';
import toast from 'react-hot-toast';
import { API_BASE } from '../types/api';

interface ColumnPairData {
    source_column: string;
    target_column: string;
    role: string;
}

interface RelationshipDetailsDialogProps {
    isOpen: boolean;
    onClose: () => void;
    onDelete: (edgeId: string) => void;
    edge: Edge | null;
    nodes: Node[];
}

const TYPE_LABELS: Record<string, string> = {
    one_to_one: 'One to One (1:1)',
    one_to_many: 'One to Many (1:N)',
    many_to_many: 'Many to Many (M:N)',
};

export function RelationshipDetailsDialog({
    isOpen,
    onClose,
    onDelete,
    edge,
    nodes,
}: RelationshipDetailsDialogProps) {
    const data = edge?.data as {
        relationshipType?: string;
        columnPairs?: ColumnPairData[];
        correlatedFanout?: boolean;
        conditioningColumn?: string | null;
    } | undefined;

    const [correlatedFanout, setCorrelatedFanout] = useState(false);
    const [conditioningColumn, setConditioningColumn] = useState('');
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        if (isOpen) {
            setCorrelatedFanout(data?.correlatedFanout ?? false);
            setConditioningColumn(data?.conditioningColumn ?? '');
        }
    }, [isOpen, data?.correlatedFanout, data?.conditioningColumn]);

    if (!isOpen || !edge) return null;

    const sourceNode = nodes.find((n) => n.id === edge.source);
    const targetNode = nodes.find((n) => n.id === edge.target);
    const sourceName = (sourceNode?.data as Record<string, unknown>)?.label as string ?? edge.source;
    const targetName = (targetNode?.data as Record<string, unknown>)?.label as string ?? edge.target;
    const sourceColumns = ((sourceNode?.data as Record<string, unknown>)?.columns
        ?? []) as { name: string; type: string; isKey?: boolean }[];

    const relType = data?.relationshipType;
    const columnPairs = data?.columnPairs ?? [];
    const joinKeys = columnPairs.filter((cp) => cp.role === 'join_key');
    const constraints = columnPairs.filter((cp) => cp.role === 'constraint');

    const handleDelete = () => {
        onDelete(edge.id);
        onClose();
    };

    const toggleCorrelatedFanout = async (value: boolean) => {
        setCorrelatedFanout(value);
        setSaving(true);
        try {
            const res = await fetch(`${API_BASE}/relationships/${edge.id}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ correlated_fanout: value }),
            });
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            if (edge.data) {
                (edge.data as Record<string, unknown>).correlatedFanout = value;
            }
            toast.success(value ? 'Correlated fan-out enabled' : 'Correlated fan-out disabled');
        } catch {
            setCorrelatedFanout(!value);
            toast.error('Failed to update relationship');
        } finally {
            setSaving(false);
        }
    };

    const updateConditioningColumn = async (value: string) => {
        const previous = conditioningColumn;
        setConditioningColumn(value);
        setSaving(true);
        try {
            const res = await fetch(`${API_BASE}/relationships/${edge.id}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ conditioning_column: value || null }),
            });
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            if (edge.data) {
                (edge.data as Record<string, unknown>).conditioningColumn = value || null;
            }
            toast.success(value
                ? `Conditioning on ${sourceName}.${value}`
                : 'Cross-table conditioning disabled');
        } catch {
            setConditioningColumn(previous);
            toast.error('Failed to update relationship');
        } finally {
            setSaving(false);
        }
    };

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm">
            <div className="bg-zinc-900 border border-blue-500/20 rounded-xl shadow-2xl w-full max-w-lg">
                {/* Header */}
                <div className="flex items-center justify-between p-6 border-b border-white/10">
                    <div className="flex items-center gap-3">
                        <div className="p-2 rounded-lg bg-blue-500/10 text-blue-400">
                            <GitBranch size={20} />
                        </div>
                        <div>
                            <h2 className="text-xl font-semibold text-white">Relationship Details</h2>
                            <p className="text-sm text-zinc-500">
                                {sourceName} &rarr; {targetName}
                            </p>
                        </div>
                    </div>
                    <button
                        onClick={onClose}
                        className="p-2 hover:bg-white/5 rounded-lg transition-colors text-zinc-400 hover:text-white"
                    >
                        <X size={20} />
                    </button>
                </div>

                {/* Content */}
                <div className="p-6 space-y-5">
                    {/* Type */}
                    <div>
                        <label className="block text-xs font-medium text-zinc-500 uppercase tracking-wider mb-1">
                            Relationship Type
                        </label>
                        <p className="text-sm text-white">
                            {relType ? TYPE_LABELS[relType] ?? relType : 'Not specified'}
                        </p>
                    </div>

                    {/* Join Keys */}
                    {joinKeys.length > 0 && (
                        <div>
                            <label className="block text-xs font-medium text-zinc-500 uppercase tracking-wider mb-2">
                                Join Keys
                            </label>
                            <div className="space-y-1.5">
                                {joinKeys.map((jk, i) => (
                                    <div key={i} className="flex items-center gap-2 text-sm">
                                        <span className="px-2 py-0.5 bg-blue-500/10 text-blue-400 rounded font-mono text-xs">
                                            {sourceName}.{jk.source_column}
                                        </span>
                                        <span className="text-zinc-600">&rarr;</span>
                                        <span className="px-2 py-0.5 bg-purple-500/10 text-purple-400 rounded font-mono text-xs">
                                            {targetName}.{jk.target_column}
                                        </span>
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}

                    {/* Constraints */}
                    {constraints.length > 0 && (
                        <div>
                            <label className="block text-xs font-medium text-zinc-500 uppercase tracking-wider mb-2">
                                Constraints
                            </label>
                            <div className="space-y-1.5">
                                {constraints.map((c, i) => (
                                    <div key={i} className="flex items-center gap-2 text-sm">
                                        <span className="w-1.5 h-1.5 rounded-full bg-purple-400 shrink-0" />
                                        <span className="px-2 py-0.5 bg-white/5 text-zinc-300 rounded font-mono text-xs">
                                            {sourceName}.{c.source_column}
                                        </span>
                                        <span className="text-zinc-600">=</span>
                                        <span className="px-2 py-0.5 bg-white/5 text-zinc-300 rounded font-mono text-xs">
                                            {targetName}.{c.target_column}
                                        </span>
                                    </div>
                                ))}
                            </div>
                            <p className="mt-2 text-xs text-zinc-500">
                                These columns must co-match on joined rows during synthesis.
                            </p>
                        </div>
                    )}

                    {/* Correlated fan-out toggle */}
                    <div>
                        <label className="block text-xs font-medium text-zinc-500 uppercase tracking-wider mb-2">
                            Synthesis
                        </label>
                        <label
                            className="flex items-start gap-2.5 cursor-pointer"
                            data-testid="details-correlated-fanout"
                        >
                            <input
                                type="checkbox"
                                checked={correlatedFanout}
                                disabled={saving}
                                onChange={(e) => toggleCorrelatedFanout(e.target.checked)}
                                className="mt-0.5 w-4 h-4 rounded border-white/10 bg-white/5 accent-purple-500"
                            />
                            <span>
                                <span className="block text-sm text-zinc-300">
                                    Correlate fan-out with sibling relationships
                                </span>
                                <span className="block text-xs text-zinc-500 mt-0.5">
                                    Hot parents stay hot across all child tables that opt in
                                    (profile engine).
                                </span>
                            </span>
                        </label>

                        <div className="mt-4">
                            <span className="block text-sm text-zinc-300 mb-1">
                                Condition child columns on parent attribute
                            </span>
                            <span className="block text-xs text-zinc-500 mb-2">
                                Each {targetName} row inherits the value distributions of its
                                parent&apos;s group (top 20 values; rarer fall back to overall).
                            </span>
                            <select
                                data-testid="details-conditioning-column"
                                value={conditioningColumn}
                                disabled={saving}
                                onChange={(e) => updateConditioningColumn(e.target.value)}
                                className="w-full px-3 py-2 bg-white/5 border border-white/10 rounded-lg text-white text-sm focus:outline-none focus:ring-2 focus:ring-purple-500/50 appearance-none cursor-pointer disabled:opacity-50"
                            >
                                <option value="" className="bg-zinc-900">None</option>
                                {sourceColumns.filter((c) => !c.isKey).map((c) => (
                                    <option key={c.name} value={c.name} className="bg-zinc-900">
                                        {sourceName}.{c.name} ({c.type})
                                    </option>
                                ))}
                                {conditioningColumn
                                    && !sourceColumns.some((c) => c.name === conditioningColumn) && (
                                    <option value={conditioningColumn} className="bg-zinc-900">
                                        {sourceName}.{conditioningColumn}
                                    </option>
                                )}
                            </select>
                        </div>
                    </div>

                    {/* No metadata */}
                    {joinKeys.length === 0 && constraints.length === 0 && (
                        <p className="text-sm text-zinc-500 italic">
                            No column mapping details configured for this relationship.
                        </p>
                    )}
                </div>

                {/* Footer */}
                <div className="flex justify-between p-6 border-t border-white/10">
                    <button
                        onClick={handleDelete}
                        className="flex items-center gap-2 px-4 py-2 rounded-lg text-red-400 hover:bg-red-500/10 transition-colors text-sm"
                    >
                        <Trash2 size={14} />
                        Delete Relationship
                    </button>
                    <button
                        onClick={onClose}
                        className="px-4 py-2 rounded-lg bg-white/5 hover:bg-white/10 text-white transition-colors text-sm"
                    >
                        Close
                    </button>
                </div>
            </div>
        </div>
    );
}
