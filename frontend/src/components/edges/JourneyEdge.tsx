import { BaseEdge, EdgeLabelRenderer, getBezierPath, type Edge, type EdgeProps } from '@xyflow/react';
import { Clock3, Route } from 'lucide-react';

interface JourneyEdgeData extends Record<string, unknown> {
  transitionId: string;
  probability: number;
  delayType: string;
  fromEventId: string;
  toEventId: string;
}

export function JourneyEdge({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data }: EdgeProps<Edge<JourneyEdgeData>>) {
  const [path, labelX, labelY] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, curvature: 0.35 });
  return (
    <>
      <BaseEdge id={id} path={path} markerEnd={markerEnd} style={{ stroke: '#c084fc', strokeWidth: 2, strokeDasharray: '7 5' }} />
      <EdgeLabelRenderer>
        <div
          role="button"
          tabIndex={0}
          aria-label={`Journey transition ${data?.fromEventId} to ${data?.toEventId}, probability ${Math.round((data?.probability ?? 0) * 100)} percent`}
          style={{ position: 'absolute', transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`, pointerEvents: 'all' }}
          className="flex items-center gap-1.5 rounded-md border border-purple-400/40 bg-zinc-950 px-2 py-1 text-[10px] text-purple-100 shadow-lg focus:outline-none focus:ring-2 focus:ring-purple-400"
        >
          <Route size={11} aria-hidden="true" />
          <span>{Math.round((data?.probability ?? 0) * 100)}%</span>
          <Clock3 size={10} aria-hidden="true" />
          <span>{data?.delayType}</span>
        </div>
      </EdgeLabelRenderer>
    </>
  );
}
