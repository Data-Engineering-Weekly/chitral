import React from 'react';
import {
  ReactFlow,
  Background,
  BackgroundVariant,
  Controls,
  ReactFlowProvider,
  ConnectionMode,
  MarkerType,
  useNodesState,
  useEdgesState,
  useReactFlow,
  type Node,
  type Edge,
  type Connection
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Route, Search, X } from 'lucide-react';
import toast from 'react-hot-toast';

import { DatasetNode } from './components/nodes/DatasetNode';
import { MetricNode } from './components/nodes/MetricNode';
import { DatasetModal } from './components/modals/DatasetModal';
import { Breadcrumb } from './components/Breadcrumb';
import { ContextMenu } from './components/ContextMenu/ContextMenu';
import { ViewDetailsModal } from './components/ContextMenu/actions/ViewDetailsModal';
import { EditMetadataModal } from './components/ContextMenu/actions/EditMetadataModal';
import { DeleteConfirmDialog } from './components/ContextMenu/actions/DeleteConfirmDialog';
import { NewCanvasDialog } from './components/NewCanvasDialog';
import { ToastProvider } from './components/Toast/ToastProvider';
import type { DatasetFormData } from './components/modals/DatasetModal';
import { useLayout } from './hooks/useLayout';
import { usePersistence } from './hooks/usePersistence';
import { useNodeActions } from './hooks/useNodeActions';
import { ConnectorsSidebar } from './components/connectors/ConnectorsSidebar';
import { SynthesisPanel } from './components/SynthesisPanel';
import { RelationshipDialog, type ColumnPair } from './components/RelationshipDialog';
import { RelationshipDetailsDialog } from './components/RelationshipDetailsDialog';
import { RelationshipEdge } from './components/edges/RelationshipEdge';
import { JourneyEdge } from './components/edges/JourneyEdge';
import { GenerationWorkspace } from './components/generation/GenerationWorkspace';
import { useGenerationCapabilities } from './hooks/useGenerationCapabilities';
import { datasetIdsForView, journeyEdges } from './lib/generationSpec';
import type { CanvasView, GenerationSpecification } from './types/generation';
import {
  SOURCE_FILTER_ALL,
  applyEdgeVisibility,
  applyNodeVisibility,
  buildSourceFilterOptions,
  type SourceFilterValue,
} from './lib/canvasSourceFilter';

const API_BASE = 'http://localhost:8000/api';

const nodeTypes = {
  dataset: DatasetNode,
  metric: MetricNode,
} as const;

const edgeTypes = {
  relationship: RelationshipEdge,
  journey: JourneyEdge,
} as const;

const defaultEdgeOptions = {
  animated: true,
  style: { stroke: '#71717a', strokeWidth: 1.5 },
  type: 'relationship',
  markerEnd: { type: MarkerType.ArrowClosed, color: '#71717a' },
};

const initialNodes: Node[] = [];
const initialEdges: Edge[] = [];

function Flow() {
  const [nodes, setNodes, onNodesChange] = useNodesState(initialNodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(initialEdges);
  const [isDatasetModalOpen, setIsDatasetModalOpen] = React.useState(false);
  const [isConnectorSidebarOpen, setIsConnectorSidebarOpen] = React.useState(false);
  const [isSynthesisPanelOpen, setIsSynthesisPanelOpen] = React.useState(false);
  const [isGenerationWorkspaceOpen, setIsGenerationWorkspaceOpen] = React.useState(false);
  const [canvasView, setCanvasView] = React.useState<CanvasView>('relational');
  const [generationSpecification, setGenerationSpecification] = React.useState<GenerationSpecification | null>(null);
  const [isNewCanvasDialogOpen, setIsNewCanvasDialogOpen] = React.useState(false);
  const [isClearingCanvas, setIsClearingCanvas] = React.useState(false);
  const [synthesisSelectionResetKey, setSynthesisSelectionResetKey] = React.useState(0);
  const [searchQuery, setSearchQuery] = React.useState('');
  const [sourceFilter, setSourceFilter] = React.useState<SourceFilterValue>(SOURCE_FILTER_ALL);
  const [focusFieldIndex, setFocusFieldIndex] = React.useState<number | undefined>(undefined);
  const [pendingConnection, setPendingConnection] = React.useState<Connection | null>(null);
  const [selectedEdge, setSelectedEdge] = React.useState<Edge | null>(null);
  const { onLayout } = useLayout(setNodes);
  const { fitView } = useReactFlow();
  const { capabilities } = useGenerationCapabilities();
  const {
    handleAction,
    isViewDetailsOpen,
    setIsViewDetailsOpen,
    isEditMetadataOpen,
    setIsEditMetadataOpen,
    isDeleteDialogOpen,
    setIsDeleteDialogOpen,
    handleDeleteSuccess,
    handleEditSuccess,
  } = useNodeActions();

  usePersistence(nodes, edges, setNodes, setEdges, onLayout);

  const sourceFilterOptions = React.useMemo(
    () => buildSourceFilterOptions(nodes),
    [nodes],
  );

  // If the active filter's source disappears (deleted / New Canvas), fall back to All.
  React.useEffect(() => {
    if (sourceFilterOptions.some(o => o.value === sourceFilter)) return;
    setSourceFilter(SOURCE_FILTER_ALL);
    setNodes((nds) => {
      const next = applyNodeVisibility(nds, searchQuery, SOURCE_FILTER_ALL);
      setEdges((eds) => applyEdgeVisibility(eds, next));
      return next;
    });
  }, [sourceFilterOptions, sourceFilter, searchQuery, setNodes, setEdges]);

  const applyCanvasVisibility = React.useCallback(
    (nextNodes: Node[], nextEdges: Edge[], query: string, filter: SourceFilterValue) => {
      const visibleNodes = applyNodeVisibility(nextNodes, query, filter);
      setNodes(visibleNodes);
      setEdges(applyEdgeVisibility(nextEdges, visibleNodes));
    },
    [setNodes, setEdges],
  );

  const handleImportSuccess = React.useCallback(async () => {
    try {
      const res = await fetch('http://localhost:8000/spec');
      if (!res.ok) {
        throw new Error(`Failed to reload canvas (${res.status})`);
      }
      const data = await res.json();
      const loadedNodes = (data.nodes ?? []) as Node[];
      const loadedEdges = (data.edges ?? []) as Edge[];
      applyCanvasVisibility(loadedNodes, loadedEdges, searchQuery, sourceFilter);
      // Re-layout after React Flow picks up the new graph
      setTimeout(() => {
        void onLayout('RIGHT');
      }, 100);
    } catch (err) {
      console.error('Failed to reload canvas after import:', err);
      toast.error('Import succeeded, but canvas refresh failed — reload the page');
    }
  }, [applyCanvasVisibility, searchQuery, sourceFilter, onLayout]);

  const handleClearCanvas = React.useCallback(async () => {
    const canvasNodes = nodes.filter(
      (n) => n.type === 'dataset' || n.type === 'metric',
    );
    if (canvasNodes.length === 0 && edges.length === 0) {
      setIsNewCanvasDialogOpen(false);
      toast.success('Canvas is already empty');
      return;
    }

    setIsClearingCanvas(true);
    try {
      // Relationships first so we don't leave orphans after dataset deletes.
      const deletes = [
        ...edges.map((edge) =>
          fetch(`${API_BASE}/relationships/${edge.id}`, { method: 'DELETE' }),
        ),
        ...canvasNodes.map((node) => {
          const endpoint =
            node.type === 'dataset'
              ? `${API_BASE}/datasets/${node.id}`
              : `${API_BASE}/metrics/${node.id}`;
          return fetch(endpoint, { method: 'DELETE' });
        }),
      ];

      const results = await Promise.allSettled(deletes);
      const failed = results.filter(
        (r) => r.status === 'rejected' || (r.status === 'fulfilled' && !r.value.ok),
      ).length;

      if (failed > 0 && failed === results.length) {
        throw new Error('All deletions failed');
      }

      setNodes([]);
      setEdges([]);
      setSearchQuery('');
      setSourceFilter(SOURCE_FILTER_ALL);
      setSelectedEdge(null);
      setPendingConnection(null);
      setIsNewCanvasDialogOpen(false);
      setSynthesisSelectionResetKey((k) => k + 1);

      if (failed > 0) {
        toast.error(`Canvas cleared with ${failed} error(s)`);
      } else {
        toast.success('Canvas cleared');
      }
    } catch (err) {
      console.error('Failed to clear canvas:', err);
      toast.error('Failed to clear canvas');
    } finally {
      setIsClearingCanvas(false);
    }
  }, [nodes, edges, setNodes, setEdges]);

  const handleCreateDataset = async (formData: DatasetFormData) => {
    try {
      // Create dataset in backend first
      const response = await fetch('http://localhost:8000/api/datasets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: formData.name,
          type: formData.type,
          description: formData.description,
          owner: formData.owner,
          ai_instructions: formData.aiInstructions || null,
          ai_synonyms: formData.synonyms || [],
          fields: formData.fields.map((field, idx) => ({
            name: field.name,
            data_type: field.dataType,
            is_primary_key: field.isPrimaryKey,
            ai_synonyms: field.synonyms || [],
            position: idx
          }))
        }),
      });

      if (!response.ok) {
        throw new Error('Failed to create dataset');
      }

      const createdDataset = await response.json();

      // Now create the node on the canvas using the backend-generated ID
      const newNode: Node = {
        id: createdDataset.id,
        type: 'dataset',
        position: {
          x: Math.random() * 400 + 100,
          y: Math.random() * 400 + 100
        },
        data: {
          label: formData.name,
          columns: formData.fields.map(field => ({
            name: field.name,
            type: field.dataType,
            isKey: field.isPrimaryKey,
          })),
          health: 100,
          // OSI metadata
          type: formData.type,
          description: formData.description,
          owner: formData.owner,
        },
      };
      setNodes((nds: Node[]) => [...nds, newNode]);
      setIsDatasetModalOpen(false);
    } catch (error) {
      console.error('Error creating dataset:', error);
      // Note: toast notifications would require importing toast from react-hot-toast
      alert('Failed to create dataset. Please try again.');
    }
  };

  const onConnect = React.useCallback(
    (connection: Connection) => {
      setPendingConnection(connection);
    },
    []
  );

  React.useEffect(() => {
    if (import.meta.env.DEV) {
      (window as unknown as Record<string, unknown>).__testTriggerConnect = (source: string, target: string) => {
        setPendingConnection({ source, target, sourceHandle: null, targetHandle: null });
      };
    }
    return () => { delete (window as unknown as Record<string, unknown>).__testTriggerConnect; };
  }, []);

  const handleRelationshipConfirm = React.useCallback(
    async (connection: Connection, relationshipType: string, columnPairs: ColumnPair[], correlatedFanout: boolean, conditioningColumn: string | null) => {
      const joinKey = columnPairs.find((cp) => cp.role === 'join_key');
      if (!joinKey) return;

      const sourceHandle = `col-${joinKey.sourceColumn}-source`;
      const targetHandle = `col-${joinKey.targetColumn}-target`;

      let relId: string | null = null;
      try {
        const res = await fetch('http://localhost:8000/api/relationships', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            sourceId: connection.source,
            targetId: connection.target,
            sourceHandle,
            targetHandle,
            relationshipType,
            correlatedFanout,
            conditioningColumn,
            columnPairs: columnPairs.map((cp) => ({
              source_column: cp.sourceColumn,
              target_column: cp.targetColumn,
              role: cp.role,
            })),
          }),
        });
        if (res.ok) {
          const created = await res.json();
          relId = created.id;
        }
      } catch (err) {
        console.error('Failed to persist relationship:', err);
      }

      const newEdge: Edge = {
        id: relId ?? `edge-${connection.source}-${connection.target}`,
        source: connection.source!,
        target: connection.target!,
        sourceHandle,
        targetHandle,
        data: {
          relationshipType,
          correlatedFanout,
          conditioningColumn,
          columnPairs: columnPairs.map((cp) => ({
            source_column: cp.sourceColumn,
            target_column: cp.targetColumn,
            role: cp.role,
          })),
        },
      };
      setEdges((eds) => [...eds, newEdge]);
      setPendingConnection(null);
    },
    [setEdges]
  );

  const onEdgeClick = React.useCallback(
    (_event: React.MouseEvent, edge: Edge) => {
      if (edge.type === 'journey') {
        setIsGenerationWorkspaceOpen(true);
        return;
      }
      setSelectedEdge(edge);
    },
    []
  );

  const handleDeleteRelationship = React.useCallback(
    async (edgeId: string) => {
      try {
        await fetch(`http://localhost:8000/api/relationships/${edgeId}`, {
          method: 'DELETE',
        });
      } catch (err) {
        console.error('Failed to delete relationship:', err);
      }
      setEdges((eds) => eds.filter((e) => e.id !== edgeId));
    },
    [setEdges]
  );

  // Search + source filter (composed)
  const handleSearch = React.useCallback((query: string) => {
    setSearchQuery(query);
    setNodes((nds) => {
      const next = applyNodeVisibility(nds, query, sourceFilter);
      setEdges((eds) => applyEdgeVisibility(eds, next));
      return next;
    });
    if (query.trim()) {
      setTimeout(() => fitView({ duration: 300 }), 100);
    }
  }, [setNodes, setEdges, sourceFilter, fitView]);

  const clearSearch = React.useCallback(() => {
    setSearchQuery('');
    setNodes((nds) => {
      const next = applyNodeVisibility(nds, '', sourceFilter);
      setEdges((eds) => applyEdgeVisibility(eds, next));
      return next;
    });
  }, [setNodes, setEdges, sourceFilter]);

  const handleSourceFilterChange = React.useCallback((value: SourceFilterValue) => {
    setSourceFilter(value);
    setNodes((nds) => {
      const next = applyNodeVisibility(nds, searchQuery, value);
      setEdges((eds) => applyEdgeVisibility(eds, next));
      return next;
    });
    setTimeout(() => fitView({ duration: 300 }), 100);
  }, [setNodes, setEdges, searchQuery, fitView]);

  const journeyDatasetIds = React.useMemo(
    () => datasetIdsForView(generationSpecification, canvasView),
    [generationSpecification, canvasView],
  );
  const eventNamesByDataset = React.useMemo(() => {
    const result = new Map<string, string[]>();
    for (const event of generationSpecification?.event_definitions ?? []) {
      result.set(event.dataset_id, [...(result.get(event.dataset_id) ?? []), event.name]);
    }
    return result;
  }, [generationSpecification]);
  const displayNodes = React.useMemo(() => nodes.map((node) => ({
    ...node,
    hidden: Boolean(node.hidden) || (journeyDatasetIds !== null && !journeyDatasetIds.has(node.id)),
    data: node.type === 'dataset' ? {
      ...node.data,
      journeyEvents: canvasView === 'relational' ? [] : eventNamesByDataset.get(node.id) ?? [],
    } : node.data,
  })), [canvasView, eventNamesByDataset, journeyDatasetIds, nodes]);
  const displayEdges = React.useMemo(() => {
    const relational = canvasView === 'journey' ? [] : edges;
    const journeys = canvasView === 'relational' ? [] : journeyEdges(generationSpecification).map((edge) => ({
      ...edge,
      markerEnd: { type: MarkerType.ArrowClosed, color: '#c084fc' },
    }));
    const visible = new Set(displayNodes.filter((node) => !node.hidden).map((node) => node.id));
    return [...relational, ...journeys].map((edge) => ({
      ...edge,
      hidden: !visible.has(edge.source) || !visible.has(edge.target),
    }));
  }, [canvasView, displayNodes, edges, generationSpecification]);

  return (
    <div data-testid="canvas-root" className="w-screen h-screen bg-zinc-950 relative">
      <ReactFlow
        nodes={displayNodes}
        edges={displayEdges}
        onNodesChange={onNodesChange}
        onEdgesChange={canvasView === 'relational' ? onEdgesChange : undefined}
        onConnect={onConnect}
        onEdgeClick={onEdgeClick}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        defaultEdgeOptions={defaultEdgeOptions}
        connectionMode={ConnectionMode.Loose}
        fitView
        className="brightness-110"
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="#3f3f46" />
        <Controls className="!bg-zinc-900 !border-zinc-800" />
      </ReactFlow>

      {/* Logo - Top Left */}
      <div className="absolute top-6 left-6 z-10 flex flex-col items-start pointer-events-none">
        <h1 className="text-2xl font-bold bg-gradient-to-r from-blue-400 to-purple-400 bg-clip-text text-transparent">Chitral</h1>
        <p className="text-xs text-zinc-500 font-mono tracking-widest uppercase">Schema Designer</p>
      </div>

      {/* Breadcrumb Navigation */}
      <Breadcrumb />

      {generationSpecification && (
        <div className="absolute left-6 top-24 z-10 flex rounded-lg border border-white/10 bg-zinc-900/90 p-1" role="group" aria-label="Canvas view">
          {(['relational', 'journey', 'combined'] as CanvasView[]).map((view) => (
            <button key={view} onClick={() => setCanvasView(view)} aria-pressed={canvasView === view} className={`rounded-md px-3 py-1.5 text-xs capitalize ${canvasView === view ? 'bg-purple-500 text-white' : 'text-zinc-400 hover:text-white'}`}>{view}</button>
          ))}
        </div>
      )}

      {/* Search + source filter - Top Right */}
      <div className="absolute top-6 right-6 z-10 w-80 space-y-2">
        <div className="relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-zinc-500 pointer-events-none" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => handleSearch(e.target.value)}
            placeholder="Search datasets and metrics..."
            className="w-full pl-10 pr-10 py-2.5 bg-zinc-900/80 backdrop-blur border border-white/10 rounded-lg text-sm text-zinc-200 placeholder-zinc-500 focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500/50 transition-all"
          />
          {searchQuery && (
            <button
              aria-label="Clear search"
              onClick={clearSearch}
              className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-300 transition-colors"
            >
              <X className="w-4 h-4" />
            </button>
          )}
        </div>
        {sourceFilterOptions.length > 1 && (
          <select
            data-testid="source-filter"
            value={sourceFilter}
            onChange={(e) => handleSourceFilterChange(e.target.value as SourceFilterValue)}
            className="w-full px-3 py-2 bg-zinc-900/80 backdrop-blur border border-white/10 rounded-lg text-sm text-zinc-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50 focus:border-blue-500/50 transition-all"
            title="Filter canvas by data source"
          >
            {sourceFilterOptions.map(opt => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        )}
        {(searchQuery || sourceFilter !== SOURCE_FILTER_ALL) && (
          <div className="px-3 py-1.5 bg-zinc-900/80 backdrop-blur border border-white/10 rounded-lg text-xs text-zinc-400">
            {nodes.filter(n => !n.hidden).length} visible
            {searchQuery ? ' result(s)' : ' node(s)'}
          </div>
        )}
      </div>

      <div data-testid="toolbar" className="absolute bottom-8 left-1/2 -translate-x-1/2 z-10 flex gap-2 p-1.5 bg-zinc-900/80 backdrop-blur border border-white/10 rounded-full shadow-2xl">
        <button onClick={() => onLayout('RIGHT')} className="px-4 py-2 text-xs font-medium text-zinc-300 hover:text-white hover:bg-white/10 rounded-full transition-all">
          Auto Layout
        </button>
        <div className="w-px bg-white/10 my-1" />
        <button
          data-testid="new-canvas-button"
          onClick={() => setIsNewCanvasDialogOpen(true)}
          className="px-4 py-2 text-xs font-medium text-amber-400 hover:bg-amber-500/10 rounded-full transition-all"
        >
          New Canvas
        </button>
        <div className="w-px bg-white/10 my-1" />
        <button onClick={() => setIsDatasetModalOpen(true)} className="px-4 py-2 text-xs font-medium text-blue-400 hover:bg-blue-500/10 rounded-full transition-all">
          + Add Dataset
        </button>
        <div className="w-px bg-white/10 my-1" />
        <button onClick={() => setIsConnectorSidebarOpen(true)} className="px-4 py-2 text-xs font-medium text-blue-400 hover:bg-blue-500/10 rounded-full transition-all flex items-center gap-1.5">
          Connect Source
        </button>
        <div className="w-px bg-white/10 my-1" />
        <button onClick={() => setIsSynthesisPanelOpen(true)} className="px-4 py-2 text-xs font-medium text-purple-400 hover:bg-purple-500/10 rounded-full transition-all flex items-center gap-1.5">
          Synthesize
        </button>
        {capabilities.generation.generation_specs && <>
          <div className="w-px bg-white/10 my-1" />
          <button data-testid="journey-workspace-button" onClick={() => setIsGenerationWorkspaceOpen(true)} className="flex items-center gap-1.5 rounded-full px-4 py-2 text-xs font-medium text-fuchsia-300 transition-all hover:bg-fuchsia-500/10">
            <Route size={13} /> Journey
          </button>
        </>}
      </div>

      <NewCanvasDialog
        isOpen={isNewCanvasDialogOpen}
        isLoading={isClearingCanvas}
        onConfirm={handleClearCanvas}
        onCancel={() => setIsNewCanvasDialogOpen(false)}
      />

      {/* Dataset Creation Modal */}
      <DatasetModal
        isOpen={isDatasetModalOpen}
        onClose={() => setIsDatasetModalOpen(false)}
        onSubmit={handleCreateDataset}
      />

      {/* Context Menu */}
      <ContextMenu onAction={handleAction} />

      {/* Connector Sidebar */}
      <ConnectorsSidebar
        isOpen={isConnectorSidebarOpen}
        onClose={() => setIsConnectorSidebarOpen(false)}
        onImportSuccess={handleImportSuccess}
      />

      {/* Synthesis Panel */}
      <SynthesisPanel
        isOpen={isSynthesisPanelOpen}
        maxTables={capabilities.generation.execution_max_tables}
        onClose={() => setIsSynthesisPanelOpen(false)}
        selectionResetKey={synthesisSelectionResetKey}
        onOpenConnectSource={() => {
          setIsSynthesisPanelOpen(false);
          setIsConnectorSidebarOpen(true);
        }}
      />

      <GenerationWorkspace
        isOpen={isGenerationWorkspaceOpen}
        onClose={() => setIsGenerationWorkspaceOpen(false)}
        capabilities={capabilities}
        datasets={nodes.filter((node) => node.type === 'dataset').map((node) => ({
          id: node.id,
          name: String(node.data.label ?? node.id),
          fields: ((node.data.columns as { name: string; type: string; isKey?: boolean }[] | undefined) ?? []).map((field) => ({ name: field.name, dataType: field.type, primaryKey: Boolean(field.isKey) })),
        }))}
        relationships={edges.map((edge) => ({ id: edge.id, source_id: edge.source, target_id: edge.target }))}
        canvasView={canvasView}
        onCanvasViewChange={setCanvasView}
        onSpecificationChange={setGenerationSpecification}
      />

      {/* Relationship Configuration Dialog */}
      <RelationshipDialog
        isOpen={pendingConnection !== null}
        onClose={() => setPendingConnection(null)}
        onConfirm={handleRelationshipConfirm}
        pendingConnection={pendingConnection}
        nodes={nodes}
      />

      {/* Relationship Details Dialog (click on edge) */}
      <RelationshipDetailsDialog
        isOpen={selectedEdge !== null}
        onClose={() => setSelectedEdge(null)}
        onDelete={handleDeleteRelationship}
        edge={selectedEdge}
        nodes={nodes}
      />

      {/* Action Modals */}
      <ViewDetailsModal
        isOpen={isViewDetailsOpen}
        onClose={() => setIsViewDetailsOpen(false)}
        onOpenEditMetadata={(fieldIndex) => {
          setFocusFieldIndex(fieldIndex);
          setIsEditMetadataOpen(true);
        }}
      />
      <EditMetadataModal
        isOpen={isEditMetadataOpen}
        onClose={() => {
          setIsEditMetadataOpen(false);
          setFocusFieldIndex(undefined);
        }}
        onSuccess={handleEditSuccess}
        focusFieldIndex={focusFieldIndex}
      />
      <DeleteConfirmDialog
        isOpen={isDeleteDialogOpen}
        onClose={() => setIsDeleteDialogOpen(false)}
        onSuccess={handleDeleteSuccess}
      />
    </div>
  );
}

export default function App() {
  return (
    <ReactFlowProvider>
      <Flow />
      <ToastProvider />
    </ReactFlowProvider>
  );
}
