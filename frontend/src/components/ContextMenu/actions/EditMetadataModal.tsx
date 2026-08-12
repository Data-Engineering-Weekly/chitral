import React, { useState, useEffect, useRef } from 'react';
import { X, Database, Plus, Trash2, GripVertical } from 'lucide-react';
import { useContextMenuStore } from '../../../stores/contextMenuStore';
import toast from 'react-hot-toast';
import { SynthesisConfigSection } from './SynthesisConfigSection';
import { sanitizeSynthesisConfig } from './synthesisConfigUtils';
import type { DatasetResponse, SynthesisConfig } from '../../../types/api';

interface EditMetadataModalProps {
    isOpen: boolean;
    onClose: () => void;
    onSuccess: (dataset: DatasetResponse | null) => void;
    focusFieldIndex?: number;
}

interface FieldData {
    name: string;
    data_type: string;
    is_primary_key: boolean;
    ai_synonyms: string[];
    position: number;
}

const DATA_TYPES = [
    'STRING', 'INTEGER', 'FLOAT', 'BOOLEAN', 'UUID',
    'DATE', 'TIMESTAMP', 'JSON', 'TEXT', 'DECIMAL'
];

export function EditMetadataModal({ isOpen, onClose, onSuccess, focusFieldIndex }: EditMetadataModalProps) {
    const { nodeId, nodeType } = useContextMenuStore();

    // Capture nodeType and nodeId in local state when modal opens to prevent loss when menu closes
    const [capturedNodeType, setCapturedNodeType] = useState<'dataset' | 'metric' | null>(null);
    const [capturedNodeId, setCapturedNodeId] = useState<string | null>(null);

    const [formData, setFormData] = useState({
        name: '',
        description: '',
        owner: '',
        ai_instructions: '',
    });
    const [fields, setFields] = useState<FieldData[]>([]);
    const [synthesisConfig, setSynthesisConfig] = useState<SynthesisConfig>({});
    const [initialLoading, setInitialLoading] = useState(true);
    const [loading, setLoading] = useState(false);
    const fieldRefs = useRef<(HTMLDivElement | null)[]>([]);

    useEffect(() => {
        if (!isOpen) {
            setInitialLoading(true);
            return;
        }
        if (isOpen && nodeId) {
            setInitialLoading(true);
            // Capture both nodeType and nodeId when modal opens
            setCapturedNodeType(nodeType);
            setCapturedNodeId(nodeId);
            // Pass nodeType and nodeId directly since state hasn't updated yet
            fetchCurrentData(nodeType, nodeId);
        }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isOpen, nodeId]);

    const fetchCurrentData = async (type: 'dataset' | 'metric' | null = capturedNodeType, id: string | null = capturedNodeId) => {
        try {
            const endpoint = type === 'dataset'
                ? `http://localhost:8000/api/datasets/${id}`
                : `http://localhost:8000/api/metrics/${id}`;

            const res = await fetch(endpoint);
            if (!res.ok) throw new Error('Failed to fetch data');
            const data = await res.json();

            setFormData({
                name: data.name || '',
                description: data.description || '',
                owner: data.owner || '',
                ai_instructions: data.ai_instructions || '',
            });

            // Load fields for datasets
            if (type === 'dataset' && data.fields) {
                setFields(data.fields.map((f: Record<string, unknown>) => ({
                    name: f.name,
                    data_type: f.data_type || f.dataType,
                    is_primary_key: f.is_primary_key || f.isPrimaryKey || false,
                    ai_synonyms: f.ai_synonyms || f.aiSynonyms || [],
                    position: f.position || 0
                })));
            }
            if (type === 'dataset') {
                setSynthesisConfig(data.synthesis_config ?? {});
            }
        } catch (err) {
            console.error('Error fetching data:', err);
            toast.error('Failed to load current data');
        } finally {
            setInitialLoading(false);
        }
    };

    // Auto-scroll to focused field
    useEffect(() => {
        if (isOpen && focusFieldIndex !== undefined && fieldRefs.current[focusFieldIndex]) {
            // Small delay to ensure the modal is fully rendered
            setTimeout(() => {
                fieldRefs.current[focusFieldIndex]?.scrollIntoView({
                    behavior: 'smooth',
                    block: 'center'
                });
                // Add a subtle highlight effect
                fieldRefs.current[focusFieldIndex]?.classList.add('ring-2', 'ring-blue-500');
                setTimeout(() => {
                    fieldRefs.current[focusFieldIndex]?.classList.remove('ring-2', 'ring-blue-500');
                }, 2000);
            }, 300);
        }
    }, [isOpen, focusFieldIndex, fields.length]);

    const handleSubmit = async (e: React.FormEvent) => {
        e.preventDefault();
        setLoading(true);

        try {
            const endpoint = capturedNodeType === 'dataset'
                ? `http://localhost:8000/api/datasets/${capturedNodeId}`
                : `http://localhost:8000/api/metrics/${capturedNodeId}`;

            const payload: Record<string, unknown> = {
                name: formData.name,
                description: formData.description,
                owner: formData.owner,
                ai_instructions: formData.ai_instructions,
            };

            // Include fields for datasets
            if (capturedNodeType === 'dataset') {
                payload.fields = fields.map((f, idx) => ({
                    name: f.name,
                    data_type: f.data_type,
                    is_primary_key: f.is_primary_key,
                    ai_synonyms: f.ai_synonyms,
                    position: idx
                }));
                // Drop entries referencing renamed/deleted columns before save
                payload.synthesis_config = sanitizeSynthesisConfig(synthesisConfig, fields);
            }

            const res = await fetch(endpoint, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });

            if (!res.ok) throw new Error('Failed to update');
            const updated = capturedNodeType === 'dataset'
                ? await res.json() as DatasetResponse
                : null;

            toast.success(`${capturedNodeType === 'dataset' ? 'Dataset' : 'Metric'} updated successfully`);
            onSuccess(updated);
            onClose();
        } catch (err) {
            console.error('Error updating:', err);
            toast.error('Failed to update metadata');
        } finally {
            setLoading(false);
        }
    };

    const addField = () => {
        setFields([...fields, {
            name: '',
            data_type: 'STRING',
            is_primary_key: false,
            ai_synonyms: [],
            position: fields.length
        }]);
    };

    const updateField = (index: number, updates: Partial<FieldData>) => {
        setFields(fields.map((f, i) => i === index ? { ...f, ...updates } : f));
    };

    const deleteField = (index: number) => {
        setFields(fields.filter((_, i) => i !== index));
    };

    const updateFieldSynonyms = (index: number, value: string) => {
        const synonyms = value.split(',').map(s => s.trim()).filter(s => s.length > 0);
        updateField(index, { ai_synonyms: synonyms });
    };

    if (!isOpen) return null;

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm">
            <div className="bg-zinc-900 border border-white/10 rounded-xl shadow-2xl w-full max-w-3xl max-h-[90vh] overflow-hidden flex flex-col">
                {/* Header */}
                <div className="flex items-center justify-between p-6 border-b border-white/10">
                    <div className="flex items-center gap-3">
                        <div className="p-2 rounded-lg bg-blue-500/10 text-blue-400">
                            <Database size={20} />
                        </div>
                        <div>
                            <h2 className="text-xl font-semibold text-white">Edit Metadata</h2>
                            <p className="text-sm text-zinc-500">
                                Update {capturedNodeType === 'dataset' ? 'dataset' : 'metric'} information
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

                {/* Form */}
                <form onSubmit={handleSubmit} className="flex-1 overflow-y-auto">
                    {initialLoading && (
                        <p
                            role="status"
                            data-testid="edit-metadata-loading"
                            className="px-6 pt-6 text-sm text-zinc-400"
                        >
                            Loading current metadata…
                        </p>
                    )}
                    <fieldset disabled={initialLoading} className="contents">
                    <div className="p-6 space-y-6">
                        {/* Table Information Section */}
                        <div>
                            <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider mb-4">
                                {capturedNodeType === 'dataset' ? 'Table' : 'Metric'} Information
                            </h3>
                            <div className="space-y-4">
                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        Name
                                    </label>
                                    <input
                                        type="text"
                                        value={formData.name}
                                        onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                                        className="w-full px-4 py-2 bg-white/5 border border-white/10 rounded-lg text-white placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
                                        placeholder="Dataset name"
                                        required
                                    />
                                </div>

                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        Description
                                    </label>
                                    <textarea
                                        value={formData.description}
                                        onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                                        className="w-full px-4 py-2 bg-white/5 border border-white/10 rounded-lg text-white placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500 resize-none"
                                        placeholder="Brief description"
                                        rows={3}
                                    />
                                </div>

                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        Owner
                                    </label>
                                    <input
                                        type="text"
                                        value={formData.owner}
                                        onChange={(e) => setFormData({ ...formData, owner: e.target.value })}
                                        className="w-full px-4 py-2 bg-white/5 border border-white/10 rounded-lg text-white placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
                                        placeholder="Team or person responsible"
                                    />
                                </div>

                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        AI Instructions
                                    </label>
                                    <textarea
                                        value={formData.ai_instructions}
                                        onChange={(e) => setFormData({ ...formData, ai_instructions: e.target.value })}
                                        className="w-full px-4 py-2 bg-white/5 border border-white/10 rounded-lg text-white placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500 resize-none"
                                        placeholder="Instructions for AI query generation"
                                        rows={2}
                                    />
                                </div>
                            </div>
                        </div>

                        {/* Fields Section (Dataset only) */}
                        {capturedNodeType === 'dataset' && (
                            <div>
                                <div className="flex items-center justify-between mb-4">
                                    <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider">
                                        Fields
                                    </h3>
                                    <button
                                        type="button"
                                        onClick={addField}
                                        className="flex items-center gap-2 px-3 py-1.5 text-sm rounded-lg bg-blue-500/10 hover:bg-blue-500/20 text-blue-400 border border-blue-500/20 transition-colors"
                                    >
                                        <Plus size={16} />
                                        Add Field
                                    </button>
                                </div>

                                {fields.length > 0 ? (
                                    <div className="space-y-3">
                                        {fields.map((field, index) => (
                                            <div
                                                key={index}
                                                ref={(el) => { fieldRefs.current[index] = el; }}
                                                className="p-4 bg-white/5 rounded-lg border border-white/10 space-y-3 transition-all"
                                            >
                                                <div className="grid grid-cols-12 gap-3">
                                                    {/* Drag Handle */}
                                                    <div className="col-span-1 flex items-center justify-center text-zinc-600">
                                                        <GripVertical size={16} />
                                                    </div>

                                                    {/* Field Name */}
                                                    <div className="col-span-5">
                                                        <input
                                                            type="text"
                                                            value={field.name}
                                                            onChange={(e) => updateField(index, { name: e.target.value })}
                                                            className="w-full px-3 py-2 bg-white/5 border border-white/10 rounded text-white text-sm placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
                                                            placeholder="Field name"
                                                            required
                                                        />
                                                    </div>

                                                    {/* Data Type */}
                                                    <div className="col-span-3">
                                                        <select
                                                            value={field.data_type}
                                                            onChange={(e) => updateField(index, { data_type: e.target.value })}
                                                            className="w-full px-3 py-2 bg-white/5 border border-white/10 rounded text-white text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                                                        >
                                                            {DATA_TYPES.map(type => (
                                                                <option key={type} value={type}>{type}</option>
                                                            ))}
                                                        </select>
                                                    </div>

                                                    {/* Primary Key Checkbox */}
                                                    <div className="col-span-2 flex items-center justify-center">
                                                        <label className="flex items-center gap-2 cursor-pointer">
                                                            <input
                                                                type="checkbox"
                                                                checked={field.is_primary_key}
                                                                onChange={(e) => updateField(index, { is_primary_key: e.target.checked })}
                                                                className="w-4 h-4 rounded border-white/10 bg-white/5 text-blue-500 focus:ring-2 focus:ring-blue-500"
                                                            />
                                                            <span className="text-xs text-zinc-400">PK</span>
                                                        </label>
                                                    </div>

                                                    {/* Delete Button */}
                                                    <div className="col-span-1 flex items-center justify-center">
                                                        <button
                                                            type="button"
                                                            onClick={() => deleteField(index)}
                                                            className="p-2 hover:bg-red-500/10 rounded text-red-400 transition-colors"
                                                            title="Delete field"
                                                        >
                                                            <Trash2 size={16} />
                                                        </button>
                                                    </div>
                                                </div>

                                                {/* AI Synonyms */}
                                                <div>
                                                    <label className="block text-xs text-zinc-500 mb-1">
                                                        AI Synonyms (comma-separated)
                                                    </label>
                                                    <input
                                                        type="text"
                                                        value={field.ai_synonyms.join(', ')}
                                                        onChange={(e) => updateFieldSynonyms(index, e.target.value)}
                                                        className="w-full px-3 py-2 bg-white/5 border border-white/10 rounded text-white text-sm placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
                                                        placeholder="e.g., user_id, uid, customer_id"
                                                    />
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                ) : (
                                    <div className="text-center py-8 text-zinc-500 bg-white/5 rounded-lg border border-white/5">
                                        No fields defined. Click "Add Field" to create one.
                                    </div>
                                )}
                            </div>
                        )}

                        {/* Synthesis fidelity config (Dataset only) */}
                        {capturedNodeType === 'dataset' && (
                            <SynthesisConfigSection
                                fields={fields}
                                config={synthesisConfig}
                                onChange={setSynthesisConfig}
                            />
                        )}
                    </div>

                    {/* Footer */}
                    <div className="flex justify-end gap-3 p-6 border-t border-white/10 bg-zinc-900/50">
                        <button
                            type="button"
                            onClick={onClose}
                            className="px-4 py-2 rounded-lg bg-white/5 hover:bg-white/10 text-white transition-colors"
                            disabled={loading}
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            className="px-4 py-2 rounded-lg bg-blue-500 hover:bg-blue-600 text-white transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                            disabled={loading}
                        >
                            {loading ? 'Saving...' : 'Save Changes'}
                        </button>
                    </div>
                    </fieldset>
                </form>
            </div>
        </div>
    );
}
