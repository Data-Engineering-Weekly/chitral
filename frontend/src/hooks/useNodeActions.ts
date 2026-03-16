import { useCallback, useState, useRef } from 'react';
import { useReactFlow } from '@xyflow/react';
import toast from 'react-hot-toast';
import { useContextMenuStore } from '../stores/contextMenuStore';
import { useFocusMode } from './useFocusMode';

const API_URL = 'http://localhost:8000/api';

export function useNodeActions() {
    const { nodeId, nodeType, closeMenu } = useContextMenuStore();
    const { setNodes, setEdges } = useReactFlow();
    const { showLineage } = useFocusMode();

    // Capture nodeId for delete so it survives store clears
    const deleteNodeIdRef = useRef<string | null>(null);

    // Modal states
    const [isViewDetailsOpen, setIsViewDetailsOpen] = useState(false);
    const [isEditMetadataOpen, setIsEditMetadataOpen] = useState(false);
    const [isDeleteDialogOpen, setIsDeleteDialogOpen] = useState(false);

    const handleAction = useCallback(async (actionId: string) => {
        if (!nodeId) return;

        console.log(`🎬 Action: ${actionId} on ${nodeType} ${nodeId}`);

        switch (actionId) {
            case 'copy-id':
                await navigator.clipboard.writeText(nodeId);
                toast.success('ID copied to clipboard');
                break;

            case 'show-lineage':
                showLineage(nodeId);
                toast.success('Loading lineage...');
                break;

            case 'view-details':
                setIsViewDetailsOpen(true);
                break;

            case 'edit-metadata':
                setIsEditMetadataOpen(true);
                break;

            case 'view-dependencies':
                // TODO: Open ViewDependenciesModal
                toast('View Dependencies modal - Coming soon');
                break;

            case 'add-relationship':
                // TODO: Open AddRelationshipModal
                toast('Add Relationship modal - Coming soon');
                break;

            case 'generate-sql':
                // TODO: Open GenerateSQLModal
                toast('Generate SQL modal - Coming soon');
                break;

            case 'data-quality':
                // TODO: Open DataQualityModal
                toast('Data Quality modal - Coming soon');
                break;

            case 'export':
                // TODO: Open ExportModal
                toast('Export modal - Coming soon');
                break;

            case 'duplicate':
                try {
                    const res = await fetch(`${API_URL}/datasets/${nodeId}/duplicate`, {
                        method: 'POST',
                    });
                    if (!res.ok) throw new Error('Failed to duplicate');
                    const newDataset = await res.json();
                    toast.success(`Duplicated as ${newDataset.name}`);
                    // TODO: Add new node to canvas
                } catch {
                    toast.error('Failed to duplicate dataset');
                }
                break;

            case 'pin':
                // TODO: Implement pin/favorite
                toast('Pin/Favorite - Coming soon');
                break;

            case 'add-note':
                // TODO: Open AddNoteModal
                toast('Add Note modal - Coming soon');
                break;

            case 'delete':
                deleteNodeIdRef.current = nodeId;
                setIsDeleteDialogOpen(true);
                break;

            case 'view-formula':
                // TODO: Open ViewFormulaModal
                toast('View Formula modal - Coming soon');
                break;

            case 'edit-metric':
                // TODO: Open EditMetricModal
                toast('Edit Metric modal - Coming soon');
                break;

            case 'test-metric':
                // TODO: Open TestMetricModal
                toast('Test Metric modal - Coming soon');
                break;

            case 'export-sql':
                // TODO: Open GenerateSQLModal for metric
                toast('Export SQL modal - Coming soon');
                break;

            case 'clone-metric':
                try {
                    const res = await fetch(`${API_URL}/metrics/${nodeId}/clone`, {
                        method: 'POST',
                    });
                    if (!res.ok) throw new Error('Failed to clone');
                    const newMetric = await res.json();
                    toast.success(`Cloned as ${newMetric.name}`);
                    // TODO: Add new node to canvas
                } catch {
                    toast.error('Failed to clone metric');
                }
                break;

            default:
                console.warn(`Unknown action: ${actionId}`);
        }

        // Only close menu for actions that don't open modals
        // Modal actions need to preserve the context (nodeId, nodeType, nodeData)
        const modalActions = ['view-details', 'edit-metadata', 'delete'];
        if (!modalActions.includes(actionId)) {
            closeMenu();
        }
    }, [nodeId, nodeType, closeMenu, showLineage]);

    const handleDeleteSuccess = () => {
        const deletedId = deleteNodeIdRef.current;
        setNodes((nds) => nds.filter((n) => n.id !== deletedId));
        setEdges((eds) => eds.filter((e) => e.source !== deletedId && e.target !== deletedId));
        deleteNodeIdRef.current = null;
    };

    const handleEditSuccess = () => {
        // Refresh the node data (could fetch from API or update locally)
        // For now, just close the modal - the node will refresh on next load
    };

    return {
        handleAction,
        isViewDetailsOpen,
        setIsViewDetailsOpen,
        isEditMetadataOpen,
        setIsEditMetadataOpen,
        isDeleteDialogOpen,
        setIsDeleteDialogOpen,
        handleDeleteSuccess,
        handleEditSuccess,
    };
}
