import { useEffect, useState, useRef } from 'react';
import { X, Database, Link as LinkIcon, MoreVertical, Edit2, Trash2 } from 'lucide-react';
import { useContextMenuStore } from '../../../stores/contextMenuStore';
import toast from 'react-hot-toast';

interface FieldRecord {
    name: string;
    data_type?: string;
    dataType?: string;
    is_primary_key?: boolean;
    isPrimaryKey?: boolean;
    ai_synonyms?: string[];
    aiSynonyms?: string[];
}

interface RelationshipRecord {
    from_dataset: string;
    to_dataset: string;
    type?: string;
}

interface Details {
    name: string;
    type?: string;
    description?: string;
    owner?: string;
    ai_instructions?: string;
    created_at: string;
    updated_at: string;
    fields?: FieldRecord[];
    formula?: string;
    relationships?: RelationshipRecord[];
}

interface ViewDetailsModalProps {
    isOpen: boolean;
    onClose: () => void;
    onOpenEditMetadata?: (focusFieldIndex?: number) => void;
}

export function ViewDetailsModal({ isOpen, onClose, onOpenEditMetadata }: ViewDetailsModalProps) {
    const { nodeId, nodeType, nodeData } = useContextMenuStore();
    const [details, setDetails] = useState<Details | null>(null);
    const [loading, setLoading] = useState(false);
    const [openMenuIndex, setOpenMenuIndex] = useState<number | null>(null);
    const [deleteConfirmIndex, setDeleteConfirmIndex] = useState<number | null>(null);
    const menuRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
        if (isOpen && nodeId) {
            fetchDetails();
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isOpen, nodeId]);

    // Click outside handler to close dropdown
    useEffect(() => {
        const handleClickOutside = (event: MouseEvent) => {
            if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
                setOpenMenuIndex(null);
            }
        };

        if (openMenuIndex !== null) {
            document.addEventListener('mousedown', handleClickOutside);
            return () => document.removeEventListener('mousedown', handleClickOutside);
        }
    }, [openMenuIndex]);

    const fetchDetails = async () => {
        setLoading(true);
        try {
            const endpoint = nodeType === 'dataset'
                ? `http://localhost:8000/api/datasets/${nodeId}`
                : `http://localhost:8000/api/metrics/${nodeId}`;

            const res = await fetch(endpoint);
            if (!res.ok) throw new Error('Failed to fetch details');
            const data = await res.json();
            setDetails(data);
        } catch (err) {
            console.error('Error fetching details:', err);
        } finally {
            setLoading(false);
        }
    };

    const handleEditField = (fieldIndex: number) => {
        setOpenMenuIndex(null);
        onClose();
        if (onOpenEditMetadata) {
            onOpenEditMetadata(fieldIndex);
        }
    };

    const handleDeleteField = async (fieldIndex: number) => {
        setOpenMenuIndex(null);
        setDeleteConfirmIndex(null);

        if (!details) return;

        try {
            const updatedFields = (details.fields ?? []).filter((_, idx) => idx !== fieldIndex);

            const res = await fetch(`http://localhost:8000/api/datasets/${nodeId}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    name: details.name,
                    type: details.type,
                    description: details.description,
                    owner: details.owner,
                    ai_instructions: details.ai_instructions,
                    fields: updatedFields.map((f, idx) => ({
                        name: f.name,
                        data_type: f.data_type || f.dataType,
                        is_primary_key: f.is_primary_key || f.isPrimaryKey,
                        ai_synonyms: f.ai_synonyms || f.aiSynonyms || [],
                        position: idx
                    }))
                }),
            });

            if (!res.ok) throw new Error('Failed to delete field');

            toast.success('Field deleted successfully');
            // Refresh the details
            fetchDetails();
        } catch (err) {
            console.error('Error deleting field:', err);
            toast.error('Failed to delete field');
        }
    };

    if (!isOpen) return null;

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm">
            <div className="bg-zinc-900 border border-white/10 rounded-xl shadow-2xl w-full max-w-2xl max-h-[80vh] overflow-hidden">
                {/* Header */}
                <div className="flex items-center justify-between p-6 border-b border-white/10">
                    <div className="flex items-center gap-3">
                        <div className="p-2 rounded-lg bg-blue-500/10 text-blue-400">
                            <Database size={20} />
                        </div>
                        <div>
                            <h2 className="text-xl font-semibold text-white">
                                {(nodeData?.label as string) || details?.name || 'Loading...'}
                            </h2>
                            <p className="text-sm text-zinc-500">
                                {nodeType === 'dataset' ? 'Dataset Details' : 'Metric Details'}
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
                <div className="p-6 overflow-y-auto max-h-[calc(80vh-120px)]">
                    {loading ? (
                        <div className="flex items-center justify-center py-12">
                            <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500"></div>
                        </div>
                    ) : details ? (
                        <div className="space-y-6">
                            {/* Metadata */}
                            <div>
                                <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider mb-3">
                                    Metadata
                                </h3>
                                <div className="grid grid-cols-2 gap-4">
                                    <div>
                                        <p className="text-xs text-zinc-500">Name</p>
                                        <p className="text-sm text-white font-mono">{details.name}</p>
                                    </div>
                                    <div>
                                        <p className="text-xs text-zinc-500">Type</p>
                                        <p className="text-sm text-white">{details.type ?? 'Dataset'}</p>
                                    </div>
                                    <div>
                                        <p className="text-xs text-zinc-500">Created</p>
                                        <p className="text-sm text-white">
                                            {new Date(details.created_at).toLocaleDateString()}
                                        </p>
                                    </div>
                                    <div>
                                        <p className="text-xs text-zinc-500">Last Updated</p>
                                        <p className="text-sm text-white">
                                            {new Date(details.updated_at).toLocaleDateString()}
                                        </p>
                                    </div>
                                </div>
                                {details.description && (
                                    <div className="mt-4">
                                        <p className="text-xs text-zinc-500">Description</p>
                                        <p className="text-sm text-zinc-300">{details.description}</p>
                                    </div>
                                )}
                            </div>

                            {/* Fields/Columns */}
                            {nodeType === 'dataset' && details.fields && details.fields.length > 0 && (
                                <div>
                                    <div className="flex items-center justify-between mb-3">
                                        <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider">
                                            Fields
                                        </h3>
                                        <span className="text-xs px-2 py-1 rounded-full bg-blue-500/10 text-blue-400 border border-blue-500/20">
                                            {details.fields.length} {details.fields.length === 1 ? 'field' : 'fields'}
                                        </span>
                                    </div>
                                    <div className="overflow-x-auto">
                                        <table className="w-full">
                                            <thead>
                                                <tr className="border-b border-white/10">
                                                    <th className="text-left text-xs font-semibold text-zinc-500 uppercase tracking-wider pb-2 pr-4">Name</th>
                                                    <th className="text-left text-xs font-semibold text-zinc-500 uppercase tracking-wider pb-2 pr-4">Type</th>
                                                    <th className="text-left text-xs font-semibold text-zinc-500 uppercase tracking-wider pb-2 pr-4">Key</th>
                                                    <th className="text-left text-xs font-semibold text-zinc-500 uppercase tracking-wider pb-2 pr-4">Synonyms</th>
                                                    <th className="text-right text-xs font-semibold text-zinc-500 uppercase tracking-wider pb-2">Actions</th>
                                                </tr>
                                            </thead>
                                            <tbody>
                                                {details.fields.map((field, idx) => {
                                                    const isPrimaryKey = field.is_primary_key || field.isPrimaryKey;
                                                    const dataType = field.data_type || field.dataType;
                                                    const synonyms = field.ai_synonyms || field.aiSynonyms || [];

                                                    return (
                                                        <tr key={idx} className="border-b border-white/5 hover:bg-white/5 transition-colors group">
                                                            <td className="py-3 pr-4">
                                                                <span className="text-sm font-mono text-white">{field.name}</span>
                                                            </td>
                                                            <td className="py-3 pr-4">
                                                                <span className="text-xs px-2 py-1 rounded bg-zinc-800 text-zinc-300 font-mono">
                                                                    {dataType}
                                                                </span>
                                                            </td>
                                                            <td className="py-3 pr-4">
                                                                {isPrimaryKey && (
                                                                    <span className="inline-flex items-center gap-1 text-xs px-2 py-1 rounded bg-yellow-500/10 text-yellow-400 border border-yellow-500/20">
                                                                        🔑 PK
                                                                    </span>
                                                                )}
                                                            </td>
                                                            <td className="py-3 pr-4">
                                                                {synonyms.length > 0 ? (
                                                                    <div className="flex flex-wrap gap-1">
                                                                        {synonyms.map((syn: string, i: number) => (
                                                                            <span key={i} className="text-xs px-2 py-0.5 rounded bg-purple-500/10 text-purple-300 border border-purple-500/20">
                                                                                {syn}
                                                                            </span>
                                                                        ))}
                                                                    </div>
                                                                ) : (
                                                                    <span className="text-xs text-zinc-600">—</span>
                                                                )}
                                                            </td>
                                                            <td className="py-3 text-right relative">
                                                                <button
                                                                    onClick={() => setOpenMenuIndex(openMenuIndex === idx ? null : idx)}
                                                                    className="p-1.5 hover:bg-white/10 rounded transition-colors text-zinc-400 hover:text-white opacity-0 group-hover:opacity-100"
                                                                >
                                                                    <MoreVertical size={16} />
                                                                </button>

                                                                {/* Dropdown Menu */}
                                                                {openMenuIndex === idx && (
                                                                    <div
                                                                        ref={menuRef}
                                                                        className="absolute right-0 top-full mt-1 w-48 bg-zinc-800 border border-white/10 rounded-lg shadow-xl z-50 py-1"
                                                                    >
                                                                        <button
                                                                            onClick={() => handleEditField(idx)}
                                                                            className="w-full px-4 py-2 text-left text-sm text-white hover:bg-white/10 transition-colors flex items-center gap-2"
                                                                        >
                                                                            <Edit2 size={14} />
                                                                            Edit Field
                                                                        </button>
                                                                        <button
                                                                            onClick={() => setDeleteConfirmIndex(idx)}
                                                                            className="w-full px-4 py-2 text-left text-sm text-red-400 hover:bg-red-500/10 transition-colors flex items-center gap-2"
                                                                        >
                                                                            <Trash2 size={14} />
                                                                            Delete Field
                                                                        </button>
                                                                    </div>
                                                                )}

                                                                {/* Delete Confirmation Dialog */}
                                                                {deleteConfirmIndex === idx && (
                                                                    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 backdrop-blur-sm">
                                                                        <div className="bg-zinc-900 border border-white/10 rounded-xl shadow-2xl p-6 max-w-md">
                                                                            <h3 className="text-lg font-semibold text-white mb-2">Delete Field?</h3>
                                                                            <p className="text-sm text-zinc-400 mb-4">
                                                                                Are you sure you want to delete the field <span className="font-mono text-white">"{field.name}"</span>? This action cannot be undone.
                                                                            </p>
                                                                            <div className="flex justify-end gap-3">
                                                                                <button
                                                                                    onClick={() => setDeleteConfirmIndex(null)}
                                                                                    className="px-4 py-2 rounded-lg bg-white/5 hover:bg-white/10 text-white transition-colors"
                                                                                >
                                                                                    Cancel
                                                                                </button>
                                                                                <button
                                                                                    onClick={() => handleDeleteField(idx)}
                                                                                    className="px-4 py-2 rounded-lg bg-red-500 hover:bg-red-600 text-white transition-colors"
                                                                                >
                                                                                    Delete
                                                                                </button>
                                                                            </div>
                                                                        </div>
                                                                    </div>
                                                                )}
                                                            </td>
                                                        </tr>
                                                    );
                                                })}
                                            </tbody>
                                        </table>
                                    </div>
                                </div>
                            )}

                            {/* Empty state for datasets without fields */}
                            {nodeType === 'dataset' && (!details.fields || (details.fields).length === 0) && (
                                <div>
                                    <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider mb-3">
                                        Fields
                                    </h3>
                                    <div className="text-center py-8 text-zinc-500 bg-white/5 rounded-lg border border-white/5">
                                        No fields defined for this dataset
                                    </div>
                                </div>
                            )}

                            {/* Metric Formula */}
                            {nodeType === 'metric' && details.formula && (
                                <div>
                                    <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider mb-3">
                                        Formula
                                    </h3>
                                    <div className="p-4 bg-black/30 rounded-lg border border-white/5">
                                        <code className="text-sm text-purple-300 font-mono">{details.formula}</code>
                                    </div>
                                </div>
                            )}

                            {/* Relationships */}
                            {details.relationships && details.relationships.length > 0 && (
                                <div>
                                    <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider mb-3 flex items-center gap-2">
                                        <LinkIcon size={14} />
                                        Relationships ({details.relationships.length})
                                    </h3>
                                    <div className="space-y-2">
                                        {details.relationships.map((rel, idx) => (
                                            <div
                                                key={idx}
                                                className="p-3 bg-white/5 rounded-lg border border-white/5"
                                            >
                                                <p className="text-sm text-white">
                                                    {rel.from_dataset} → {rel.to_dataset}
                                                </p>
                                                <p className="text-xs text-zinc-500">
                                                    {rel.type ?? 'Related'}
                                                </p>
                                            </div>
                                        ))}
                                    </div>
                                </div>
                            )}
                        </div>
                    ) : (
                        <div className="text-center py-12 text-zinc-500">
                            No details available
                        </div>
                    )}
                </div>

                {/* Footer */}
                <div className="flex justify-end gap-3 p-6 border-t border-white/10">
                    <button
                        onClick={onClose}
                        className="px-4 py-2 rounded-lg bg-white/5 hover:bg-white/10 text-white transition-colors"
                    >
                        Close
                    </button>
                </div>
            </div>
        </div>
    );
}
