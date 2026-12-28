import { useEffect, useState } from "react";
import { Check, FolderOpen, Magnet, X } from "lucide-react";
import type { AppSettings, SidecarStatus } from "../types";
import { api } from "../api";
import { SPEED_PRESETS } from "../format";
import { GlassSurface } from "./GlassSurface";

interface SettingsModalProps {
  open: boolean;
  settings: AppSettings;
  onClose: () => void;
  onSaved: (next: AppSettings) => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function SettingsModal({
  open,
  settings,
  onClose,
  onSaved,
  onNotify,
}: SettingsModalProps) {
  const [draft, setDraft] = useState<AppSettings>(settings);
  const [extId, setExtId] = useState("");
  const [sidecars, setSidecars] = useState<SidecarStatus | null>(null);

  useEffect(() => {
    if (open) {
      setDraft(settings);
      setExtId("");
      api.getSidecarStatus().then(setSidecars).catch(() => setSidecars(null));
    }
  }, [open, settings]);

  if (!open) return null;

  const pickFolder = async () => {
    const picked = await api.pickFolder(draft.downloads_folder);
    if (picked) setDraft((d) => ({ ...d, downloads_folder: picked }));
  };

  const pairExtension = async () => {
    const cleaned = extId.trim().toLowerCase();
    if (!/^[a-p]{32}$/.test(cleaned)) {
      onNotify("Extension ID must be 32 lowercase characters (a–p)", "err");
      return;
    }
    try {
      const ids = await api.registerExtensionId(cleaned);
      setDraft((d) => ({ ...d, extension_ids: ids }));
      setExtId("");
      onNotify("Browser extension paired successfully", "ok");
    } catch (e) {
      onNotify(String(e), "err");
    }
  };

  const registerMagnet = async () => {
    try {
      await api.registerMagnetHandler();
      onNotify("Registered NovaFetch as magnet: handler", "ok");
    } catch (e) {
      onNotify(String(e), "err");
    }
  };

  const save = async () => {
    try {
      const updated = await api.updateSettings(draft);
      onSaved(updated);
      onNotify("Settings updated", "ok");
      onClose();
    } catch (e) {
      onNotify(String(e), "err");
    }
  };

  return (
    <div
      className="backdrop-enter fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-[6px]"
      onMouseDown={(e) => e.target === e.currentTarget && onClose()}
    >
      <GlassSurface variant="modal" className="modal-enter w-[520px] max-h-[86vh] overflow-y-auto rounded-[24px]">
        <div
          className="flex items-center justify-between border-b px-6 py-4"
          style={{ borderColor: "var(--glass-border)" }}
        >
          <h2 className="text-[16px] font-light tracking-tight" style={{ color: "var(--text)" }}>
            Preferences &amp; <span className="font-editorial">System</span>
          </h2>
          <button onClick={onClose} className="pill-glass h-7 w-7 cursor-pointer">
            <X size={13.5} />
          </button>
        </div>

        <div className="space-y-4 px-6 py-5">
          <div>
            <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
              Default download folder
            </label>
            <div className="flex gap-2">
              <input
                type="text"
                value={draft.downloads_folder}
                onChange={(e) => setDraft({ ...draft, downloads_folder: e.target.value })}
                className="glass-input min-w-0 flex-1 rounded-full px-4 py-2 text-[12px]"
              />
              <button onClick={pickFolder} className="pill-glass shrink-0 gap-1.5 px-3.5 py-2 text-[12px] cursor-pointer">
                <FolderOpen size={13} />
                Browse
              </button>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                Global speed limit
              </label>
              <select
                value={draft.global_speed_limit}
                onChange={(e) => setDraft({ ...draft, global_speed_limit: Number(e.target.value) })}
                className="glass-input w-full rounded-full px-3.5 py-2 text-[12px] cursor-pointer"
              >
                {SPEED_PRESETS.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.label}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-1.5 block text-[11px]" style={{ color: "var(--text-muted)" }}>
                Default connections
              </label>
              <select
                value={draft.default_connections}
                onChange={(e) => setDraft({ ...draft, default_connections: Number(e.target.value) })}
                className="glass-input w-full rounded-full px-3.5 py-2 text-[12px] cursor-pointer"
              >
                {[1, 2, 4, 8, 16].map((n) => (
                  <option key={n} value={n}>
                    {n}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <label
            className="flex items-center justify-between rounded-2xl border px-4 py-3 cursor-pointer"
            style={{
              background: "var(--glass-subtle-bg)",
              borderColor: "var(--glass-border)",
            }}
          >
            <div>
              <div className="text-[12.5px] font-medium" style={{ color: "var(--text)" }}>
                Clipboard monitor
              </div>
              <div className="text-[11px]" style={{ color: "var(--text-muted)" }}>
                Prompt automatically when copying a download URL or magnet link
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={draft.clipboard_monitor}
              onClick={() => setDraft((d) => ({ ...d, clipboard_monitor: !d.clipboard_monitor }))}
              className="relative h-6 w-11 rounded-full border transition-colors cursor-pointer"
              style={{
                background: draft.clipboard_monitor ? "var(--pill-solid-bg)" : "var(--glass-subtle-bg)",
                borderColor: "var(--glass-border-bright)",
              }}
            >
              <span
                className="absolute top-0.5 h-4.5 w-4.5 rounded-full transition-transform"
                style={{
                  width: 18,
                  height: 18,
                  left: 2,
                  background: draft.clipboard_monitor ? "var(--pill-solid-text)" : "var(--text-secondary)",
                  transform: draft.clipboard_monitor ? "translateX(20px)" : "translateX(0px)",
                }}
              />
            </button>
          </label>

          <div className="border-t pt-4" style={{ borderColor: "var(--glass-border)" }}>
            <div className="mb-1.5 text-[11px]" style={{ color: "var(--text-muted)" }}>
              Browser extension pairing (Chrome / Edge)
            </div>
            <div className="flex gap-2">
              <input
                type="text"
                value={extId}
                onChange={(e) => setExtId(e.target.value)}
                placeholder="32-char extension ID"
                className="glass-input min-w-0 flex-1 rounded-full px-4 py-2 text-[12px] font-mono"
              />
              <button onClick={pairExtension} className="pill-glass shrink-0 px-4 py-2 text-[12px] font-medium cursor-pointer">
                Pair
              </button>
            </div>
            {draft.extension_ids.length > 0 && (
              <div className="mt-1.5 px-2 text-[10.5px] font-mono truncate" style={{ color: "var(--text-muted)" }}>
                Active: {draft.extension_ids.join(", ")}
              </div>
            )}
          </div>

          <div className="border-t pt-4 space-y-2.5" style={{ borderColor: "var(--glass-border)" }}>
            <div className="flex items-center justify-between">
              <div className="text-[11.5px]" style={{ color: "var(--text-secondary)" }}>
                Magnet protocol handler
              </div>
              <button onClick={registerMagnet} className="pill-glass gap-1.5 px-3 py-1.5 text-[11.5px] cursor-pointer">
                <Magnet size={12} />
                Set as default
              </button>
            </div>

            {sidecars && (
              <div
                className="rounded-2xl border px-4 py-3 text-[11px] space-y-1.5"
                style={{
                  background: "var(--glass-subtle-bg)",
                  borderColor: "var(--glass-border)",
                  color: "var(--text-muted)",
                }}
              >
                <div className="flex items-center justify-between">
                  <span>yt-dlp sidecar</span>
                  <span style={{ color: sidecars.yt_dlp_path ? "var(--ok)" : "var(--warn)" }}>
                    {sidecars.yt_dlp_path ? (
                      <span className="inline-flex items-center gap-1">
                        <Check size={11} />
                        {sidecars.yt_dlp_version || "Detected"}
                      </span>
                    ) : (
                      "Not found"
                    )}
                  </span>
                </div>
                <div className="flex items-center justify-between">
                  <span>ffmpeg sidecar</span>
                  <span style={{ color: sidecars.ffmpeg_path ? "var(--ok)" : "var(--warn)" }}>
                    {sidecars.ffmpeg_path ? (
                      <span className="inline-flex items-center gap-1">
                        <Check size={11} />
                        Detected
                      </span>
                    ) : (
                      "Not found"
                    )}
                  </span>
                </div>
              </div>
            )}
          </div>
        </div>

        <div
          className="flex items-center justify-end gap-2.5 border-t px-6 py-3.5"
          style={{ borderColor: "var(--glass-border)" }}
        >
          <button onClick={onClose} className="pill-glass px-4 py-1.5 text-[12px] cursor-pointer">
            Cancel
          </button>
          <button onClick={save} className="pill-primary px-5 py-1.5 text-[12px] cursor-pointer">
            Save changes
          </button>
        </div>
      </GlassSurface>
    </div>
  );
}
