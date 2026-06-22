import {
    BaseEdge,
    EdgeLabelRenderer,
    getSmoothStepPath,
    type EdgeProps,
    type Edge,
} from '@xyflow/react';

const TYPE_LABELS: Record<string, string> = {
    one_to_one: '1:1',
    one_to_many: '1:N',
    many_to_many: 'M:N',
};

type RelationshipEdgeData = {
    relationshipType?: string;
    columnPairs?: { source_column: string; target_column: string; role: string }[];
    correlatedFanout?: boolean;
    conditioningColumn?: string | null;
};

export function RelationshipEdge({
    id,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    markerEnd,
    style,
    data,
}: EdgeProps<Edge<RelationshipEdgeData>>) {
    const [edgePath, labelX, labelY] = getSmoothStepPath({
        sourceX,
        sourceY,
        targetX,
        targetY,
        sourcePosition,
        targetPosition,
    });

    const relType = data?.relationshipType;
    const label = relType ? TYPE_LABELS[relType] ?? relType : null;
    const hasConstraints = data?.columnPairs?.some((cp) => cp.role === 'constraint');

    return (
        <>
            <BaseEdge id={id} path={edgePath} markerEnd={markerEnd} style={style} />
            {label && (
                <EdgeLabelRenderer>
                    <div
                        style={{
                            position: 'absolute',
                            transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
                            pointerEvents: 'all',
                        }}
                        className="flex items-center gap-1 px-2 py-0.5 rounded-full bg-zinc-800 border border-white/10 text-[10px] font-mono text-zinc-300 cursor-pointer hover:border-blue-500/40 hover:text-white transition-colors"
                    >
                        <span>{label}</span>
                        {hasConstraints && (
                            <span className="w-1.5 h-1.5 rounded-full bg-purple-400" title="Has constraints" />
                        )}
                        {data?.correlatedFanout && (
                            <span className="w-1.5 h-1.5 rounded-full bg-orange-400" title="Correlated fan-out" />
                        )}
                        {data?.conditioningColumn && (
                            <span
                                className="w-1.5 h-1.5 rounded-full border border-purple-400 bg-transparent"
                                title={`Conditioned on ${data.conditioningColumn}`}
                            />
                        )}
                    </div>
                </EdgeLabelRenderer>
            )}
        </>
    );
}
