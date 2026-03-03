import { create } from 'zustand';

interface ContextMenuStore {
    isOpen: boolean;
    nodeId: string | null;
    nodeType: 'dataset' | 'metric' | null;
    nodeData: any;
    position: { x: number; y: number };
    openMenu: (nodeId: string, nodeType: 'dataset' | 'metric', nodeData: any, position: { x: number; y: number }) => void;
    closeMenu: () => void;
}

export const useContextMenuStore = create<ContextMenuStore>((set) => ({
    isOpen: false,
    nodeId: null,
    nodeType: null,
    nodeData: null,
    position: { x: 0, y: 0 },
    openMenu: (nodeId, nodeType, nodeData, position) =>
        set({ isOpen: true, nodeId, nodeType, nodeData, position }),
    closeMenu: () =>
        set({ isOpen: false, nodeId: null, nodeType: null, nodeData: null }),
}));
