import React, { useEffect, useRef } from 'react';
import {
    Eye, Edit, Trash2, Copy, Star, GitBranch, Link, Plus,
    Code, BarChart, Download, MessageSquare, Play, FileCode
} from 'lucide-react';
import { useContextMenuStore } from '../../stores/contextMenuStore';
import { cn } from '../../lib/utils';

interface MenuItem {
    id: string;
    label: string;
    icon: React.ReactNode;
    destructive?: boolean;
    divider?: boolean;
}

const datasetMenuItems: MenuItem[] = [
    { id: 'view-details', label: 'View Details', icon: <Eye size={14} /> },
    { id: 'edit-metadata', label: 'Edit Metadata', icon: <Edit size={14} /> },
    { id: 'show-lineage', label: 'Show Lineage', icon: <GitBranch size={14} />, divider: true },
    { id: 'view-dependencies', label: 'View Dependencies', icon: <Link size={14} /> },
    { id: 'add-relationship', label: 'Add Relationship', icon: <Plus size={14} />, divider: true },
    { id: 'generate-sql', label: 'Generate SQL', icon: <Code size={14} /> },
    { id: 'data-quality', label: 'Data Quality', icon: <BarChart size={14} /> },
    { id: 'export', label: 'Export', icon: <Download size={14} />, divider: true },
    { id: 'duplicate', label: 'Duplicate', icon: <Copy size={14} /> },
    { id: 'copy-id', label: 'Copy ID', icon: <Copy size={14} /> },
    { id: 'pin', label: 'Pin/Favorite', icon: <Star size={14} /> },
    { id: 'add-note', label: 'Add Note', icon: <MessageSquare size={14} />, divider: true },
    { id: 'delete', label: 'Delete', icon: <Trash2 size={14} />, destructive: true },
];

const metricMenuItems: MenuItem[] = [
    { id: 'view-formula', label: 'View Formula', icon: <Eye size={14} /> },
    { id: 'edit-metric', label: 'Edit Metric', icon: <Edit size={14} /> },
    { id: 'test-metric', label: 'Test Metric', icon: <Play size={14} />, divider: true },
    { id: 'export-sql', label: 'Export as SQL', icon: <FileCode size={14} /> },
    { id: 'clone-metric', label: 'Clone Metric', icon: <Copy size={14} /> },
    { id: 'copy-id', label: 'Copy ID', icon: <Copy size={14} />, divider: true },
    { id: 'delete', label: 'Delete', icon: <Trash2 size={14} />, destructive: true },
];

interface ContextMenuProps {
    onAction: (actionId: string) => void;
}

export function ContextMenu({ onAction }: ContextMenuProps) {
    const { isOpen, nodeType, position, closeMenu } = useContextMenuStore();
    const menuRef = useRef<HTMLDivElement>(null);

    const menuItems = nodeType === 'dataset' ? datasetMenuItems : metricMenuItems;

    useEffect(() => {
        const handleClickOutside = (event: MouseEvent) => {
            if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
                closeMenu();
            }
        };

        const handleEscape = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {
                closeMenu();
            }
        };

        if (isOpen) {
            document.addEventListener('mousedown', handleClickOutside);
            document.addEventListener('keydown', handleEscape);
        }

        return () => {
            document.removeEventListener('mousedown', handleClickOutside);
            document.removeEventListener('keydown', handleEscape);
        };
    }, [isOpen, closeMenu]);

    if (!isOpen) return null;

    const handleItemClick = (actionId: string) => {
        onAction(actionId);
        // Don't close menu here - let useNodeActions decide based on action type
        // Modal actions need to preserve context (nodeId, nodeType, nodeData)
    };

    return (
        <div
            ref={menuRef}
            data-testid="context-menu"
            className="fixed z-50 min-w-[200px] bg-zinc-900/95 backdrop-blur-xl border border-white/10 rounded-lg shadow-2xl py-1"
            style={{
                top: `${position.y}px`,
                left: `${position.x}px`,
            }}
        >
            {menuItems.map((item, index) => (
                <React.Fragment key={item.id}>
                    <button
                        onClick={() => handleItemClick(item.id)}
                        className={cn(
                            "w-full flex items-center gap-3 px-3 py-2 text-sm transition-colors",
                            item.destructive
                                ? "text-red-400 hover:bg-red-500/10 hover:text-red-300"
                                : "text-zinc-300 hover:bg-white/5 hover:text-white"
                        )}
                    >
                        <span className={item.destructive ? "text-red-400" : "text-zinc-500"}>
                            {item.icon}
                        </span>
                        {item.label}
                    </button>
                    {item.divider && index < menuItems.length - 1 && (
                        <div className="h-px bg-white/5 my-1" />
                    )}
                </React.Fragment>
            ))}
        </div>
    );
}
