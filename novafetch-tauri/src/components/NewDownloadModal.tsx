import { useEffect, useState } from "react";
import { ArrowUpRight, FolderOpen, Magnet, Search, X } from "lucide-react";
import type { QueueConfig, TorrentProbeInfo, VideoProbeInfo } from "../types";
import { api } from "../api";
import { detectSourceKind, formatBytes } from "../format";
import { GlassSurface } from "./GlassSurface";

interface NewDownloadModalProps {
  open: boolean;
  initialUrl?: string;
  defaultFolder: string;
  defaultConnections: number;
  queues: QueueConfig[];
  onClose: () => void;
  onCreated: (taskId: string) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function NewDownloadModal({
  open,
  initialUrl = "",
  defaultFolder,
  defaultConnections,
  queues,
  onClose,
  onCreated,
  onNotify,
}: NewDownloadModalProps) {
  const [url, setUrl] = useState(initialUrl);
  const [filename, setFilename] = useState("");
  const [folder, setFolder] = useState(defaultFolder);
  const [connections, setConnections] = useState(defaultConnections || 4);
  const [queueName, setQueueName] = useState(queues[0]?.name || "Main Queue");
  const [formatId, setFormatId] = useState("");
  const [probing, setProbing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [videoInfo, setVideoInfo] = useState<VideoProbeInfo | null>(null);
  const [torrentInfo, setTorrentInfo] = useState<TorrentProbeInfo | null>(null);
  const [probeError, setProbeError] = useState("");

  useEffect(() => {
    if (open) {
      setUrl(initialUrl);
      setFilename("");
      setFolder(defaultFolder);
      setConnections(defaultConnections || 4);
      setQueueName(queues[0]?.name || "Main Queue");
      setFormatId("");
      setVideoInfo(null);
      setTorrentInfo(null);
      setProbeError("");
    }
  }, [open, initialUrl, defaultFolder, defaultConnections, queues]);

  if (!open) return null;

  const kind = detectSourceKind(url);

  const handleInspect = async () => {
    if (kind === "invalid") {
      setProbeError("Enter a valid http(s):// URL, magnet:? link, or .torrent file.");
      return;
    }
    setProbing(true);
    setProbeError("");
    setVideoInfo(null);
    setTorrentInfo(null);
    try {
      if (kind === "torrent") {
        const info = await api.probeTorrent(url.trim());
        setTorrentInfo(info);
        if (!filename && info.name) setFilename(info.name);
      } else if (kind === "video") {
        const info = await api.probeVideo(url.trim());
        setVideoInfo(info);
        if (!filename && info.title) setFilename(`${info.title}.mp4`);
        if (info.error) setProbeError(info.error);
      } else {
        const clean = url.trim().split("?")[0];
        const parts = clean.split("/");
        const guess = parts[parts.length - 1];
        if (!filename && guess) setFilename(decodeURIComponent(guess));
      }
    } catch (e) {
      setProbeError(String(e));
    } finally {
      setProbing(false);
    }
  };

  const pickTorrent = async () => {
    const picked = await api.pickTorrentFile();
    if (picked) {
      setUrl(picked);
      setProbeError("");
    }
  };

  const pickFolder = async () => {
    const picked = await api.pickFolder(folder);
    if (picked) setFolder(picked);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (kind === "invalid") {
      setProbeError("Enter a valid http(s):// URL, magnet:? link, or .torrent file.");
      return;
    }
    setSubmitting(true);
    try {
      const id = await api.enqueue({
        url: url.trim(),
        filename: filename.trim() || undefined,
        save_folder: folder.trim() || undefined,
        connections,
        format_id: formatId || undefined,
        queue_name: queueName,
      });
      onCreated(id);
      onClose();
    } catch (err) {
      onNotify(String(err), "err");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="backdrop-enter fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-[6px]"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <form onSubmit={handleSubmit}>
        <GlassSurface variant="modal" className="modal-enter w-[540px] rounded-[24px]">
          <div
            className="flex items-center justify-between border-b px-6 py-4"
            style={{ borderColor: "var(--glass-border)" }}
          >
            <div className="flex items-center gap-2.5">
              <h2 className="text-[16px] font-light tracking-tight" style={{ color: "var(--text)" }}>
                New <span className="font-editorial">Download</span>
              </h2>
              {url.trim() && kind !== "invalid" && (
                <span
                  className="rounded-full border px-2 py-0.5 text-[9.5px] font-medium uppercase tracking-[0.08em]"
                  style={{
                    background: "var(--glass-active-bg)",
                    borderColor: "var(--glass-border-bright)",
                    color: "var(--text)",
                  }}
                >
                  {kind}
                </span>
              )}
            </div>
            <button type="button" onClick={onClose} className="pill-glass h-7 w-7 cursor-pointer">
              <X size={13.5} />
            </button>
          </div>

          <div className="space-y-4 px-6 py-5">
            <div>
              <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                URL, magnet link, or .torrent path
              </label>
              <div className="flex gap-2">
                <input
                  autoFocus
                  type="text"
                  value={url}
                  onChange={(e) => {
                    setUrl(e.target.value);
                    setProbeError("");
                  }}
                  placeholder="https://… or magnet:?xt=urn:btih:…"
                  className="glass-input min-w-0 flex-1 rounded-full px-4 py-2 text-[12.5px]"
                />
                <button
                  type="button"
                  onClick={pickTorrent}
                  title="Choose .torrent file"
                  className="pill-glass h-[38px] w-[38px] shrink-0 cursor-pointer"
                >
                  <Magnet size={14} />
                </button>
                <button
                  type="button"
                  onClick={handleInspect}
                  disabled={probing || kind === "invalid"}
                  className="pill-glass shrink-0 gap-1.5 px-3.5 py-2 text-[12px] font-medium disabled:opacity-40 cursor-pointer"
                >
                  <Search size={13} />
                  {probing ? "…" : "Inspect"}
                </button>
              </div>
            </div>

            {(videoInfo || torrentInfo || probeError) && (
              <div
                className="rounded-2xl border px-3.5 py-2.5 text-[11.5px]"
                style={{
                  background: probeError ? "var(--danger-soft)" : "var(--glass-subtle-bg)",
                  borderColor: probeError ? "rgba(244,63,94,0.28)" : "var(--glass-border)",
                  color: probeError ? "var(--danger)" : "var(--text-secondary)",
                }}
              >
                {probeError ? (
                  probeError
                ) : torrentInfo ? (
                  <span>
                    {torrentInfo.name} ·{" "}
                    {torrentInfo.total_size > 0
                      ? formatBytes(torrentInfo.total_size)
                      : "Metadata via peers"}{" "}
                    · {torrentInfo.trackers} tracker(s)
                  </span>
                ) : videoInfo ? (
                  <span>
                    {videoInfo.title} · {videoInfo.formats.length} format(s) ready
                  </span>
                ) : null}
              </div>
            )}

            <div className="grid grid-cols-5 gap-3">
              <div className={videoInfo && videoInfo.formats.length > 0 ? "col-span-3" : "col-span-5"}>
                <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                  Filename (optional)
                </label>
                <input
                  type="text"
                  value={filename}
                  onChange={(e) => setFilename(e.target.value)}
                  placeholder="Auto-detected"
                  className="glass-input w-full rounded-full px-4 py-2 text-[12.5px]"
                />
              </div>

              {videoInfo && videoInfo.formats.length > 0 && (
                <div className="col-span-2">
                  <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                    Quality
                  </label>
                  <select
                    value={formatId}
                    onChange={(e) => setFormatId(e.target.value)}
                    className="glass-input w-full rounded-full px-3.5 py-2 text-[12px] cursor-pointer"
                  >
                    <option value="">Best (auto)</option>
                    {videoInfo.formats.map((f) => (
                      <option key={f.format_id} value={f.format_id}>
                        {f.label}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>

            <div>
              <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                Destination
              </label>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={folder}
                  onChange={(e) => setFolder(e.target.value)}
                  className="glass-input min-w-0 flex-1 rounded-full px-4 py-2 text-[12px]"
                />
                <button
                  type="button"
                  onClick={pickFolder}
                  className="pill-glass shrink-0 gap-1.5 px-3.5 py-2 text-[12px] cursor-pointer"
                >
                  <FolderOpen size={13} />
                  Browse
                </button>
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                  Connections
                </label>
                <div
                  className="flex rounded-full border p-0.5"
                  style={{
                    background: "var(--glass-subtle-bg)",
                    borderColor: "var(--glass-border)",
                  }}
                >
                  {[1, 4, 8, 16].map((n) => (
                    <button
                      key={n}
                      type="button"
                      onClick={() => setConnections(n)}
                      className="flex-1 rounded-full py-1 text-[12px] tabular transition-all cursor-pointer"
                      style={{
                        background: connections === n ? "var(--glass-active-bg)" : "transparent",
                        color: connections === n ? "var(--text)" : "var(--text-muted)",
                        boxShadow:
                          connections === n ? "inset 0 1px 0 rgba(255,255,255,0.22)" : "none",
                        fontWeight: connections === n ? 600 : 400,
                      }}
                    >
                      {n}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                  Queue
                </label>
                <select
                  value={queueName}
                  onChange={(e) => setQueueName(e.target.value)}
                  className="glass-input w-full rounded-full px-3.5 py-[7px] text-[12px] cursor-pointer"
                >
                  {queues.map((q) => (
                    <option key={q.name} value={q.name}>
                      {q.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </div>

          <div
            className="flex items-center justify-end gap-2.5 border-t px-6 py-3.5"
            style={{ borderColor: "var(--glass-border)" }}
          >
            <button type="button" onClick={onClose} className="pill-glass px-4 py-1.5 text-[12px] cursor-pointer">
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || kind === "invalid"}
              className="pill-primary py-1.5 pr-1.5 pl-4 text-[12px] disabled:opacity-45 cursor-pointer"
            >
              <span>{submitting ? "Adding…" : "Start Download"}</span>
              <span className="pill-primary-chip">
                <ArrowUpRight size={12} strokeWidth={2.2} />
              </span>
            </button>
          </div>
        </GlassSurface>
      </form>
    </div>
  );
}
