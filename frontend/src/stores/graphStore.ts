import { create } from 'zustand';

interface GraphStore {
    mode: 'full' | 'focus';
    focusNodeId: string | null;
    setFocusMode: (nodeId: string) => void;
    setFullMode: () => void;
}

export const useGraphStore = create<GraphStore>((set) => ({
    mode: 'full',
    focusNodeId: null,
    setFocusMode: (nodeId) => set({ mode: 'focus', focusNodeId: nodeId }),
    setFullMode: () => set({ mode: 'full', focusNodeId: null }),
}));
