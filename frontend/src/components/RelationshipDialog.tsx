import { useState, useCallback } from 'react';
import { X, GitBranch, Plus, Trash2, ArrowLeftRight } from 'lucide-react';
import type { Node, Connection } from '@xyflow/react';

export interface ColumnPair {
    sourceColumn: string;
    targetColumn: string;
    role: 'join_key' | 'constraint';
}

interface RelationshipDialogProps {
    isOpen: boolean;
    onClose: () => void;
    onConfirm: (
        connection: Connection,
        relationshipType: string,
        columnPairs: ColumnPair[],
        correlatedFanout: boolean,
        conditioningColumn: string | null,
    ) => void;
    pendingConnection: Connection | null;
    nodes: Node[];
}

const RELATIONSHIP_TYPES = [
    { value: 'one_to_many', label: 'One to Many (1:N)' },
    { value: 'one_to_one', label: 'One to One (1:1)' },
    { value: 'many_to_many', label: 'Many to Many (M:N)' },
] as const;

const ROLE_OPTIONS = [
    { value: 'join_key', label: 'Join Key' },
    { value: 'constraint', label: 'Constraint' },
] as const;

type ColMeta = { name: string; type: string; isKey?: boolean };

export function RelationshipDialog({
    isOpen,
    onClose,
    onConfirm,
    pendingConnection,
    nodes,
}: RelationshipDialogProps) {
    const [relationshipType, setRelationshipType] = useState<string>('one_to_many');
    const [swapped, setSwapped] = useState(false);
    const [correlatedFanout, setCorrelatedFanout] = useState(false);
    const [conditioningColumn, setConditioningColumn] = useState<string>('');
    const [columnPairs, setColumnPairs] = useState<ColumnPair[]>([
        { sourceColumn: '', targetColumn: '', role: 'join_key' },
    ]);

    const resetState = useCallback(() => {
        setRelationshipType('one_to_many');
        setSwapped(false);
        setCorrelatedFanout(false);
        setConditioningColumn('');
        setColumnPairs([{ sourceColumn: '', targetColumn: '', role: 'join_key' }]);
    }, []);

    if (!isOpen || !pendingConnection) return null;

    const nodeA = nodes.find((n) => n.id === pendingConnection.source);
    const nodeB = nodes.find((n) => n.id === pendingConnection.target);

    if (!nodeA || !nodeB) return null;

    const sourceNode = swapped ? nodeB : nodeA;
    const targetNode = swapped ? nodeA : nodeB;

    const sourceColumns: ColMeta[] =
        (sourceNode.data as Record<string, unknown>).columns as ColMeta[] || [];
    const targetColumns: ColMeta[] =
        (targetNode.data as Record<string, unknown>).columns as ColMeta[] || [];

    const sourceName = (sourceNode.data as Record<string, unknown>).label as string;
    const targetName = (targetNode.data as Record<string, unknown>).label as string;

    const hasJoinKey = columnPairs.some(
        (cp) => cp.role === 'join_key' && cp.sourceColumn && cp.targetColumn
    );
    const allPairsFilled = columnPairs.every(
        (cp) => cp.sourceColumn && cp.targetColumn
    );
    const isValid = hasJoinKey && allPairsFilled;

    const updatePair = (index: number, field: keyof ColumnPair, value: string) => {
        setColumnPairs((prev) =>
            prev.map((cp, i) => (i === index ? { ...cp, [field]: value } : cp))
        );
    };

    const addPair = () => {
        setColumnPairs((prev) => [
            ...prev,
            { sourceColumn: '', targetColumn: '', role: 'constraint' },
        ]);
    };

    const removePair = (index: number) => {
        setColumnPairs((prev) => prev.filter((_, i) => i !== index));
    };

    const handleSwap = () => {
        setSwapped((prev) => !prev);
        setConditioningColumn(''); // parent side changed — selection no longer valid
        setColumnPairs((prev) =>
            prev.map((cp) => ({
                sourceColumn: cp.targetColumn,
                targetColumn: cp.sourceColumn,
                role: cp.role,
            }))
        );
    };

    const handleConfirm = () => {
        if (!isValid) return;
        const effectiveConnection: Connection = swapped
            ? { source: pendingConnection.target, target: pendingConnection.source, sourceHandle: null, targetHandle: null }
            : pendingConnection;
        onConfirm(
            effectiveConnection, relationshipType, columnPairs,
            correlatedFanout, conditioningColumn || null,
        );
        resetState();
    };

    const handleClose = () => {
        resetState();
        onClose();
    };

    const joinKeyPair = columnPairs.find((cp) => cp.role === 'join_key' && cp.sourceColumn && cp.targetColumn);
    const constraintPairs = columnPairs.filter((cp) => cp.role === 'constraint' && cp.sourceColumn && cp.targetColumn);

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm">
            <div className="bg-zinc-900 border border-blue-500/20 rounded-xl shadow-2xl w-full max-w-2xl max-h-[90vh] flex flex-col">
                {/* Header */}
                <div className="flex items-center justify-between p-6 border-b border-white/10 shrink-0">
                    <div className="flex items-center gap-3">
                        <div className="p-2 rounded-lg bg-blue-500/10 text-blue-400">
                            <GitBranch size={20} />
                        </div>
                        <div>
                            <h2 className="text-xl font-semibold text-white">Configure Relationship</h2>
                            <p className="text-sm text-zinc-500">Define join columns and constraints between tables</p>
                        </div>
                    </div>
                    <button
                        onClick={handleClose}
                        className="p-2 hover:bg-white/5 rounded-lg transition-colors text-zinc-400 hover:text-white"
                    >
                        <X size={20} />
                    </button>
                </div>

                {/* Content */}
                <div className="p-6 space-y-5 overflow-y-auto">
                    {/* Tables with swap control */}
                    <div className="flex items-center gap-3 text-sm text-zinc-300">
                        <span className="px-2 py-1 bg-blue-500/10 text-blue-400 rounded font-mono">{sourceName}</span>
                        <button
                            onClick={handleSwap}
                            title="Swap source and target"
                            className="p-1.5 rounded-lg hover:bg-white/10 text-zinc-500 hover:text-white transition-colors"
                        >
                            <ArrowLeftRight size={14} />
                        </button>
                        <span className="px-2 py-1 bg-purple-500/10 text-purple-400 rounded font-mono">{targetName}</span>
                    </div>

                    {/* Relationship type */}
                    <div>
                        <label className="block text-sm font-medium text-zinc-300 mb-2">
                            Relationship Type
                        </label>
                        <select
                            data-testid="relationship-type-select"
                            value={relationshipType}
                            onChange={(e) => setRelationshipType(e.target.value)}
                            className="w-full px-4 py-2.5 bg-white/5 border border-white/10 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-blue-500/50 appearance-none cursor-pointer"
                        >
                            {RELATIONSHIP_TYPES.map((rt) => (
                                <option key={rt.value} value={rt.value} className="bg-zinc-900">
                                    {rt.label}
                                </option>
                            ))}
                        </select>
                    </div>

                    {/* Column pairs table */}
                    <div>
                        <div className="flex items-center justify-between mb-3">
                            <label className="text-sm font-medium text-zinc-300">
                                Column Mappings
                            </label>
                            <button
                                onClick={addPair}
                                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-blue-400 hover:bg-blue-500/10 rounded-lg transition-colors"
                            >
                                <Plus size={14} />
                                Add Column Pair
                            </button>
                        </div>

                        <div className="space-y-3">
                            {/* Header row */}
                            <div className="grid grid-cols-[1fr_1fr_140px_36px] gap-2 text-xs font-medium text-zinc-500 px-1">
                                <span>Source ({sourceName})</span>
                                <span>Target ({targetName})</span>
                                <span>Role</span>
                                <span />
                            </div>

                            {columnPairs.map((pair, index) => (
                                <div
                                    key={index}
                                    className="grid grid-cols-[1fr_1fr_140px_36px] gap-2 items-center"
                                >
                                    <select
                                        data-testid={`relationship-source-column-${index}`}
                                        value={pair.sourceColumn}
                                        onChange={(e) => updatePair(index, 'sourceColumn', e.target.value)}
                                        className="px-3 py-2 bg-white/5 border border-white/10 rounded-lg text-white text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/50 appearance-none cursor-pointer"
                                    >
                                        <option value="" className="bg-zinc-900">Select column...</option>
                                        {sourceColumns.map((col) => (
                                            <option key={col.name} value={col.name} className="bg-zinc-900">
                                                {col.name} ({col.type}){col.isKey ? ' PK' : ''}
                                            </option>
                                        ))}
                                    </select>

                                    <select
                                        data-testid={`relationship-target-column-${index}`}
                                        value={pair.targetColumn}
                                        onChange={(e) => updatePair(index, 'targetColumn', e.target.value)}
                                        className="px-3 py-2 bg-white/5 border border-white/10 rounded-lg text-white text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/50 appearance-none cursor-pointer"
                                    >
                                        <option value="" className="bg-zinc-900">Select column...</option>
                                        {targetColumns.map((col) => (
                                            <option key={col.name} value={col.name} className="bg-zinc-900">
                                                {col.name} ({col.type}){col.isKey ? ' PK' : ''}
                                            </option>
                                        ))}
                                    </select>

                                    <select
                                        data-testid={`relationship-role-${index}`}
                                        value={pair.role}
                                        onChange={(e) => updatePair(index, 'role', e.target.value)}
                                        className="px-3 py-2 bg-white/5 border border-white/10 rounded-lg text-white text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/50 appearance-none cursor-pointer"
                                    >
                                        {ROLE_OPTIONS.map((ro) => (
                                            <option key={ro.value} value={ro.value} className="bg-zinc-900">
                                                {ro.label}
                                            </option>
                                        ))}
                                    </select>

                                    <button
                                        onClick={() => removePair(index)}
                                        disabled={columnPairs.length <= 1}
                                        className="p-2 text-zinc-500 hover:text-red-400 rounded-lg transition-colors disabled:opacity-30 disabled:cursor-not-allowed"
                                    >
                                        <Trash2 size={14} />
                                    </button>
                                </div>
                            ))}
                        </div>
                    </div>

                    {/* Info box */}
                    {isValid && (
                        <div className="p-3 bg-blue-500/5 border border-blue-500/10 rounded-lg text-xs text-zinc-400 space-y-1">
                            {joinKeyPair && (
                                <p>
                                    Synthesis will ensure{' '}
                                    <span className="text-blue-400 font-mono">{targetName}.{joinKeyPair.targetColumn}</span>{' '}
                                    only contains values from{' '}
                                    <span className="text-blue-400 font-mono">{sourceName}.{joinKeyPair.sourceColumn}</span>.
                                </p>
                            )}
                            {constraintPairs.map((cp, i) => (
                                <p key={i}>
                                    Constraint:{' '}
                                    <span className="text-purple-400 font-mono">{targetName}.{cp.targetColumn}</span>{' '}
                                    will co-match{' '}
                                    <span className="text-purple-400 font-mono">{sourceName}.{cp.sourceColumn}</span>{' '}
                                    on joined rows.
                                </p>
                            ))}
                        </div>
                    )}

                    {!hasJoinKey && columnPairs.some((cp) => cp.sourceColumn || cp.targetColumn) && (
                        <p className="text-xs text-amber-400/80">
                            At least one column pair must have the &quot;Join Key&quot; role.
                        </p>
                    )}

                    {/* Cross-table conditioning (profile engine) */}
                    <div className="p-3 rounded-lg bg-white/5 border border-white/10 space-y-2">
                        <span className="block text-sm text-zinc-300">
                            Condition child columns on a parent attribute
                        </span>
                        <span className="block text-xs text-zinc-500">
                            Profile-engine synthesis: each <span className="font-mono">{targetName}</span> row
                            inherits the value distributions of its parent&apos;s group (e.g. a
                            premium customer&apos;s orders get premium-shaped amounts). The top 20
                            parent values become groups; rarer values fall back to the overall
                            distribution.
                        </span>
                        <select
                            data-testid="conditioning-column-select"
                            value={conditioningColumn}
                            onChange={(e) => setConditioningColumn(e.target.value)}
                            className="w-full px-3 py-2 bg-white/5 border border-white/10 rounded-lg text-white text-sm focus:outline-none focus:ring-2 focus:ring-purple-500/50 appearance-none cursor-pointer"
                        >
                            <option value="" className="bg-zinc-900">None</option>
                            {sourceColumns.filter((col) => !col.isKey).map((col) => (
                                <option key={col.name} value={col.name} className="bg-zinc-900">
                                    {sourceName}.{col.name} ({col.type})
                                </option>
                            ))}
                        </select>
                    </div>

                    {/* Correlated fan-out (profile engine) */}
                    <label
                        className="flex items-start gap-2.5 cursor-pointer p-3 rounded-lg bg-white/5 border border-white/10"
                        data-testid="correlated-fanout-toggle"
                    >
                        <input
                            type="checkbox"
                            checked={correlatedFanout}
                            onChange={(e) => setCorrelatedFanout(e.target.checked)}
                            className="mt-0.5 w-4 h-4 rounded border-white/10 bg-white/5 accent-purple-500"
                        />
                        <span>
                            <span className="block text-sm text-zinc-300">
                                Correlate fan-out with sibling relationships
                            </span>
                            <span className="block text-xs text-zinc-500 mt-0.5">
                                During profile-engine synthesis, a &quot;hot&quot; parent row stays hot
                                in every child table that opts in (e.g. a busy customer has many
                                orders AND many reviews).
                            </span>
                        </span>
                    </label>
                </div>

                {/* Footer */}
                <div className="flex justify-end gap-3 p-6 border-t border-white/10 shrink-0">
                    <button
                        onClick={handleClose}
                        className="px-4 py-2 rounded-lg bg-white/5 hover:bg-white/10 text-white transition-colors"
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleConfirm}
                        className="px-4 py-2 rounded-lg bg-blue-500 hover:bg-blue-600 text-white transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                        disabled={!isValid}
                    >
                        Create Relationship
                    </button>
                </div>
            </div>
        </div>
    );
}
