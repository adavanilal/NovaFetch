import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { open } from "@tauri-apps/plugin-dialog";
import type {
  AppSettings,
  DownloadsSnapshot,
  EnqueueRequest,
  HashResult,
  QueueConfig,
  SidecarStatus,
  TorrentProbeInfo,
  VideoProbeInfo,
} from "./types";

export const api = {
  getSnapshot: () => invoke<DownloadsSnapshot>("get_snapshot"),
  getSettings: () => invoke<AppSettings>("get_settings"),
  updateSettings: (settings: Partial<AppSettings>) =>
    invoke<AppSettings>("update_settings", { patch: settings }),
  getSidecarStatus: () => invoke<SidecarStatus>("get_sidecar_status"),
  getAppVersion: () => invoke<string>("get_app_version"),

  enqueue: (req: EnqueueRequest) => invoke<string>("enqueue_download", { req }),
  pause: (taskId: string) => invoke<void>("pause_download", { taskId }),
  resume: (taskId: string) => invoke<void>("resume_download", { taskId }),
  cancel: (taskId: string) => invoke<void>("cancel_download", { taskId }),
  remove: (taskId: string, deleteFile = false) =>
    invoke<void>("delete_download", { taskId, deleteFile }),
  pauseAll: () => invoke<void>("pause_all"),
  resumeAll: () => invoke<void>("resume_all"),
  clearCompleted: () => invoke<void>("clear_completed"),
  setTaskSpeedLimit: (taskId: string, bytesPerSec: number) =>
    invoke<void>("set_task_speed_limit", { taskId, bytesPerSec }),
  updateDestination: (taskId: string, filename?: string, saveFolder?: string) =>
    invoke<string>("update_task_destination", { taskId, filename, saveFolder }),
  refreshUrl: (taskId: string, newUrl: string) =>
    invoke<string>("refresh_task_url", { taskId, newUrl }),

  configureQueue: (cfg: QueueConfig) => invoke<QueueConfig[]>("configure_queue", { cfg }),
  setQueueActive: (name: string, active: boolean) =>
    invoke<QueueConfig[]>("set_queue_active", { name, active }),

  probeVideo: (url: string) => invoke<VideoProbeInfo>("probe_video", { url }),
  probeTorrent: (source: string) => invoke<TorrentProbeInfo>("probe_torrent", { source }),
  verifyHash: (taskId: string, expected: string) =>
    invoke<HashResult>("verify_task_hash", { taskId, expected }),

  openFile: (path: string) => invoke<void>("open_file", { path }),
  revealInFolder: (path: string) => invoke<void>("reveal_in_folder", { path }),
  openFolder: (path: string) => invoke<void>("open_folder", { path }),

  registerExtensionId: (extensionId: string) =>
    invoke<string[]>("register_extension_id", { extensionId }),
  registerMagnetHandler: () => invoke<boolean>("register_magnet_handler"),

  pickFolder: async (defaultPath?: string): Promise<string | null> => {
    const selected = await open({
      directory: true,
      multiple: false,
      defaultPath,
      title: "Select Download Folder",
    });
    return typeof selected === "string" ? selected : null;
  },

  pickTorrentFile: async (): Promise<string | null> => {
    const selected = await open({
      multiple: false,
      filters: [{ name: "Torrent Files", extensions: ["torrent"] }],
      title: "Select .torrent File",
    });
    return typeof selected === "string" ? selected : null;
  },

  onSnapshot: (cb: (snap: DownloadsSnapshot) => void): Promise<UnlistenFn> =>
    listen<DownloadsSnapshot>("downloads:snapshot", (e) => cb(e.payload)),
  onIncoming: (cb: (taskId: string) => void): Promise<UnlistenFn> =>
    listen<string>("downloads:incoming", (e) => cb(e.payload)),
  onClipboardUrl: (cb: (url: string) => void): Promise<UnlistenFn> =>
    listen<string>("clipboard:url", (e) => cb(e.payload)),
};
