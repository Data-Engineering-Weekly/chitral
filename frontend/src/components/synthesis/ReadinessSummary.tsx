import { AlertTriangle, ArrowRight, GitBranch, Info } from 'lucide-react';
import type { RelationshipResponse, SynthesisConfig } from '../../types/api';

export interface SelectedDataset {
    id: string;
    name: string;
    synthesis_config: SynthesisConfig | null;
}

interface ReadinessSummaryProps {
    selected: SelectedDataset[];
    relationships: RelationshipResponse[];
    datasetNamesById: Map<string, string>;
}

/**
 * Pre-run summary: what's designed (relationships, constraints, conditioning)
 * for the selected tables, with hints when the design is incomplete.
 * Design happens on the canvas; this is the read-only checkpoint.
 */
export function ReadinessSummary({ selected, relationships, datasetNamesById }: ReadinessSummaryProps) {
    const selectedIds = new Set(selected.map(d => d.id));

    const internal = relationships.filter(
        r => selectedIds.has(r.source_id) && selectedIds.has(r.target_id),
    );
    const boundary = relationships.filter(
        r => selectedIds.has(r.target_id) !== selectedIds.has(r.source_id)
            && (selectedIds.has(r.target_id) || selectedIds.has(r.source_id)),
    );

    const typeLabel = (t: string | null) =>
        t === 'one_to_one' ? '1:1' : t === 'many_to_many' ? 'M:N' : '1:N';

    const hasAnyConfig = selected.some(d => {
        const c = d.synthesis_config;
        return c && (
            c.discriminator_column
            || (c.ordering_rules?.length ?? 0) > 0
            || (c.composite_unique_keys?.length ?? 0) > 0
        );
    });
    const nothingDesigned = internal.length === 0 && !hasAnyConfig;

    return (
        <div
            data-testid="readiness-summary"
            className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3 space-y-3"
        >
            <p className="text-xs font-medium text-zinc-400 flex items-center gap-1.5">
                <GitBranch size={12} />
                What will be preserved
            </p>

            {/* Relationships among the selected tables */}
            {internal.length > 0 && (
                <div className="space-y-1.5">
                    {internal.map(rel => {
                        const join = rel.column_pairs.find(cp => cp.role === 'join_key');
                        const constraints = rel.column_pairs.filter(cp => cp.role === 'constraint');
                        return (
                            <div key={rel.id} className="text-xs text-zinc-300">
                                <span className="font-mono">{datasetNamesById.get(rel.source_id)}</span>
                                <ArrowRight size={10} className="inline mx-1 text-zinc-600" />
                                <span className="font-mono">{datasetNamesById.get(rel.target_id)}</span>
                                <span className="text-zinc-500"> · {typeLabel(rel.relationship_type)}</span>
                                {join && (
                                    <span className="text-zinc-500"> · join {join.source_column}</span>
                                )}
                                <span className="ml-1 inline-flex gap-1 align-middle">
                                    {constraints.map(c => (
                                        <span key={c.target_column} className="px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-300 text-[10px]">
                                            co-match {c.target_column}
                                        </span>
                                    ))}
                                    {rel.correlated_fanout && (
                                        <span className="px-1.5 py-0.5 rounded bg-orange-500/10 text-orange-300 text-[10px]">
                                            correlated fan-out
                                        </span>
                                    )}
                                    {rel.conditioning_column && (
                                        <span className="px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-300 text-[10px]">
                                            conditioned on {rel.conditioning_column}
                                        </span>
                                    )}
                                </span>
                            </div>
                        );
                    })}
                </div>
            )}

            {/* Per-table synthesis config */}
            <div className="space-y-1">
                {selected.map(d => {
                    const c = d.synthesis_config;
                    const chips: { key: string; label: string }[] = [];
                    if (c?.ordering_rules?.length) {
                        chips.push({ key: 'ord', label: `ordering ×${c.ordering_rules.length}` });
                    }
                    if (c?.composite_unique_keys?.length) {
                        chips.push({ key: 'cuk', label: `composite key ×${c.composite_unique_keys.length}` });
                    }
                    if (c?.discriminator_column) {
                        chips.push({ key: 'disc', label: `discriminator: ${c.discriminator_column}` });
                    }
                    return (
                        <div key={d.id} className="flex items-center gap-2 text-xs">
                            <span className="font-mono text-zinc-300">{d.name}</span>
                            {chips.length > 0 ? (
                                chips.map(chip => (
                                    <span key={chip.key} className="px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-300 text-[10px]">
                                        {chip.label}
                                    </span>
                                ))
                            ) : (
                                <span className="text-[10px] text-zinc-600">no synthesis config</span>
                            )}
                        </div>
                    );
                })}
            </div>

            {/* Boundary warnings: half-selected relationships */}
            {boundary.length > 0 && (
                <div className="space-y-1">
                    {boundary.map(rel => {
                        const childIn = selectedIds.has(rel.target_id);
                        const insideName = datasetNamesById.get(childIn ? rel.target_id : rel.source_id);
                        const outsideName = datasetNamesById.get(childIn ? rel.source_id : rel.target_id);
                        return (
                            <p key={rel.id} className="text-[11px] text-amber-300 flex items-start gap-1.5">
                                <AlertTriangle size={11} className="mt-0.5 shrink-0" />
                                <span>
                                    <span className="font-mono">{insideName}</span>
                                    {childIn ? ' references ' : ' is referenced by '}
                                    <span className="font-mono">{outsideName}</span>
                                    {childIn
                                        ? ' — include it to keep referential integrity, or FKs fall back to value generation.'
                                        : ' — that table is not part of this job.'}
                                </span>
                            </p>
                        );
                    })}
                </div>
            )}

            {/* Global hint */}
            {nothingDesigned && (
                <p className="text-[11px] text-zinc-500 flex items-start gap-1.5">
                    <Info size={11} className="mt-0.5 shrink-0" />
                    Nothing designed yet for these tables — draw relationships and set
                    synthesis settings on the canvas first (right-click a table → Edit
                    Metadata, or drag between tables to relate them).
                </p>
            )}
        </div>
    );
}
