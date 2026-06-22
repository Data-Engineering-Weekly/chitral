import { useState } from 'react';
import { BookmarkPlus, CheckCircle2, Loader2 } from 'lucide-react';
import type { ConnectorCredentials } from '../../types/api';

interface SaveSourceInlineProps {
    credentials: ConnectorCredentials;
    database: string;
    schemaName: string;
    onSave: (
        name: string,
        creds: ConnectorCredentials,
        database: string,
        schemaName: string,
        role: 'source' | 'sink',
    ) => Promise<{ ok: boolean; message: string }>;
}

/**
 * "Save as data source" — shown after a successful connection test so the
 * connection can be reused in the Synthesize panel with zero re-entry.
 */
export function SaveSourceInline({ credentials, database, schemaName, onSave }: SaveSourceInlineProps) {
    const [name, setName] = useState('');
    const [role, setRole] = useState<'source' | 'sink'>('source');
    const [saving, setSaving] = useState(false);
    const [saved, setSaved] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const handleSave = async () => {
        if (!name.trim()) return;
        setSaving(true);
        setError(null);
        const result = await onSave(name.trim(), credentials, database, schemaName, role);
        setSaving(false);
        if (result.ok) {
            setSaved(true);
        } else {
            setError(result.message);
        }
    };

    if (saved) {
        return (
            <div
                className="flex items-center gap-2 p-3 rounded-lg bg-purple-500/10 border border-purple-500/20 text-sm text-purple-300"
                data-testid="source-saved-confirmation"
            >
                <CheckCircle2 size={14} />
                Saved as &ldquo;{name.trim()}&rdquo; — available in the Synthesize panel.
            </div>
        );
    }

    return (
        <div className="p-3 rounded-lg bg-zinc-900 border border-zinc-800 space-y-2">
            <p className="text-xs font-medium text-zinc-400 flex items-center gap-1.5">
                <BookmarkPlus size={12} />
                Save as data source
            </p>
            <p className="text-[11px] text-zinc-500">
                Reuse this connection in the Synthesize panel without re-entering anything.
            </p>
            <div className="flex gap-2" data-testid="save-source-role">
                <button
                    type="button"
                    onClick={() => setRole('source')}
                    className={`flex-1 py-1.5 rounded-lg text-xs font-medium transition-colors ${role === 'source' ? 'bg-purple-500/15 text-purple-300 border border-purple-500/30' : 'bg-zinc-800/50 text-zinc-500 border border-zinc-700/50 hover:text-zinc-300'}`}
                    title="Real data — profiled as the input for generation"
                >
                    Source (real data)
                </button>
                <button
                    type="button"
                    onClick={() => setRole('sink')}
                    className={`flex-1 py-1.5 rounded-lg text-xs font-medium transition-colors ${role === 'sink' ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30' : 'bg-zinc-800/50 text-zinc-500 border border-zinc-700/50 hover:text-zinc-300'}`}
                    title="Destination — synthetic tables are written here (same-named tables replaced)"
                >
                    Sink (write target)
                </button>
            </div>
            <div className="flex gap-2">
                <input
                    type="text"
                    data-testid="save-source-name"
                    value={name}
                    onChange={e => { setName(e.target.value); setError(null); }}
                    placeholder="e.g. marketing-warehouse"
                    className="flex-1 px-3 py-2 bg-zinc-800 border border-zinc-700 rounded-lg text-sm text-white placeholder:text-zinc-500 focus:outline-none focus:border-purple-500 transition-colors"
                />
                <button
                    onClick={handleSave}
                    data-testid="save-source-button"
                    disabled={saving || !name.trim()}
                    className="px-3 py-2 rounded-lg bg-purple-600 hover:bg-purple-500 disabled:opacity-40 disabled:cursor-not-allowed text-white text-sm font-medium transition-colors flex items-center gap-1.5"
                >
                    {saving ? <Loader2 size={13} className="animate-spin" /> : null}
                    Save
                </button>
            </div>
            {error && <p className="text-xs text-red-400">{error}</p>}
        </div>
    );
}
