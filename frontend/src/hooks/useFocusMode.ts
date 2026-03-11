import { useCallback } from 'react';
import { useReactFlow } from '@xyflow/react';
import { useGraphStore } from '../stores/graphStore';

const API_URL = 'http://localhost:8000/api/datasets';

export function useFocusMode() {
    const { setNodes, setEdges, fitView } = useReactFlow();
    const { setFocusMode, setFullMode } = useGraphStore();

    const showLineage = useCallback(async (datasetId: string, upstreamDepth = 2, downstreamDepth = 2) => {
        try {
            console.log(`🎯 Loading lineage for ${datasetId}...`);
            const res = await fetch(
                `${API_URL}/${datasetId}/lineage?upstream_depth=${upstreamDepth}&downstream_depth=${downstreamDepth}`
            );

            if (!res.ok) {
                throw new Error(`Failed to load lineage: ${res.statusText}`);
            }

            const data = await res.json();

            // Transform nodes to React Flow format
            const nodes = data.nodes.map((node: Record<string, unknown>) => ({
                id: node.id,
                type: node.type || 'dataset',
                position: { x: node.position_x || 0, y: node.position_y || 0 },
                data: {
                    label: node.name,
                    name: node.name,
                    description: node.description,
                    owner: node.owner,
                    // Transform fields to columns format expected by DatasetNode
                    columns: node.fields ? (node.fields as Record<string, unknown>[]).map((field: Record<string, unknown>) => ({
                        name: field.name,
                        type: field.data_type || field.dataType,
                        isKey: field.is_primary_key || field.isPrimaryKey,
                    })) : [],
                    fields: node.fields || [],
                    formula: node.formula,
                    healthScore: node.health_score,
                    health: node.health_score,
                },
            }));

            // Transform edges to React Flow format
            const edges = data.edges.map((edge: Record<string, unknown>) => ({
                id: edge.id,
                source: edge.source_id,
                target: edge.target_id,
                sourceHandle: edge.source_handle,
                targetHandle: edge.target_handle,
                type: 'smoothstep',
                animated: true,
            }));

            setNodes(nodes);
            setEdges(edges);
            setFocusMode(datasetId);

            // Apply layout and fit view
            setTimeout(() => {
                fitView({ duration: 500, padding: 0.2 });
            }, 100);

            console.log(`✅ Loaded ${data.stats.total_nodes} nodes in lineage`);
        } catch (err) {
            console.error('❌ Failed to load lineage:', err);
        }
    }, [setNodes, setEdges, setFocusMode, fitView]);

    const exitFocus = useCallback(async () => {
        console.log('🔙 Exiting focus mode...');
        setFullMode();

        // Reload full graph from /spec endpoint
        try {
            const res = await fetch('http://localhost:8000/spec');
            const data = await res.json();

            if (data.nodes) {
                setNodes(data.nodes);
            }
            if (data.edges) {
                setEdges(data.edges);
            }

            setTimeout(() => fitView({ duration: 500 }), 100);
        } catch (err) {
            console.error('Failed to reload full graph:', err);
        }
    }, [setFullMode, setNodes, setEdges, fitView]);

    return { showLineage, exitFocus };
}
