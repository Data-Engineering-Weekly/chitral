import { useCallback } from 'react';
import ELK from 'elkjs/lib/elk.bundled.js';
import { useReactFlow } from '@xyflow/react';

const elk = new ELK();

const defaultOptions = {
    'elk.algorithm': 'layered',
    'elk.direction': 'RIGHT',
    'elk.layered.spacing.nodeNodeBetweenLayers': '150',
    'elk.spacing.nodeNode': '100',
    'elk.layered.spacing.edgeNodeBetweenLayers': '50',
    'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX',
};

export const useLayout = () => {
    const { getNodes, getEdges, setNodes, fitView } = useReactFlow();

    const onLayout = useCallback(async (direction = 'RIGHT') => {
        const nodes = getNodes();
        const edges = getEdges();

        const layoutOptions = {
            ...defaultOptions,
            'elk.direction': direction,
        };

        const graph = {
            id: 'root',
            layoutOptions,
            children: nodes.map((node) => ({
                id: node.id,
                width: node.type === 'dataset' ? 240 : 180,
                height: node.type === 'dataset' ? 200 : 50,
            })),
            edges: edges.map((edge) => ({
                id: edge.id,
                sources: [edge.source],
                targets: [edge.target],
            })),
        };

        try {
            const layout = await elk.layout(graph);
            const layoutNodes = nodes.map((node) => {
                const layoutNode = layout.children?.find((n) => n.id === node.id);
                if (layoutNode) {
                    return { ...node, position: { x: layoutNode.x!, y: layoutNode.y! } };
                }
                return node;
            });

            setNodes(layoutNodes);

            // Fit view with animation after layout
            window.requestAnimationFrame(() => {
                fitView({ duration: 800 });
            });
        } catch (err) {
            console.error('Layout failed', err);
        }
    }, [getNodes, getEdges, setNodes, fitView]);

    return { onLayout };
};
