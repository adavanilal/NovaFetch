import { FolderOpen, Pause, Trash2, X } from "lucide-react";
import type { DownloadTask } from "../types";
import { formatBytes, formatSpeed } from "../format";
import { GlassSurface } from "./GlassSurface";

interface IncomingToastProps {
  task: DownloadTask;
  onDismiss: () => void;
  onInspect: () => void;
  onPause: () => void;
  onCancel: () => void;
  onOpenFolder: () => void;
}

export function IncomingToast({
  task,
  onDismiss,
  onInspect,
  onPause,
  onCancel,
  onOpenFolder,
}: IncomingToastProps) {
  const isCompleted = task.status === "completed";
  const pct = isCompleted ? 100 : Math.max(0, Math.min(100, task.progress));

  return (
    <GlassSurface
      variant="modal"
      className="modal-enter fixed right-5 bottom-12 z-40 w-[336px] rounded-[20px] p-4"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div
            className="text-[9.5px] font-medium uppercase tracking-[0.12em]"
            style={{ color: isCompleted ? "var(--ok)" : "var(--text-muted)" }}
          >
            {isCompleted ? "Completed" : "Captured in background"}
          </div>
          <div
            onClick={onInspect}
            className="mt-0.5 truncate text-[12.5px] font-medium cursor-pointer hover:underline"
            style={{ color: "var(--text)" }}
          >
            {task.title || task.filename}
          </div>
        </div>
        <button onClick={onDismiss} className="pill-glass h-6 w-6 cursor-pointer">
          <X size={12} />
        </button>
      </div>

      <div
        className="mt-3 h-[2.5px] w-full overflow-hidden rounded-full"
        style={{ backgroundColor: "var(--track)" }}
      >
        <div
          className={`h-full rounded-full ${task.status === "downloading" ? "progress-liquid-active" : ""}`}
          style={{
            width: `${pct > 0 ? Math.max(pct, 2) : 0}%`,
            backgroundColor: isCompleted ? "var(--ok)" : "var(--filament)",
          }}
        />
      </div>

      <div className="mt-2.5 flex items-center justify-between text-[11px]">
        <span className="tabular" style={{ color: "var(--text-muted)" }}>
          {isCompleted
            ? formatBytes(task.file_size || task.downloaded_bytes)
            : task.speed > 0
              ? `${formatSpeed(task.speed)} · ${pct.toFixed(0)}%`
              : "Connecting…"}
        </span>
        <div className="flex items-center gap-1">
          <button onClick={onOpenFolder} title="Show in folder" className="pill-glass h-6 w-6 cursor-pointer">
            <FolderOpen size={11.5} />
          </button>
          {!isCompleted && (
            <>
              <button onClick={onPause} title="Start later" className="pill-glass h-6 w-6 cursor-pointer">
                <Pause size={11.5} />
              </button>
              <button
                onClick={onCancel}
                title="Cancel & remove"
                className="pill-glass h-6 w-6 cursor-pointer hover:!text-[var(--danger)]"
              >
                <Trash2 size={11.5} />
              </button>
            </>
          )}
        </div>
      </div>
    </GlassSurface>
  );
}
