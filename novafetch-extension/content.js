/**
 * NovaFetch Content Script — In-Page Media Sniffer & Floating Downloader
 * ======================================================================
 * Features:
 *   1. Displays floating "Download this video" button over video players (like IDM).
 *   2. Extracts YouTube formats & subtitles directly from player response (1440p, 1080p, 720p, TTML/VTT).
 *   3. Displays interactive dropdown panel letting users choose video quality or subtitles.
 *   4. Works on YouTube, 100xdevs, Vimeo, BunnyCDN, and all HTML5 video players.
 */

"use strict";

const BUTTON_ID   = "novafetch-floating-bar";
const PANEL_ID    = "novafetch-media-panel";
const STYLE_ID    = "novafetch-content-styles";

let detectedMedia = [];
let panelVisible  = false;
let currentAnchor = null;

const CSS = `
  #novafetch-floating-bar {
    position: absolute;
    z-index: 2147483647;
    top: 14px;
    right: 14px;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 7px 14px;
    background: linear-gradient(135deg, rgba(79, 70, 229, 0.95), rgba(124, 58, 237, 0.95));
    border: 1px solid rgba(255, 255, 255, 0.25);
    border-radius: 20px;
    color: #ffffff;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    box-shadow: 0 4px 18px rgba(79, 70, 229, 0.5), 0 2px 6px rgba(0, 0, 0, 0.4);
    backdrop-filter: blur(8px);
    user-select: none;
    transition: all 0.2s ease;
    opacity: 0.92;
  }
  #novafetch-floating-bar:hover {
    opacity: 1;
    transform: translateY(-1px);
    box-shadow: 0 6px 22px rgba(79, 70, 229, 0.65);
  }
  #novafetch-floating-bar .nf-icon {
    font-size: 14px;
  }
  #novafetch-floating-bar .nf-count {
    background: rgba(255, 255, 255, 0.28);
    padding: 1px 7px;
    border-radius: 10px;
    font-size: 11px;
  }

  /* Dropdown Panel */
  #novafetch-media-panel {
    position: absolute;
    z-index: 2147483647;
    top: 50px;
    right: 14px;
    width: 420px;
    max-height: 420px;
    overflow-y: auto;
    background: #0f121d;
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-radius: 12px;
    box-shadow: 0 12px 36px rgba(0, 0, 0, 0.8), 0 2px 8px rgba(79, 70, 229, 0.3);
    color: #e2e8f0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 12px;
    padding: 12px;
    display: none;
    box-sizing: border-box;
  }
  #novafetch-media-panel.nf-open {
    display: block;
    animation: nfFadeIn 0.18s ease-out;
  }
  @keyframes nfFadeIn {
    from { opacity: 0; transform: translateY(-6px); }
    to { opacity: 1; transform: translateY(0); }
  }

  .nf-panel-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-bottom: 8px;
    margin-bottom: 8px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  }
  .nf-panel-title {
    font-weight: 700;
    color: #f8fafc;
    font-size: 13px;
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .nf-panel-close {
    background: transparent;
    border: none;
    color: #94a3b8;
    font-size: 16px;
    cursor: pointer;
    padding: 2px 6px;
    border-radius: 4px;
  }
  .nf-panel-close:hover {
    color: #fff;
    background: rgba(255, 255, 255, 0.1);
  }

  .nf-media-list {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .nf-media-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 8px 10px;
    background: #181d2e;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 8px;
    transition: background 0.15s;
  }
  .nf-media-item:hover {
    background: #20273d;
    border-color: rgba(99, 102, 241, 0.4);
  }
  .nf-item-info {
    display: flex;
    flex-direction: column;
    gap: 2px;
    max-width: 280px;
  }
  .nf-item-label {
    font-weight: 600;
    color: #f8fafc;
    font-size: 12px;
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .nf-item-sub {
    font-size: 10px;
    color: #94a3b8;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .nf-item-badge {
    padding: 1px 6px;
    background: rgba(99, 102, 241, 0.2);
    border: 1px solid rgba(99, 102, 241, 0.4);
    border-radius: 4px;
    color: #a5b4fc;
    font-size: 9px;
    font-weight: 700;
  }
  .nf-item-badge.vtt {
    background: rgba(52, 211, 153, 0.2);
    border-color: rgba(52, 211, 153, 0.4);
    color: #6ee7b7;
  }
  .nf-item-badge.audio {
    background: rgba(245, 158, 11, 0.2);
    border-color: rgba(245, 158, 11, 0.4);
    color: #fcd34d;
  }
  .nf-dl-btn {
    background: #4f46e5;
    border: none;
    color: #fff;
    padding: 6px 12px;
    border-radius: 6px;
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s;
    white-space: nowrap;
  }
  .nf-dl-btn:hover {
    background: #4338ca;
  }
  .nf-dl-btn.nf-done {
    background: #10b981;
    pointer-events: none;
  }
`;

function injectStyles() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_ID;
  style.textContent = CSS;
  document.head.appendChild(style);
}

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

const GENERIC_BLACKLIST = new Set([
  "100xdevs learner account",
  "100xdevs",
  "youtube",
  "vimeo",
  "course content",
  "resources",
  "notes",
  "all notes",
  "discord link",
  "how to join discord server",
  "search your courses",
  "report an issue",
  "mark complete",
  "bookmark",
  "home",
  "dashboard",
  "login",
  "sign in",
  "sign up",
  "video",
  "media",
  "watch",
]);

function isGenericTitle(str) {
  if (!str) return true;
  const l = str.trim().toLowerCase();
  if (l.length < 3) return true;
  if (GENERIC_BLACKLIST.has(l)) return true;
  if (/^[\d\s:.\-]+$/.test(l)) return true;
  return false;
}

function extractBestPageTitle() {
  // 1. YouTube specific
  if (location.hostname.includes("youtube.com")) {
    const ytEl = document.querySelector(
      "ytd-watch-metadata h1 yt-formatted-string, h1.ytd-video-primary-info-renderer, #title h1 yt-formatted-string, h1.title"
    );
    if (ytEl && ytEl.textContent.trim()) {
      const c = cleanTitle(ytEl.textContent.trim());
      if (!isGenericTitle(c)) return c;
    }
  }

  // 2. Active item in course navigation / sidebar (100xdevs, Coursera, Udemy)
  const activeSelectors = [
    "[aria-current='page']",
    "[aria-current='true']",
    "[aria-selected='true']",
    "[class*='active'][class*='item']",
    "[class*='active'][class*='video']",
    "[class*='active'][class*='lesson']",
    "[class*='active'][class*='lecture']",
    "div[class*='bg-blue-']",
    "div[class*='bg-primary']",
  ];
  for (const sel of activeSelectors) {
    const el = document.querySelector(sel);
    if (el) {
      const titleSpan = el.querySelector("[class*='title'], span, div, p") || el;
      const raw = titleSpan.textContent.replace(/\s+/g, " ").trim();
      const stripped = raw.replace(/\s*(Done\s*)?\d{1,2}:\d{2}(:\d{2})?\s*$/, "").trim();
      const c = cleanTitle(stripped);
      if (c && !isGenericTitle(c) && c.length > 5) {
        return c;
      }
    }
  }

  // 3. Prominent headings (e.g. h1 below video player on 100xdevs)
  const headings = Array.from(document.querySelectorAll("h1, h2, h3, [class*='video-title'], [class*='lecture-name']"));
  for (const h of headings) {
    if (h.offsetParent === null) continue;
    const raw = h.textContent.replace(/\s+/g, " ").trim();
    if (isGenericTitle(raw)) continue;
    if (/day\s*\d|lecture|class|chapter|session|dsa|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\|/i.test(raw)) {
      return cleanTitle(raw);
    }
  }

  // 4. Any visible h1 that is not generic
  for (const h1 of document.querySelectorAll("h1")) {
    if (h1.offsetParent === null) continue;
    const raw = h1.textContent.replace(/\s+/g, " ").trim();
    const c = cleanTitle(raw);
    if (!isGenericTitle(c)) return c;
  }

  // 5. Fallback to document.title
  if (document.title) {
    const c = cleanTitle(document.title);
    if (!isGenericTitle(c)) return c;
  }

  return "";
}

let lastSyncedTitle = "";

function syncRealTitleWithBackground() {
  const t = extractBestPageTitle();
  if (t && !isGenericTitle(t) && t !== lastSyncedTitle) {
    lastSyncedTitle = t;
    chrome.runtime.sendMessage({ action: "set_tab_title", title: t }).catch(() => {});
    for (const m of detectedMedia) {
      if (
        !m.suggestedFilename ||
        m.suggestedFilename.startsWith("100xDevs") ||
        m.suggestedFilename.startsWith("Media") ||
        m.suggestedFilename.startsWith("Video") ||
        m.suggestedFilename.startsWith("video")
      ) {
        const ext = m.format === "vtt" ? "vtt" : "mp4";
        const qSuffix = m.quality ? ` [${m.quality}]` : "";
        m.suggestedFilename = `${t}${qSuffix}.${ext}`;
      }
    }
    updateMediaUI();
  }
}

function findVideoContainer() {
  // Check YouTube
  const yt = document.querySelector("#movie_player, .html5-video-player, ytd-player");
  if (yt) return yt;

  // Check any video element
  const video = document.querySelector("video");
  if (video) {
    let p = video.parentElement;
    for (let i = 0; i < 5 && p; i++) {
      const rect = p.getBoundingClientRect();
      if (rect.width > 280 && rect.height > 160) {
        return p;
      }
      p = p.parentElement;
    }
    return video.parentElement || document.body;
  }

  return document.body;
}

// ── YouTube Native Format Extraction ──────────────────────────────────────────

function extractYouTubeFormats() {
  if (!location.hostname.includes("youtube.com")) return [];

  let data = null;
  const scripts = document.querySelectorAll("script");
  for (const s of scripts) {
    const text = s.textContent || "";
    if (text.includes("ytInitialPlayerResponse =")) {
      const m = text.match(/ytInitialPlayerResponse\s*=\s*(\{.+?\});/s);
      if (m) {
        try {
          data = JSON.parse(m[1]);
          break;
        } catch {}
      }
    }
  }

  if (!data) return [];

  const title = (data.videoDetails?.title || document.title.split("-")[0] || "YouTube Video").trim();
  const pageUrl = location.href;
  const streams = [];

  // 1. Subtitles / Captions
  const captionTracks = data.captions?.playerCaptionsTracklistRenderer?.captionTracks || [];
  captionTracks.forEach((c) => {
    const lang = c.name?.simpleText || c.languageCode || "Subtitles";
    const isAsr = c.kind === "asr";
    const subLabel = isAsr ? `💬 ${lang} (ASR Auto)` : `💬 ${lang} Subtitles`;
    const subUrl = c.baseUrl.includes("&fmt=") ? c.baseUrl : `${c.baseUrl}&fmt=vtt`;
    streams.push({
      id: "yt-sub-" + c.languageCode + (isAsr ? "-asr" : ""),
      url: subUrl,
      type: "subtitle",
      format: "vtt",
      quality: "TTML/VTT",
      label: subLabel,
      suggestedFilename: `${title} [${lang}].vtt`.replace(/[<>:"/\\|?*]/g, "_"),
      referrer: pageUrl,
    });
  });

  // 2. Video Formats (Adaptive & Standard)
  const allFormats = [
    ...(data.streamingData?.formats || []),
    ...(data.streamingData?.adaptiveFormats || []),
  ];

  const seenQualities = new Set();
  // Order of preference
  const RESOLUTION_ORDER = ["2160p", "1440p", "1080p", "720p", "480p", "360p", "240p", "144p"];

  const qualityBuckets = {};

  allFormats.forEach((f) => {
    const height = f.height;
    const mime = f.mimeType || "";
    const itag = String(f.itag);

    if (height) {
      const qLabel = `${height}p`;
      const ext = mime.includes("webm") ? "mkv" : "mp4";
      if (!qualityBuckets[qLabel]) {
        qualityBuckets[qLabel] = {
          id: "yt-vid-" + itag,
          url: f.url || pageUrl,
          type: "video",
          format: ext,
          quality: `${qLabel} HD`,
          label: `🎬 Video quality ${qLabel} (${ext.toUpperCase()})`,
          itag: itag,
          suggestedFilename: `${title} [${qLabel}].${ext}`.replace(/[<>:"/\\|?*]/g, "_"),
          referrer: pageUrl,
          height: height,
        };
      }
    } else if (mime.includes("audio") && !qualityBuckets["audio_hq"]) {
      const isM4a = itag === "140" || mime.includes("mp4");
      const ext = isM4a ? "m4a" : "opus";
      qualityBuckets["audio_hq"] = {
        id: "yt-aud-" + itag,
        url: f.url || pageUrl,
        type: "audio",
        format: ext,
        quality: isM4a ? "Audio (HQ M4A)" : "Audio (HQ)",
        label: isM4a ? "🎵 Audio Track (128kbps M4A)" : `🎵 Audio Track (${f.audioBitrate || 160}kbps)`,
        itag: itag,
        suggestedFilename: `${title} [Audio].${ext}`.replace(/[<>:"/\\|?*]/g, "_"),
        referrer: pageUrl,
        height: -1,
      };
    }
  });

  // Sort by resolution descending (video first, then audio)
  const sortedQualities = Object.values(qualityBuckets).sort((a, b) => b.height - a.height);
  streams.push(...sortedQualities);

  return streams;
}

// ── Floating Button & Dropdown Rendering ──────────────────────────────────────

function renderFloatingBar(container) {
  injectStyles();
  let bar = document.getElementById(BUTTON_ID);
  if (!bar) {
    bar = document.createElement("div");
    bar.id = BUTTON_ID;
    bar.innerHTML = `
      <span class="nf-icon">⚡</span>
      <span class="nf-text">Download Video / Media</span>
      <span class="nf-count" id="nf-count-badge">0</span>
    `;
    bar.addEventListener("click", (e) => {
      e.stopPropagation();
      togglePanel();
    });
  }

  if (container !== document.body) {
    const pos = window.getComputedStyle(container).position;
    if (!pos || pos === "static") {
      container.style.position = "relative";
    }
  }

  if (bar.parentElement !== container) {
    container.appendChild(bar);
  }

  const badge = document.getElementById("nf-count-badge");
  if (badge) {
    badge.textContent = String(detectedMedia.length);
  }

  currentAnchor = container;
}

function renderPanel(container) {
  let panel = document.getElementById(PANEL_ID);
  if (!panel) {
    panel = document.createElement("div");
    panel.id = PANEL_ID;
    document.addEventListener("click", (e) => {
      if (!panel.contains(e.target) && e.target.id !== BUTTON_ID && !e.target.closest("#" + BUTTON_ID)) {
        closePanel();
      }
    });
  }

  if (panel.parentElement !== container) {
    container.appendChild(panel);
  }

  panel.textContent = "";

  const headerEl = document.createElement("div");
  headerEl.className = "nf-panel-header";

  const titleEl = document.createElement("div");
  titleEl.className = "nf-panel-title";
  titleEl.textContent = `⚡ NovaFetch Streams (${detectedMedia.length})`;

  const closeBtn = document.createElement("button");
  closeBtn.className = "nf-panel-close";
  closeBtn.id = "nf-panel-close-btn";
  closeBtn.textContent = "✕";
  closeBtn.addEventListener("click", closePanel);

  headerEl.appendChild(titleEl);
  headerEl.appendChild(closeBtn);
  panel.appendChild(headerEl);

  const listEl = document.createElement("div");
  listEl.className = "nf-media-list";

  if (detectedMedia.length === 0) {
    const emptyEl = document.createElement("div");
    emptyEl.style.padding = "15px";
    emptyEl.style.textAlign = "center";
    emptyEl.style.color = "#94a3b8";
    emptyEl.textContent = "Playing video... detecting media streams.";
    listEl.appendChild(emptyEl);
  } else {
    detectedMedia.forEach((m) => {
      const isSub = m.type === "subtitle" || m.format === "vtt";
      const isAud = m.type === "audio" || m.format === "m4a" || m.format === "mp3" || m.format === "opus";
      let icon = "🎬";
      let badgeClass = "nf-item-badge";
      if (isSub) {
        icon = "💬";
        badgeClass = "nf-item-badge vtt";
      } else if (isAud) {
        icon = "🎵";
        badgeClass = "nf-item-badge audio";
      }
      const badgeText = m.quality || (m.format ? String(m.format).toUpperCase() : "MEDIA");

      const row = document.createElement("div");
      row.className = "nf-media-item";

      const info = document.createElement("div");
      info.className = "nf-item-info";

      const lblRow = document.createElement("div");
      lblRow.className = "nf-item-label";

      const iconSpan = document.createElement("span");
      iconSpan.textContent = icon;
      const textSpan = document.createElement("span");
      textSpan.textContent = m.label || "Media Stream";
      const badgeSpan = document.createElement("span");
      badgeSpan.className = badgeClass;
      badgeSpan.textContent = badgeText;

      lblRow.appendChild(iconSpan);
      lblRow.appendChild(textSpan);
      lblRow.appendChild(badgeSpan);

      const subRow = document.createElement("div");
      subRow.className = "nf-item-sub";
      subRow.title = m.suggestedFilename || m.url || "";
      subRow.textContent = m.suggestedFilename || m.url || "";

      info.appendChild(lblRow);
      info.appendChild(subRow);

      const btn = document.createElement("button");
      btn.className = "nf-dl-btn";
      btn.textContent = "⬇ Download";
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        btn.textContent = "Sending…";
        btn.disabled = true;

        chrome.runtime.sendMessage(
          {
            action: "download_media_item",
            url: m.url,
            formatId: m.itag || "",
            referrer: m.referrer || location.href,
            filename: m.suggestedFilename,
          },
          (resp) => {
            if (resp?.ok) {
              btn.textContent = "✓ Queued";
              btn.classList.add("nf-done");
            } else {
              btn.textContent = "Failed";
              btn.disabled = false;
            }
          }
        );
      });

      row.appendChild(info);
      row.appendChild(btn);
      listEl.appendChild(row);
    });
  }

  panel.appendChild(listEl);
}

function togglePanel() {
  panelVisible = !panelVisible;
  const panel = document.getElementById(PANEL_ID);
  if (panel) {
    if (panelVisible) {
      panel.classList.add("nf-open");
    } else {
      panel.classList.remove("nf-open");
    }
  }
}

function closePanel() {
  panelVisible = false;
  const panel = document.getElementById(PANEL_ID);
  if (panel) {
    panel.classList.remove("nf-open");
  }
}

function updateMediaUI() {
  const container = findVideoContainer();
  if (container) {
    renderFloatingBar(container);
    renderPanel(container);
  }
}

function checkYouTubeStreams() {
  if (location.hostname.includes("youtube.com")) {
    const ytStreams = extractYouTubeFormats();
    if (ytStreams.length > 0) {
      // Merge with detected media
      const map = new Map();
      for (const item of ytStreams) {
        map.set(item.itag || item.quality || item.url, item);
      }
      for (const item of detectedMedia) {
        const k = item.itag || item.quality || item.url;
        if (!map.has(k)) map.set(k, item);
      }
      detectedMedia = Array.from(map.values());
      updateMediaUI();

      // Register with background.js so popup also gets them
      chrome.runtime.sendMessage({
        action: "register_page_streams",
        streams: ytStreams,
      }).catch(() => {});
    }
  }
}

const GRABBABLE_EXTS = new Set([
  "zip","gz","tar","bz2","7z","rar","xz","zst",
  "exe","msi","dmg","pkg","deb","rpm","apk",
  "mp4","mkv","avi","mov","wmv","flv","webm","m4v","ts","m3u8","mpd",
  "mp3","flac","aac","ogg","wav","m4a",
  "pdf","doc","docx","xls","xlsx","ppt","pptx","epub","csv",
  "iso","img","bin","png","jpg","jpeg","webp"
]);

function collectPageLinks() {
  const seen = new Set();
  const links = [];

  function pushLink(rawUrl, text, tagHint) {
    if (!rawUrl) return;
    let absUrl = "";
    try {
      absUrl = new URL(rawUrl, location.href).href;
    } catch {
      return;
    }
    if (!absUrl.startsWith("http://") && !absUrl.startsWith("https://")) return;
    if (seen.has(absUrl)) return;
    seen.add(absUrl);

    let ext = "";
    let filename = "";
    try {
      const p = new URL(absUrl).pathname;
      filename = decodeURIComponent(p.split("/").filter(Boolean).pop() || "");
      const dot = filename.lastIndexOf(".");
      ext = dot !== -1 ? filename.slice(dot + 1).toLowerCase() : "";
    } catch {}

    links.push({
      url: absUrl,
      label: (text || filename || absUrl).trim().slice(0, 80),
      filename,
      ext,
      tag: tagHint,
      referrer: location.href,
      isDownloadable: GRABBABLE_EXTS.has(ext) || tagHint === "video" || tagHint === "audio",
    });
  }

  document.querySelectorAll("a[href]").forEach((a) => pushLink(a.getAttribute("href"), a.textContent, "link"));
  document.querySelectorAll("video[src], video source[src]").forEach((v) => pushLink(v.getAttribute("src"), v.title || "Video", "video"));
  document.querySelectorAll("audio[src], audio source[src]").forEach((a) => pushLink(a.getAttribute("src"), a.title || "Audio", "audio"));

  return links;
}

// Track Alt/Delete hold to let user bypass passive download capture
window.addEventListener("keydown", (e) => {
  if (e.key === "Alt" || e.key === "Delete") {
    chrome.runtime.sendMessage({ action: "set_bypass_key", active: true }).catch(() => {});
  }
}, true);

window.addEventListener("keyup", (e) => {
  if (e.key === "Alt" || e.key === "Delete") {
    chrome.runtime.sendMessage({ action: "set_bypass_key", active: false }).catch(() => {});
  }
}, true);

window.addEventListener("blur", () => {
  chrome.runtime.sendMessage({ action: "set_bypass_key", active: false }).catch(() => {});
});

// ── Listen for Detected Media & Page Title Requests ───────────────────────────
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.action === "get_page_title") {
    const t = extractBestPageTitle();
    sendResponse({ ok: true, title: t });
    return false;
  }

  if (msg.action === "scan_page_links") {
    sendResponse({ ok: true, links: collectPageLinks() });
    return false;
  }

  if (msg.action === "media_detected" && Array.isArray(msg.mediaList)) {
    const bestTitle = extractBestPageTitle();
    const map = new Map();
    for (const item of detectedMedia) {
      map.set(item.itag || item.quality || item.url, item);
    }
    for (const item of msg.mediaList) {
      if (bestTitle && !isGenericTitle(bestTitle)) {
        const isGenericName = !item.suggestedFilename ||
          item.suggestedFilename.startsWith("100xDevs") ||
          item.suggestedFilename.startsWith("Media") ||
          item.suggestedFilename.startsWith("Video") ||
          item.suggestedFilename.startsWith("video");
        if (isGenericName) {
          const ext = item.format === "vtt" ? "vtt" : "mp4";
          const qSuffix = item.quality ? ` [${item.quality}]` : "";
          item.suggestedFilename = `${bestTitle}${qSuffix}.${ext}`;
        }
      }
      map.set(item.itag || item.quality || item.url, item);
    }
    detectedMedia = Array.from(map.values());
    updateMediaUI();
  }
});

// Initial load check
chrome.runtime.sendMessage({ action: "get_tab_media" }, (resp) => {
  if (resp?.ok && Array.isArray(resp.mediaList) && resp.mediaList.length > 0) {
    const bestTitle = extractBestPageTitle();
    detectedMedia = resp.mediaList;
    if (bestTitle && !isGenericTitle(bestTitle)) {
      for (const item of detectedMedia) {
        const isGenericName = !item.suggestedFilename ||
          item.suggestedFilename.startsWith("100xDevs") ||
          item.suggestedFilename.startsWith("Media") ||
          item.suggestedFilename.startsWith("Video") ||
          item.suggestedFilename.startsWith("video");
        if (isGenericName) {
          const ext = item.format === "vtt" ? "vtt" : "mp4";
          const qSuffix = item.quality ? ` [${item.quality}]` : "";
          item.suggestedFilename = `${bestTitle}${qSuffix}.${ext}`;
        }
      }
    }
    updateMediaUI();
  }
});

// ── SPA Navigation Detection (Next.js, 100xdevs, React router, etc.) ─────────
let currentHref = location.href;

function handleSpaNavigation() {
  if (location.href !== currentHref) {
    currentHref = location.href;
    // Clear old media streams and old title from previous lecture
    detectedMedia = [];
    lastSyncedTitle = "";
    updateMediaUI();

    // Notify background.js to reset cached media and title for this tab
    chrome.runtime.sendMessage({
      action: "tab_navigated",
      newUrl: currentHref,
    }).catch(() => {});

    setTimeout(syncRealTitleWithBackground, 400);
    setTimeout(syncRealTitleWithBackground, 1000);
    setTimeout(syncRealTitleWithBackground, 2000);
  }
}

// Hook browser history pushState and replaceState
try {
  const origPush = history.pushState;
  history.pushState = function(...args) {
    origPush.apply(this, args);
    handleSpaNavigation();
  };
  const origReplace = history.replaceState;
  history.replaceState = function(...args) {
    origReplace.apply(this, args);
    handleSpaNavigation();
  };
} catch {}

window.addEventListener("popstate", handleSpaNavigation);

// Watch DOM for dynamic video player insertions and SPA navigation (debounced)
let domDebounceTimer = null;
const domObserver = new MutationObserver((mutations) => {
  handleSpaNavigation();

  // If mutations are exclusively within NovaFetch UI elements, ignore
  const isInternal = mutations.every((m) => {
    return m.target && m.target.nodeType === 1 && m.target.closest && (m.target.closest("#" + BUTTON_ID) || m.target.closest("#" + PANEL_ID));
  });
  if (isInternal) return;

  if (domDebounceTimer) clearTimeout(domDebounceTimer);
  domDebounceTimer = setTimeout(() => {
    syncRealTitleWithBackground();
    if (document.querySelector("video, #movie_player, .html5-video-player")) {
      updateMediaUI();
      checkYouTubeStreams();
    }
  }, 500);
});

domObserver.observe(document.documentElement, {
  childList: true,
  subtree: true,
});

// YouTube SPA event
window.addEventListener("yt-navigate-finish", () => {
  detectedMedia = [];
  lastSyncedTitle = "";
  setTimeout(checkYouTubeStreams, 600);
  setTimeout(syncRealTitleWithBackground, 800);
});

setTimeout(checkYouTubeStreams, 1000);
setTimeout(checkYouTubeStreams, 2500);
setTimeout(syncRealTitleWithBackground, 400);
setTimeout(syncRealTitleWithBackground, 1200);
setTimeout(syncRealTitleWithBackground, 2500);
setTimeout(updateMediaUI, 1200);
