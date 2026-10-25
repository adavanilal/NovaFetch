/**
 * NovaFetch Extension — Service Worker (background.js)
 * =====================================================
 * Features:
 *   1. Real-time media sniffing via chrome.webRequest (HLS .m3u8, DASH .mpd, GoogleVideo, MP4, VTT/SRT).
 *   2. Floating in-page video detection & dropdown stream picker (like IDM).
 *   3. Passive download interception for browser downloads.
 *   4. Native Messaging bridge dispatch to com.novafetch.host.
 */

"use strict";

const HOST_NAME = "com.novafetch.host";
const PROTO_VER = 1;

// ── In-Memory Media Registry per Tab ──────────────────────────────────────────
// tabId -> Map(uniqueKey -> mediaItem)
const tabMediaMap = new Map();
// tabId -> cleanTitle
const tabTitles = new Map();

// Track download IDs we've already intercepted to prevent loops
const handledIds = new Set();

// ── Helpers ───────────────────────────────────────────────────────────────────

function cleanTitle(raw) {
  if (!raw) return "";
  let t = raw;
  // Remove LMS & site prefixes (e.g. "100xDevs Learner Account - ", "YouTube - ")
  t = t.replace(/^100xDevs\s*(Learner\s*Account)?\s*[-–|:]\s*/i, "");
  t = t.replace(/\s*[-–|:]\s*(YouTube|100xDevs.*)$/i, "");
  // Replace slashes with dash so dates like 23/10/2026 become 23-10-2026
  t = t.replace(/[\/\\]/g, "-");
  // Replace pipes and colons with dash
  t = t.replace(/[|:]/g, " - ");
  // Remove remaining forbidden characters
  t = t.replace(/[<>"?*\x00-\x1f]/g, "");
  // Collapse spaces and dashes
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
  if (m) return m[1];
  return "";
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

  // Fast reject of standard web assets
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
      label: label,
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
    // Ignore internal player byte-range buffer chunks (range=, sq=, rbuf=) so Chrome does not get flooded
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

  // 4. HLS Stream Playlists (.m3u8, e.g. BunnyCDN on 100xdevs)
  if (
    urlLower.includes(".m3u8") ||
    urlLower.includes("playlist.m3u8") ||
    urlLower.includes("master.m3u8")
  ) {
    const q = extractQuality(url);
    const label = q ? `🎬 Video (${q} HLS Stream)` : "🎬 Video (HLS Stream .m3u8)";
    return {
      type: "video",
      format: "m3u8",
      label: label,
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

  // 6. Direct Video Files (.mp4, .webm, .mkv, .mov)
  if (
    urlLower.includes(".mp4") ||
    urlLower.includes(".webm") ||
    urlLower.includes(".mkv")
  ) {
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

  // Check response headers if present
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
  // Key uniquely by type, stream path hash, and itag/quality so multiple resolutions and videos coexist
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
      id: "media-" + Math.random().toString(36).substr(2, 9),
      url: url,
      type: classification.type,
      format: classification.format,
      quality: classification.quality,
      label: classification.label,
      itag: classification.itag || "",
      referrer: details.initiator || tab?.url || "",
      suggestedFilename: suggestedFilename,
      detectedAt: Date.now(),
    };

    mediaForTab.set(key, item);

    // Update badge
    const count = mediaForTab.size;
    chrome.action.setBadgeText({ tabId: details.tabId, text: String(count) });
    chrome.action.setBadgeBackgroundColor({ tabId: details.tabId, color: "#6366F1" });

    // Notify tab content script
    const mediaList = Array.from(mediaForTab.values());
    chrome.tabs.sendMessage(details.tabId, {
      action: "media_detected",
      mediaList: mediaList,
    }).catch(() => {});
  }

  // 1. Check if we already have the real video/lecture title cached
  const cachedTitle = tabTitles.get(details.tabId);
  if (cachedTitle && !isGenericTitle(cachedTitle)) {
    chrome.tabs.get(details.tabId, (tab) => storeMedia(cachedTitle, tab));
    return;
  }

  // 2. Query content script for real video heading from the DOM
  chrome.tabs.sendMessage(details.tabId, { action: "get_page_title" }, (resp) => {
    if (resp?.ok && resp.title && !isGenericTitle(resp.title)) {
      const clean = cleanTitle(resp.title);
      tabTitles.set(details.tabId, clean);
      chrome.tabs.get(details.tabId, (tab) => storeMedia(clean, tab));
    } else {
      chrome.tabs.get(details.tabId, (tab) => {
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
    chrome.action.setBadgeText({ tabId, text: "" });
  }
});

// ── Native Messaging Dispatcher ───────────────────────────────────────────────

async function getCookiesForUrl(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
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
    message: message,
    priority: isError ? 2 : 0,
  });
}

async function dispatchMediaToNovaFetch(url, referrer, filename, formatId = "") {
  console.log("[NovaFetch] Dispatching media:", url, "format:", formatId);
  try {
    const cookies = await getCookiesForUrl(url);
    const payload = {
      version: PROTO_VER,
      action: "enqueue",
      url: url,
      referrer: referrer || "",
      cookies: cookies,
      userAgent: navigator.userAgent,
      suggestedFilename: filename || "video.mp4",
      formatId: formatId || "",
    };
    const response = await sendToHost(payload);
    if (response?.ok) {
      notify("Download Started", `${filename}\nSent to NovaFetch Desktop.`);
      return { ok: true, jobId: response.jobId };
    } else {
      notify("Failed to Queue", response?.error || "Error", true);
      return { ok: false, error: response?.error };
    }
  } catch (err) {
    notify("Host Connection Failed", err.message, true);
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

chrome.downloads.onCreated.addListener(async (item) => {
  if (handledIds.has(item.id)) return;
  const path = new URL(item.url).pathname;
  const dot = path.lastIndexOf(".");
  const ext = dot !== -1 ? path.slice(dot + 1).toLowerCase() : "";

  if (!DOWNLOAD_EXTENSIONS.has(ext)) return;

  handledIds.add(item.id);
  try {
    await chrome.downloads.cancel(item.id);
  } catch {}

  await dispatchMediaToNovaFetch(item.url, item.referrer, item.filename);
});

// ── Context Menu ──────────────────────────────────────────────────────────────

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "novafetch-download",
    title: "Download with NovaFetch",
    contexts: ["link", "video", "audio"],
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "novafetch-download") return;
  const url = info.srcUrl || info.linkUrl || tab?.url;
  const referrer = tab?.url || "";
  await dispatchMediaToNovaFetch(url, referrer, "media_download");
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

  if (msg.action === "set_tab_title") {
    const tabId = sender.tab?.id || msg.tabId;
    if (tabId && msg.title) {
      const clean = cleanTitle(msg.title);
      if (!isGenericTitle(clean)) {
        tabTitles.set(tabId, clean);

        // Update all media items previously stored for this tab
        const mediaForTab = tabMediaMap.get(tabId);
        if (mediaForTab && mediaForTab.size > 0) {
          for (const item of mediaForTab.values()) {
            const ext = item.format === "vtt" ? "vtt" : "mp4";
            const qSuffix = item.quality ? ` [${item.quality}]` : "";
            item.suggestedFilename = `${clean}${qSuffix}.${ext}`;
          }
          // Re-broadcast updated media list to the tab
          const mediaList = Array.from(mediaForTab.values());
          chrome.tabs.sendMessage(tabId, {
            action: "media_detected",
            mediaList: mediaList,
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
      chrome.action.setBadgeText({ tabId, text: "" });
    }
    sendResponse({ ok: true });
    return false;
  }

  if (msg.action === "register_page_streams") {
    // Content script on YouTube or other sites discovered streams directly from player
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
      chrome.action.setBadgeText({ tabId, text: String(count) });
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#6366F1" });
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
});

// ── Context Menus ─────────────────────────────────────────────────────────────
chrome.runtime.onInstalled.addListener(() => {
  try {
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
  } catch (e) {
    // Context menu already exists
  }
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  const targetUrl = info.srcUrl || info.linkUrl;
  if (!targetUrl) return;
  const referrer = tab?.url || "";
  dispatchMediaToNovaFetch(targetUrl, referrer);
});

