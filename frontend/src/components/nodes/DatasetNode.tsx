import { Handle, Position, type NodeProps, type Node } from '@xyflow/react';
import { ArrowUpDown, Database, KeyRound, MoreHorizontal, GitBranch, Split, Sparkles } from 'lucide-react';
import { cn } from '../../lib/utils';
import { useFocusMode } from '../../hooks/useFocusMode';
import { useContextMenuStore } from '../../stores/contextMenuStore';
import type { SynthesisConfig } from '../../types/api';

type Column = {
    name: string;
    type: string;
    isKey?: boolean;
};

type DatasetData = {
    label: string;
    columns: Column[];
    health?: number;
    synthesisConfig?: SynthesisConfig | null;
    datasourceId?: string | null;
    datasourceName?: string | null;
    datasourceConnectorType?: string | null;
    journeyEvents?: string[];
};

export function DatasetNode({ data, selected, id }: NodeProps<Node<DatasetData>>) {
    const { showLineage } = useFocusMode();
    const { openMenu } = useContextMenuStore();

    const cfg = data.synthesisConfig;
    const orderingCount = cfg?.ordering_rules?.length ?? 0;
    const compositeCount = cfg?.composite_unique_keys?.length ?? 0;
    const discriminator = cfg?.discriminator_column ?? null;
    const hasSynthesisBadges = orderingCount > 0 || compositeCount > 0 || !!discriminator;

    const handleMenuClick = (e: React.MouseEvent) => {
        e.stopPropagation();
        openMenu(id, 'dataset', data, { x: e.clientX, y: e.clientY });
    };

    return (
        <div
            data-testid={`dataset-node-${id}`}
            className={cn(
                "group relative min-w-[240px] rounded-xl border border-white/10 bg-zinc-900/70 backdrop-blur-xl shadow-2xl transition-all duration-300",
                selected ? "border-blue-500/50 shadow-[0_0_30px_-5px_theme(colors.blue.500/0.3)]" : "hover:border-white/20"
            )}
        >
            {/* Header */}
            <div className="flex items-center justify-between border-b border-white/5 p-4">
                <div className="flex items-center gap-3">
                    <div className="rounded-lg bg-blue-500/10 p-2 text-blue-400">
                        <Database size={16} />
                    </div>
                    <div>
                        <div className="font-semibold text-zinc-100 text-sm">{data.label}</div>
                        <div className="text-[10px] text-zinc-500 font-medium uppercase tracking-wider">
                            Table
                        </div>
                    </div>
                </div>
                <button
                    data-testid="node-menu-trigger"
                    onClick={handleMenuClick}
                    className="text-zinc-500 hover:text-zinc-300 transition-colors"
                >
                    <MoreHorizontal size={16} />
                </button>
            </div>

            {/* Columns */}
            <div className="p-2 space-y-1">
                {data.columns.slice(0, 5).map((col: Column, i: number) => (
                    <div
                        key={i}
                        className="group/col flex items-center justify-between rounded-md px-2 py-1.5 text-xs text-zinc-400 hover:bg-white/5 hover:text-zinc-200 transition-colors"
                    >
                        <div className="flex items-center gap-2">
                            {col.isKey && (
                                <div className="h-1.5 w-1.5 rounded-full bg-yellow-500/80 shadow-[0_0_8px_theme(colors.yellow.500)]" />
                            )}
                            <span className={cn(col.isKey && "font-medium text-yellow-100/90")}>
                                {col.name}
                            </span>
                        </div>
                        <span className="text-[10px] text-zinc-600 font-mono group-hover/col:text-zinc-500">
                            {col.type}
                        </span>

                        {/* Handles for column-level lineage (visible on hover) */}
                        <Handle
                            type="source"
                            position={Position.Right}
                            id={`col-${col.name}-source`}
                            className="!h-2 !w-2 !bg-blue-500/50 !border-none !-right-1 opacity-0 group-hover/col:opacity-100 transition-opacity"
                        />
                        <Handle
                            type="target"
                            position={Position.Left}
                            id={`col-${col.name}-target`}
                            className="!h-2 !w-2 !bg-blue-500/50 !border-none !-left-1 opacity-0 group-hover/col:opacity-100 transition-opacity"
                        />
                    </div>
                ))}
                {data.columns.length > 5 && (
                    <div className="px-2 py-1 text-[10px] text-zinc-600 italic">
                        + {data.columns.length - 5} more columns...
                    </div>
                )}
            </div>

            {/* Synthesis config badges */}
            {!!data.journeyEvents?.length && (
                <div data-testid="journey-event-badges" className="flex flex-wrap gap-1 border-t border-purple-400/20 px-4 py-2">
                    {data.journeyEvents.map((event) => (
                        <span key={event} className="flex items-center gap-1 rounded-full border border-purple-400/30 bg-purple-500/10 px-1.5 py-0.5 text-[10px] text-purple-200">
                            <Sparkles size={9} aria-hidden="true" />{event}
                        </span>
                    ))}
                </div>
            )}

            {/* Synthesis config badges */}
            {hasSynthesisBadges && (
                <div
                    data-testid="synthesis-badges"
                    className="flex items-center gap-2 border-t border-white/5 px-4 py-2"
                >
                    {orderingCount > 0 && (
                        <span
                            title={`${orderingCount} ordering rule${orderingCount !== 1 ? 's' : ''}`}
                            className="flex items-center gap-1 text-[10px] text-purple-300/80"
                        >
                            <ArrowUpDown size={10} /> {orderingCount}
                        </span>
                    )}
                    {compositeCount > 0 && (
                        <span
                            title={`${compositeCount} composite unique key${compositeCount !== 1 ? 's' : ''}`}
                            className="flex items-center gap-1 text-[10px] text-amber-300/80"
                        >
                            <KeyRound size={10} /> {compositeCount}
                        </span>
                    )}
                    {discriminator && (
                        <span
                            title={`Discriminator: ${discriminator}`}
                            className="flex items-center gap-1 text-[10px] text-blue-300/80"
                        >
                            <Split size={10} /> {discriminator}
                        </span>
                    )}
                </div>
            )}

            {/* Footer / Health */}
            {data.health !== undefined && (
                <div className="flex items-center justify-between border-t border-white/5 px-4 py-3">
                    <div className="text-[10px] text-zinc-500">Health Score</div>
                    <div className={cn(
                        "text-xs font-bold",
                        data.health > 80 ? "text-emerald-400" :
                            data.health > 50 ? "text-yellow-400" : "text-red-400"
                    )}>
                        {data.health}%
                    </div>
                </div>
            )}

            {/* Show Lineage Button */}
            <div className="border-t border-white/5 px-3 py-2">
                <button
                    onClick={() => showLineage(id)}
                    className="w-full flex items-center justify-center gap-2 px-3 py-1.5 text-xs text-blue-400 hover:text-blue-300 hover:bg-blue-500/10 rounded-md transition-colors"
                >
                    <GitBranch size={12} />
                    Show Lineage
                </button>
            </div>

            {/* Main Node Handles */}
            <Handle type="target" position={Position.Left} className="!w-1 !h-8 !rounded-r-full !bg-zinc-600 !border-none !-left-0.5" />
            <Handle type="source" position={Position.Right} className="!w-1 !h-8 !rounded-l-full !bg-zinc-600 !border-none !-right-0.5" />
        </div>
    );
}
