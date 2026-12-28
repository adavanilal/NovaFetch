export function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = bytes;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return i === 0 ? `${Math.round(val)} B` : `${val.toFixed(val >= 100 ? 0 : 1)} ${units[i]}`;
}

export function formatSpeed(bytesPerSec: number): string {
  if (!bytesPerSec || bytesPerSec <= 0) return "0 KB/s";
  return `${formatBytes(bytesPerSec)}/s`;
}

export function formatEta(seconds: number): string {
  if (!seconds || seconds <= 0 || seconds > 86400 * 7) return "—";
  const total = Math.floor(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

export function getHostFromUrl(url: string): string {
  const low = url.trim().toLowerCase();
  if (low.startsWith("magnet:?")) return "magnet link";
  if (low.endsWith(".torrent") && !low.startsWith("http")) return "local torrent";
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url.slice(0, 32);
  }
}

export function detectSourceKind(url: string): "torrent" | "video" | "http" | "invalid" {
  const s = url.trim();
  const low = s.toLowerCase();
  if (!s) return "invalid";
  if (low.startsWith("magnet:?") && low.includes("xt=urn:btih:")) return "torrent";
  if (low.split("?")[0].split("#")[0].endsWith(".torrent")) {
    if (low.startsWith("http://") || low.startsWith("https://") || low.startsWith("file://") || /^[a-z]:[\\/]/i.test(s)) {
      return "torrent";
    }
  }
  if (!low.startsWith("http://") && !low.startsWith("https://")) return "invalid";
  const videoHosts = [
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "facebook.com",
    "reddit.com",
  ];
  try {
    const host = new URL(s).hostname.toLowerCase();
    if (videoHosts.some((h) => host.includes(h))) return "video";
  } catch {
    return "invalid";
  }
  if (low.includes(".m3u8") || low.includes(".mpd")) return "video";
  return "http";
}

export function basename(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

export function dirname(path: string): string {
  const idx = Math.max(path.lastIndexOf("\\"), path.lastIndexOf("/"));
  return idx > 0 ? path.slice(0, idx) : path;
}

export const SPEED_PRESETS = [
  { label: "Unlimited", value: 0 },
  { label: "512 KB/s", value: 512 * 1024 },
  { label: "1 MB/s", value: 1024 * 1024 },
  { label: "2 MB/s", value: 2 * 1024 * 1024 },
  { label: "5 MB/s", value: 5 * 1024 * 1024 },
  { label: "10 MB/s", value: 10 * 1024 * 1024 },
];
