import {
  ExternalLink,
  FolderOpen,
  Pause,
  Play,
  RefreshCw,
  Trash2,
} from "lucide-react";
import type { DownloadTask } from "../types";
import { formatBytes, formatEta, formatSpeed, getHostFromUrl } from "../format";
import { FileTypeBadge } from "./Icons";
import { GlassSurface } from "./GlassSurface";

interface DownloadRowProps {
  task: DownloadTask;
  selected: boolean;
  onSelect: () => void;
  onPause: () => void;
  onResume: () => void;
  onOpen: () => void;
  onReveal: () => void;
  onRemove: () => void;
}

export function DownloadRow({
  task,
  selected,
  onSelect,
  onPause,
  onResume,
  onOpen,
  onReveal,
  onRemove,
}: DownloadRowProps) {
  const isDownloading = task.status === "downloading";
  const isCompleted = task.status === "completed";
  const isPaused = task.status === "paused";
  const isQueued = task.status === "queued";
  const isExpired = task.status === "expired";
  const isError = task.status === "error" || task.status === "cancelled";

  const pct = Math.max(0, Math.min(100, isCompleted ? 100 : task.progress || 0));

  const barColor = isCompleted
    ? "var(--ok)"
    : isError
      ? "var(--danger)"
      : isPaused || isExpired
        ? "var(--warn)"
        : "var(--filament)";

  const host = getHostFromUrl(task.url);
  const metaParts: string[] = [host];
  if (task.category === "Torrent" && isDownloading && typeof task.peers === "number") {
    metaParts.push(`${task.peers} peers`);
  } else if (task.queue_name && task.queue_name !== "Main Queue") {
    metaParts.push(task.queue_name);
  }
  if (isExpired) metaParts.push("Link expired");
  else if (isError && task.error_message) metaParts.push(task.error_message.slice(0, 48));

  return (
    <GlassSurface
      onClick={onSelect}
      lift
      interactive
      className="group flex items-center gap-3.5 rounded-[16px] px-4 py-3 cursor-pointer"
      style={{
        borderColor: selected ? "var(--glass-border-bright)" : undefined,
      }}
    >
      <FileTypeBadge category={task.category} isVideo={task.is_video} />

      <div className="min-w-0 flex-1">
        <div className="flex items-center justify-between gap-3">
          <span
            className="truncate text-[13px] font-medium"
            style={{ color: "var(--text)" }}
            title={task.title || task.filename}
          >
            {task.title || task.filename}
          </span>

          <div className="flex shrink-0 items-center gap-2.5 tabular text-[11.5px]">
            {isDownloading && (
              <>
                <span className="flex items-center gap-1.5 font-medium" style={{ color: "var(--text)" }}>
                  <span
                    className="h-1.5 w-1.5 rounded-full"
                    style={{ backgroundColor: "var(--ok)", boxShadow: "0 0 8px var(--ok-glow)" }}
                  />
                  {formatSpeed(task.speed)}
                </span>
                <span style={{ color: "var(--text-muted)" }}>{formatEta(task.eta)}</span>
              </>
            )}
            {isQueued && <span style={{ color: "var(--text-muted)" }}>Queued</span>}
            {isPaused && <span style={{ color: "var(--warn)" }}>Paused</span>}
            {isExpired && <span style={{ color: "var(--warn)" }}>Expired</span>}
            {isError && (
              <span style={{ color: "var(--danger)" }}>
                {task.status === "cancelled" ? "Cancelled" : "Failed"}
              </span>
            )}
            {isCompleted && (
              <span style={{ color: "var(--ok)" }}>
                {formatBytes(task.file_size || task.downloaded_bytes)}
              </span>
            )}
          </div>
        </div>

        {/* Hairline liquid filament */}
        {!isCompleted && (
          <div
            className="mt-2 h-[2.5px] w-full overflow-hidden rounded-full"
            style={{ backgroundColor: "var(--track)" }}
          >
            <div
              className={`h-full rounded-full transition-[width] duration-200 ${
                isDownloading ? "progress-liquid-active" : ""
              }`}
              style={{
                width: `${pct > 0 ? Math.max(pct, 1.5) : 0}%`,
                backgroundColor: isDownloading ? undefined : barColor,
              }}
            />
          </div>
        )}

        <div
          className="mt-1.5 flex items-center justify-between gap-3 text-[11px]"
          style={{ color: "var(--text-muted)" }}
        >
          <span className="truncate">{metaParts.join(" · ")}</span>
          {!isCompleted && (
            <span className="shrink-0 tabular">
              {task.file_size > 0
                ? `${formatBytes(task.downloaded_bytes)} / ${formatBytes(task.file_size)} · ${pct.toFixed(0)}%`
                : formatBytes(task.downloaded_bytes)}
            </span>
          )}
        </div>
      </div>

      {/* Tactile circular glass hover actions */}
      <div
        className="flex shrink-0 items-center gap-1 opacity-55 transition-opacity group-hover:opacity-100"
        onClick={(e) => e.stopPropagation()}
      >
        {(isDownloading || isQueued) && (
          <button onClick={onPause} title="Pause" className="pill-glass h-7 w-7 cursor-pointer">
            <Pause size={12.5} strokeWidth={1.7} />
          </button>
        )}
        {(isPaused || isError) && (
          <button
            onClick={onResume}
            title={isPaused ? "Resume" : "Retry"}
            className="pill-glass h-7 w-7 cursor-pointer"
            style={{ color: "var(--text)" }}
          >
            <Play size={12.5} strokeWidth={1.7} />
          </button>
        )}
        {isExpired && (
          <button
            onClick={onSelect}
            title="Refresh expired link"
            className="pill-glass h-7 w-7 cursor-pointer"
            style={{ color: "var(--warn)" }}
          >
            <RefreshCw size={12.5} strokeWidth={1.7} />
          </button>
        )}
        {isCompleted && (
          <button onClick={onOpen} title="Open file" className="pill-glass h-7 w-7 cursor-pointer">
            <ExternalLink size={12.5} strokeWidth={1.7} />
          </button>
        )}
        <button onClick={onReveal} title="Show in folder" className="pill-glass h-7 w-7 cursor-pointer">
          <FolderOpen size={12.5} strokeWidth={1.7} />
        </button>
        <button
          onClick={onRemove}
          title="Remove"
          className="pill-glass h-7 w-7 cursor-pointer hover:!text-[var(--danger)]"
        >
          <Trash2 size={12.5} strokeWidth={1.7} />
        </button>
      </div>
    </GlassSurface>
  );
}
