import { useCallback, type Dispatch, type SetStateAction } from 'react';
import ELK from 'elkjs/lib/elk.bundled.js';
import { useReactFlow, type Node } from '@xyflow/react';

const elk = new ELK();

const defaultOptions = {
    'elk.algorithm': 'layered',
    'elk.direction': 'RIGHT',
    'elk.layered.spacing.nodeNodeBetweenLayers': '150',
    'elk.spacing.nodeNode': '100',
    'elk.layered.spacing.edgeNodeBetweenLayers': '50',
    'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX',
};

type SetNodes = Dispatch<SetStateAction<Node[]>>;

/**
 * ELK auto-layout. Pass the ``setNodes`` from ``useNodesState`` so updates
 * hit the controlled ``nodes={nodes}`` state (``useReactFlow().setNodes``
 * alone is unreliable in controlled mode).
 */
export const useLayout = (setNodes: SetNodes) => {
    const { getNodes, getEdges, fitView } = useReactFlow();

    const onLayout = useCallback(async (direction = 'RIGHT') => {
        const nodes = getNodes();
        const edges = getEdges();

        const layoutOptions = {
            ...defaultOptions,
            'elk.direction': direction,
        };

        // Layout visible nodes; keep hidden ones in place for when the filter clears.
        const layoutTargets = nodes.filter(n => !n.hidden);
        const layoutTargetIds = new Set(layoutTargets.map(n => n.id));
        const layoutEdges = edges.filter(
            e => !e.hidden
                && layoutTargetIds.has(e.source)
                && layoutTargetIds.has(e.target),
        );

        const graph = {
            id: 'root',
            layoutOptions,
            children: layoutTargets.map((node) => ({
                id: node.id,
                width: node.type === 'dataset' ? 240 : 180,
                height: node.type === 'dataset' ? 200 : 50,
            })),
            edges: layoutEdges.map((edge) => ({
                id: edge.id,
                sources: [edge.source],
                targets: [edge.target],
            })),
        };

        try {
            const layout = await elk.layout(graph);
            const positions = new Map(
                (layout.children ?? []).map(n => [n.id, { x: n.x ?? 0, y: n.y ?? 0 }]),
            );

            setNodes((prev) =>
                prev.map((node) => {
                    const pos = positions.get(node.id);
                    if (!pos) return node;
                    return { ...node, position: pos };
                }),
            );

            window.requestAnimationFrame(() => {
                fitView({ duration: 800 });
            });
        } catch (err) {
            console.error('Layout failed', err);
        }
    }, [getNodes, getEdges, setNodes, fitView]);

    return { onLayout };
};
