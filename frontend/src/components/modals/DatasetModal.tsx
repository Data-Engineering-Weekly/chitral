import React from 'react';
import { X, Database, Table2, Plus, Trash2, Sparkles, Tag } from 'lucide-react';
import { cn } from '../../lib/utils';

type DatasetModalProps = {
    isOpen: boolean;
    onClose: () => void;
    onSubmit: (dataset: DatasetFormData) => void;
};

export type DatasetFormData = {
    name: string;
    type: 'dimension' | 'fact';
    description: string;
    owner: string;
    // AI Context
    aiInstructions: string;
    synonyms: string[];
    fields: FieldData[];
};

export type FieldData = {
    name: string;
    dataType: string;
    isPrimaryKey: boolean;
    isNullable: boolean;
    description: string;
    // AI Context
    synonyms: string[];
};

const DATA_TYPES = [
    'VARCHAR', 'INTEGER', 'BIGINT', 'DECIMAL', 'FLOAT', 'DOUBLE',
    'BOOLEAN', 'DATE', 'TIMESTAMP', 'UUID', 'JSON', 'TEXT'
];

export function DatasetModal({ isOpen, onClose, onSubmit }: DatasetModalProps) {
    const [step, setStep] = React.useState(1);
    const [formData, setFormData] = React.useState<DatasetFormData>({
        name: '',
        type: 'dimension',
        description: '',
        owner: '',
        aiInstructions: '',
        synonyms: [],
        fields: [
            { name: 'id', dataType: 'UUID', isPrimaryKey: true, isNullable: false, description: 'Primary key', synonyms: [] }
        ],
    });
    const [synonymInput, setSynonymInput] = React.useState('');
    const [fieldSynonymInputs, setFieldSynonymInputs] = React.useState<{ [key: number]: string }>({});

    if (!isOpen) return null;

    const handleSubmit = () => {
        onSubmit(formData);
        // Reset form
        setFormData({
            name: '',
            type: 'dimension',
            description: '',
            owner: '',
            aiInstructions: '',
            synonyms: [],
            fields: [{ name: 'id', dataType: 'UUID', isPrimaryKey: true, isNullable: false, description: 'Primary key', synonyms: [] }],
        });
        setStep(1);
        setSynonymInput('');
        setFieldSynonymInputs({});
    };

    const addField = () => {
        setFormData({
            ...formData,
            fields: [...formData.fields, { name: '', dataType: 'VARCHAR', isPrimaryKey: false, isNullable: true, description: '', synonyms: [] }],
        });
    };

    const removeField = (index: number) => {
        setFormData({
            ...formData,
            fields: formData.fields.filter((_, i) => i !== index),
        });
    };

    const updateField = (index: number, field: Partial<FieldData>) => {
        const newFields = [...formData.fields];
        newFields[index] = { ...newFields[index], ...field };
        setFormData({ ...formData, fields: newFields });
    };

    const addSynonym = () => {
        if (synonymInput.trim()) {
            setFormData({ ...formData, synonyms: [...formData.synonyms, synonymInput.trim()] });
            setSynonymInput('');
        }
    };

    const removeSynonym = (index: number) => {
        setFormData({ ...formData, synonyms: formData.synonyms.filter((_, i) => i !== index) });
    };

    const addFieldSynonym = (fieldIndex: number) => {
        const input = fieldSynonymInputs[fieldIndex] || '';
        if (input.trim()) {
            const newFields = [...formData.fields];
            newFields[fieldIndex].synonyms = [...newFields[fieldIndex].synonyms, input.trim()];
            setFormData({ ...formData, fields: newFields });
            setFieldSynonymInputs({ ...fieldSynonymInputs, [fieldIndex]: '' });
        }
    };

    const removeFieldSynonym = (fieldIndex: number, synonymIndex: number) => {
        const newFields = [...formData.fields];
        newFields[fieldIndex].synonyms = newFields[fieldIndex].synonyms.filter((_, i) => i !== synonymIndex);
        setFormData({ ...formData, fields: newFields });
    };

    const canProceed = step === 1 ? formData.name.trim() !== '' : formData.fields.length > 0;

    return (
        <>
            {/* Backdrop */}
            <div
                className="fixed inset-0 bg-black/60 backdrop-blur-sm z-40 animate-in fade-in duration-200"
                onClick={onClose}
            />

            {/* Modal */}
            <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center p-4 pointer-events-none">
                <div
                    className="bg-zinc-900/95 backdrop-blur-xl border border-white/10 rounded-2xl shadow-2xl w-full max-w-3xl max-h-[90vh] overflow-hidden pointer-events-auto animate-in slide-in-from-bottom-8 sm:slide-in-from-bottom-0 sm:zoom-in-95 duration-300 flex flex-col"
                    onClick={(e) => e.stopPropagation()}
                >
                    {/* Header */}
                    <div className="flex items-center justify-between p-6 border-b border-white/10 shrink-0">
                        <div>
                            <h2 className="text-xl font-bold text-zinc-100">Create Dataset</h2>
                            <p className="text-sm text-zinc-500 mt-1">Define an OSI-compliant semantic dataset with AI context</p>
                        </div>
                        <button
                            onClick={onClose}
                            className="p-2 hover:bg-white/10 rounded-lg transition-colors text-zinc-400 hover:text-zinc-100"
                        >
                            <X size={20} />
                        </button>
                    </div>

                    {/* Step Indicator */}
                    <div className="flex items-center justify-center gap-2 p-4 border-b border-white/10 shrink-0">
                        <button
                            onClick={() => setStep(1)}
                            className={cn(
                                "flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-all",
                                step === 1 ? "bg-blue-500/20 text-blue-400" : "text-zinc-500 hover:text-zinc-300"
                            )}
                        >
                            <Database size={16} />
                            Basic Info
                        </button>
                        <div className="h-px w-8 bg-white/10" />
                        <button
                            onClick={() => canProceed && setStep(2)}
                            disabled={!canProceed}
                            className={cn(
                                "flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-all",
                                step === 2 ? "bg-blue-500/20 text-blue-400" : "text-zinc-500 hover:text-zinc-300",
                                !canProceed && "opacity-50 cursor-not-allowed"
                            )}
                        >
                            <Table2 size={16} />
                            Fields
                        </button>
                    </div>

                    {/* Content */}
                    <div className="flex-1 overflow-y-auto p-6">
                        {step === 1 && (
                            <div className="space-y-6">
                                {/* Dataset Name */}
                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        Dataset Name <span className="text-red-400">*</span>
                                    </label>
                                    <input
                                        type="text"
                                        value={formData.name}
                                        onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                                        placeholder="e.g., dim_customers, fct_orders"
                                        className="w-full px-4 py-2.5 bg-zinc-800/50 border border-white/10 rounded-lg text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500/50 transition-all"
                                    />
                                    <p className="text-xs text-zinc-500 mt-1">Use snake_case with dim_ or fct_ prefix</p>
                                </div>

                                {/* Dataset Type */}
                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        Dataset Type <span className="text-red-400">*</span>
                                    </label>
                                    <div className="grid grid-cols-2 gap-3">
                                        <button
                                            type="button"
                                            onClick={() => setFormData({ ...formData, type: 'dimension' })}
                                            className={cn(
                                                "p-4 rounded-lg border-2 transition-all text-left",
                                                formData.type === 'dimension'
                                                    ? "border-blue-500 bg-blue-500/10"
                                                    : "border-white/10 hover:border-white/20"
                                            )}
                                        >
                                            <div className="text-sm font-semibold text-zinc-100">📊 Dimension</div>
                                            <div className="text-xs text-zinc-500 mt-1">Descriptive attributes (who, what, where)</div>
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => setFormData({ ...formData, type: 'fact' })}
                                            className={cn(
                                                "p-4 rounded-lg border-2 transition-all text-left",
                                                formData.type === 'fact'
                                                    ? "border-orange-500 bg-orange-500/10"
                                                    : "border-white/10 hover:border-white/20"
                                            )}
                                        >
                                            <div className="text-sm font-semibold text-zinc-100">📈 Fact</div>
                                            <div className="text-xs text-zinc-500 mt-1">Measurable events (transactions, metrics)</div>
                                        </button>
                                    </div>
                                </div>

                                {/* Description */}
                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        Description
                                    </label>
                                    <textarea
                                        value={formData.description}
                                        onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                                        placeholder="Describe the business purpose of this dataset..."
                                        rows={3}
                                        className="w-full px-4 py-2.5 bg-zinc-800/50 border border-white/10 rounded-lg text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500/50 transition-all resize-none"
                                    />
                                </div>

                                {/* Owner */}
                                <div>
                                    <label className="block text-sm font-medium text-zinc-300 mb-2">
                                        Owner
                                    </label>
                                    <input
                                        type="text"
                                        value={formData.owner}
                                        onChange={(e) => setFormData({ ...formData, owner: e.target.value })}
                                        placeholder="e.g., data-team, analytics-team"
                                        className="w-full px-4 py-2.5 bg-zinc-800/50 border border-white/10 rounded-lg text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500/50 transition-all"
                                    />
                                </div>

                                {/* AI Context Section */}
                                <div className="border-t border-white/10 pt-6">
                                    <div className="flex items-center gap-2 mb-4">
                                        <Sparkles size={18} className="text-purple-400" />
                                        <h3 className="text-sm font-semibold text-zinc-100">AI Context</h3>
                                        <span className="text-xs text-purple-400 bg-purple-500/10 px-2 py-0.5 rounded-full">Helps AI understand your data</span>
                                    </div>

                                    {/* AI Instructions */}
                                    <div className="mb-4">
                                        <label className="block text-sm font-medium text-zinc-300 mb-2">
                                            AI Instructions
                                        </label>
                                        <textarea
                                            value={formData.aiInstructions}
                                            onChange={(e) => setFormData({ ...formData, aiInstructions: e.target.value })}
                                            placeholder="e.g., Use this dataset for customer analytics. It provides demographic information and purchase history..."
                                            rows={3}
                                            className="w-full px-4 py-2.5 bg-zinc-800/50 border border-purple-500/20 rounded-lg text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-purple-500/50 focus:border-purple-500/50 transition-all resize-none"
                                        />
                                        <p className="text-xs text-zinc-500 mt-1">Tell AI agents how and when to use this dataset</p>
                                    </div>

                                    {/* Synonyms */}
                                    <div>
                                        <label className="block text-sm font-medium text-zinc-300 mb-2">
                                            Synonyms
                                        </label>
                                        <div className="flex gap-2 mb-2">
                                            <input
                                                type="text"
                                                value={synonymInput}
                                                onChange={(e) => setSynonymInput(e.target.value)}
                                                onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addSynonym())}
                                                placeholder="e.g., customers, shoppers, buyers"
                                                className="flex-1 px-4 py-2 bg-zinc-800/50 border border-purple-500/20 rounded-lg text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-purple-500/50"
                                            />
                                            <button
                                                onClick={addSynonym}
                                                className="px-4 py-2 bg-purple-500/20 text-purple-400 rounded-lg text-sm font-medium hover:bg-purple-500/30 transition-all"
                                            >
                                                Add
                                            </button>
                                        </div>
                                        {formData.synonyms.length > 0 && (
                                            <div className="flex flex-wrap gap-2">
                                                {formData.synonyms.map((syn, i) => (
                                                    <span key={i} className="inline-flex items-center gap-1 px-3 py-1 bg-purple-500/10 text-purple-300 rounded-full text-xs">
                                                        <Tag size={12} />
                                                        {syn}
                                                        <button onClick={() => removeSynonym(i)} className="ml-1 hover:text-purple-100">
                                                            <X size={12} />
                                                        </button>
                                                    </span>
                                                ))}
                                            </div>
                                        )}
                                        <p className="text-xs text-zinc-500 mt-1">Alternative names AI might use to find this dataset</p>
                                    </div>
                                </div>
                            </div>
                        )}

                        {step === 2 && (
                            <div className="space-y-4">
                                <div className="flex items-center justify-between">
                                    <h3 className="text-sm font-semibold text-zinc-300">Field Definitions</h3>
                                    <button
                                        onClick={addField}
                                        className="flex items-center gap-2 px-3 py-1.5 text-xs font-medium text-blue-400 hover:bg-blue-500/10 rounded-lg transition-all"
                                    >
                                        <Plus size={14} />
                                        Add Field
                                    </button>
                                </div>

                                <div className="space-y-3">
                                    {formData.fields.map((field, index) => (
                                        <div key={index} className="p-4 bg-zinc-800/30 border border-white/10 rounded-lg space-y-3">
                                            <div className="flex items-start gap-3">
                                                <div className="flex-1 grid grid-cols-2 gap-3">
                                                    <input
                                                        type="text"
                                                        value={field.name}
                                                        onChange={(e) => updateField(index, { name: e.target.value })}
                                                        placeholder="Field name"
                                                        className="px-3 py-2 bg-zinc-900/50 border border-white/10 rounded-lg text-sm text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
                                                    />
                                                    <select
                                                        value={field.dataType}
                                                        onChange={(e) => updateField(index, { dataType: e.target.value })}
                                                        className="px-3 py-2 bg-zinc-900/50 border border-white/10 rounded-lg text-sm text-zinc-100 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
                                                    >
                                                        {DATA_TYPES.map(type => (
                                                            <option key={type} value={type}>{type}</option>
                                                        ))}
                                                    </select>
                                                </div>
                                                {formData.fields.length > 1 && (
                                                    <button
                                                        onClick={() => removeField(index)}
                                                        className="p-2 text-zinc-500 hover:text-red-400 hover:bg-red-500/10 rounded-lg transition-all"
                                                    >
                                                        <Trash2 size={16} />
                                                    </button>
                                                )}
                                            </div>

                                            <div className="flex items-center gap-4">
                                                <label className="flex items-center gap-2 text-xs text-zinc-400 cursor-pointer">
                                                    <input
                                                        type="checkbox"
                                                        checked={field.isPrimaryKey}
                                                        onChange={(e) => updateField(index, { isPrimaryKey: e.target.checked, isNullable: !e.target.checked })}
                                                        className="rounded border-white/20 bg-zinc-800 text-blue-500 focus:ring-2 focus:ring-blue-500/50"
                                                    />
                                                    Primary Key
                                                </label>
                                                <label className="flex items-center gap-2 text-xs text-zinc-400 cursor-pointer">
                                                    <input
                                                        type="checkbox"
                                                        checked={field.isNullable}
                                                        onChange={(e) => updateField(index, { isNullable: e.target.checked })}
                                                        disabled={field.isPrimaryKey}
                                                        className="rounded border-white/20 bg-zinc-800 text-blue-500 focus:ring-2 focus:ring-blue-500/50 disabled:opacity-50"
                                                    />
                                                    Nullable
                                                </label>
                                            </div>

                                            <input
                                                type="text"
                                                value={field.description}
                                                onChange={(e) => updateField(index, { description: e.target.value })}
                                                placeholder="Field description"
                                                className="w-full px-3 py-2 bg-zinc-900/50 border border-white/10 rounded-lg text-xs text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
                                            />

                                            {/* Field AI Context */}
                                            <div className="pt-2 border-t border-white/5">
                                                <div className="flex items-center gap-2 mb-2">
                                                    <Sparkles size={14} className="text-purple-400" />
                                                    <label className="text-xs font-medium text-zinc-400">AI Synonyms</label>
                                                </div>
                                                <div className="flex gap-2 mb-2">
                                                    <input
                                                        type="text"
                                                        value={fieldSynonymInputs[index] || ''}
                                                        onChange={(e) => setFieldSynonymInputs({ ...fieldSynonymInputs, [index]: e.target.value })}
                                                        onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addFieldSynonym(index))}
                                                        placeholder="e.g., customer ID, client ID"
                                                        className="flex-1 px-3 py-1.5 bg-zinc-900/50 border border-purple-500/20 rounded text-xs text-zinc-100 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-purple-500/50"
                                                    />
                                                    <button
                                                        onClick={() => addFieldSynonym(index)}
                                                        className="px-3 py-1.5 bg-purple-500/20 text-purple-400 rounded text-xs font-medium hover:bg-purple-500/30 transition-all"
                                                    >
                                                        Add
                                                    </button>
                                                </div>
                                                {field.synonyms.length > 0 && (
                                                    <div className="flex flex-wrap gap-1.5">
                                                        {field.synonyms.map((syn, synIdx) => (
                                                            <span key={synIdx} className="inline-flex items-center gap-1 px-2 py-0.5 bg-purple-500/10 text-purple-300 rounded text-xs">
                                                                {syn}
                                                                <button onClick={() => removeFieldSynonym(index, synIdx)} className="hover:text-purple-100">
                                                                    <X size={10} />
                                                                </button>
                                                            </span>
                                                        ))}
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    ))}
                                </div>
                            </div>
                        )}
                    </div>

                    {/* Footer */}
                    <div className="flex items-center justify-between p-6 border-t border-white/10 shrink-0">
                        <button
                            onClick={onClose}
                            className="px-4 py-2 text-sm font-medium text-zinc-300 hover:text-white hover:bg-white/10 rounded-lg transition-all"
                        >
                            Cancel
                        </button>
                        <div className="flex items-center gap-3">
                            {step === 2 && (
                                <button
                                    onClick={() => setStep(1)}
                                    className="px-4 py-2 text-sm font-medium text-zinc-300 hover:text-white hover:bg-white/10 rounded-lg transition-all"
                                >
                                    ← Back
                                </button>
                            )}
                            {step === 1 ? (
                                <button
                                    onClick={() => setStep(2)}
                                    disabled={!canProceed}
                                    className={cn(
                                        "px-4 py-2 text-sm font-medium text-white bg-blue-500 hover:bg-blue-600 rounded-lg transition-all shadow-lg shadow-blue-500/20",
                                        !canProceed && "opacity-50 cursor-not-allowed"
                                    )}
                                >
                                    Next: Fields →
                                </button>
                            ) : (
                                <button
                                    onClick={handleSubmit}
                                    className="px-4 py-2 text-sm font-medium text-white bg-blue-500 hover:bg-blue-600 rounded-lg transition-all shadow-lg shadow-blue-500/20"
                                >
                                    Create Dataset
                                </button>
                            )}
                        </div>
                    </div>
                </div>
            </div >
        </>
    );
}
