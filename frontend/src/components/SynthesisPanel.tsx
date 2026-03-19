import { useState, useEffect, useRef } from 'react';
import { X, Beaker, Loader2, Download, CheckCircle2, AlertTriangle, XCircle } from 'lucide-react';
import {
    useSynthesis,
    type ConnectorCredentials,
    type SQLiteCredentials,
    type SnowflakeCredentials,
    type TableSynthesisConfig,
    type SynthesisJob,
} from '../hooks/useSnowflakeIntrospect';

const API_BASE = 'http://localhost:8000/api';

interface DatasetInfo {
    id: string;
    name: string;
    field_count: number;
}

interface SynthesisPanelProps {
    isOpen: boolean;
    onClose: () => void;
}

type ConnectorType = 'snowflake' | 'sqlite';
type PanelStep = 'configure' | 'running' | 'done';

export function SynthesisPanel({ isOpen, onClose }: SynthesisPanelProps) {
    const [step, setStep] = useState<PanelStep>('configure');
    const [connectorType, setConnectorType] = useState<ConnectorType>('sqlite');

    // SQLite config
    const [dbPath, setDbPath] = useState('');

    // Snowflake config
    const [sfAccount, setSfAccount] = useState('');
    const [sfUser, setSfUser] = useState('');
    const [sfPassword, setSfPassword] = useState('');
    const [sfWarehouse, setSfWarehouse] = useState('');
    const [sfRole, setSfRole] = useState('');

    // Shared config
    const [database, setDatabase] = useState('main');
    const [schemaName, setSchemaName] = useState('main');
    const [sampleRows, setSampleRows] = useState(5000);
    const [scale, setScale] = useState(1.0);
    const [preserveRelationships, setPreserveRelationships] = useState(true);

    // Datasets from backend
    const [datasets, setDatasets] = useState<DatasetInfo[]>([]);
    const [selectedDatasetIds, setSelectedDatasetIds] = useState<Set<string>>(new Set());
    const [datasetsLoading, setDatasetsLoading] = useState(false);

    const { startGeneration, pollStatus, downloadUrl, job, isLoading, error, setJob } = useSynthesis();
    const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

    useEffect(() => {
        if (isOpen) {
            loadDatasets();
        }
        return () => { if (pollRef.current) clearInterval(pollRef.current); };
    }, [isOpen]);

    const loadDatasets = async () => {
        setDatasetsLoading(true);
        try {
            const res = await fetch(`${API_BASE}/datasets?limit=500`);
            if (!res.ok) return;
            const data = await res.json();
            const items: DatasetInfo[] = (data.items ?? []).map((ds: { id: string; name: string; fields?: unknown[] }) => ({
                id: ds.id,
                name: ds.name,
                field_count: ds.fields?.length ?? 0,
            }));
            setDatasets(items);
            if (items.length > 0) {
                setSelectedDatasetIds(new Set(items.map((d: DatasetInfo) => d.id)));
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
            if (next.has(id)) next.delete(id); else next.add(id);
            return next;
        });
    };

    const buildCredentials = (): ConnectorCredentials => {
        if (connectorType === 'sqlite') {
            return { connector_type: 'sqlite', db_path: dbPath, database, schema_name: schemaName } as SQLiteCredentials;
        }
        return { connector_type: 'snowflake', account: sfAccount, user: sfUser, password: sfPassword, warehouse: sfWarehouse, role: sfRole, database } as SnowflakeCredentials;
    };

    const handleGenerate = async () => {
        const selected = datasets.filter(d => selectedDatasetIds.has(d.id));
        if (selected.length === 0) return;

        const tables: TableSynthesisConfig[] = selected.map(d => ({
            dataset_id: d.id,
            table_name: d.name,
            sample_rows: sampleRows,
        }));

        setStep('running');
        const jobId = await startGeneration({
            credentials: buildCredentials(),
            database,
            schema_name: schemaName,
            tables,
            preserve_relationships: preserveRelationships,
            scale,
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

    const credentialsValid = connectorType === 'sqlite'
        ? dbPath.trim().length > 0
        : sfAccount.trim().length > 0 && sfUser.trim().length > 0 && sfPassword.trim().length > 0 && sfWarehouse.trim().length > 0;

    if (!isOpen) return null;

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
                            {/* Connector type */}
                            <div>
                                <label className="block text-xs font-medium text-zinc-400 mb-2">Data Source</label>
                                <div className="flex gap-2">
                                    <button
                                        onClick={() => setConnectorType('sqlite')}
                                        className={`flex-1 py-2 rounded-lg text-sm font-medium transition-colors ${connectorType === 'sqlite' ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30' : 'bg-zinc-800/50 text-zinc-400 border border-zinc-700/50 hover:text-zinc-300'}`}
                                    >
                                        SQLite
                                    </button>
                                    <button
                                        onClick={() => setConnectorType('snowflake')}
                                        className={`flex-1 py-2 rounded-lg text-sm font-medium transition-colors ${connectorType === 'snowflake' ? 'bg-[#29B5E8]/15 text-[#29B5E8] border border-[#29B5E8]/30' : 'bg-zinc-800/50 text-zinc-400 border border-zinc-700/50 hover:text-zinc-300'}`}
                                    >
                                        Snowflake
                                    </button>
                                </div>
                            </div>

                            {/* SQLite credentials */}
                            {connectorType === 'sqlite' && (
                                <div>
                                    <label className="block text-xs font-medium text-zinc-400 mb-1">Database File Path</label>
                                    <input
                                        type="text"
                                        value={dbPath}
                                        onChange={e => setDbPath(e.target.value)}
                                        placeholder="/path/to/database.db"
                                        className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-emerald-500 transition-colors font-mono"
                                    />
                                </div>
                            )}

                            {/* Snowflake credentials */}
                            {connectorType === 'snowflake' && (
                                <div className="space-y-3">
                                    {[
                                        { label: 'Account', value: sfAccount, setter: setSfAccount, placeholder: 'myorg-myaccount' },
                                        { label: 'User', value: sfUser, setter: setSfUser, placeholder: 'data_engineer' },
                                        { label: 'Password', value: sfPassword, setter: setSfPassword, placeholder: '........', type: 'password' },
                                        { label: 'Warehouse', value: sfWarehouse, setter: setSfWarehouse, placeholder: 'COMPUTE_WH' },
                                    ].map(({ label, value, setter, placeholder, type }) => (
                                        <div key={label}>
                                            <label className="block text-xs font-medium text-zinc-400 mb-1">{label}</label>
                                            <input
                                                type={type ?? 'text'}
                                                value={value}
                                                onChange={e => setter(e.target.value)}
                                                placeholder={placeholder}
                                                className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-blue-500 transition-colors"
                                            />
                                        </div>
                                    ))}
                                    <div>
                                        <label className="block text-xs font-medium text-zinc-400 mb-1">Role <span className="text-zinc-600">(optional)</span></label>
                                        <input type="text" value={sfRole} onChange={e => setSfRole(e.target.value)} placeholder="SYSADMIN" className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-blue-500 transition-colors" />
                                    </div>
                                </div>
                            )}

                            {/* Database / Schema */}
                            <div className="grid grid-cols-2 gap-3">
                                <div>
                                    <label className="block text-xs font-medium text-zinc-400 mb-1">Database</label>
                                    <input type="text" value={database} onChange={e => setDatabase(e.target.value)} className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-purple-500 transition-colors" />
                                </div>
                                <div>
                                    <label className="block text-xs font-medium text-zinc-400 mb-1">Schema</label>
                                    <input type="text" value={schemaName} onChange={e => setSchemaName(e.target.value)} className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-purple-500 transition-colors" />
                                </div>
                            </div>

                            {/* Dataset selection */}
                            <div>
                                <div className="flex items-center justify-between mb-2">
                                    <label className="text-xs font-medium text-zinc-400">Datasets to Synthesize</label>
                                    {datasets.length > 0 && (
                                        <button
                                            onClick={() => {
                                                if (selectedDatasetIds.size === datasets.length) setSelectedDatasetIds(new Set());
                                                else setSelectedDatasetIds(new Set(datasets.map(d => d.id)));
                                            }}
                                            className="text-xs text-purple-400 hover:text-purple-300 transition-colors"
                                        >
                                            {selectedDatasetIds.size === datasets.length ? 'Deselect All' : 'Select All'}
                                        </button>
                                    )}
                                </div>
                                {datasetsLoading ? (
                                    <div className="flex items-center gap-2 py-4 text-zinc-500 text-sm justify-center">
                                        <Loader2 size={14} className="animate-spin" /> Loading datasets...
                                    </div>
                                ) : datasets.length === 0 ? (
                                    <div className="text-center py-4 text-zinc-500 text-sm">
                                        No datasets imported yet. Use Connect Source to import tables first.
                                    </div>
                                ) : (
                                    <div className="rounded-lg border border-zinc-800 divide-y divide-zinc-800 max-h-48 overflow-y-auto">
                                        {datasets.map(ds => (
                                            <label key={ds.id} className="flex items-center gap-3 px-3 py-2 hover:bg-zinc-800 cursor-pointer group transition-colors">
                                                <input
                                                    type="checkbox"
                                                    checked={selectedDatasetIds.has(ds.id)}
                                                    onChange={() => toggleDataset(ds.id)}
                                                    className="w-3.5 h-3.5 rounded border-zinc-600 bg-zinc-800 accent-purple-500"
                                                />
                                                <span className="flex-1 text-sm text-zinc-300 group-hover:text-white font-mono transition-colors">{ds.name}</span>
                                                <span className="text-xs text-zinc-500">{ds.field_count} fields</span>
                                            </label>
                                        ))}
                                    </div>
                                )}
                            </div>

                            {/* Generation parameters */}
                            <div className="space-y-3 pt-2 border-t border-zinc-800">
                                <p className="text-xs font-medium text-zinc-400">Generation Parameters</p>
                                <div className="grid grid-cols-2 gap-3">
                                    <div>
                                        <label className="block text-xs text-zinc-500 mb-1">Sample Rows</label>
                                        <input
                                            type="number"
                                            value={sampleRows}
                                            onChange={e => setSampleRows(Math.max(1, parseInt(e.target.value) || 1))}
                                            min={1}
                                            className="w-full px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white focus:outline-none focus:border-purple-500 transition-colors tabular-nums"
                                        />
                                    </div>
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
                                </div>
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
                            disabled={isLoading || selectedDatasetIds.size === 0 || !credentialsValid}
                            className="w-full py-2.5 rounded-lg bg-purple-600 hover:bg-purple-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-semibold transition-colors flex items-center justify-center gap-2"
                        >
                            {isLoading ? <Loader2 size={14} className="animate-spin" /> : <Beaker size={14} />}
                            Generate Synthetic Data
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
            </div>

            {/* Progress steps */}
            {(job.status === 'running' || job.status === 'pending') && (
                <div className="space-y-2">
                    {['Profiling tables', 'Sampling rows', 'Training synthesizer', 'Generating data', 'Serializing'].map((label) => {
                        const msg = job.progress_message.toLowerCase();
                        const isActive = msg.includes(label.toLowerCase().split(' ')[0]);
                        const isPast = ['profiling', 'sampling', 'training', 'generating', 'serializing']
                            .indexOf(label.toLowerCase().split(' ')[0]) <
                            ['profiling', 'sampling', 'training', 'generating', 'serializing']
                                .findIndex(s => msg.includes(s));

                        return (
                            <div key={label} className={`flex items-center gap-2 text-sm ${isActive ? 'text-purple-400' : isPast ? 'text-zinc-500' : 'text-zinc-600'}`}>
                                {isActive ? <Loader2 size={12} className="animate-spin" /> : <div className={`w-3 h-3 rounded-full border ${isPast ? 'border-zinc-600 bg-zinc-700' : 'border-zinc-700'}`} />}
                                <span>{label}</span>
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
                <a
                    href={downloadUrl}
                    download
                    className="flex items-center justify-center gap-2 w-full py-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-semibold transition-colors"
                >
                    <Download size={14} />
                    Download Synthetic Data (ZIP)
                </a>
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
