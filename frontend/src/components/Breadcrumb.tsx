import { useGraphStore } from '../stores/graphStore';
import { useFocusMode } from '../hooks/useFocusMode';
import { ChevronRight, Home } from 'lucide-react';

export function Breadcrumb() {
    const { mode, focusNodeId } = useGraphStore();
    const { exitFocus } = useFocusMode();

    if (mode !== 'focus') return null;

    return (
        <div className="absolute top-20 left-6 z-10 flex items-center gap-2 text-sm bg-zinc-900/80 backdrop-blur border border-white/10 rounded-lg px-4 py-2">
            <button
                onClick={exitFocus}
                className="flex items-center gap-2 text-blue-400 hover:text-blue-300 transition-colors"
            >
                <Home size={14} />
                All Datasets
            </button>
            <ChevronRight size={14} className="text-zinc-600" />
            <span className="text-zinc-300 font-medium">{focusNodeId}</span>
            <span className="text-zinc-600 text-xs">(Lineage View)</span>
        </div>
    );
}
