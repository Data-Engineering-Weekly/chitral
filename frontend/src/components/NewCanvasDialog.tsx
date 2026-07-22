import { AlertTriangle, Loader2 } from 'lucide-react';

interface NewCanvasDialogProps {
    isOpen: boolean;
    isLoading: boolean;
    onConfirm: () => void;
    onCancel: () => void;
}

export function NewCanvasDialog({
    isOpen,
    isLoading,
    onConfirm,
    onCancel,
}: NewCanvasDialogProps) {
    if (!isOpen) return null;

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={isLoading ? undefined : onCancel} />
            <div
                data-testid="new-canvas-dialog"
                className="relative bg-zinc-900 border border-zinc-700 rounded-2xl shadow-2xl w-full max-w-md p-6 space-y-5"
            >
                <div className="flex items-start gap-3">
                    <div className="p-2 rounded-lg bg-amber-500/10 text-amber-400 shrink-0">
                        <AlertTriangle size={20} />
                    </div>
                    <div>
                        <h3 className="text-base font-semibold text-white">New Canvas</h3>
                        <p className="text-sm text-zinc-400 mt-1">
                            This will clear the current canvas. Continue?
                        </p>
                    </div>
                </div>

                <p className="text-xs text-zinc-500 leading-relaxed">
                    Imported tables and metrics on the canvas will be removed.
                    Saved data source connections are kept.
                </p>

                <div className="flex justify-end gap-2 pt-1">
                    <button
                        type="button"
                        onClick={onCancel}
                        disabled={isLoading}
                        className="px-4 py-2 text-sm rounded-lg bg-white/5 hover:bg-white/10 text-zinc-300 transition-colors disabled:opacity-50"
                    >
                        Cancel
                    </button>
                    <button
                        type="button"
                        data-testid="new-canvas-confirm"
                        onClick={onConfirm}
                        disabled={isLoading}
                        className="px-4 py-2 text-sm rounded-lg bg-amber-600 hover:bg-amber-500 text-white transition-colors disabled:opacity-50 flex items-center gap-2"
                    >
                        {isLoading && <Loader2 size={14} className="animate-spin" />}
                        {isLoading ? 'Clearing…' : 'Continue'}
                    </button>
                </div>
            </div>
        </div>
    );
}
