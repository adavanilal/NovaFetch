import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowUpRight,
  Pause,
  Play,
  Plus,
  Search,
  Trash2,
} from "lucide-react";
import { api } from "./api";
import { formatSpeed } from "./format";
import type {
  AppSettings,
  CategoryFilter,
  DownloadsSnapshot,
  StatusFilter,
} from "./types";
import { Sidebar } from "./components/Sidebar";
import { DownloadRow } from "./components/DownloadRow";
import { InspectorDrawer } from "./components/InspectorDrawer";
import { NewDownloadModal } from "./components/NewDownloadModal";
import { QueuesModal } from "./components/QueuesModal";
import { SettingsModal } from "./components/SettingsModal";
import { IncomingToast } from "./components/IncomingToast";
import { GlassSurface } from "./components/GlassSurface";
import { OrbitalRadar } from "./components/OrbitalRadar";

const EMPTY_SNAPSHOT: DownloadsSnapshot = {
  tasks: [],
  stats: {
    active: 0,
    queued: 0,
    completed: 0,
    paused: 0,
    failed: 0,
    total_speed: 0,
    total_tasks: 0,
  },
  queues: [],
  bridge: { online: false, host: "127.0.0.1", port: 7878 },
};

const DEFAULT_SETTINGS: AppSettings = {
  downloads_folder: "",
  default_connections: 4,
  global_speed_limit: 0,
  clipboard_monitor: false,
  theme: "dark",
  extension_ids: [],
};

export function App() {
  const [snapshot, setSnapshot] = useState<DownloadsSnapshot>(EMPTY_SNAPSHOT);
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_SETTINGS);
  const [version, setVersion] = useState("2.0.0");

  const [statusFilter, setStatusFilter] = useState<StatusFilter>("All");
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>("All");
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const [newOpen, setNewOpen] = useState(false);
  const [newInitialUrl, setNewInitialUrl] = useState("");
  const [queuesOpen, setQueuesOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [incomingId, setIncomingId] = useState<string | null>(null);
  const [toast, setToast] = useState<{ msg: string; tone: "ok" | "err" } | null>(null);

  const stageRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  const notify = (msg: string, tone: "ok" | "err" = "ok") => {
    setToast({ msg, tone });
    window.setTimeout(() => {
      setToast((cur) => (cur?.msg === msg ? null : cur));
    }, 3000);
  };

  useEffect(() => {
    document.documentElement.classList.toggle("dark", settings.theme === "dark");
  }, [settings.theme]);

  useEffect(() => {
    api.getSnapshot().then(setSnapshot).catch(() => {});
    api.getSettings().then(setSettings).catch(() => {});
    api.getAppVersion().then(setVersion).catch(() => {});

    const unlisteners: (() => void)[] = [];
    api.onSnapshot(setSnapshot).then((fn) => unlisteners.push(fn));
    api.onIncoming((tid) => setIncomingId(tid)).then((fn) => unlisteners.push(fn));
    api
      .onClipboardUrl((url) => {
        setNewInitialUrl(url);
        setNewOpen(true);
      })
      .then((fn) => unlisteners.push(fn));

    return () => {
      unlisteners.forEach((fn) => fn());
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && (e.key === "k" || e.key === "f" || e.key === "K" || e.key === "F")) {
        e.preventDefault();
        searchRef.current?.focus();
      } else if (mod && (e.key === "n" || e.key === "N")) {
        e.preventDefault();
        setNewInitialUrl("");
        setNewOpen(true);
      } else if (e.key === "Escape") {
        if (newOpen) setNewOpen(false);
        else if (queuesOpen) setQueuesOpen(false);
        else if (settingsOpen) setSettingsOpen(false);
        else if (selectedId) setSelectedId(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [newOpen, queuesOpen, settingsOpen, selectedId]);

  const categoryCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const t of snapshot.tasks) {
      counts[t.category] = (counts[t.category] || 0) + 1;
    }
    return counts;
  }, [snapshot.tasks]);

  const filteredTasks = useMemo(() => {
    const q = search.trim().toLowerCase();
    return snapshot.tasks.filter((t) => {
      if (categoryFilter !== "All" && t.category !== categoryFilter) return false;
      if (statusFilter !== "All") {
        if (statusFilter === "error") {
          if (t.status !== "error" && t.status !== "expired" && t.status !== "cancelled") return false;
        } else if (t.status !== statusFilter) {
          return false;
        }
      }
      if (q) {
        const hay = `${t.title} ${t.filename} ${t.url}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [snapshot.tasks, categoryFilter, statusFilter, search]);

  const selectedTask = useMemo(
    () => snapshot.tasks.find((t) => t.id === selectedId) || null,
    [snapshot.tasks, selectedId]
  );

  const incomingTask = useMemo(
    () => snapshot.tasks.find((t) => t.id === incomingId) || null,
    [snapshot.tasks, incomingId]
  );

  const viewTitle =
    categoryFilter !== "All"
      ? categoryFilter === "Music"
        ? "Audio"
        : categoryFilter === "Compressed"
          ? "Archives"
          : categoryFilter === "Program"
            ? "Apps"
            : categoryFilter
      : statusFilter === "All"
        ? "Downloads"
        : statusFilter === "downloading"
          ? "Active"
          : statusFilter === "error"
            ? "Attention"
            : statusFilter.charAt(0).toUpperCase() + statusFilter.slice(1);

  const toggleTheme = async () => {
    const nextTheme = settings.theme === "dark" ? "light" : "dark";
    setSettings((s) => ({ ...s, theme: nextTheme }));
    try {
      const updated = await api.updateSettings({ theme: nextTheme });
      setSettings(updated);
    } catch {}
  };

  const handleStagePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!stageRef.current) return;
    const x = `${e.clientX}px`;
    const y = `${e.clientY}px`;
    stageRef.current.style.setProperty("--stage-x", x);
    stageRef.current.style.setProperty("--stage-y", y);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    const text = e.dataTransfer.getData("text/uri-list") || e.dataTransfer.getData("text/plain");
    if (text && (text.startsWith("http") || text.startsWith("magnet:"))) {
      setNewInitialUrl(text.trim().split(/\s+/)[0]);
      setNewOpen(true);
    }
  };

  return (
    <div
      ref={stageRef}
      onPointerMove={handleStagePointerMove}
      onDragOver={(e) => e.preventDefault()}
      onDrop={handleDrop}
      className="liquid-stage flex h-full w-full gap-3 p-3"
    >
      {/* Atmospheric Liquid Glass Backdrop */}
      <div className="liquid-orb liquid-orb-1" />
      <div className="liquid-orb liquid-orb-2" />
      <div className="liquid-orb liquid-orb-3" />
      <div className="liquid-grid" />
      <div className="liquid-cursor-glow" />

      {/* Floating Left Smoked-Glass Rail */}
      <div className="relative z-10 h-full">
        <Sidebar
          statusFilter={statusFilter}
          categoryFilter={categoryFilter}
          stats={snapshot.stats}
          bridge={snapshot.bridge}
          theme={settings.theme}
          categoryCounts={categoryCounts}
          version={version}
          onStatusChange={setStatusFilter}
          onCategoryChange={setCategoryFilter}
          onOpenQueues={() => setQueuesOpen(true)}
          onOpenSettings={() => setSettingsOpen(true)}
          onToggleTheme={toggleTheme}
        />
      </div>

      {/* Main Floating Workspace */}
      <div className="relative z-10 flex min-w-0 flex-1 flex-col gap-3">
        {/* Top Floating Glass Bar */}
        <GlassSurface
          className="flex h-[54px] shrink-0 items-center justify-between gap-4 rounded-full px-4"
          interactive
        >
          <div className="flex items-center gap-3 pl-1">
            <h1
              className="text-[15px] font-light tracking-tight"
              style={{ color: "var(--text)" }}
            >
              {viewTitle}
            </h1>
            {snapshot.stats.active > 0 && (
              <span
                className="flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium tabular"
                style={{
                  background: "var(--glass-subtle-bg)",
                  borderColor: "var(--glass-border)",
                  color: "var(--ok)",
                }}
              >
                <span
                  className="h-1.5 w-1.5 rounded-full"
                  style={{ backgroundColor: "var(--ok)", boxShadow: "0 0 8px var(--ok-glow)" }}
                />
                {formatSpeed(snapshot.stats.total_speed)}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {/* Glass Search Pill */}
            <div className="relative">
              <Search
                size={12.5}
                strokeWidth={1.75}
                className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2"
                style={{ color: "var(--text-muted)" }}
              />
              <input
                ref={searchRef}
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search… (Ctrl+K)"
                className="glass-input h-8 w-[190px] rounded-full pr-3 pl-8 text-[12px] transition-[width] focus:w-[240px]"
              />
            </div>

            <button
              onClick={() => api.resumeAll().catch(() => {})}
              title="Resume all paused"
              className="pill-glass h-8 w-8 cursor-pointer"
            >
              <Play size={12.5} strokeWidth={1.75} />
            </button>

            <button
              onClick={() => api.pauseAll().catch(() => {})}
              title="Pause all active"
              className="pill-glass h-8 w-8 cursor-pointer"
            >
              <Pause size={12.5} strokeWidth={1.75} />
            </button>

            {snapshot.stats.completed > 0 && (
              <button
                onClick={() => api.clearCompleted().catch(() => {})}
                title="Clear completed"
                className="pill-glass h-8 w-8 cursor-pointer"
              >
                <Trash2 size={12.5} strokeWidth={1.75} />
              </button>
            )}

            {/* Signature AERIUM-style White Liquid Pill CTA */}
            <button
              onClick={() => {
                setNewInitialUrl("");
                setNewOpen(true);
              }}
              className="pill-primary h-8 py-1 pr-1 pl-3.5 text-[12px] cursor-pointer"
            >
              <span>New Download</span>
              <span className="pill-primary-chip">
                <Plus size={12} strokeWidth={2.5} />
              </span>
            </button>
          </div>
        </GlassSurface>

        {/* Body Split: List + Slide-over Glass Inspector */}
        <div className="flex min-h-0 flex-1 gap-3 overflow-hidden">
          <div className="min-w-0 flex-1 flex flex-col gap-3 overflow-y-auto pr-0.5">
            {snapshot.tasks.length > 0 && (
              <div
                className="grid grid-cols-4 divide-x rounded-[18px] border px-2 py-2.5 backdrop-blur-md"
                style={{
                  background: "var(--glass-subtle-bg)",
                  borderColor: "var(--glass-border)",
                }}
              >
                {[
                  { val: formatSpeed(snapshot.stats.total_speed), lbl: "Throughput" },
                  { val: String(snapshot.stats.active), lbl: "Active" },
                  { val: String(snapshot.stats.completed), lbl: "Completed" },
                  { val: String(snapshot.stats.total_tasks), lbl: "Total" },
                ].map((m, i) => (
                  <div
                    key={m.lbl}
                    className="px-4"
                    style={{ borderColor: i > 0 ? "var(--glass-border)" : "transparent" }}
                  >
                    <div className="font-display text-[20px] tabular leading-tight" style={{ color: "var(--text)" }}>
                      {m.val}
                    </div>
                    <div
                      className="mt-0.5 text-[10px] uppercase tracking-[0.11em]"
                      style={{ color: "var(--text-muted)" }}
                    >
                      {m.lbl}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {filteredTasks.length === 0 ? (
              <GlassSurface
                interactive
                className="flex flex-1 flex-col items-center justify-center rounded-[22px] px-8 py-12 text-center"
              >
                <OrbitalRadar active={false} segments={[]} size={172} />
                <h2
                  className="mt-6 text-[24px] font-light tracking-tight"
                  style={{ color: "var(--text)" }}
                >
                  {search ? (
                    "No matching results"
                  ) : (
                    <>
                      Quietly Faster <span className="font-editorial">Beneath the Surface</span>
                    </>
                  )}
                </h2>
                <p
                  className="mt-2 max-w-[340px] text-[12px] leading-relaxed"
                  style={{ color: "var(--text-muted)" }}
                >
                  {search
                    ? "Try a different keyword or clear the active filter."
                    : "Drop any URL or magnet link anywhere on this surface, press Ctrl+N, or capture streams straight from Chrome and Edge."}
                </p>
                {!search && (
                  <button
                    onClick={() => {
                      setNewInitialUrl("");
                      setNewOpen(true);
                    }}
                    className="pill-primary mt-6 py-2 pr-2 pl-5 text-[12.5px] cursor-pointer"
                  >
                    <span>Add your first download</span>
                    <span className="pill-primary-chip">
                      <ArrowUpRight size={12.5} strokeWidth={2.3} />
                    </span>
                  </button>
                )}
              </GlassSurface>
            ) : (
              <div className="space-y-2 pb-1">
                {filteredTasks.map((task) => (
                  <DownloadRow
                    key={task.id}
                    task={task}
                    selected={task.id === selectedId}
                    onSelect={() => setSelectedId(task.id === selectedId ? null : task.id)}
                    onPause={() => api.pause(task.id).catch((e) => notify(String(e), "err"))}
                    onResume={() => api.resume(task.id).catch((e) => notify(String(e), "err"))}
                    onOpen={() => api.openFile(task.save_path).catch((e) => notify(String(e), "err"))}
                    onReveal={() => api.revealInFolder(task.save_path).catch((e) => notify(String(e), "err"))}
                    onRemove={() => {
                      if (selectedId === task.id) setSelectedId(null);
                      if (incomingId === task.id) setIncomingId(null);
                      api.remove(task.id, false).catch((e) => notify(String(e), "err"));
                    }}
                  />
                ))}
              </div>
            )}
          </div>

          <InspectorDrawer
            task={selectedTask}
            onClose={() => setSelectedId(null)}
            onNotify={notify}
          />
        </div>

        {/* Slim Floating Status Pill */}
        <div
          className="flex h-[28px] shrink-0 items-center justify-between rounded-full border px-4 text-[10.5px] tabular backdrop-blur-md"
          style={{
            background: "var(--glass-subtle-bg)",
            borderColor: "var(--glass-border)",
            color: "var(--text-muted)",
          }}
        >
          <span>
            {snapshot.stats.active} active · {snapshot.stats.queued} queued · {snapshot.stats.completed} completed
          </span>
          <span>
            {settings.global_speed_limit > 0
              ? `Limit ${formatSpeed(settings.global_speed_limit)}`
              : "Unlimited speed"}
          </span>
        </div>
      </div>

      {/* Incoming Background Download Glass Toast */}
      {incomingTask && (
        <IncomingToast
          task={incomingTask}
          onDismiss={() => setIncomingId(null)}
          onInspect={() => {
            setSelectedId(incomingTask.id);
            setIncomingId(null);
          }}
          onPause={() => api.pause(incomingTask.id).catch(() => {})}
          onCancel={() => {
            api.remove(incomingTask.id, false).catch(() => {});
            setIncomingId(null);
          }}
          onOpenFolder={() => api.revealInFolder(incomingTask.save_path).catch(() => {})}
        />
      )}

      {/* Glass Modals */}
      <NewDownloadModal
        open={newOpen}
        initialUrl={newInitialUrl}
        defaultFolder={settings.downloads_folder}
        defaultConnections={settings.default_connections}
        queues={snapshot.queues}
        onClose={() => setNewOpen(false)}
        onCreated={(id) => {
          setSelectedId(id);
          notify("Download queued", "ok");
        }}
        onNotify={notify}
      />

      <QueuesModal
        open={queuesOpen}
        queues={snapshot.queues}
        onClose={() => setQueuesOpen(false)}
        onNotify={notify}
      />

      <SettingsModal
        open={settingsOpen}
        settings={settings}
        onClose={() => setSettingsOpen(false)}
        onSaved={setSettings}
        onNotify={notify}
      />

      {toast && (
        <GlassSurface
          variant="modal"
          interactive={false}
          className="modal-enter fixed bottom-12 left-1/2 z-[60] -translate-x-1/2 rounded-full px-4 py-1.5 text-[12px] font-medium"
          style={{
            color: toast.tone === "err" ? "var(--danger)" : "var(--text)",
            borderColor: toast.tone === "err" ? "rgba(244,63,94,0.4)" : undefined,
          }}
        >
          {toast.msg}
        </GlassSurface>
      )}
    </div>
  );
}
export default App;
