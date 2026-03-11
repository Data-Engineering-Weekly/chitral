import { useEffect, useRef } from 'react';
import type { Node, Edge } from '@xyflow/react';

const API_URL = 'http://localhost:8000/spec';

export function usePersistence(
    nodes: Node[],
    edges: Edge[],
    setNodes: (nodes: Node[]) => void,
    setEdges: (edges: Edge[]) => void,
    onLayout?: () => Promise<void>
) {
    const isLoaded = useRef(false);

    // Load on Mount
    useEffect(() => {
        async function load() {
            try {
                const res = await fetch(API_URL);
                const data = await res.json();

                if (data.nodes) {
                    setNodes(data.nodes);
                }
                if (data.edges) {
                    setEdges(data.edges);
                }
                isLoaded.current = true;
                console.log('✅ Graph loaded from backend');

                // Apply auto-layout after loading
                if (data.nodes && data.edges && onLayout) {
                    // Small delay to ensure React Flow is ready
                    setTimeout(() => {
                        console.log('🎨 Applying auto-layout...');
                        onLayout();
                    }, 100);
                }
            } catch (err) {
                console.error('❌ Failed to load graph:', err);
            }
        }
        load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    // Save on Change (Debounced)
    useEffect(() => {
        if (!isLoaded.current) return;

        const timer = setTimeout(async () => {
            try {
                const payload = { nodes, edges };
                await fetch(API_URL, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                console.log('💾 Graph saved to spec.yaml');
            } catch (err) {
                console.error('❌ Failed to save graph:', err);
            }
        }, 1000); // 1s Debounce

        return () => clearTimeout(timer);
    }, [nodes, edges]);
}
