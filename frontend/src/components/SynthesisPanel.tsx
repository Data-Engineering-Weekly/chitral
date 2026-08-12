import { useState, useEffect, useRef } from 'react';
import { X, Beaker, Loader2, Download, CheckCircle2, AlertTriangle, XCircle, Dices, ChevronDown, ChevronRight, Search, Settings2 } from 'lucide-react';
import { useSynthesis } from '../hooks/useSnowflakeIntrospect';
import { useDataSources } from '../hooks/useDataSources';
import { ReadinessSummary } from './synthesis/ReadinessSummary';
import {
    API_BASE,
    ENGINE_STEPS,
    SINK_WRITE_STEP,
    isJsonField,
    type RelationshipResponse,
    type SynthesisConfig,
    type SynthesisJob,
    type TableSynthesisConfig,
} from '../types/api';

interface DatasetInfo {
    id: string;
    name: string;
    field_count: number;
    json_fields: string[];
    synthesis_config: SynthesisConfig | null;
}

interface SynthesisPanelProps {
    isOpen: boolean;
    onClose: () => void;
    onOpenConnectSource?: () => void;
    /** Bump when the canvas is cleared (New Canvas) to drop stale table picks. */
    selectionResetKey?: number;
    /** Server-advertised emergency execution cap. */
    maxTables?: number;
}

type PanelStep = 'configure' | 'running' | 'done';

function pruneIdSet(prev: Set<string>, liveIds: Set<string>): Set<string> {
    let changed = false;
    const next = new Set<string>();
    for (const id of prev) {
        if (liveIds.has(id)) next.add(id);
        else changed = true;
    }
    return changed ? next : prev;
}

function pruneIdMap<T>(prev: Map<string, T>, liveIds: Set<string>): Map<string, T> {
    let changed = false;
    const next = new Map<string, T>();
    for (const [id, value] of prev) {
        if (liveIds.has(id)) next.set(id, value);
        else changed = true;
    }
    return changed ? next : prev;
}

export function SynthesisPanel({
    isOpen, onClose, onOpenConnectSource, selectionResetKey = 0, maxTables = 3,
}: SynthesisPanelProps) {
    const [step, setStep] = useState<PanelStep>('configure');

    // Data source (saved connection — credentials live server-side)
    const dataSources = useDataSources(isOpen);
    const sourceConnections = dataSources.sources.filter(s => s.role !== 'sink');
    const [selectedSourceId, setSelectedSourceId] = useState('');
    // Optional sink: write generated tables into this saved connection
    const [selectedSinkId, setSelectedSinkId] = useState('');
    // Tables that actually exist in the picked source (null = unknown)
    const [sourceTables, setSourceTables] = useState<Set<string> | null>(null);

    // Table selection is bounded by server-advertised resource admission.
    const [tableSearch, setTableSearch] = useState('');
    const [selectedDatasetIds, setSelectedDatasetIds] = useState<Set<string>>(new Set());
    const [outputRows, setOutputRows] = useState<Map<string, string>>(new Map());
    const [llmCols, setLlmCols] = useState<Map<string, Set<string>>>(new Map());
    const [expandedLlm, setExpandedLlm] = useState<Set<string>>(new Set());

    // Advanced knobs (collapsed by default)
    const [advancedOpen, setAdvancedOpen] = useState(false);
    const [scale, setScale] = useState(1.0);
    const [seed, setSeed] = useState('');                 // '' = random server-side
    const [preserveRelationships, setPreserveRelationships] = useState(true);

    // Canvas data
    const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
    const [relationships, setRelationships] = useState<RelationshipResponse[]>([]);
    const [datasetsLoading, setDatasetsLoading] = useState(false);

    const { startGeneration, pollStatus, downloadUrl, job, isLoading, error, setJob } = useSynthesis();
    const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

    useEffect(() => {
        if (isOpen) {
            loadCanvasData();
        }
        return () => { if (pollRef.current) clearInterval(pollRef.current); };
    }, [isOpen]);

    // Drop table picks that no longer exist on the canvas (re-import / delete).
    useEffect(() => {
        const liveIds = new Set(datasets.map(d => d.id));
        setSelectedDatasetIds(prev => pruneIdSet(prev, liveIds));
        setOutputRows(prev => pruneIdMap(prev, liveIds));
        setLlmCols(prev => pruneIdMap(prev, liveIds));
        setExpandedLlm(prev => pruneIdSet(prev, liveIds));
    }, [datasets]);

    // New Canvas (and similar) bumps this key so selections never carry over.
    useEffect(() => {
        if (selectionResetKey === 0) return;
        setSelectedDatasetIds(new Set());
        setOutputRows(new Map());
        setLlmCols(new Map());
        setExpandedLlm(new Set());
        setTableSearch('');
        setSelectedSourceId('');
        setSelectedSinkId('');
        setSourceTables(null);
        setDatasets([]);
        setRelationships([]);
        if (isOpen) {
            void loadCanvasData();
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [selectionResetKey]);

    // Introspect the picked source so table mismatches surface BEFORE the job
    useEffect(() => {
        if (!selectedSourceId) {
            setSourceTables(null);
            return;
        }
        let cancelled = false;
        dataSources.introspectSource(selectedSourceId)
            .then(tables => {
                if (!cancelled) setSourceTables(new Set(tables.map(t => t.name)));
            })
            .catch(() => {
                if (!cancelled) setSourceTables(null);
            });
        return () => { cancelled = true; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [selectedSourceId]);

    const loadCanvasData = async () => {
        setDatasetsLoading(true);
        try {
            const [dsRes, relRes] = await Promise.all([
                fetch(`${API_BASE}/datasets?limit=500`),
                fetch(`${API_BASE}/relationships`),
            ]);
            if (dsRes.ok) {
                const data = await dsRes.json();
                const items: DatasetInfo[] = (data.items ?? []).map(
                    (ds: {
                        id: string; name: string;
                        // the API serializes field keys with camelCase aliases
                        fields?: { name: string; data_type?: string; dataType?: string }[];
                        synthesis_config?: SynthesisConfig | null;
                        synthesisConfig?: SynthesisConfig | null;
                    }) => ({
                        id: ds.id,
                        name: ds.name,
                        field_count: ds.fields?.length ?? 0,
                        json_fields: (ds.fields ?? [])
                            .filter(f => isJsonField(f.data_type ?? f.dataType ?? ''))
                            .map(f => f.name),
                        synthesis_config: ds.synthesis_config ?? ds.synthesisConfig ?? null,
                    }),
                );
                setDatasets(items);
            }
            if (relRes.ok) {
                setRelationships(await relRes.json());
            }
        } catch {
            // ignore
        } finally {
            setDatasetsLoading(false);
        }
    };

    const toggleDataset = (id: string) => {
        setSelectedDatasetIds(prev => {
            const next = new Set(prev);
            if (next.has(id)) {
                next.delete(id);
            } else {
                // Cap against tables that still exist on the canvas — ignore
                // any stale IDs that haven't been pruned yet this tick.
                const liveIds = new Set(datasets.map(d => d.id));
                const liveSelected = [...next].filter(sid => liveIds.has(sid)).length;
                if (liveSelected < maxTables) next.add(id);
            }
            return next;
        });
    };

    const setDatasetOutputRows = (id: string, value: string) => {
        setOutputRows(prev => {
            const next = new Map(prev);
            if (value.trim() === '') next.delete(id); else next.set(id, value);
            return next;
        });
    };

    const toggleLlmColumn = (datasetId: string, column: string) => {
        setLlmCols(prev => {
            const next = new Map(prev);
            const cols = new Set(next.get(datasetId) ?? []);
            if (cols.has(column)) cols.delete(column); else cols.add(column);
            if (cols.size === 0) next.delete(datasetId); else next.set(datasetId, cols);
            return next;
        });
    };

    const toggleLlmExpanded = (id: string) => {
        setExpandedLlm(prev => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id); else next.add(id);
            return next;
        });
    };

    const randomizeSeed = () => {
        setSeed(String(Math.floor(Math.random() * 2 ** 31)));
    };

    const handleGenerate = async () => {
        const selected = datasets.filter(d => selectedDatasetIds.has(d.id));
        if (selected.length === 0 || selected.length > maxTables || !selectedSourceId) return;

        const tables: TableSynthesisConfig[] = selected.map(d => {
            const cfg: TableSynthesisConfig = {
                dataset_id: d.id,
                table_name: d.name,
            };
            const rows = parseInt(outputRows.get(d.id) ?? '', 10);
            if (!Number.isNaN(rows) && rows > 0) cfg.output_rows = rows;
            const cols = llmCols.get(d.id);
            if (cols && cols.size > 0) cfg.llm_json_columns = [...cols];
            return cfg;
        });

        const parsedSeed = parseInt(seed, 10);

        setStep('running');
        const jobId = await startGeneration({
            datasource_id: selectedSourceId,
            ...(selectedSinkId ? { sink_id: selectedSinkId } : {}),
            tables,
            preserve_relationships: preserveRelationships,
            scale,
            engine: 'profile',
            seed: !Number.isNaN(parsedSeed) ? parsedSeed : null,
        });

        if (!jobId) {
            setStep('configure');
            return;
        }

        pollRef.current = setInterval(async () => {
            const status = await pollStatus(jobId);
            if (status && (status.status === 'done' || status.status === 'failed')) {
                if (pollRef.current) clearInterval(pollRef.current);
                pollRef.current = null;
                setStep('done');
            }
        }, 2000);
    };

    const handleClose = () => {
        if (pollRef.current) clearInterval(pollRef.current);
        pollRef.current = null;
        setStep('configure');
        setJob(null);
        onClose();
    };

    if (!isOpen) return null;

    const sinkConnections = dataSources.sources.filter(s => s.role === 'sink');
    // Only count / gate on datasets that still exist on the canvas.
    const selectedDatasets = datasets.filter(d => selectedDatasetIds.has(d.id));
    const selectedCount = selectedDatasets.length;
    const filteredDatasets = datasets.filter(
        d => d.name.toLowerCase().includes(tableSearch.trim().toLowerCase()),
    );
    const atCap = selectedCount >= maxTables;
    // selected canvas tables that don't exist in the picked source
    const missingFromSource = sourceTables === null
        ? []
        : selectedDatasets.filter(d => !sourceTables.has(d.name)).map(d => d.name);
    const canGenerate = !!selectedSourceId
        && selectedCount >= 1
        && selectedCount <= maxTables
        && missingFromSource.length === 0;
    const datasetNamesById = new Map(datasets.map(d => [d.id, d.name]));

    return (
        <>
            <div className="fixed inset-0 z-30 bg-black/40 backdrop-blur-sm" onClick={handleClose} />
            <div className="fixed right-0 top-0 bottom-0 z-40 w-[460px] bg-zinc-950 border-l border-zinc-800 flex flex-col shadow-2xl animate-in slide-in-from-right duration-200">
                {/* Header */}
                <div className="flex items-center justify-between px-5 py-4 border-b border-zinc-800">
                    <div className="flex items-center gap-2.5">
                        <Beaker size={16} className="text-purple-400" />
                        <span className="text-sm font-semibold text-white">Generate Synthetic Data</span>
                    </div>
                    <button onClick={handleClose} className="text-zinc-500 hover:text-white transition-colors">
                        <X size={16} />
                    </button>
                </div>

                <div className="flex-1 overflow-y-auto px-5 py-4 space-y-5">
                    {step === 'configure' && (
                        <>
                            {/* 1 — Data source */}
                            <div>
                                <label className="block text-xs font-medium text-zinc-400 mb-2">
                                    1 · Data source
                                </label>
                                {sourceConnections.length === 0 ? (
                                    <div className="p-3 rounded-lg border border-dashed border-zinc-700 text-center space-y-2">
                                        <p className="text-xs text-zinc-500">
                                            No saved data sources yet. Connect once and save it — then
                                            generating data is just picking tables.
                                        </p>
                                        {onOpenConnectSource && (
                                            <button
                                                onClick={onOpenConnectSource}
                                                data-testid="open-connect-source"
                                                className="text-xs text-purple-300 hover:text-purple-200 px-3 py-1.5 rounded-lg bg-purple-500/10 border border-purple-500/20 transition-colors"
                                            >
                                                Open Connect Source
                                            </button>
                                        )}
                                    </div>
                                ) : (
                                    <div className="space-y-2">
                                        <select
                                            data-testid="datasource-select"
                                            value={selectedSourceId}
                                            onChange={e => setSelectedSourceId(e.target.value)}
                                            className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-purple-500 transition-colors"
                                        >
                                            <option value="">Select a data source…</option>
                                            {sourceConnections.map(s => (
                                                <option key={s.id} value={s.id}>
                                                    {s.name} ({s.connector_type})
                                                </option>
                                            ))}
                                        </select>
                                        <div
                                            className="rounded-lg border border-zinc-800 divide-y divide-zinc-800"
                                            data-testid="datasource-source-list"
                                        >
                                            {sourceConnections.map(s => (
                                                <button
                                                    key={s.id}
                                                    type="button"
                                                    data-testid={`datasource-source-${s.name}`}
                                                    onClick={() => setSelectedSourceId(s.id)}
                                                    className={`w-full flex items-center gap-2 px-3 py-2 text-left transition-colors ${
                                                        selectedSourceId === s.id
                                                            ? 'bg-purple-500/10'
                                                            : 'hover:bg-zinc-900/80'
                                                    }`}
                                                >
                                                    <span className="text-sm text-white truncate flex-1">
                                                        {s.name}
                                                    </span>
                                                    <span className="text-[11px] text-zinc-500 shrink-0">
                                                        {s.connector_type}
                                                    </span>
                                                </button>
                                            ))}
                                        </div>
                                    </div>
                                )}
                            </div>

                            {/* 2 — Tables (bounded by server resource policy) */}
                            <div>
                                <div className="flex items-center justify-between mb-2">
                                    <label className="text-xs font-medium text-zinc-400">
                                        2 · Tables
                                    </label>
                                    <span
                                        data-testid="table-counter"
                                        className={`text-xs tabular-nums ${atCap ? 'text-purple-300' : 'text-zinc-500'}`}
                                    >
                                        {selectedCount}/{maxTables} selected
                                    </span>
                                </div>
                                <div className="relative mb-2">
                                    <Search size={12} className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-600" />
                                    <input
                                        type="text"
                                        data-testid="table-search"
                                        value={tableSearch}
                                        onChange={e => setTableSearch(e.target.value)}
                                        placeholder="Search tables…"
                                        className="w-full pl-8 pr-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-600 focus:outline-none focus:border-purple-500 transition-colors"
                                    />
                                </div>
                                {datasetsLoading ? (
                                    <div className="flex items-center gap-2 py-4 text-zinc-500 text-sm justify-center">
                                        <Loader2 size={14} className="animate-spin" /> Loading tables...
                                    </div>
                                ) : datasets.length === 0 ? (
                                    <div className="text-center py-4 text-zinc-500 text-sm">
                                        No tables on the canvas yet. Use Connect Source to import tables first.
                                    </div>
                                ) : filteredDatasets.length === 0 ? (
                                    <div className="text-center py-4 text-zinc-500 text-sm">
                                        No tables match &ldquo;{tableSearch}&rdquo;.
                                    </div>
                                ) : (
                                    <div className="rounded-lg border border-zinc-800 divide-y divide-zinc-800 max-h-56 overflow-y-auto">
                                        {filteredDatasets.map(ds => {
                                            const isSelected = selectedDatasetIds.has(ds.id);
                                            const isDisabled = !isSelected && atCap;
                                            const llmSelected = llmCols.get(ds.id)?.size ?? 0;
                                            return (
                                                <div key={ds.id}>
                                                    <div className={`flex items-center gap-3 px-3 py-2 group transition-colors ${isDisabled ? 'opacity-40' : 'hover:bg-zinc-800'}`}>
                                                        <input
                                                            type="checkbox"
                                                            checked={isSelected}
                                                            disabled={isDisabled}
                                                            title={isDisabled ? `Maximum ${maxTables} tables per job` : undefined}
                                                            onChange={() => toggleDataset(ds.id)}
                                                            className="w-3.5 h-3.5 rounded border-zinc-600 bg-zinc-800 accent-purple-500 cursor-pointer disabled:cursor-not-allowed"
                                                        />
                                                        <span className="flex-1 text-sm text-zinc-300 group-hover:text-white font-mono transition-colors truncate">{ds.name}</span>
                                                        {isSelected && (
                                                            <input
                                                                type="number"
                                                                min={1}
                                                                value={outputRows.get(ds.id) ?? ''}
                                                                onChange={e => setDatasetOutputRows(ds.id, e.target.value)}
                                                                placeholder="auto rows"
                                                                title="Rows to generate (empty = profiled rows × scale)"
                                                                className="w-24 px-2 py-1 bg-zinc-800 border border-zinc-700 rounded text-xs text-white placeholder:text-zinc-600 focus:outline-none focus:border-purple-500 tabular-nums"
                                                            />
                                                        )}
                                                        {isSelected && ds.json_fields.length > 0 && (
                                                            <button
                                                                onClick={() => toggleLlmExpanded(ds.id)}
                                                                className={`flex items-center gap-0.5 text-[11px] px-1.5 py-0.5 rounded transition-colors ${llmSelected > 0 ? 'text-purple-300 bg-purple-500/15' : 'text-zinc-500 hover:text-zinc-300'}`}
                                                                title="Configure LLM generation for JSON columns"
                                                            >
                                                                {expandedLlm.has(ds.id) ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                                                                LLM{llmSelected > 0 ? ` (${llmSelected})` : ''}
                                                            </button>
                                                        )}
                                                        <span className="text-xs text-zinc-500 shrink-0">{ds.field_count} fields</span>
                                                    </div>
                                                    {isSelected && expandedLlm.has(ds.id) && ds.json_fields.length > 0 && (
                                                        <div className="px-3 pb-2 pl-9 space-y-1 bg-zinc-900/50">
                                                            <p className="text-[10px] text-zinc-500 pt-1">
                                                                JSON columns generated via LLM templates (semantic coherence, one API call per column):
                                                            </p>
                                                            {ds.json_fields.map(col => (
                                                                <label key={col} className="flex items-center gap-2 cursor-pointer">
                                                                    <input
                                                                        type="checkbox"
                                                                        checked={llmCols.get(ds.id)?.has(col) ?? false}
                                                                        onChange={() => toggleLlmColumn(ds.id, col)}
                                                                        className="w-3 h-3 rounded border-zinc-600 bg-zinc-800 accent-purple-500"
                                                                    />
                                                                    <span className="text-xs text-zinc-400 font-mono">{col}</span>
                                                                </label>
                                                            ))}
                                                        </div>
                                                    )}
                                                </div>
                                            );
                                        })}
                                    </div>
                                )}
                            </div>

                            {/* Source / canvas mismatch — the job WILL fail at profiling */}
                            {missingFromSource.length > 0 && (
                                <div
                                    data-testid="source-mismatch-warning"
                                    className="p-3 rounded-lg bg-red-500/10 border border-red-500/20 text-xs text-red-300 space-y-1"
                                >
                                    <p className="font-medium">
                                        Not found in this data source: {missingFromSource.map(n => (
                                            <span key={n} className="font-mono">{n} </span>
                                        ))}
                                    </p>
                                    <p className="text-red-300/70">
                                        The selected source doesn&rsquo;t contain these tables — pick the
                                        database the canvas was imported from, or save a new data source
                                        in Connect Source.
                                    </p>
                                </div>
                            )}

                            {/* 3 — Readiness summary */}
                            {selectedDatasets.length > 0 && (
                                <ReadinessSummary
                                    selected={selectedDatasets}
                                    relationships={relationships}
                                    datasetNamesById={datasetNamesById}
                                />
                            )}

                            {/* 4 — Output */}
                            <div>
                                <label className="block text-xs font-medium text-zinc-400 mb-2">
                                    3 · Output
                                </label>
                                <select
                                    data-testid="sink-select"
                                    value={selectedSinkId}
                                    onChange={e => setSelectedSinkId(e.target.value)}
                                    className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-purple-500 transition-colors"
                                >
                                    <option value="">Download only (CSV / Parquet)</option>
                                    {sinkConnections.map(s => (
                                        <option key={s.id} value={s.id}>
                                            Download + write to {s.name} ({s.connector_type})
                                        </option>
                                    ))}
                                </select>
                                {selectedSinkId ? (
                                    <p className="text-[11px] text-amber-300/80 mt-1.5">
                                        Tables with the same names in the sink will be replaced.
                                    </p>
                                ) : sinkConnections.length === 0 ? (
                                    <p className="text-[11px] text-zinc-600 mt-1.5">
                                        To write into a database, save a connection with the
                                        Sink role in Connect Source.
                                    </p>
                                ) : null}
                            </div>

                            {/* Advanced */}
                            <div className="rounded-lg border border-zinc-800">
                                <button
                                    data-testid="advanced-toggle"
                                    onClick={() => setAdvancedOpen(o => !o)}
                                    className="w-full flex items-center justify-between px-3 py-2.5 text-xs font-medium text-zinc-400 hover:text-zinc-200 transition-colors"
                                >
                                    <span className="flex items-center gap-1.5">
                                        <Settings2 size={12} /> Advanced
                                    </span>
                                    {advancedOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                                </button>
                                {advancedOpen && (
                                    <div className="px-3 pb-3 space-y-3 border-t border-zinc-800 pt-3">
                                        <div className="grid grid-cols-2 gap-3">
                                            <div>
                                                <label className="block text-xs text-zinc-500 mb-1">Scale Factor</label>
                                                <input
                                                    type="number"
                                                    value={scale}
                                                    onChange={e => setScale(Math.max(0.1, Math.min(10, parseFloat(e.target.value) || 1)))}
                                                    step={0.1}
                                                    min={0.1}
                                                    max={10}
                                                    className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-purple-500 transition-colors tabular-nums"
                                                />
                                            </div>
                                            <div>
                                                <label className="block text-xs text-zinc-500 mb-1">Seed <span className="text-zinc-600">(optional)</span></label>
                                                <div className="flex gap-1.5">
                                                    <input
                                                        type="number"
                                                        data-testid="seed-input"
                                                        value={seed}
                                                        onChange={e => setSeed(e.target.value)}
                                                        placeholder="random"
                                                        className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-600 focus:outline-none focus:border-purple-500 transition-colors tabular-nums"
                                                    />
                                                    <button
                                                        onClick={randomizeSeed}
                                                        data-testid="seed-randomize"
                                                        title="Randomize seed"
                                                        className="px-2.5 rounded-lg bg-zinc-800 border border-zinc-700 text-zinc-400 hover:text-purple-300 transition-colors"
                                                    >
                                                        <Dices size={14} />
                                                    </button>
                                                </div>
                                            </div>
                                        </div>
                                        <p className="text-[11px] text-zinc-500">
                                            Same seed reproduces identical output. Scale multiplies each table's profiled row count; per-table row overrides take precedence.
                                        </p>
                                        <label className="flex items-center gap-2 cursor-pointer">
                                            <input
                                                type="checkbox"
                                                checked={preserveRelationships}
                                                onChange={e => setPreserveRelationships(e.target.checked)}
                                                className="w-3.5 h-3.5 rounded border-zinc-600 bg-zinc-800 accent-purple-500"
                                            />
                                            <span className="text-sm text-zinc-300">Preserve relationships between tables</span>
                                        </label>
                                    </div>
                                )}
                            </div>

                            {error && (
                                <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/20 text-xs text-red-400 flex items-start gap-2">
                                    <XCircle size={14} className="mt-0.5 shrink-0" />
                                    <span>{error}</span>
                                </div>
                            )}
                        </>
                    )}

                    {(step === 'running' || step === 'done') && job && (
                        <JobProgress job={job} downloadUrl={job.job_id ? downloadUrl(job.job_id) : ''} />
                    )}
                </div>

                {/* Footer */}
                {step === 'configure' && (
                    <div className="px-5 py-4 border-t border-zinc-800">
                        <button
                            onClick={handleGenerate}
                            data-testid="generate-button"
                            disabled={isLoading || !canGenerate}
                            className="w-full py-2.5 rounded-lg bg-purple-600 hover:bg-purple-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-semibold transition-colors flex items-center justify-center gap-2"
                        >
                            {isLoading ? <Loader2 size={14} className="animate-spin" /> : <Beaker size={14} />}
                            Generate Data
                        </button>
                    </div>
                )}

                {step === 'done' && (
                    <div className="px-5 py-4 border-t border-zinc-800">
                        <button
                            onClick={handleClose}
                            className="w-full py-2.5 rounded-lg bg-zinc-700 hover:bg-zinc-600 text-white text-sm font-medium transition-colors"
                        >
                            Close
                        </button>
                    </div>
                )}
            </div>
        </>
    );
}

function JobProgress({ job, downloadUrl }: { job: SynthesisJob; downloadUrl: string }) {
    const [format, setFormat] = useState<'csv' | 'parquet'>('csv');

    const statusIcon = () => {
        switch (job.status) {
            case 'pending': return <Loader2 size={18} className="animate-spin text-zinc-400" />;
            case 'running': return <Loader2 size={18} className="animate-spin text-purple-400" />;
            case 'done': return <CheckCircle2 size={18} className="text-emerald-400" />;
            case 'failed': return <XCircle size={18} className="text-red-400" />;
        }
    };

    const statusLabel = () => {
        switch (job.status) {
            case 'pending': return 'Queued...';
            case 'running': return 'Running...';
            case 'done': return 'Complete';
            case 'failed': return 'Failed';
        }
    };

    const steps = job.sink_name
        ? [...ENGINE_STEPS.profile, SINK_WRITE_STEP]
        : ENGINE_STEPS.profile;
    const activeIdx = steps.findIndex(s => s.key === job.progress_step);

    return (
        <div className="space-y-4">
            {/* Status header */}
            <div className="flex items-center gap-3 p-4 rounded-lg bg-zinc-900 border border-zinc-800">
                {statusIcon()}
                <div className="flex-1">
                    <p className="text-sm font-medium text-white">{statusLabel()}</p>
                    {job.progress_message && (
                        <p className="text-xs text-zinc-400 mt-0.5">{job.progress_message}</p>
                    )}
                </div>
                <div className="text-right">
                    {job.engine && (
                        <p className="text-[10px] uppercase tracking-wide text-zinc-500">{job.engine} engine</p>
                    )}
                    {job.seed !== null && job.seed !== undefined && (
                        <button
                            onClick={() => navigator.clipboard?.writeText(String(job.seed))}
                            title="Copy seed — rerun with it to reproduce this output"
                            className="text-[11px] text-zinc-400 hover:text-purple-300 tabular-nums transition-colors"
                        >
                            seed {job.seed}
                        </button>
                    )}
                </div>
            </div>

            {/* Progress steps (driven by structured progress_step) */}
            {(job.status === 'running' || job.status === 'pending') && (
                <div className="space-y-2">
                    {steps.map((s, i) => {
                        const isActive = i === activeIdx;
                        const isPast = activeIdx >= 0 && i < activeIdx;
                        return (
                            <div key={s.key} className={`flex items-center gap-2 text-sm ${isActive ? 'text-purple-400' : isPast ? 'text-zinc-500' : 'text-zinc-600'}`}>
                                {isActive ? <Loader2 size={12} className="animate-spin" /> : isPast ? <CheckCircle2 size={12} className="text-zinc-500" /> : <div className="w-3 h-3 rounded-full border border-zinc-700" />}
                                <span>{s.label}</span>
                            </div>
                        );
                    })}
                </div>
            )}

            {/* Quality score */}
            {job.status === 'done' && job.quality_score !== null && job.quality_score >= 0 && (
                <div className="p-4 rounded-lg bg-emerald-500/10 border border-emerald-500/20">
                    <p className="text-xs text-emerald-300 font-medium">Quality Score</p>
                    <p className="text-2xl font-bold text-emerald-400 mt-1">{job.quality_score.toFixed(1)}%</p>
                </div>
            )}

            {/* Download */}
            {job.status === 'done' && downloadUrl && (
                <div className="space-y-2">
                    {(
                        <div className="flex gap-1 p-1 rounded-lg bg-zinc-900 border border-zinc-800">
                            {(['csv', 'parquet'] as const).map(fmt => (
                                <button
                                    key={fmt}
                                    onClick={() => setFormat(fmt)}
                                    className={`flex-1 py-1.5 rounded-md text-xs font-medium uppercase tracking-wide transition-colors ${format === fmt ? 'bg-emerald-600/30 text-emerald-300' : 'text-zinc-500 hover:text-zinc-300'}`}
                                >
                                    {fmt}
                                </button>
                            ))}
                        </div>
                    )}
                    <a
                        href={`${downloadUrl}?format=${format}`}
                        download
                        className="flex items-center justify-center gap-2 w-full py-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-semibold transition-colors"
                    >
                        <Download size={14} />
                        Download Synthetic Data ({format.toUpperCase()})
                    </a>
                </div>
            )}

            {/* Error */}
            {job.status === 'failed' && job.error && (
                <div className="p-3 rounded-lg bg-red-500/10 border border-red-500/20 text-sm text-red-400">
                    {job.error}
                </div>
            )}

            {/* Warnings */}
            {job.diagnostic_warnings && job.diagnostic_warnings.length > 0 && (
                <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/20 text-xs text-amber-300 space-y-1">
                    <p className="font-medium flex items-center gap-1.5">
                        <AlertTriangle size={12} /> Warnings
                    </p>
                    {job.diagnostic_warnings.map((w, i) => <p key={i}>&bull; {w}</p>)}
                </div>
            )}
        </div>
    );
}
