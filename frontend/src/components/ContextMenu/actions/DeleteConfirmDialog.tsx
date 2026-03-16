import { useState, useEffect } from 'react';
import { X, AlertTriangle } from 'lucide-react';
import { useContextMenuStore } from '../../../stores/contextMenuStore';
import toast from 'react-hot-toast';

interface DeleteConfirmDialogProps {
    isOpen: boolean;
    onClose: () => void;
    onSuccess: () => void;
}

export function DeleteConfirmDialog({ isOpen, onClose, onSuccess }: DeleteConfirmDialogProps) {
    const { nodeId, nodeType, nodeData } = useContextMenuStore();

    // Capture store values when dialog opens so they survive store clears
    // (same pattern as EditMetadataModal)
    const [capturedNodeId, setCapturedNodeId] = useState<string | null>(null);
    const [capturedNodeType, setCapturedNodeType] = useState<'dataset' | 'metric' | null>(null);
    const [capturedNodeName, setCapturedNodeName] = useState('this item');

    const [confirmText, setConfirmText] = useState('');
    const [loading, setLoading] = useState(false);

    useEffect(() => {
        if (isOpen && nodeId) {
            setCapturedNodeId(nodeId);
            setCapturedNodeType(nodeType);
            setCapturedNodeName((nodeData?.label as string) || 'this item');
            setConfirmText('');
        }
    }, [isOpen, nodeId, nodeType, nodeData]);

    const isConfirmed = confirmText === capturedNodeName;

    const handleDelete = async () => {
        if (!isConfirmed || !capturedNodeId) return;

        setLoading(true);
        try {
            const endpoint = capturedNodeType === 'dataset'
                ? `http://localhost:8000/api/datasets/${capturedNodeId}`
                : `http://localhost:8000/api/metrics/${capturedNodeId}`;

            const res = await fetch(endpoint, {
                method: 'DELETE',
            });

            if (!res.ok) throw new Error('Failed to delete');

            const result = await res.json();
            toast.success(
                `${capturedNodeType === 'dataset' ? 'Dataset' : 'Metric'} deleted${result.deleted_relationships ? ` (${result.deleted_relationships} relationships removed)` : ''
                }`
            );

            onSuccess();
            onClose();
        } catch (err) {
            console.error('Error deleting:', err);
            toast.error('Failed to delete');
        } finally {
            setLoading(false);
        }
    };

    if (!isOpen) return null;

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm">
            <div className="bg-zinc-900 border border-red-500/20 rounded-xl shadow-2xl w-full max-w-md">
                {/* Header */}
                <div className="flex items-center justify-between p-6 border-b border-white/10">
                    <div className="flex items-center gap-3">
                        <div className="p-2 rounded-lg bg-red-500/10 text-red-400">
                            <AlertTriangle size={20} />
                        </div>
                        <div>
                            <h2 className="text-xl font-semibold text-white">Delete {capturedNodeType === 'dataset' ? 'Dataset' : 'Metric'}</h2>
                            <p className="text-sm text-zinc-500">This action cannot be undone</p>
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
                <div className="p-6 space-y-4">
                    <div className="p-4 bg-red-500/10 border border-red-500/20 rounded-lg">
                        <p className="text-sm text-red-300">
                            <strong>Warning:</strong> Deleting this {capturedNodeType} will also remove all associated relationships.
                            This action is permanent and cannot be undone.
                        </p>
                    </div>

                    <div>
                        <p className="text-sm text-zinc-300 mb-2">
                            To confirm deletion, please type the {capturedNodeType} name:
                        </p>
                        <p className="text-sm font-mono text-white bg-white/5 px-3 py-2 rounded border border-white/10 mb-3">
                            {capturedNodeName}
                        </p>
                        <input
                            type="text"
                            value={confirmText}
                            onChange={(e) => setConfirmText(e.target.value)}
                            className="w-full px-4 py-2 bg-white/5 border border-white/10 rounded-lg text-white placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-red-500"
                            placeholder={`Type "${capturedNodeName}" to confirm`}
                            autoFocus
                        />
                    </div>
                </div>

                {/* Footer */}
                <div className="flex justify-end gap-3 p-6 border-t border-white/10">
                    <button
                        onClick={onClose}
                        className="px-4 py-2 rounded-lg bg-white/5 hover:bg-white/10 text-white transition-colors"
                        disabled={loading}
                    >
                        Cancel
                    </button>
                    <button
                        onClick={handleDelete}
                        className="px-4 py-2 rounded-lg bg-red-500 hover:bg-red-600 text-white transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                        disabled={!isConfirmed || loading}
                    >
                        {loading ? 'Deleting...' : 'Delete Permanently'}
                    </button>
                </div>
            </div>
        </div>
    );
}
