import { Plus, Trash2, X } from 'lucide-react';
import { isJsonField, isOrderableField, type SynthesisConfig } from '../../../types/api';
import type { FieldLike } from './synthesisConfigUtils';


interface SynthesisConfigSectionProps {
    fields: FieldLike[];
    config: SynthesisConfig;
    onChange: (config: SynthesisConfig) => void;
}

/**
 * Per-dataset synthesis fidelity settings (profile engine).
 * F1: ordering rules. Extended by composite unique keys (F2) and the
 * discriminator column (F4).
 */
export function SynthesisConfigSection({ fields, config, onChange }: SynthesisConfigSectionProps) {
    const rules = config.ordering_rules ?? [];
    const groups = config.composite_unique_keys ?? [];
    const orderableColumns = fields
        .filter(f => f.name.trim() && !f.is_primary_key && isOrderableField(f.data_type))
        .map(f => f.name);
    // Composite key members: any non-PK, non-JSON column.
    const keyableColumns = fields
        .filter(f => f.name.trim() && !f.is_primary_key && !isJsonField(f.data_type))
        .map(f => f.name);

    const setRule = (index: number, key: 'lower' | 'higher', value: string) => {
        const next = rules.map((r, i) => (i === index ? { ...r, [key]: value } : r));
        onChange({ ...config, ordering_rules: next });
    };

    const addRule = () => {
        onChange({ ...config, ordering_rules: [...rules, { lower: '', higher: '' }] });
    };

    const removeRule = (index: number) => {
        onChange({ ...config, ordering_rules: rules.filter((_, i) => i !== index) });
    };

    const addGroup = () => {
        onChange({ ...config, composite_unique_keys: [...groups, []] });
    };

    const removeGroup = (index: number) => {
        onChange({
            ...config,
            composite_unique_keys: groups.filter((_, i) => i !== index),
        });
    };

    const addGroupColumn = (index: number, column: string) => {
        if (!column) return;
        const next = groups.map((g, i) =>
            i === index && !g.includes(column) ? [...g, column] : g,
        );
        onChange({ ...config, composite_unique_keys: next });
    };

    const removeGroupColumn = (index: number, column: string) => {
        const next = groups.map((g, i) =>
            i === index ? g.filter(c => c !== column) : g,
        );
        onChange({ ...config, composite_unique_keys: next });
    };

    return (
        <div data-testid="synthesis-config-section">
            <h3 className="text-sm font-semibold text-zinc-400 uppercase tracking-wider mb-1">
                Synthesis
            </h3>
            <p className="text-xs text-zinc-500 mb-4">
                Fidelity settings for the profile engine. Stored on the dataset — every
                synthesis job uses them.
            </p>

            {/* Discriminator column */}
            <div className="space-y-2 mb-6">
                <p className="text-sm font-medium text-zinc-300">Discriminator column</p>
                <p className="text-xs text-zinc-500">
                    Other columns&apos; distributions are profiled and generated per value of
                    this column, so rows stay internally coherent (e.g. returned orders get
                    returned-order amounts). Must be low-cardinality — at most 20 distinct
                    groups; rarer values are grouped as &quot;other&quot;. Validated when
                    profiling runs.
                </p>
                <select
                    data-testid="discriminator-select"
                    value={config.discriminator_column ?? ''}
                    onChange={e => onChange({
                        ...config,
                        discriminator_column: e.target.value || null,
                    })}
                    className="w-full px-3 py-2 bg-white/5 border border-white/10 rounded text-white text-sm focus:outline-none focus:ring-2 focus:ring-purple-500"
                >
                    <option value="">None</option>
                    {keyableColumns.map(c => (
                        <option key={c} value={c}>{c}</option>
                    ))}
                </select>
            </div>

            {/* Ordering rules */}
            <div className="space-y-3">
                <div className="flex items-center justify-between">
                    <div>
                        <p className="text-sm font-medium text-zinc-300">Ordering rules</p>
                        <p className="text-xs text-zinc-500">
                            Guarantee <span className="font-mono">lower &le; higher</span> on every
                            generated row (e.g. order_date &le; ship_date).
                        </p>
                    </div>
                    <button
                        type="button"
                        data-testid="add-ordering-rule"
                        onClick={addRule}
                        disabled={orderableColumns.length < 2}
                        className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg bg-purple-500/10 hover:bg-purple-500/20 text-purple-400 border border-purple-500/20 transition-colors disabled:opacity-40 disabled:cursor-not-allowed shrink-0"
                    >
                        <Plus size={14} />
                        Add rule
                    </button>
                </div>

                {rules.length > 0 && (
                    <div className="space-y-2">
                        {rules.map((rule, index) => {
                            const invalid =
                                rule.lower !== '' && rule.lower === rule.higher;
                            return (
                                <div key={index} className="flex items-center gap-2">
                                    <select
                                        data-testid={`rule-lower-${index}`}
                                        value={rule.lower}
                                        onChange={e => setRule(index, 'lower', e.target.value)}
                                        className="flex-1 px-3 py-2 bg-white/5 border border-white/10 rounded text-white text-sm focus:outline-none focus:ring-2 focus:ring-purple-500"
                                    >
                                        <option value="">lower column…</option>
                                        {orderableColumns.map(c => (
                                            <option key={c} value={c}>{c}</option>
                                        ))}
                                    </select>
                                    <span className="text-zinc-500 text-sm shrink-0">&le;</span>
                                    <select
                                        data-testid={`rule-higher-${index}`}
                                        value={rule.higher}
                                        onChange={e => setRule(index, 'higher', e.target.value)}
                                        className={`flex-1 px-3 py-2 bg-white/5 border rounded text-white text-sm focus:outline-none focus:ring-2 focus:ring-purple-500 ${invalid ? 'border-red-500/50' : 'border-white/10'}`}
                                    >
                                        <option value="">higher column…</option>
                                        {orderableColumns.map(c => (
                                            <option key={c} value={c}>{c}</option>
                                        ))}
                                    </select>
                                    <button
                                        type="button"
                                        onClick={() => removeRule(index)}
                                        className="p-2 hover:bg-red-500/10 rounded text-red-400 transition-colors shrink-0"
                                        title="Remove rule"
                                    >
                                        <Trash2 size={14} />
                                    </button>
                                </div>
                            );
                        })}
                        {rules.some(r => r.lower !== '' && r.lower === r.higher) && (
                            <p className="text-xs text-red-400">
                                Rule columns must differ.
                            </p>
                        )}
                    </div>
                )}
            </div>

            {/* Composite unique keys */}
            <div className="space-y-3 mt-6">
                <div className="flex items-center justify-between">
                    <div>
                        <p className="text-sm font-medium text-zinc-300">Composite unique keys</p>
                        <p className="text-xs text-zinc-500">
                            Column combinations guaranteed distinct on every generated row
                            (e.g. site_id + slot). Member columns trade some distribution
                            fidelity for exactness.
                        </p>
                    </div>
                    <button
                        type="button"
                        data-testid="add-composite-group"
                        onClick={addGroup}
                        disabled={keyableColumns.length < 2}
                        className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg bg-purple-500/10 hover:bg-purple-500/20 text-purple-400 border border-purple-500/20 transition-colors disabled:opacity-40 disabled:cursor-not-allowed shrink-0"
                    >
                        <Plus size={14} />
                        Add key
                    </button>
                </div>

                {groups.map((group, index) => {
                    const remaining = keyableColumns.filter(c => !group.includes(c));
                    return (
                        <div
                            key={index}
                            data-testid={`composite-group-${index}`}
                            className="flex items-center gap-2 flex-wrap p-2 rounded-lg bg-white/5 border border-white/10"
                        >
                            {group.map(col => (
                                <span
                                    key={col}
                                    className="flex items-center gap-1 px-2 py-1 rounded bg-purple-500/15 text-purple-300 text-xs font-mono"
                                >
                                    {col}
                                    <button
                                        type="button"
                                        onClick={() => removeGroupColumn(index, col)}
                                        className="hover:text-white transition-colors"
                                        title="Remove column"
                                    >
                                        <X size={11} />
                                    </button>
                                </span>
                            ))}
                            {remaining.length > 0 && (
                                <select
                                    value=""
                                    onChange={e => addGroupColumn(index, e.target.value)}
                                    className="px-2 py-1 bg-white/5 border border-white/10 rounded text-zinc-400 text-xs focus:outline-none focus:ring-2 focus:ring-purple-500"
                                >
                                    <option value="">+ add column…</option>
                                    {remaining.map(c => (
                                        <option key={c} value={c}>{c}</option>
                                    ))}
                                </select>
                            )}
                            <span className="flex-1" />
                            {group.length === 1 && (
                                <span className="text-xs text-amber-400">needs &ge;2 columns</span>
                            )}
                            <button
                                type="button"
                                onClick={() => removeGroup(index)}
                                className="p-1.5 hover:bg-red-500/10 rounded text-red-400 transition-colors shrink-0"
                                title="Remove key"
                            >
                                <Trash2 size={14} />
                            </button>
                        </div>
                    );
                })}
            </div>
        </div>
    );
}
