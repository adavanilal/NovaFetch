import {
  AlertCircle,
  ArrowDownToLine,
  CheckCircle2,
  Clock,
  FileArchive,
  FileAudio,
  FileText,
  Film,
  Layers,
  Magnet,
  Moon,
  Package,
  PauseCircle,
  Settings,
  Sun,
  Timer,
} from "lucide-react";
import type { AppStats, BridgeStatus, CategoryFilter, StatusFilter } from "../types";
import { GlassSurface } from "./GlassSurface";

interface SidebarProps {
  statusFilter: StatusFilter;
  categoryFilter: CategoryFilter;
  stats: AppStats;
  bridge: BridgeStatus;
  theme: "dark" | "light";
  categoryCounts: Record<string, number>;
  version: string;
  onStatusChange: (s: StatusFilter) => void;
  onCategoryChange: (c: CategoryFilter) => void;
  onOpenQueues: () => void;
  onOpenSettings: () => void;
  onToggleTheme: () => void;
}

export function Sidebar({
  statusFilter,
  categoryFilter,
  stats,
  bridge,
  theme,
  categoryCounts,
  version,
  onStatusChange,
  onCategoryChange,
  onOpenQueues,
  onOpenSettings,
  onToggleTheme,
}: SidebarProps) {
  const statusItems: { id: StatusFilter; label: string; count: number; Icon: typeof Layers }[] = [
    { id: "All", label: "All", count: stats.total_tasks, Icon: Layers },
    { id: "downloading", label: "Active", count: stats.active, Icon: ArrowDownToLine },
    { id: "queued", label: "Queued", count: stats.queued, Icon: Clock },
    { id: "completed", label: "Completed", count: stats.completed, Icon: CheckCircle2 },
    { id: "paused", label: "Paused", count: stats.paused, Icon: PauseCircle },
    { id: "error", label: "Attention", count: stats.failed, Icon: AlertCircle },
  ];

  const categories: { id: CategoryFilter; label: string; Icon: typeof Film }[] = [
    { id: "Video", label: "Video", Icon: Film },
    { id: "Music", label: "Audio", Icon: FileAudio },
    { id: "Compressed", label: "Archives", Icon: FileArchive },
    { id: "Program", label: "Apps", Icon: Package },
    { id: "Document", label: "Documents", Icon: FileText },
    { id: "Torrent", label: "Torrents", Icon: Magnet },
  ];

  const isSelected = (type: "status" | "cat", id: string) =>
    type === "status"
      ? categoryFilter === "All" && statusFilter === id
      : categoryFilter === id;

  return (
    <GlassSurface
      className="flex h-full w-[212px] shrink-0 flex-col rounded-[20px]"
      interactive
    >
      {/* Brand header */}
      <div className="flex items-center justify-between px-4 pt-4 pb-3">
        <div className="flex items-center gap-2.5">
          <img
            src="/logo.png"
            alt="NovaFetch"
            className="h-6 w-6 rounded-lg object-cover ring-1 ring-white/15"
          />
          <span
            className="text-[13px] font-semibold tracking-[0.09em] uppercase"
            style={{ color: "var(--text)" }}
          >
            NovaFetch
          </span>
        </div>
        <span
          className="rounded-full border px-1.5 py-0.5 text-[9.5px] font-medium tabular"
          style={{
            background: "var(--glass-subtle-bg)",
            borderColor: "var(--glass-border)",
            color: "var(--text-muted)",
          }}
        >
          {version}
        </span>
      </div>

      {/* Views */}
      <nav className="flex-1 overflow-y-auto px-2.5 py-1">
        <div className="space-y-0.5">
          {statusItems.map(({ id, label, count, Icon }) => {
            const active = isSelected("status", id);
            return (
              <button
                key={id}
                onClick={() => {
                  onCategoryChange("All");
                  onStatusChange(id);
                }}
                className="flex w-full items-center justify-between rounded-full px-3 py-1.5 text-left text-[12.5px] transition-all cursor-pointer"
                style={{
                  background: active ? "var(--glass-active-bg)" : "transparent",
                  color: active ? "var(--text)" : "var(--text-secondary)",
                  boxShadow: active
                    ? "inset 0 1px 0 rgba(255,255,255,0.18), 0 4px 12px rgba(0,0,0,0.18)"
                    : "none",
                  fontWeight: active ? 500 : 400,
                }}
              >
                <span className="flex items-center gap-2.5">
                  <Icon
                    size={13.5}
                    strokeWidth={1.65}
                    style={{ color: active ? "var(--text)" : "var(--text-muted)" }}
                  />
                  <span>{label}</span>
                </span>
                {count > 0 && (
                  <span
                    className="tabular text-[11px]"
                    style={{ color: active ? "var(--text)" : "var(--text-muted)" }}
                  >
                    {count}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <div className="my-3.5 mx-2 border-t" style={{ borderColor: "var(--glass-border)" }} />

        <div
          className="mb-1.5 px-3 text-[10px] font-medium uppercase tracking-[0.12em]"
          style={{ color: "var(--text-muted)" }}
        >
          Library
        </div>

        <div className="space-y-0.5">
          {categories.map(({ id, label, Icon }) => {
            const active = isSelected("cat", id);
            const cnt = categoryCounts[id] || 0;
            return (
              <button
                key={id}
                onClick={() => {
                  onStatusChange("All");
                  onCategoryChange(active ? "All" : id);
                }}
                className="flex w-full items-center justify-between rounded-full px-3 py-1.5 text-left text-[12.5px] transition-all cursor-pointer"
                style={{
                  background: active ? "var(--glass-active-bg)" : "transparent",
                  color: active ? "var(--text)" : "var(--text-secondary)",
                  boxShadow: active
                    ? "inset 0 1px 0 rgba(255,255,255,0.16)"
                    : "none",
                  fontWeight: active ? 500 : 400,
                }}
              >
                <span className="flex items-center gap-2.5">
                  <Icon
                    size={13.5}
                    strokeWidth={1.65}
                    style={{ color: active ? "var(--text)" : "var(--text-muted)" }}
                  />
                  <span>{label}</span>
                </span>
                {cnt > 0 && (
                  <span className="tabular text-[11px]" style={{ color: "var(--text-muted)" }}>
                    {cnt}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </nav>

      {/* Footer glass utilities */}
      <div
        className="space-y-1.5 border-t px-2.5 py-2.5"
        style={{ borderColor: "var(--glass-border)" }}
      >
        <button
          onClick={onOpenQueues}
          className="flex w-full items-center gap-2.5 rounded-full px-3 py-1.5 text-[12px] transition-colors hover:bg-[var(--glass-hover-bg)] cursor-pointer"
          style={{ color: "var(--text-secondary)" }}
        >
          <Timer size={13.5} strokeWidth={1.6} style={{ color: "var(--text-muted)" }} />
          <span>Queues &amp; Schedule</span>
        </button>

        <div className="flex items-center gap-1.5">
          <button
            onClick={onOpenSettings}
            className="flex flex-1 items-center gap-2.5 rounded-full px-3 py-1.5 text-[12px] transition-colors hover:bg-[var(--glass-hover-bg)] cursor-pointer"
            style={{ color: "var(--text-secondary)" }}
          >
            <Settings size={13.5} strokeWidth={1.6} style={{ color: "var(--text-muted)" }} />
            <span>Settings</span>
          </button>

          <button
            onClick={onToggleTheme}
            title={`Switch to ${theme === "dark" ? "light" : "dark"} glass`}
            className="pill-glass h-7 w-7 cursor-pointer"
          >
            {theme === "dark" ? (
              <Sun size={13} strokeWidth={1.65} />
            ) : (
              <Moon size={13} strokeWidth={1.65} />
            )}
          </button>
        </div>

        <button
          onClick={onOpenSettings}
          className="mt-1 flex w-full items-center justify-between rounded-full border px-3 py-1.5 text-[10.5px] transition-colors hover:border-[var(--glass-border-bright)] cursor-pointer"
          style={{
            background: "var(--glass-subtle-bg)",
            borderColor: "var(--glass-border)",
            color: "var(--text-muted)",
          }}
        >
          <span className="flex items-center gap-2">
            <span
              className="inline-block h-1.5 w-1.5 rounded-full"
              style={{
                backgroundColor: bridge.online ? "var(--ok)" : "var(--warn)",
                boxShadow: bridge.online ? "0 0 8px var(--ok-glow)" : "none",
              }}
            />
            <span>Bridge</span>
          </span>
          <span className="tabular">{bridge.online ? `:${bridge.port}` : "offline"}</span>
        </button>
      </div>
    </GlassSurface>
  );
}
