import { useEffect, useState } from "react";
import {
  Check,
  Copy,
  ExternalLink,
  FolderOpen,
  RefreshCw,
  ShieldCheck,
  X,
} from "lucide-react";
import type { DownloadTask, HashResult } from "../types";
import { api } from "../api";
import { formatBytes, formatEta, formatSpeed, SPEED_PRESETS } from "../format";
import { GlassSurface } from "./GlassSurface";
import { OrbitalRadar } from "./OrbitalRadar";

interface InspectorDrawerProps {
  task: DownloadTask | null;
  onClose: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function InspectorDrawer({ task, onClose, onNotify }: InspectorDrawerProps) {
  const [copied, setCopied] = useState(false);
  const [hashInput, setHashInput] = useState("");
  const [hashResult, setHashResult] = useState<HashResult | null>(null);
  const [hashing, setHashing] = useState(false);
  const [refreshUrl, setRefreshUrl] = useState("");

  useEffect(() => {
    setHashInput("");
    setHashResult(null);
    setRefreshUrl("");
  }, [task?.id]);

  if (!task) return null;

  const isCompleted = task.status === "completed";
  const isActive = task.status === "downloading";
  const pct = Math.max(0, Math.min(100, isCompleted ? 100 : task.progress));

  const copyUrl = async () => {
    try {
      await navigator.clipboard.writeText(task.url);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      onNotify("Could not copy URL", "err");
    }
  };

  const runHash = async () => {
    setHashing(true);
    setHashResult(null);
    try {
      const res = await api.verifyHash(task.id, hashInput.trim());
      setHashResult(res);
    } catch (e) {
      onNotify(String(e), "err");
    } finally {
      setHashing(false);
    }
  };

  const submitRefresh = async () => {
    const trimmed = refreshUrl.trim();
    if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
      onNotify("Enter a valid http(s):// URL", "err");
      return;
    }
    try {
      await api.refreshUrl(task.id, trimmed);
      setRefreshUrl("");
      onNotify("Refreshed link and resumed download", "ok");
    } catch (e) {
      onNotify(String(e), "err");
    }
  };

  const radarLabel =
    task.category === "Torrent" && typeof task.peers === "number"
      ? `${task.peers} swarm peers`
      : task.segments.length > 0
        ? `${task.segments.length} segments`
        : `${task.connections} stream${task.connections === 1 ? "" : "s"}`;

  return (
    <GlassSurface
      className="drawer-enter flex h-full w-[332px] shrink-0 flex-col rounded-[20px]"
      interactive
    >
      {/* Header */}
      <div
        className="flex items-center justify-between border-b px-4 py-3"
        style={{ borderColor: "var(--glass-border)" }}
      >
        <span
          className="text-[11px] font-medium uppercase tracking-[0.12em]"
          style={{ color: "var(--text-muted)" }}
        >
          Inspector
        </span>
        <button onClick={onClose} className="pill-glass h-6 w-6 cursor-pointer">
          <X size={12.5} strokeWidth={1.75} />
        </button>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto px-4 py-4 space-y-5">
        {/* Live Orbital Radar */}
        <div className="pt-1 pb-2">
          <OrbitalRadar
            active={isActive}
            segments={task.segments}
            peers={task.peers}
            label={radarLabel}
            size={168}
          />
        </div>

        {/* Title & editorial progress */}
        <div className="text-center px-1">
          <div
            className="break-words text-[13.5px] font-medium leading-snug"
            style={{ color: "var(--text)" }}
          >
            {task.title || task.filename}
          </div>
          <div
            className="mt-1 flex items-center justify-center gap-2 text-[11px]"
            style={{ color: "var(--text-muted)" }}
          >
            <span className="capitalize">{task.status}</span>
            <span>·</span>
            <span>{task.category}</span>
            <span>·</span>
            <span className="tabular">{pct.toFixed(1)}%</span>
          </div>
        </div>

        {/* Editorial thin-weight stats strip */}
        <div
          className="grid grid-cols-3 divide-x rounded-2xl border py-3 text-center tabular"
          style={{
            background: "var(--glass-subtle-bg)",
            borderColor: "var(--glass-border)",
          }}
        >
          <div className="px-2">
            <div className="font-display text-[17px]" style={{ color: "var(--text)" }}>
              {task.file_size > 0 ? formatBytes(task.file_size) : "—"}
            </div>
            <div className="mt-0.5 text-[9.5px] uppercase tracking-[0.1em]" style={{ color: "var(--text-muted)" }}>
              Size
            </div>
          </div>
          <div className="px-2" style={{ borderColor: "var(--glass-border)" }}>
            <div className="font-display text-[17px]" style={{ color: "var(--text)" }}>
              {isActive ? formatSpeed(task.speed) : "—"}
            </div>
            <div className="mt-0.5 text-[9.5px] uppercase tracking-[0.1em]" style={{ color: "var(--text-muted)" }}>
              Speed
            </div>
          </div>
          <div className="px-2" style={{ borderColor: "var(--glass-border)" }}>
            <div className="font-display text-[17px]" style={{ color: "var(--text)" }}>
              {isActive ? formatEta(task.eta) : "—"}
            </div>
            <div className="mt-0.5 text-[9.5px] uppercase tracking-[0.1em]" style={{ color: "var(--text-muted)" }}>
              ETA
            </div>
          </div>
        </div>

        {/* Segment Bar */}
        <div>
          <div className="mb-1.5 flex items-center justify-between text-[11px]">
            <span style={{ color: "var(--text-muted)" }}>Transfer map</span>
            <span style={{ color: task.accepts_ranges ? "var(--ok)" : "var(--text-muted)" }}>
              {task.accepts_ranges ? "Resumable" : "Single stream"}
            </span>
          </div>
          <div
            className="flex h-2.5 w-full gap-[2px] overflow-hidden rounded-full p-[2px] border"
            style={{
              background: "var(--glass-subtle-bg)",
              borderColor: "var(--glass-border)",
            }}
          >
            {task.segments.length > 0 && task.file_size > 0 ? (
              task.segments.map((seg) => {
                const segTotal = Math.max(1, seg.end - seg.start + 1);
                const fillPct = Math.min(100, (seg.downloaded / segTotal) * 100);
                const col =
                  seg.status === "completed"
                    ? "var(--ok)"
                    : seg.status === "failed"
                      ? "var(--danger)"
                      : "var(--filament)";
                return (
                  <div
                    key={seg.index}
                    className="h-full overflow-hidden rounded-full"
                    style={{ flexGrow: segTotal, backgroundColor: "var(--track)" }}
                  >
                    <div className="h-full rounded-full" style={{ width: `${fillPct}%`, backgroundColor: col }} />
                  </div>
                );
              })
            ) : (
              <div
                className={`h-full rounded-full ${isActive ? "progress-liquid-active" : ""}`}
                style={{
                  width: `${pct}%`,
                  backgroundColor: isCompleted ? "var(--ok)" : isActive ? undefined : "var(--filament)",
                }}
              />
            )}
          </div>
        </div>

        {/* Expired link recovery */}
        {task.status === "expired" && (
          <div
            className="rounded-2xl border p-3 space-y-2"
            style={{
              background: "var(--warn-soft)",
              borderColor: "rgba(252, 211, 77, 0.28)",
            }}
          >
            <div className="flex items-center gap-1.5 text-[11.5px] font-medium" style={{ color: "var(--warn)" }}>
              <RefreshCw size={12.5} />
              <span>Link expired (403/410)</span>
            </div>
            <input
              type="text"
              value={refreshUrl}
              onChange={(e) => setRefreshUrl(e.target.value)}
              placeholder="Paste fresh http(s):// URL…"
              className="glass-input w-full rounded-xl px-3 py-1.5 text-[12px]"
            />
            <button onClick={submitRefresh} className="pill-primary w-full justify-center py-1.5 text-[12px] cursor-pointer">
              Refresh &amp; Resume
            </button>
          </div>
        )}

        {/* Source & Destination */}
        <div className="space-y-3">
          <div>
            <div className="mb-1 flex items-center justify-between text-[11px]" style={{ color: "var(--text-muted)" }}>
              <span>Source</span>
              <button
                onClick={copyUrl}
                className="flex items-center gap-1 transition-colors hover:text-[var(--text)] cursor-pointer"
              >
                {copied ? <Check size={11} /> : <Copy size={11} />}
                <span>{copied ? "Copied" : "Copy"}</span>
              </button>
            </div>
            <div
              className="selectable break-all rounded-xl border px-3 py-2 text-[11px]"
              style={{
                background: "var(--glass-subtle-bg)",
                borderColor: "var(--glass-border)",
                color: "var(--text-secondary)",
              }}
            >
              {task.url}
            </div>
          </div>

          <div>
            <div className="mb-1 text-[11px]" style={{ color: "var(--text-muted)" }}>
              Destination
            </div>
            <div
              className="selectable break-all rounded-xl border px-3 py-2 text-[11px]"
              style={{
                background: "var(--glass-subtle-bg)",
                borderColor: "var(--glass-border)",
                color: "var(--text-secondary)",
              }}
            >
              {task.save_path}
            </div>
            <div className="mt-2 flex gap-2">
              {isCompleted && (
                <button
                  onClick={() => api.openFile(task.save_path).catch((e) => onNotify(String(e), "err"))}
                  className="pill-glass flex-1 gap-1.5 py-1.5 text-[11.5px] font-medium cursor-pointer"
                >
                  <ExternalLink size={12} />
                  Open
                </button>
              )}
              <button
                onClick={() => api.revealInFolder(task.save_path).catch((e) => onNotify(String(e), "err"))}
                className="pill-glass flex-1 gap-1.5 py-1.5 text-[11.5px] font-medium cursor-pointer"
              >
                <FolderOpen size={12} />
                Reveal
              </button>
            </div>
          </div>
        </div>

        {/* Speed Limit */}
        <div>
          <label className="mb-1 block text-[11px]" style={{ color: "var(--text-muted)" }}>
            Speed limit
          </label>
          <select
            value={task.speed_limit || 0}
            onChange={(e) =>
              api
                .setTaskSpeedLimit(task.id, Number(e.target.value))
                .catch((err) => onNotify(String(err), "err"))
            }
            className="glass-input w-full rounded-xl px-3 py-1.5 text-[12px] cursor-pointer"
          >
            {SPEED_PRESETS.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
        </div>

        {/* Checksum Verifier */}
        <div className="border-t pt-4" style={{ borderColor: "var(--glass-border)" }}>
          <div className="mb-2 flex items-center gap-1.5 text-[11px] font-medium" style={{ color: "var(--text-secondary)" }}>
            <ShieldCheck size={13} style={{ color: "var(--text-muted)" }} />
            <span>Checksum verification</span>
          </div>
          <div className="flex gap-1.5">
            <input
              type="text"
              value={hashInput}
              onChange={(e) => setHashInput(e.target.value)}
              placeholder="SHA-256 or MD5…"
              className="glass-input min-w-0 flex-1 rounded-full px-3 py-1.5 text-[11.5px]"
            />
            <button
              onClick={runHash}
              disabled={hashing || !isCompleted}
              className="pill-glass shrink-0 px-3.5 py-1.5 text-[11.5px] font-medium disabled:opacity-40 cursor-pointer"
            >
              {hashing ? "…" : "Verify"}
            </button>
          </div>
          {hashResult && (
            <div
              className="selectable mt-2 break-all rounded-xl border px-3 py-2 text-[10.5px] font-mono"
              style={{
                background:
                  hashResult.matched === true
                    ? "rgba(110, 231, 183, 0.1)"
                    : hashResult.matched === false
                      ? "var(--danger-soft)"
                      : "var(--glass-subtle-bg)",
                borderColor: "var(--glass-border)",
                color:
                  hashResult.matched === true
                    ? "var(--ok)"
                    : hashResult.matched === false
                      ? "var(--danger)"
                      : "var(--text-secondary)",
              }}
            >
              {hashResult.matched === true
                ? `Match (${hashResult.algorithm.toUpperCase()}): `
                : hashResult.matched === false
                  ? `Mismatch (${hashResult.algorithm.toUpperCase()}): `
                  : `${hashResult.algorithm.toUpperCase()}: `}
              {hashResult.digest}
            </div>
          )}
        </div>
      </div>
    </GlassSurface>
  );
}
