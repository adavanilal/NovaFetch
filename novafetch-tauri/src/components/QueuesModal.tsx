import { useEffect, useState } from "react";
import { Play, Square, X } from "lucide-react";
import type { QueueConfig } from "../types";
import { api } from "../api";
import { GlassSurface } from "./GlassSurface";

interface QueuesModalProps {
  open: boolean;
  queues: QueueConfig[];
  onClose: () => void;
  onNotify: (msg: string, tone?: "ok" | "err") => void;
}

export function QueuesModal({ open, queues, onClose, onNotify }: QueuesModalProps) {
  const [drafts, setDrafts] = useState<QueueConfig[]>([]);

  useEffect(() => {
    if (open) {
      setDrafts(queues.map((q) => ({ ...q })));
    }
  }, [open, queues]);

  if (!open) return null;

  const updateDraft = (name: string, patch: Partial<QueueConfig>) => {
    setDrafts((prev) => prev.map((q) => (q.name === name ? { ...q, ...patch } : q)));
  };

  const toggleActive = async (q: QueueConfig) => {
    try {
      await api.configureQueue(q);
      await api.setQueueActive(q.name, !q.active);
      updateDraft(q.name, { active: !q.active });
    } catch (e) {
      onNotify(String(e), "err");
    }
  };

  const saveAll = async () => {
    try {
      for (const q of drafts) {
        await api.configureQueue(q);
      }
      onNotify("Queue schedule saved", "ok");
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
      <GlassSurface variant="modal" className="modal-enter w-[540px] rounded-[24px]">
        <div
          className="flex items-center justify-between border-b px-6 py-4"
          style={{ borderColor: "var(--glass-border)" }}
        >
          <h2 className="text-[16px] font-light tracking-tight" style={{ color: "var(--text)" }}>
            Queues &amp; <span className="font-editorial">Schedule</span>
          </h2>
          <button onClick={onClose} className="pill-glass h-7 w-7 cursor-pointer">
            <X size={13.5} />
          </button>
        </div>

        <div className="space-y-3 px-6 py-5">
          {drafts.map((q) => (
            <div
              key={q.name}
              className="rounded-2xl border p-4 space-y-3"
              style={{
                background: "var(--glass-subtle-bg)",
                borderColor: "var(--glass-border)",
              }}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span
                    className="inline-block h-1.5 w-1.5 rounded-full"
                    style={{
                      backgroundColor: q.active ? "var(--ok)" : "var(--text-muted)",
                      boxShadow: q.active ? "0 0 8px var(--ok-glow)" : "none",
                    }}
                  />
                  <span className="text-[13px] font-medium" style={{ color: "var(--text)" }}>
                    {q.name}
                  </span>
                </div>
                <button
                  onClick={() => toggleActive(q)}
                  className="pill-glass gap-1.5 px-3 py-1 text-[11px] font-medium cursor-pointer"
                  style={{ color: q.active ? "var(--warn)" : "var(--ok)" }}
                >
                  {q.active ? <Square size={10} /> : <Play size={10} />}
                  {q.active ? "Stop" : "Start"}
                </button>
              </div>

              <div className="grid grid-cols-4 gap-2.5">
                <div>
                  <label className="mb-1 block text-[10px]" style={{ color: "var(--text-muted)" }}>
                    Concurrency
                  </label>
                  <select
                    value={q.max_concurrent}
                    onChange={(e) => updateDraft(q.name, { max_concurrent: Number(e.target.value) })}
                    className="glass-input w-full rounded-xl px-2.5 py-1.5 text-[12px]"
                  >
                    {[1, 2, 3, 4, 5].map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="mb-1 block text-[10px]" style={{ color: "var(--text-muted)" }}>
                    Start (HH:MM)
                  </label>
                  <input
                    type="text"
                    placeholder="02:00"
                    value={q.start_time}
                    onChange={(e) => updateDraft(q.name, { start_time: e.target.value })}
                    className="glass-input w-full rounded-xl px-2.5 py-1.5 text-[12px] tabular"
                  />
                </div>

                <div>
                  <label className="mb-1 block text-[10px]" style={{ color: "var(--text-muted)" }}>
                    Stop (HH:MM)
                  </label>
                  <input
                    type="text"
                    placeholder="06:00"
                    value={q.stop_time}
                    onChange={(e) => updateDraft(q.name, { stop_time: e.target.value })}
                    className="glass-input w-full rounded-xl px-2.5 py-1.5 text-[12px] tabular"
                  />
                </div>

                <div>
                  <label className="mb-1 block text-[10px]" style={{ color: "var(--text-muted)" }}>
                    On complete
                  </label>
                  <select
                    value={q.completion_action}
                    onChange={(e) => updateDraft(q.name, { completion_action: e.target.value })}
                    className="glass-input w-full rounded-xl px-2 py-1.5 text-[11.5px]"
                  >
                    <option value="Do Nothing">Nothing</option>
                    <option value="Exit NovaFetch">Exit app</option>
                    <option value="Sleep PC">Sleep PC</option>
                  </select>
                </div>
              </div>
            </div>
          ))}
        </div>

        <div
          className="flex items-center justify-end gap-2.5 border-t px-6 py-3.5"
          style={{ borderColor: "var(--glass-border)" }}
        >
          <button onClick={onClose} className="pill-glass px-4 py-1.5 text-[12px] cursor-pointer">
            Cancel
          </button>
          <button onClick={saveAll} className="pill-primary px-5 py-1.5 text-[12px] cursor-pointer">
            Save Schedule
          </button>
        </div>
      </GlassSurface>
    </div>
  );
}
