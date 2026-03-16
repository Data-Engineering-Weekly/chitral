import { Handle, Position, type NodeProps, type Node } from '@xyflow/react';
import { Sigma, MoreHorizontal } from 'lucide-react';
import { cn } from '../../lib/utils';
import { useContextMenuStore } from '../../stores/contextMenuStore';

type MetricData = {
    label: string;
    logic: string;
};

export function MetricNode({ data, selected, id }: NodeProps<Node<MetricData>>) {
    const { openMenu } = useContextMenuStore();

    const handleMenuClick = (e: React.MouseEvent) => {
        e.stopPropagation();
        openMenu(id, 'metric', data, { x: e.clientX, y: e.clientY });
    };

    return (
        <div
            data-testid={`metric-node-${id}`}
            className={cn(
                "group relative flex items-center gap-3 rounded-full border px-4 py-2 transition-all duration-500",
                "bg-zinc-900/80 backdrop-blur-xl",
                selected
                    ? "border-purple-500 shadow-[0_0_30px_-5px_theme(colors.purple.500/0.5)]"
                    : "border-purple-500/30 shadow-[0_0_15px_-5px_theme(colors.purple.500/0.2)] hover:border-purple-500/60 hover:shadow-[0_0_20px_-5px_theme(colors.purple.500/0.4)]"
            )}
        >
            <div className="flex bg-purple-500/20 p-1.5 rounded-full text-purple-400 shadow-[inset_0_0_10px_theme(colors.purple.500/0.2)]">
                <Sigma size={14} />
            </div>

            <div className="flex flex-col">
                <span className="text-xs font-bold text-zinc-100 tracking-wide">{data.label}</span>
                <span className="text-[9px] text-zinc-500 font-mono hidden group-hover:block transition-all absolute -bottom-6 left-1/2 -translate-x-1/2 whitespace-nowrap bg-black/90 px-2 py-0.5 rounded text-zinc-300 pointer-events-none border border-white/10">
                    {data.logic}
                </span>
            </div>

            <button
                data-testid="node-menu-trigger"
                onClick={handleMenuClick}
                className="ml-auto text-zinc-500 hover:text-zinc-300 transition-colors opacity-0 group-hover:opacity-100"
            >
                <MoreHorizontal size={14} />
            </button>

            <Handle type="target" position={Position.Left} className="!h-2 !w-2 !bg-purple-500 !border-none opacity-0 group-hover:opacity-100 transition-opacity" />
            <Handle type="source" position={Position.Right} className="!h-2 !w-2 !bg-purple-500 !border-none opacity-0 group-hover:opacity-100 transition-opacity" />
        </div>
    );
}
