/**
 * NovaFetch Extension — Service Worker (background.js)
 * =====================================================
 * Features:
 *   1. Real-time media sniffing via chrome.webRequest (HLS .m3u8, DASH .mpd, GoogleVideo, MP4, VTT/SRT).
 *   2. Floating in-page video detection & dropdown stream picker (like IDM).
 *   3. Smart passive download interception (Alt/Del bypass, >10 MB threshold toggle, Workspace exclusion).
 *   4. Batch link grabber & expired stream link refresh bridge.
 *   5. Native Messaging bridge dispatch to com.novafetch.host.
 */

const HOST_NAME = "com.novafetch.host";
const PROTO_VER = 2;

// ── In-Memory State ───────────────────────────────────────────────────────────
// tabId -> Map(uniqueKey -> mediaItem)
const tabMediaMap = new Map();
// tabId -> cleanTitle
const tabTitles = new Map();
// Track download IDs we've already intercepted to prevent loops
const handledIds = new Set();
// Hold Alt/Delete bypass timestamp (ms)
let bypassActiveUntil = 0;

const DEFAULT_SETTINGS = {
  autoCapture: true,
  thresholdEnabled: false,
  minSizeMb: 10,
};

async function getSettings() {
  try {
    const res = await chrome.storage.local.get("nfSettings");
    return { ...DEFAULT_SETTINGS, ...(res?.nfSettings || {}) };
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function cleanTitle(raw) {
  if (!raw) return "";
  let t = raw;
  t = t.replace(/^100xDevs\s*(Learner\s*Account)?\s*[-–|:]\s*/i, "");
  t = t.replace(/\s*[-–|:]\s*(YouTube|100xDevs.*)$/i, "");
  t = t.replace(/[\/\\]/g, "-");
  t = t.replace(/[|:]/g, " - ");
  t = t.replace(/[<>"?*\x00-\x1f]/g, "");
  t = t.replace(/\s+/g, " ");
  t = t.replace(/\s*-\s*(-\s*)+/g, " - ");
  t = t.replace(/-{2,}/g, "-").trim();
  return t;
}

const GENERIC_TITLES = new Set([
  "100xdevs learner account",
  "100xdevs",
  "youtube",
  "vimeo",
  "video",
  "media",
  "download",
  "course content",
  "resources",
  "notes",
  "all notes",
]);

function isGenericTitle(str) {
  if (!str) return true;
  const l = str.trim().toLowerCase();
  return l.length < 3 || GENERIC_TITLES.has(l);
}

function getHeader(headers, name) {
  if (!headers) return "";
  const target = name.toLowerCase();
  for (const h of headers) {
    if (h.name && h.name.toLowerCase() === target) {
      return h.value || "";
    }
  }
  return "";
}

function getQueryParam(rawUrl, param) {
  try {
    return new URL(rawUrl).searchParams.get(param) || "";
  } catch {
    return "";
  }
}

function extractQuality(url) {
  const m = url.match(/(2160p|1516p|1440p|1080p|720p|480p|360p|240p|\d{3,4}x\d{3,4})/i);
  return m ? m[1] : "";
}

const ITAG_MAP = {
  "313": "2160p 4K",
  "272": "2160p 4K",
  "271": "1440p HD",
  "308": "1440p HD",
  "400": "1440p HD",
  "137": "1080p HD",
  "248": "1080p HD",
  "399": "1080p HD",
  "136": "720p HD",
  "247": "720p HD",
  "22":  "720p HD",
  "135": "480p",
  "244": "480p",
  "134": "360p",
  "243": "360p",
  "18":  "360p",
  "133": "240p",
  "242": "240p",
  "160": "144p",
  "278": "144p",
};

function classifyMedia(url, headers) {
  const urlLower = url.toLowerCase();

  if (/\.(js|css|html|png|jpg|jpeg|gif|svg|woff2?|json)(\?|$)/i.test(url)) {
    return null;
  }

  // 1. YouTube Subtitles (api/timedtext)
  if (urlLower.includes("/api/timedtext")) {
    const lang = getQueryParam(url, "lang") || "EN";
    const kind = getQueryParam(url, "kind");
    const isAsr = kind === "asr";
    const label = isAsr
      ? `💬 Subtitles (${lang.toUpperCase()} ASR Auto)`
      : `💬 Subtitles (${lang.toUpperCase()})`;
    return {
      type: "subtitle",
      format: "vtt",
      label,
      quality: isAsr ? "TTML (ASR)" : "TTML Subtitles",
      itag: `sub-${lang}-${kind || "std"}`,
    };
  }

  // 2. Generic Subtitles (.vtt, .srt, .ttml)
  if (
    urlLower.includes(".vtt") ||
    urlLower.includes(".srt") ||
    urlLower.includes(".ttml") ||
    urlLower.includes("subtitles")
  ) {
    return {
      type: "subtitle",
      format: "vtt",
      label: "💬 Subtitles (.vtt / .srt)",
      quality: "Subtitles",
      itag: "sub-generic",
    };
  }

  // 3. YouTube Stream (googlevideo.com/videoplayback)
  if (urlLower.includes("googlevideo.com/videoplayback") || urlLower.includes("/videoplayback")) {
    if (url.includes("range=") || url.includes("sq=") || url.includes("rbuf=")) {
      return null;
    }

    const itag = getQueryParam(url, "itag");
    const mime = getQueryParam(url, "mime") || "";
    const isAudio = mime.startsWith("audio/") || ["140", "251", "250", "249"].includes(itag);

    if (isAudio) {
      return {
        type: "audio",
        format: "m4a",
        label: "🎵 Audio Stream (HQ)",
        quality: "Audio",
        itag: itag || "audio",
      };
    }

    const res = ITAG_MAP[itag] || extractQuality(url) || "HD Video";
    const ext = mime.includes("webm") ? "mkv" : "mp4";
    return {
      type: "video",
      format: ext,
      label: `🎬 Video (${res} ${ext.toUpperCase()})`,
      quality: res,
      itag: itag || res,
    };
  }

  // 4. HLS Stream Playlists (.m3u8)
  if (
    urlLower.includes(".m3u8") ||
    urlLower.includes("playlist.m3u8") ||
    urlLower.includes("master.m3u8")
  ) {
    const q = extractQuality(url);
    return {
      type: "video",
      format: "m3u8",
      label: q ? `🎬 Video (${q} HLS Stream)` : "🎬 Video (HLS Stream .m3u8)",
      quality: q || "HLS",
      itag: q || "m3u8",
    };
  }

  // 5. DASH Manifest (.mpd)
  if (urlLower.includes(".mpd") || urlLower.includes("manifest.mpd")) {
    return {
      type: "video",
      format: "mpd",
      label: "🎬 Video (DASH Stream .mpd)",
      quality: "DASH",
      itag: "mpd",
    };
  }

  // 6. Direct Video Files (.mp4, .webm, .mkv)
  if (urlLower.includes(".mp4") || urlLower.includes(".webm") || urlLower.includes(".mkv")) {
    if (urlLower.includes(".ts") || urlLower.includes(".m4s")) {
      return null;
    }
    const q = extractQuality(url);
    return {
      type: "video",
      format: "mp4",
      label: q ? `🎬 Video (${q} MP4)` : "🎬 Video (Direct MP4)",
      quality: q || "MP4",
      itag: q || "mp4",
    };
  }

  const ctype = getHeader(headers, "content-type").toLowerCase();
  if (ctype.includes("application/vnd.apple.mpegurl") || ctype.includes("application/x-mpegurl")) {
    const q = extractQuality(url);
    return {
      type: "video",
      format: "m3u8",
      label: q ? `🎬 Video (${q} HLS)` : "🎬 Video (HLS Stream)",
      quality: q || "HLS",
      itag: q || "m3u8",
    };
  }
  if (ctype.startsWith("video/")) {
    if (urlLower.includes(".ts") || urlLower.includes(".m4s")) return null;
    return {
      type: "video",
      format: "mp4",
      label: "🎬 Video Stream",
      quality: "Video",
      itag: "video-stream",
    };
  }
  if (ctype.includes("text/vtt") || ctype.includes("subrip")) {
    return {
      type: "subtitle",
      format: "vtt",
      label: "💬 Subtitles",
      quality: "Subtitles",
      itag: "vtt",
    };
  }

  return null;
}

// ── WebRequest Media Sniffer Listener ─────────────────────────────────────────

function handleIncomingMediaRequest(details) {
  if (details.tabId < 0) return;
  const url = details.url;

  const classification = classifyMedia(url, details.responseHeaders);
  if (!classification) return;

  if (!tabMediaMap.has(details.tabId)) {
    tabMediaMap.set(details.tabId, new Map());
  }
  const mediaForTab = tabMediaMap.get(details.tabId);

  let streamId = "";
  try {
    const p = new URL(url).pathname.split("/").filter(Boolean);
    if (p.length > 1) streamId = p[0];
  } catch {}
  const key = `${classification.type}_${streamId}_${classification.itag || classification.quality || classification.format}`;
  if (mediaForTab.has(key)) return;

  function storeMedia(titleText, tab) {
    const clean = cleanTitle(titleText);
    const safeTitle = (!clean || isGenericTitle(clean)) ? "Video" : clean;
    const ext = classification.format === "vtt" ? "vtt" : "mp4";
    const qSuffix = classification.quality ? ` [${classification.quality}]` : "";
    const suggestedFilename = `${safeTitle}${qSuffix}.${ext}`;

    const item = {
      id: "media-" + Math.random().toString(36).slice(2, 11),
      url,
      type: classification.type,
      format: classification.format,
      quality: classification.quality,
      label: classification.label,
      itag: classification.itag || "",
      referrer: details.initiator || tab?.url || "",
      suggestedFilename,
      detectedAt: Date.now(),
    };

    mediaForTab.set(key, item);

    const count = mediaForTab.size;
    chrome.action.setBadgeText({ tabId: details.tabId, text: String(count) }).catch(() => {});
    chrome.action.setBadgeBackgroundColor({ tabId: details.tabId, color: "#6366F1" }).catch(() => {});

    const mediaList = Array.from(mediaForTab.values());
    chrome.tabs.sendMessage(details.tabId, {
      action: "media_detected",
      mediaList,
    }).catch(() => {});
  }

  const cachedTitle = tabTitles.get(details.tabId);
  if (cachedTitle && !isGenericTitle(cachedTitle)) {
    chrome.tabs.get(details.tabId, (tab) => {
      if (chrome.runtime.lastError) return;
      storeMedia(cachedTitle, tab);
    });
    return;
  }

  chrome.tabs.sendMessage(details.tabId, { action: "get_page_title" }, (resp) => {
    const hasLastErr = Boolean(chrome.runtime.lastError);
    if (!hasLastErr && resp?.ok && resp.title && !isGenericTitle(resp.title)) {
      const clean = cleanTitle(resp.title);
      tabTitles.set(details.tabId, clean);
      chrome.tabs.get(details.tabId, (tab) => {
        if (chrome.runtime.lastError) return;
        storeMedia(clean, tab);
      });
    } else {
      chrome.tabs.get(details.tabId, (tab) => {
        if (chrome.runtime.lastError) return;
        storeMedia(tab?.title, tab);
      });
    }
  });
}

chrome.webRequest.onHeadersReceived.addListener(
  handleIncomingMediaRequest,
  { urls: ["<all_urls>"] },
  ["responseHeaders", "extraHeaders"]
);

chrome.webRequest.onResponseStarted.addListener(
  handleIncomingMediaRequest,
  { urls: ["<all_urls>"] },
  ["responseHeaders", "extraHeaders"]
);

// ── Clean up on tab close / navigate ──────────────────────────────────────────

chrome.tabs.onRemoved.addListener((tabId) => {
  tabMediaMap.delete(tabId);
  tabTitles.delete(tabId);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.url) {
    tabMediaMap.delete(tabId);
    tabTitles.delete(tabId);
    chrome.action.setBadgeText({ tabId, text: "" }).catch(() => {});
  }
});

// ── Native Messaging Dispatcher ───────────────────────────────────────────────

async function getCookiesForUrl(url, referrer = "") {
  const cookieMap = new Map();
  const targets = [url];
  if (referrer && referrer.startsWith("http")) {
    targets.push(referrer);
  }
  for (const target of targets) {
    try {
      const cookies = await chrome.cookies.getAll({ url: target });
      for (const c of cookies) {
        if (!cookieMap.has(c.name)) {
          cookieMap.set(c.name, c.value);
        }
      }
    } catch {}
  }
  return Array.from(cookieMap.entries())
    .map(([k, v]) => `${k}=${v}`)
    .join("; ");
}

function sendToHost(payload) {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendNativeMessage(HOST_NAME, payload, (response) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
      } else {
        resolve(response);
      }
    });
  });
}

function notify(title, message, isError = false) {
  chrome.notifications.create({
    type: "basic",
    iconUrl: "icons/icon48.png",
    title: `NovaFetch — ${title}`,
    message,
    priority: isError ? 2 : 0,
  });
}

function isOfflineError(errStr) {
  const lower = String(errStr || "").toLowerCase();
  return lower === "daemon_offline" || lower.includes("not running on 127.0.0.1:7878");
}

async function dispatchMediaToNovaFetch(url, referrer, filename, formatId = "") {
  try {
    const cookies = await getCookiesForUrl(url, referrer);
    const payload = {
      version: PROTO_VER,
      action: "enqueue",
      url,
      referrer: referrer || "",
      cookies,
      userAgent: navigator.userAgent,
      suggestedFilename: filename || "",
      formatId: formatId || "",
    };
    const response = await sendToHost(payload);
    if (response?.ok) {
      notify("Download Started", `${filename || url}\nSent to NovaFetch Desktop.`);
      return { ok: true, jobId: response.jobId };
    }
    if (isOfflineError(response?.error)) {
      notify(
        "NovaFetch Desktop Offline",
        "Launch NovaFetch Desktop (127.0.0.1:7878) and try again.",
        true
      );
      return { ok: false, error: "NovaFetch Desktop Offline" };
    }
    notify("Failed to Queue", response?.detail || response?.error || "Error", true);
    return { ok: false, error: response?.error || "Error" };
  } catch (err) {
    notify("Host Connection Failed", err.message, true);
    return { ok: false, error: err.message };
  }
}

async function dispatchBatchToNovaFetch(items, referrer = "") {
  try {
    const enriched = [];
    for (const item of items) {
      if (!item?.url || !item.url.startsWith("http")) continue;
      const cookies = await getCookiesForUrl(item.url, item.referrer || referrer);
      enriched.push({
        url: item.url,
        referrer: item.referrer || referrer || "",
        cookies,
        userAgent: navigator.userAgent,
        suggestedFilename: item.filename || "",
      });
    }
    if (enriched.length === 0) {
      return { ok: false, error: "No valid HTTP/HTTPS URLs selected." };
    }
    const response = await sendToHost({
      version: PROTO_VER,
      action: "enqueue_batch",
      items: enriched,
    });
    if (response?.ok) {
      const cnt = response.count ?? enriched.length;
      notify("Batch Queued", `${cnt} download(s) sent to NovaFetch Desktop.`);
      return { ok: true, count: cnt, jobIds: response.jobIds || [] };
    }
    if (isOfflineError(response?.error)) {
      notify("NovaFetch Desktop Offline", "Launch NovaFetch Desktop and try again.", true);
      return { ok: false, error: "NovaFetch Desktop Offline" };
    }
    return { ok: false, error: response?.detail || response?.error || "Batch enqueue failed" };
  } catch (err) {
    notify("Host Connection Failed", err.message, true);
    return { ok: false, error: err.message };
  }
}

async function dispatchRefreshUrlToNovaFetch(jobId, url, referrer = "", filename = "") {
  try {
    const cookies = await getCookiesForUrl(url, referrer);
    const response = await sendToHost({
      version: PROTO_VER,
      action: "refresh_url",
      jobId: jobId || "",
      url,
      referrer: referrer || "",
      cookies,
      userAgent: navigator.userAgent,
      suggestedFilename: filename || "",
    });
    if (response?.ok) {
      notify("Link Refreshed", "NovaFetch resumed download from saved byte offset.");
      return { ok: true, jobId: response.jobId };
    }
    if (isOfflineError(response?.error)) {
      notify("NovaFetch Desktop Offline", "Launch NovaFetch Desktop and try again.", true);
      return { ok: false, error: "NovaFetch Desktop Offline" };
    }
    return { ok: false, error: response?.detail || response?.error || "Refresh failed" };
  } catch (err) {
    return { ok: false, error: err.message };
  }
}

// ── Passive Download Interception ─────────────────────────────────────────────

const DOWNLOAD_EXTENSIONS = new Set([
  "zip","gz","tar","bz2","7z","rar","xz","zst",
  "exe","msi","dmg","pkg","deb","rpm","apk",
  "mp4","mkv","avi","mov","wmv","flv","webm","m4v","ts",
  "mp3","flac","aac","ogg","wav","m4a",
  "pdf","docx","xlsx","pptx","epub",
  "iso","img","bin","m3u8",
]);

const IGNORED_SCHEMES = ["blob:", "data:", "chrome-extension:", "chrome:", "about:", "javascript:"];
const WORKSPACE_HOSTS = new Set(["docs.google.com", "mail.google.com", "sheets.google.com", "slides.google.com"]);

function shouldIgnoreDownloadUrl(rawUrl) {
  if (!rawUrl) return true;
  const lower = rawUrl.toLowerCase();
  if (IGNORED_SCHEMES.some((s) => lower.startsWith(s))) {
    return true;
  }
  try {
    const parsed = new URL(rawUrl);
    if (!["http:", "https:"].includes(parsed.protocol)) {
      return true;
    }
    if (WORKSPACE_HOSTS.has(parsed.hostname.toLowerCase())) {
      return true;
    }
  } catch {
    return true;
  }
  return false;
}

chrome.downloads.onCreated.addListener(async (item) => {
  if (handledIds.has(item.id)) return;
  if (Date.now() < bypassActiveUntil) return;

  const targetUrl = item.finalUrl || item.url;
  if (shouldIgnoreDownloadUrl(targetUrl)) return;

  const settings = await getSettings();
  if (!settings.autoCapture) return;

  if (settings.thresholdEnabled && item.fileSize > 0) {
    const minBytes = (Number(settings.minSizeMb) || 10) * 1024 * 1024;
    if (item.fileSize < minBytes) return;
  }

  let ext = "";
  try {
    const path = new URL(targetUrl).pathname;
    const dot = path.lastIndexOf(".");
    ext = dot !== -1 ? path.slice(dot + 1).toLowerCase() : "";
  } catch {
    return;
  }

  if (!DOWNLOAD_EXTENSIONS.has(ext)) return;

  handledIds.add(item.id);
  try {
    await chrome.downloads.cancel(item.id);
    await chrome.downloads.erase({ id: item.id });
  } catch {}

  await dispatchMediaToNovaFetch(targetUrl, item.referrer, item.filename);
});

// ── Context Menus (Single Unified Registration) ───────────────────────────────

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "nf_download_link",
      title: "Download link with NovaFetch",
      contexts: ["link"],
    });
    chrome.contextMenus.create({
      id: "nf_download_media",
      title: "Download video/audio with NovaFetch",
      contexts: ["video", "audio"],
    });
    chrome.contextMenus.create({
      id: "nf_download_image",
      title: "Download image with NovaFetch",
      contexts: ["image"],
    });
    chrome.contextMenus.create({
      id: "nf_download_all",
      title: "Download All Links with NovaFetch",
      contexts: ["page"],
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId === "nf_download_all") {
    if (!tab?.id) return;
    chrome.tabs.sendMessage(tab.id, { action: "scan_page_links" }, async (resp) => {
      if (chrome.runtime.lastError || !resp?.ok || !Array.isArray(resp.links) || resp.links.length === 0) {
        notify("Link Grabber", "No downloadable links found on this page.", true);
        return;
      }
      const candidates = resp.links.filter((l) => l.isDownloadable);
      if (candidates.length === 0) {
        notify("Link Grabber", "Open the NovaFetch popup → Page Links to filter all page URLs.");
        return;
      }
      await dispatchBatchToNovaFetch(candidates, tab.url || "");
    });
    return;
  }

  if (!["nf_download_link", "nf_download_media", "nf_download_image"].includes(info.menuItemId)) {
    return;
  }
  const targetUrl = info.srcUrl || info.linkUrl;
  if (!targetUrl) return;
  const referrer = tab?.url || "";
  await dispatchMediaToNovaFetch(targetUrl, referrer);
});

// ── Message Dispatcher (Popup & Content Script) ───────────────────────────────

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.action === "ping_host") {
    chrome.runtime.sendNativeMessage(HOST_NAME, { action: "ping" }, (resp) => {
      if (chrome.runtime.lastError) {
        sendResponse({ ok: false, error: chrome.runtime.lastError.message });
      } else {
        sendResponse(resp);
      }
    });
    return true;
  }

  if (msg.action === "set_bypass_key") {
    bypassActiveUntil = msg.active ? Date.now() + 3000 : 0;
    sendResponse({ ok: true });
    return false;
  }

  if (msg.action === "set_tab_title") {
    const tabId = sender.tab?.id || msg.tabId;
    if (tabId && msg.title) {
      const clean = cleanTitle(msg.title);
      if (!isGenericTitle(clean)) {
        tabTitles.set(tabId, clean);

        const mediaForTab = tabMediaMap.get(tabId);
        if (mediaForTab && mediaForTab.size > 0) {
          for (const item of mediaForTab.values()) {
            const ext = item.format === "vtt" ? "vtt" : "mp4";
            const qSuffix = item.quality ? ` [${item.quality}]` : "";
            item.suggestedFilename = `${clean}${qSuffix}.${ext}`;
          }
          const mediaList = Array.from(mediaForTab.values());
          chrome.tabs.sendMessage(tabId, {
            action: "media_detected",
            mediaList,
          }).catch(() => {});
        }
      }
    }
    sendResponse({ ok: true });
    return false;
  }

  if (msg.action === "tab_navigated") {
    const tabId = sender.tab?.id || msg.tabId;
    if (tabId) {
      tabMediaMap.delete(tabId);
      tabTitles.delete(tabId);
      chrome.action.setBadgeText({ tabId, text: "" }).catch(() => {});
    }
    sendResponse({ ok: true });
    return false;
  }

  if (msg.action === "register_page_streams") {
    const tabId = sender.tab?.id;
    if (tabId && Array.isArray(msg.streams)) {
      if (!tabMediaMap.has(tabId)) {
        tabMediaMap.set(tabId, new Map());
      }
      const mediaForTab = tabMediaMap.get(tabId);
      for (const item of msg.streams) {
        const key = `${item.type}_${item.itag || item.quality || item.url}`;
        if (!mediaForTab.has(key)) {
          mediaForTab.set(key, item);
        }
      }
      const count = mediaForTab.size;
      chrome.action.setBadgeText({ tabId, text: String(count) }).catch(() => {});
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#6366F1" }).catch(() => {});
    }
    sendResponse({ ok: true });
    return false;
  }

  if (msg.action === "get_tab_media") {
    const tabId = msg.tabId || sender.tab?.id;
    const items = tabId ? Array.from(tabMediaMap.get(tabId)?.values() || []) : [];
    sendResponse({ ok: true, mediaList: items });
    return false;
  }

  if (msg.action === "download_media_item") {
    const { url, referrer, filename, formatId } = msg;
    dispatchMediaToNovaFetch(url, referrer, filename, formatId).then(sendResponse);
    return true;
  }

  if (msg.action === "manual_enqueue") {
    dispatchMediaToNovaFetch(msg.url, msg.referrer, msg.suggestedFilename).then(sendResponse);
    return true;
  }

  if (msg.action === "enqueue_batch") {
    dispatchBatchToNovaFetch(msg.items || [], msg.referrer || "").then(sendResponse);
    return true;
  }

  if (msg.action === "refresh_url") {
    dispatchRefreshUrlToNovaFetch(msg.jobId, msg.url, msg.referrer, msg.suggestedFilename).then(sendResponse);
    return true;
  }
});
