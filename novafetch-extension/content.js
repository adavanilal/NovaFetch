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
let bypassKeyHeld = false;
let userDraggedPos = null; // { left, top } once user drags bar
let isDraggingBar = false;
let suppressNextClick = false;
let dismissedForHref = "";

function isContextValid() {
  try {
    return Boolean(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id);
  } catch {
    return false;
  }
}

function safeSendMessage(message, callback) {
  if (!isContextValid()) {
    if (callback) callback(null);
    return;
  }
  try {
    if (callback) {
      chrome.runtime.sendMessage(message, (resp) => {
        if (chrome.runtime.lastError) {
          callback(null);
        } else {
          callback(resp);
        }
      });
    } else {
      const maybePromise = chrome.runtime.sendMessage(message);
      if (maybePromise && typeof maybePromise.catch === "function") {
        maybePromise.catch(() => {});
      }
    }
  } catch {
    if (callback) callback(null);
  }
}

const CSS = `
  #novafetch-floating-bar {
    position: fixed;
    z-index: 2147483647;
    top: 14px;
    left: 14px;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 7px 14px 7px 11px;
    background: linear-gradient(135deg, rgba(17, 19, 23, 0.94), rgba(29, 34, 51, 0.94));
    border: 1px solid rgba(129, 140, 248, 0.45);
    border-radius: 20px;
    color: #f8fafc;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 12px;
    font-weight: 600;
    cursor: grab;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.55), 0 0 18px rgba(99, 102, 241, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.12);
    backdrop-filter: blur(10px);
    user-select: none;
    touch-action: none;
    transition: opacity 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease;
    opacity: 0.95;
  }
  #novafetch-floating-bar:hover {
    opacity: 1;
    border-color: rgba(56, 189, 248, 0.7);
    box-shadow: 0 8px 26px rgba(0, 0, 0, 0.65), 0 0 22px rgba(56, 189, 248, 0.45);
  }
  #novafetch-floating-bar.nf-dragging {
    cursor: grabbing !important;
    transition: none !important;
    opacity: 1 !important;
    border-color: rgba(16, 185, 129, 0.75);
    box-shadow: 0 12px 30px rgba(0, 0, 0, 0.7), 0 0 24px rgba(99, 102, 241, 0.65);
  }
  #novafetch-floating-bar .nf-grip {
    color: #8e96a8;
    font-size: 11px;
    letter-spacing: -1px;
    padding-right: 2px;
    cursor: grab;
  }
  #novafetch-floating-bar .nf-icon {
    font-size: 14px;
    color: #38bdf8;
  }
  #novafetch-floating-bar .nf-count {
    background: #DCE7F5;
    color: #111317;
    padding: 1px 8px;
    border-radius: 10px;
    font-size: 11px;
    font-weight: 700;
  }
  #novafetch-floating-bar .nf-bar-close {
    background: transparent;
    border: none;
    color: #8e96a8;
    font-size: 12px;
    line-height: 1;
    cursor: pointer;
    padding: 2px 4px;
    border-radius: 6px;
    margin-left: 2px;
  }
  #novafetch-floating-bar .nf-bar-close:hover {
    color: #f8fafc;
    background: rgba(255, 255, 255, 0.12);
  }

  /* Dropdown Panel */
  #novafetch-media-panel {
    position: fixed;
    z-index: 2147483647;
    top: 56px;
    left: 14px;
    width: 424px;
    max-width: calc(100vw - 16px);
    max-height: 430px;
    overflow-y: auto;
    background: #141720;
    border: 1px solid #2A2E3A;
    border-top: 2px solid #6366F1;
    border-radius: 14px;
    box-shadow: 0 16px 40px rgba(0, 0, 0, 0.85), 0 0 24px rgba(99, 102, 241, 0.2);
    color: #f8fafc;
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
    padding-bottom: 9px;
    margin-bottom: 9px;
    border-bottom: 1px solid #2A2E3A;
  }
  .nf-panel-title {
    font-weight: 700;
    color: #f8fafc;
    font-size: 13px;
    display: flex;
    align-items: center;
    gap: 7px;
  }
  .nf-panel-close {
    background: transparent;
    border: none;
    color: #8e96a8;
    font-size: 16px;
    cursor: pointer;
    padding: 2px 7px;
    border-radius: 6px;
  }
  .nf-panel-close:hover {
    color: #fff;
    background: #242936;
  }

  .nf-media-list {
    display: flex;
    flex-direction: column;
    gap: 7px;
  }
  .nf-media-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 9px 11px;
    background: #1A1D24;
    border: 1px solid #2A2E3A;
    border-radius: 10px;
    transition: background 0.15s, border-color 0.15s;
  }
  .nf-media-item:hover {
    background: #212530;
    border-color: rgba(99, 102, 241, 0.5);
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
    color: #8e96a8;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .nf-item-badge {
    padding: 2px 6px;
    background: #2A1F42;
    border: 1px solid rgba(196, 181, 253, 0.35);
    border-radius: 5px;
    color: #C4B5FD;
    font-size: 9px;
    font-weight: 700;
  }
  .nf-item-badge.vtt {
    background: #152F27;
    border-color: rgba(110, 231, 183, 0.35);
    color: #6EE7B7;
  }
  .nf-item-badge.audio {
    background: #332614;
    border-color: rgba(252, 211, 77, 0.35);
    color: #FCD34D;
  }
  .nf-dl-btn {
    background: #6366F1;
    border: none;
    color: #fff;
    padding: 6px 12px;
    border-radius: 7px;
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s;
    white-space: nowrap;
  }
  .nf-dl-btn:hover {
    background: #4F46E5;
  }
  .nf-dl-btn.nf-done {
    background: #10B981;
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
    safeSendMessage({ action: "set_tab_title", title: t });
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

function isRealVideoElement(el) {
  if (!el) return false;
  const style = window.getComputedStyle(el);
  if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") <= 0) {
    return false;
  }
  const rect = el.getBoundingClientRect();
  if (rect.width < 260 || rect.height < 150) {
    return false;
  }
  // Ignore silent looping UI thumbnails / hero backgrounds (e.g. Dribbble shot previews, GIF-style loops)
  if (el.tagName === "VIDEO" && el.muted && el.loop && !el.controls) {
    return false;
  }
  return true;
}

function findVisibleVideoRect() {
  let bestRect = null;
  let bestArea = 0;

  const candidates = [];
  if (location.hostname.includes("youtube.com")) {
    const yt = document.querySelector("#movie_player, .html5-video-player");
    if (yt) candidates.push(yt);
  }
  document.querySelectorAll("video").forEach((v) => candidates.push(v));

  for (const el of candidates) {
    if (!isRealVideoElement(el)) continue;
    const r = el.getBoundingClientRect();
    // Skip videos completely scrolled off-screen unless user pinned bar
    if (!userDraggedPos && (r.bottom < 24 || r.top > window.innerHeight - 24 || r.right < 24 || r.left > window.innerWidth - 24)) {
      continue;
    }
    const area = r.width * r.height;
    if (area > bestArea) {
      bestArea = area;
      bestRect = r;
    }
  }
  return bestRect;
}

function hasAnyVideoOnPage() {
  if (location.hostname.includes("youtube.com") && isRealVideoElement(document.querySelector("#movie_player, .html5-video-player"))) {
    return true;
  }
  const videos = document.querySelectorAll("video");
  for (const v of videos) {
    if (isRealVideoElement(v)) return true;
  }
  return false;
}

function scanDirectDomVideos() {
  const title = extractBestPageTitle() || cleanTitle(document.title) || "Video";
  let added = false;
  document.querySelectorAll("video").forEach((v) => {
    if (!isRealVideoElement(v)) return;
    const src = v.currentSrc || v.src || v.querySelector("source")?.src || "";
    if (!src || !src.startsWith("http")) return;
    if (detectedMedia.some((m) => m.url === src)) return;
    const extMatch = src.split("?")[0].match(/\.(mp4|webm|mkv|m3u8|mpd)$/i);
    const fmt = extMatch ? extMatch[1].toLowerCase() : "mp4";
    detectedMedia.push({
      id: "dom-vid-" + Math.random().toString(36).slice(2, 9),
      url: src,
      type: "video",
      format: fmt,
      quality: fmt.toUpperCase(),
      label: `🎬 Video (${fmt.toUpperCase()})`,
      itag: fmt,
      referrer: location.href,
      suggestedFilename: `${title}.${fmt === "m3u8" || fmt === "mpd" ? "mp4" : fmt}`,
    });
    added = true;
  });
  return added;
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

function createLogoSvg(sizePx = 16) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", String(sizePx));
  svg.setAttribute("height", String(sizePx));
  svg.setAttribute("viewBox", "0 0 1024 1024");
  svg.style.display = "block";
  svg.style.flexShrink = "0";

  const bg = document.createElementNS(ns, "rect");
  bg.setAttribute("x", "48");
  bg.setAttribute("y", "48");
  bg.setAttribute("width", "928");
  bg.setAttribute("height", "928");
  bg.setAttribute("rx", "220");
  bg.setAttribute("fill", "#4F46E5");

  const arrow = document.createElementNS(ns, "polygon");
  arrow.setAttribute("points", "438,188 586,188 586,438 736,438 512,700 288,438 438,438");
  arrow.setAttribute("fill", "#FFFFFF");

  const bolt = document.createElementNS(ns, "polygon");
  bolt.setAttribute("points", "542,212 456,376 518,376 476,520 572,342 510,342");
  bolt.setAttribute("fill", "#22D3EE");

  const tray = document.createElementNS(ns, "rect");
  tray.setAttribute("x", "268");
  tray.setAttribute("y", "748");
  tray.setAttribute("width", "488");
  tray.setAttribute("height", "78");
  tray.setAttribute("rx", "39");
  tray.setAttribute("fill", "#22D3EE");

  svg.appendChild(bg);
  svg.appendChild(arrow);
  svg.appendChild(bolt);
  svg.appendChild(tray);
  return svg;
}

function clampBarPosition(left, top, bar) {
  const bw = bar.offsetWidth || 210;
  const bh = bar.offsetHeight || 34;
  const maxLeft = Math.max(6, window.innerWidth - bw - 6);
  const maxTop = Math.max(6, window.innerHeight - bh - 6);
  return {
    left: Math.min(maxLeft, Math.max(6, left)),
    top: Math.min(maxTop, Math.max(6, top)),
  };
}

function positionFloatingUI(videoRect) {
  const bar = document.getElementById(BUTTON_ID);
  if (!bar) return;

  const bw = bar.offsetWidth || 210;
  let targetLeft;
  let targetTop;

  if (userDraggedPos) {
    const clamped = clampBarPosition(userDraggedPos.left, userDraggedPos.top, bar);
    userDraggedPos = clamped;
    targetLeft = clamped.left;
    targetTop = clamped.top;
  } else if (videoRect) {
    const rawLeft = videoRect.right - bw - 14;
    const rawTop = videoRect.top + 12;
    const clamped = clampBarPosition(rawLeft, rawTop, bar);
    targetLeft = clamped.left;
    targetTop = clamped.top;
  } else {
    return;
  }

  bar.style.setProperty("left", `${Math.round(targetLeft)}px`, "important");
  bar.style.setProperty("top", `${Math.round(targetTop)}px`, "important");
  bar.style.setProperty("right", "auto", "important");

  positionPanelRelativeToBar();
}

function positionPanelRelativeToBar() {
  const bar = document.getElementById(BUTTON_ID);
  const panel = document.getElementById(PANEL_ID);
  if (!bar || !panel) return;

  const br = bar.getBoundingClientRect();
  const pw = Math.min(420, window.innerWidth - 16);
  const ph = panel.offsetHeight || 260;

  let left = br.right - pw;
  left = Math.min(window.innerWidth - pw - 8, Math.max(8, left));

  let top = br.bottom + 8;
  if (top + ph > window.innerHeight - 8 && br.top - ph - 8 >= 8) {
    top = br.top - ph - 8;
  } else {
    top = Math.min(window.innerHeight - 80, Math.max(8, top));
  }

  panel.style.setProperty("left", `${Math.round(left)}px`, "important");
  panel.style.setProperty("top", `${Math.round(top)}px`, "important");
  panel.style.setProperty("right", "auto", "important");
}

function renderFloatingBar(videoRect) {
  injectStyles();
  const mountRoot = document.body || document.documentElement;
  let bar = document.getElementById(BUTTON_ID);
  if (!bar) {
    bar = document.createElement("div");
    bar.id = BUTTON_ID;
    bar.title = "Drag anywhere on screen • Double-click to reset to video";

    const grip = document.createElement("span");
    grip.className = "nf-grip";
    grip.textContent = "⋮⋮";

    const iconWrap = document.createElement("span");
    iconWrap.className = "nf-icon";
    iconWrap.appendChild(createLogoSvg(16));

    const textSpan = document.createElement("span");
    textSpan.className = "nf-text";
    textSpan.textContent = "Download Video / Media";

    const countSpan = document.createElement("span");
    countSpan.className = "nf-count";
    countSpan.id = "nf-count-badge";
    countSpan.textContent = "0";

    const dismissBtn = document.createElement("button");
    dismissBtn.className = "nf-bar-close";
    dismissBtn.type = "button";
    dismissBtn.title = "Hide on this page";
    dismissBtn.textContent = "✕";
    dismissBtn.addEventListener("pointerdown", (e) => {
      e.stopPropagation();
    });
    dismissBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      dismissedForHref = location.href;
      hideMediaUI();
    });

    bar.appendChild(grip);
    bar.appendChild(iconWrap);
    bar.appendChild(textSpan);
    bar.appendChild(countSpan);
    bar.appendChild(dismissBtn);

    // Drag anywhere across viewport (window-level tracking so fast mouse moves never drop)
    let startX = 0;
    let startY = 0;
    let origLeft = 0;
    let origTop = 0;

    bar.addEventListener("dragstart", (e) => e.preventDefault());

    bar.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      isDraggingBar = true;
      suppressNextClick = false;
      startX = e.clientX;
      startY = e.clientY;
      const r = bar.getBoundingClientRect();
      origLeft = r.left;
      origTop = r.top;
    });

    const onPointerMove = (e) => {
      if (!isDraggingBar) return;
      const dx = e.clientX - startX;
      const dy = e.clientY - startY;
      if (!suppressNextClick && Math.hypot(dx, dy) > 4) {
        suppressNextClick = true;
        bar.classList.add("nf-dragging");
      }
      if (suppressNextClick) {
        userDraggedPos = clampBarPosition(origLeft + dx, origTop + dy, bar);
        positionFloatingUI(null);
      }
    };

    const endDrag = () => {
      if (!isDraggingBar) return;
      isDraggingBar = false;
      bar.classList.remove("nf-dragging");
    };

    window.addEventListener("pointermove", onPointerMove, { capture: true });
    window.addEventListener("pointerup", endDrag, { capture: true });
    window.addEventListener("pointercancel", endDrag, { capture: true });

    bar.addEventListener("dblclick", (e) => {
      e.stopPropagation();
      userDraggedPos = null;
      const rect = findVisibleVideoRect();
      if (rect) positionFloatingUI(rect);
    });

    bar.addEventListener("click", (e) => {
      e.stopPropagation();
      if (suppressNextClick) {
        suppressNextClick = false;
        return;
      }
      togglePanel();
    });
  }

  if (bar.parentElement !== mountRoot) {
    mountRoot.appendChild(bar);
  }

  const badge = document.getElementById("nf-count-badge");
  if (badge) {
    badge.textContent = String(detectedMedia.length);
  }

  positionFloatingUI(videoRect);
  currentAnchor = mountRoot;
}

function renderPanel() {
  const mountRoot = document.body || document.documentElement;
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

  if (panel.parentElement !== mountRoot) {
    mountRoot.appendChild(panel);
  }

  panel.textContent = "";

  const headerEl = document.createElement("div");
  headerEl.className = "nf-panel-header";

  const titleEl = document.createElement("div");
  titleEl.className = "nf-panel-title";
  titleEl.appendChild(createLogoSvg(18));
  const titleText = document.createElement("span");
  titleText.textContent = `NovaFetch Streams (${detectedMedia.length})`;
  titleEl.appendChild(titleText);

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

        safeSendMessage(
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

function hideMediaUI() {
  const bar = document.getElementById(BUTTON_ID);
  if (bar) bar.remove();
  const panel = document.getElementById(PANEL_ID);
  if (panel) panel.remove();
  panelVisible = false;
  currentAnchor = null;
}

function togglePanel() {
  panelVisible = !panelVisible;
  const panel = document.getElementById(PANEL_ID);
  if (panel) {
    if (panelVisible) {
      panel.classList.add("nf-open");
      positionPanelRelativeToBar();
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
  if (!isContextValid() || dismissedForHref === location.href || !hasAnyVideoOnPage()) {
    hideMediaUI();
    return;
  }
  scanDirectDomVideos();
  if (detectedMedia.length === 0) {
    hideMediaUI();
    return;
  }
  const videoRect = findVisibleVideoRect();
  if (!videoRect && !userDraggedPos) {
    hideMediaUI();
    return;
  }
  renderFloatingBar(videoRect);
  renderPanel();
  if (panelVisible) {
    const panel = document.getElementById(PANEL_ID);
    if (panel) panel.classList.add("nf-open");
    positionPanelRelativeToBar();
  }
}

let scrollRafPending = false;
function schedulePositionSync() {
  if (scrollRafPending || isDraggingBar) return;
  scrollRafPending = true;
  requestAnimationFrame(() => {
    scrollRafPending = false;
    if (detectedMedia.length === 0 || !hasAnyVideoOnPage()) {
      hideMediaUI();
      return;
    }
    const videoRect = findVisibleVideoRect();
    if (!videoRect && !userDraggedPos) {
      hideMediaUI();
      return;
    }
    if (document.getElementById(BUTTON_ID)) {
      positionFloatingUI(videoRect);
    } else {
      updateMediaUI();
    }
  });
}

window.addEventListener("scroll", schedulePositionSync, { passive: true, capture: true });
window.addEventListener("resize", schedulePositionSync, { passive: true });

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
      safeSendMessage({
        action: "register_page_streams",
        streams: ytStreams,
      });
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
  if ((e.key === "Alt" || e.key === "Delete") && !bypassKeyHeld) {
    bypassKeyHeld = true;
    safeSendMessage({ action: "set_bypass_key", active: true });
  }
}, true);

window.addEventListener("keyup", (e) => {
  if ((e.key === "Alt" || e.key === "Delete") && bypassKeyHeld) {
    bypassKeyHeld = false;
    safeSendMessage({ action: "set_bypass_key", active: false });
  }
}, true);

window.addEventListener("blur", () => {
  if (bypassKeyHeld) {
    bypassKeyHeld = false;
    safeSendMessage({ action: "set_bypass_key", active: false });
  }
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
safeSendMessage({ action: "get_tab_media" }, (resp) => {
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
    safeSendMessage({
      action: "tab_navigated",
      newUrl: currentHref,
    });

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
  if (!isContextValid()) {
    if (domDebounceTimer) clearTimeout(domDebounceTimer);
    hideMediaUI();
    domObserver.disconnect();
    return;
  }
  handleSpaNavigation();

  // If mutations are exclusively within NovaFetch UI elements, ignore
  const isInternal = mutations.every((m) => {
    return m.target && m.target.nodeType === 1 && m.target.closest && (m.target.closest("#" + BUTTON_ID) || m.target.closest("#" + PANEL_ID));
  });
  if (isInternal) return;

  if (domDebounceTimer) clearTimeout(domDebounceTimer);
  domDebounceTimer = setTimeout(() => {
    if (!isContextValid()) {
      hideMediaUI();
      domObserver.disconnect();
      return;
    }
    syncRealTitleWithBackground();
    updateMediaUI();
    if (hasAnyVideoOnPage()) {
      checkYouTubeStreams();
    }
  }, 500);
});

// Clean up any stale floating UI from previous extension context on script load
hideMediaUI();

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
