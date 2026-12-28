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
let activeVideoEl = null;
let videoResizeObserver = null;
let lastBarPos = { left: 14, top: 14 };
let scrollBurstUntil = 0;
let scrollLockRafId = 0;
let activeIframeWindows = new Set();
let topFrameClaimed = false;
let iframeAnnounceTime = 0;
let outsideClickInstalled = false;
let lastDeepShadowScan = 0;

function getOutputExtension(item) {
  if (!item) return "mp4";
  const fmt = String(item.format || "").toLowerCase();
  if (item.type === "subtitle" || ["vtt", "srt", "ttml"].includes(fmt)) {
    return ["vtt", "srt", "ttml"].includes(fmt) ? fmt : "vtt";
  }
  if (item.type === "audio" || ["m4a", "mp3", "opus", "aac", "wav", "flac"].includes(fmt)) {
    return ["m4a", "mp3", "opus", "aac", "wav", "flac"].includes(fmt) ? fmt : "m4a";
  }
  if (["mkv", "webm", "mov"].includes(fmt)) return fmt;
  return "mp4";
}

function getStreamDedupKey(item) {
  const itag = String(item?.itag || "");
  if (itag && !["m3u8", "mpd", "mp4", "mkv", "webm", "stream", "best", "HLS", "DASH", "sub-generic"].includes(itag)) {
    return `${item.type || "video"}_${itag}`;
  }
  return `${item?.type || "video"}_${item?.url || ""}`;
}

function getMountRoot() {
  return document.fullscreenElement || document.documentElement || document.body;
}

function extractBalancedJsonObject(text, marker) {
  const idx = text.indexOf(marker);
  if (idx === -1) return null;
  const start = text.indexOf("{", idx + marker.length);
  if (start === -1) return null;
  let depth = 0;
  let inStr = false;
  let escaped = false;
  for (let i = start; i < text.length; i++) {
    const ch = text[i];
    if (inStr) {
      if (escaped) {
        escaped = false;
      } else if (ch === "\\") {
        escaped = true;
      } else if (ch === '"') {
        inStr = false;
      }
      continue;
    }
    if (ch === '"') inStr = true;
    else if (ch === "{") depth++;
    else if (ch === "}") {
      depth--;
      if (depth === 0) {
        return text.slice(start, i + 1);
      }
    }
  }
  return null;
}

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
    const maybePromise = chrome.runtime.sendMessage(message);
    if (maybePromise && typeof maybePromise.then === "function") {
      maybePromise.then(
        (resp) => {
          if (callback) callback(resp ?? null);
        },
        () => {
          if (callback) callback(null);
        }
      );
    } else if (callback) {
      callback(null);
    }
  } catch {
    if (callback) callback(null);
  }
}

const CSS = `
  #novafetch-floating-bar {
    position: fixed !important;
    z-index: 2147483647 !important;
    top: 0 !important;
    left: 0 !important;
    right: auto !important;
    bottom: auto !important;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 8px 5px 8px;
    background: linear-gradient(155deg, rgba(24, 27, 34, 0.80) 0%, rgba(10, 12, 16, 0.72) 100%);
    backdrop-filter: blur(22px) saturate(155%);
    -webkit-backdrop-filter: blur(22px) saturate(155%);
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 9999px;
    color: #F5F6F8;
    font-family: "Segoe UI Variable Text", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 11.5px;
    font-weight: 500;
    line-height: 1;
    cursor: pointer;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.24), 0 10px 28px rgba(0, 0, 0, 0.62);
    user-select: none;
    touch-action: none;
    opacity: 1;
    box-sizing: border-box;
    pointer-events: auto !important;
    will-change: transform;
    isolation: isolate;
    transition: border-color 0.16s ease, background 0.16s ease;
  }
  #novafetch-floating-bar:hover {
    background: linear-gradient(155deg, rgba(32, 36, 44, 0.88) 0%, rgba(14, 16, 21, 0.82) 100%);
    border-color: rgba(255, 255, 255, 0.30);
  }
  #novafetch-floating-bar.nf-dragging {
    cursor: grabbing !important;
    border-color: rgba(255, 255, 255, 0.42);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.32), 0 14px 36px rgba(0, 0, 0, 0.72);
  }
  #novafetch-floating-bar .nf-grip {
    color: rgba(255, 255, 255, 0.36);
    font-size: 10px;
    letter-spacing: -1px;
    padding-right: 1px;
    cursor: grab;
  }
  #novafetch-floating-bar .nf-icon {
    display: inline-flex;
    align-items: center;
  }
  #novafetch-floating-bar .nf-text {
    white-space: nowrap;
  }
  #novafetch-floating-bar .nf-count {
    background: #F4F5F7;
    color: #0A0B0E;
    padding: 2px 6px;
    border-radius: 9999px;
    font-size: 10px;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
  }
  #novafetch-floating-bar .nf-bar-close {
    background: transparent;
    border: none;
    color: rgba(255, 255, 255, 0.48);
    font-size: 11px;
    line-height: 1;
    cursor: pointer;
    padding: 2px 4px;
    border-radius: 9999px;
    margin-left: 1px;
  }
  #novafetch-floating-bar .nf-bar-close:hover {
    color: #F5F6F8;
    background: rgba(255, 255, 255, 0.14);
  }

  /* Smoked Liquid Glass Dropdown Panel */
  #novafetch-media-panel {
    position: fixed;
    z-index: 2147483647;
    top: 56px;
    left: 14px;
    width: 420px;
    max-width: calc(100vw - 16px);
    max-height: 430px;
    overflow-y: auto;
    background: linear-gradient(160deg, rgba(22, 24, 30, 0.86) 0%, rgba(9, 10, 14, 0.84) 100%);
    backdrop-filter: blur(30px) saturate(160%);
    -webkit-backdrop-filter: blur(30px) saturate(160%);
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 18px;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22), 0 24px 60px rgba(0, 0, 0, 0.82);
    color: #F5F6F8;
    font-family: "Segoe UI Variable Text", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 12px;
    padding: 13px;
    display: none;
    box-sizing: border-box;
  }
  #novafetch-media-panel.nf-open {
    display: block;
    animation: nfFadeIn 0.18s cubic-bezier(0.22, 1, 0.36, 1);
  }
  @keyframes nfFadeIn {
    from { opacity: 0; transform: translateY(-6px) scale(0.985); }
    to { opacity: 1; transform: translateY(0) scale(1); }
  }

  .nf-panel-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-bottom: 10px;
    margin-bottom: 10px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.09);
  }
  .nf-panel-title {
    font-weight: 500;
    letter-spacing: 0.01em;
    color: #F5F6F8;
    font-size: 12.5px;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .nf-panel-close {
    background: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.1);
    color: #B5BAC4;
    font-size: 12px;
    cursor: pointer;
    width: 24px;
    height: 24px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    border-radius: 9999px;
  }
  .nf-panel-close:hover {
    color: #fff;
    border-color: rgba(255, 255, 255, 0.28);
    background: rgba(255, 255, 255, 0.12);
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
    gap: 10px;
    padding: 9px 11px;
    background: rgba(255, 255, 255, 0.045);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 12px;
    transition: background 0.15s, border-color 0.15s;
  }
  .nf-media-item:hover {
    background: rgba(255, 255, 255, 0.08);
    border-color: rgba(255, 255, 255, 0.22);
  }
  .nf-item-info {
    display: flex;
    flex-direction: column;
    gap: 2px;
    max-width: 278px;
    min-width: 0;
  }
  .nf-item-label {
    font-weight: 500;
    color: #F5F6F8;
    font-size: 11.5px;
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .nf-item-sub {
    font-size: 10px;
    color: #767C89;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .nf-item-badge {
    padding: 1.5px 6px;
    background: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 9999px;
    color: #D4D9E2;
    font-size: 8.5px;
    font-weight: 600;
    text-transform: uppercase;
  }
  .nf-item-badge.vtt {
    background: rgba(110, 231, 183, 0.09);
    border-color: rgba(110, 231, 183, 0.28);
    color: #6EE7B7;
  }
  .nf-item-badge.audio {
    background: rgba(252, 211, 77, 0.09);
    border-color: rgba(252, 211, 77, 0.28);
    color: #FCD34D;
  }
  .nf-dl-btn {
    background: #F4F5F7;
    border: 1px solid rgba(255, 255, 255, 0.45);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.8), 0 4px 12px rgba(0, 0, 0, 0.35);
    color: #0A0B0E;
    padding: 5px 12px;
    border-radius: 9999px;
    font-size: 10.5px;
    font-weight: 600;
    cursor: pointer;
    transition: opacity 0.15s, transform 0.15s;
    white-space: nowrap;
  }
  .nf-dl-btn:hover {
    opacity: 0.92;
    transform: translateY(-0.5px);
  }
  .nf-dl-btn.nf-done {
    background: rgba(110, 231, 183, 0.18);
    border-color: rgba(110, 231, 183, 0.4);
    box-shadow: none;
    color: #6EE7B7;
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
  t = t.replace(/\s*[-–|:]\s*(YouTube|Vimeo)\s*$/i, "");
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
        m.suggestedFilename.startsWith("Media") ||
        m.suggestedFilename.startsWith("Video") ||
        m.suggestedFilename.startsWith("video")
      ) {
        const ext = getOutputExtension(m);
        const qSuffix = m.quality ? ` [${m.quality}]` : "";
        m.suggestedFilename = `${t}${qSuffix}.${ext}`;
      }
    }
    updateMediaUI();
  }
}

function queryVideosLight() {
  const light = Array.from(document.getElementsByTagName("video"));
  if (light.length > 0) return light;
  const now = performance.now();
  if (now - lastDeepShadowScan < 5000) return [];
  lastDeepShadowScan = now;
  return querySelectorAllDeep("video");
}

function querySelectorAllDeep(selector, root = document) {
  const results = [];
  const stack = [root];
  while (stack.length > 0) {
    const node = stack.pop();
    if (!node || typeof node.querySelectorAll !== "function") continue;
    try {
      node.querySelectorAll(selector).forEach((el) => results.push(el));
      node.querySelectorAll("*").forEach((el) => {
        if (el.shadowRoot) stack.push(el.shadowRoot);
      });
    } catch {}
  }
  return results;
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
  // Ignore short silent looping UI thumbnails / hero backgrounds unless full-length video (>15s)
  if (el.tagName === "VIDEO" && el.muted && el.loop && !el.controls) {
    const dur = Number(el.duration);
    if (!Number.isFinite(dur) || dur <= 15) {
      return false;
    }
  }
  return true;
}

function isVideoPlayerIframe(el) {
  if (window !== window.top || !el || el.tagName !== "IFRAME") return false;
  const style = window.getComputedStyle(el);
  if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") <= 0) {
    return false;
  }
  const rect = el.getBoundingClientRect();
  if (rect.width < 280 || rect.height < 160) return false;
  try {
    if (el.contentWindow && activeIframeWindows.has(el.contentWindow)) {
      return true;
    }
  } catch {}
  if (detectedMedia.length === 0) return false;
  const allowAttr = (el.getAttribute("allow") || "").toLowerCase();
  const hasAttrs = el.allowFullscreen || el.hasAttribute("allowfullscreen") || allowAttr.includes("fullscreen") || allowAttr.includes("autoplay");
  const srcLow = (el.getAttribute("src") || "").toLowerCase();
  const isEmbedSrc = /\/(e|embed|player|watch|v)\//i.test(srcLow) || /(youtube|vimeo|playdrive|bunny|stream|jwplayer)/i.test(srcLow);
  return Boolean(hasAttrs || isEmbedSrc);
}

function findPlayerIframeElement() {
  if (window !== window.top) return null;
  let best = null;
  let bestArea = 0;
  document.querySelectorAll("iframe").forEach((fr) => {
    if (!isVideoPlayerIframe(fr)) return;
    const r = fr.getBoundingClientRect();
    const visW = Math.max(0, Math.min(window.innerWidth, r.right) - Math.max(0, r.left));
    const visH = Math.max(0, Math.min(window.innerHeight, r.bottom) - Math.max(0, r.top));
    const visArea = visW * visH;
    if (visH >= 60 && visArea > bestArea) {
      bestArea = visArea;
      best = fr;
    }
  });
  return best;
}

function pickActiveVideoAndAnchor() {
  const candidates = [];
  if (location.hostname.includes("youtube.com")) {
    const yt = document.querySelector("#movie_player, .html5-video-player");
    if (yt) candidates.push(yt);
  }
  queryVideosLight().forEach((v) => candidates.push(v));

  let bestEl = null;
  let bestScore = 0;

  for (const el of candidates) {
    if (!isRealVideoElement(el)) continue;
    const r = el.getBoundingClientRect();
    const totalArea = Math.max(1, r.width * r.height);
    const visW = Math.max(0, Math.min(window.innerWidth, r.right) - Math.max(0, r.left));
    const visH = Math.max(0, Math.min(window.innerHeight, r.bottom) - Math.max(0, r.top));
    const visArea = visW * visH;
    if (!userDraggedPos && (visH < 40 || visW < 60)) {
      continue;
    }

    let score = visArea;
    if (el.tagName === "VIDEO" && !el.paused && visArea >= totalArea * 0.35) {
      score *= 1.5;
    }
    if (el === activeVideoEl && visArea >= totalArea * 0.45) {
      score *= 1.25;
    }
    if (score > bestScore) {
      bestScore = score;
      bestEl = el;
    }
  }

  if (!bestEl) {
    const frameEl = findPlayerIframeElement();
    if (frameEl) {
      return {
        videoEl: frameEl,
        rect: frameEl.getBoundingClientRect(),
      };
    }
    return null;
  }

  return {
    videoEl: bestEl,
    rect: bestEl.getBoundingClientRect(),
  };
}

function findVisibleVideoRect() {
  const target = pickActiveVideoAndAnchor();
  return target ? target.rect : null;
}

function hasAnyVideoOnPage() {
  if (location.hostname.includes("youtube.com") && isRealVideoElement(document.querySelector("#movie_player, .html5-video-player"))) {
    return true;
  }
  const videos = queryVideosLight();
  for (const v of videos) {
    if (isRealVideoElement(v)) return true;
  }
  if (findPlayerIframeElement()) {
    return true;
  }
  return false;
}

function scanPerformanceResources() {
  if (typeof performance === "undefined" || !performance.getEntriesByType) return false;
  const title = extractBestPageTitle() || cleanTitle(document.title) || "Video";
  let added = false;
  try {
    const entries = performance.getEntriesByType("resource");
    for (const entry of entries) {
      const u = entry?.name || "";
      if (!u.startsWith("http")) continue;
      const low = u.toLowerCase();
      if (/\.(ts|m4s|js|css|png|jpg|jpeg|svg|woff2?)(\?|$)/i.test(low)) continue;
      let item = null;
      if (low.includes(".m3u8")) {
        item = { type: "video", format: "m3u8", quality: "HLS", label: "🎬 Video (HLS Stream .m3u8)" };
      } else if (low.includes(".mpd")) {
        item = { type: "video", format: "mpd", quality: "DASH", label: "🎬 Video (DASH Stream .mpd)" };
      } else if (/\.(mp4|webm|mkv)(\?|$)/i.test(low)) {
        item = { type: "video", format: "mp4", quality: "MP4", label: "🎬 Video (Direct MP4)" };
      } else if (/\.(vtt|srt)(\?|$)/i.test(low)) {
        item = { type: "subtitle", format: "vtt", quality: "Subtitles", label: "💬 Subtitles (.vtt)" };
      }
      if (item && !detectedMedia.some((m) => m.url === u)) {
        const ext = item.format === "vtt" ? "vtt" : "mp4";
        detectedMedia.push({
          id: "perf-" + Math.random().toString(36).slice(2, 9),
          url: u,
          ...item,
          itag: item.format,
          referrer: location.href,
          suggestedFilename: `${title}.${ext}`,
        });
        added = true;
      }
    }
  } catch {}
  return added;
}

function scanDirectDomVideos() {
  const title = extractBestPageTitle() || cleanTitle(document.title) || "Video";
  let added = false;
  let hasActiveVideoWithSrc = false;

  queryVideosLight().forEach((v) => {
    if (!isRealVideoElement(v)) return;
    const src = v.currentSrc || v.src || v.querySelector("source")?.src || "";
    if (src || v.readyState >= 1) {
      hasActiveVideoWithSrc = true;
    }

    // Collect HTML5 subtitle tracks (<track src="*.vtt">)
    v.querySelectorAll("track[src]").forEach((tr) => {
      const tUrl = tr.src || "";
      if (tUrl.startsWith("http") && !detectedMedia.some((m) => m.url === tUrl)) {
        const lang = tr.label || tr.srclang || "Subtitles";
        detectedMedia.push({
          id: "dom-sub-" + Math.random().toString(36).slice(2, 9),
          url: tUrl,
          type: "subtitle",
          format: "vtt",
          quality: lang,
          label: `💬 ${lang} Subtitles`,
          itag: `sub-${lang}`,
          referrer: location.href,
          suggestedFilename: `${title} [${lang}].vtt`,
        });
        added = true;
      }
    });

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

  if (scanPerformanceResources()) {
    added = true;
  }

  // Remove generic page-stream fallback once any concrete media stream is discovered
  const hasRealStream = detectedMedia.some((m) => !String(m.id || "").startsWith("dom-page-vid"));
  if (hasRealStream) {
    detectedMedia = detectedMedia.filter((m) => !String(m.id || "").startsWith("dom-page-vid"));
  } else if ((hasActiveVideoWithSrc || findPlayerIframeElement()) && detectedMedia.length === 0) {
    const frameEl = findPlayerIframeElement();
    const targetUrl = frameEl?.getAttribute("src") || location.href;
    detectedMedia.push({
      id: "dom-page-vid",
      url: targetUrl,
      type: "video",
      format: "mp4",
      quality: "Page Stream",
      label: "🎬 Capture Playing Video",
      itag: "best",
      referrer: location.href,
      suggestedFilename: `${title}.mp4`,
    });
    added = true;
  }

  return added;
}

// Listen for MAIN-world page_hook.js captures & cross-origin iframe video signals
window.addEventListener("message", (event) => {
  if (!event.data || typeof event.data !== "object") return;

  if (event.data.source === "novafetch-iframe-active" && window === window.top) {
    if (event.source) activeIframeWindows.add(event.source);
    try {
      const origin = event.origin && event.origin !== "null" ? event.origin : "*";
      event.source?.postMessage({ source: "novafetch-top-claimed" }, origin);
    } catch {}
    if (Array.isArray(event.data.streams)) {
      const map = new Map(detectedMedia.map((m) => [getStreamDedupKey(m), m]));
      for (const st of event.data.streams) {
        if (st && typeof st.url === "string" && /^https?:\/\//i.test(st.url)) {
          const k = getStreamDedupKey(st);
          if (!map.has(k)) {
            map.set(k, st);
          }
        }
      }
      detectedMedia = Array.from(map.values());
    }
    updateMediaUI();
    return;
  }

  if (event.data.source === "novafetch-top-claimed" && window !== window.top && event.source === window.top) {
    topFrameClaimed = true;
    if (!document.fullscreenElement) {
      hideMediaUI();
    }
    return;
  }

  if (event.source !== window || event.data.source !== "novafetch-page-hook") {
    return;
  }
  const s = event.data.stream;
  if (!s || typeof s.url !== "string" || !/^https?:\/\//i.test(s.url)) return;
  const title = extractBestPageTitle() || cleanTitle(document.title) || "Video";
  const ext = getOutputExtension(s);
  const item = {
    id: "hook-" + Math.random().toString(36).slice(2, 9),
    url: s.url,
    type: s.type || "video",
    format: s.format || "mp4",
    quality: s.quality || "Stream",
    label: s.label || "🎬 Video Stream",
    itag: s.format || "stream",
    referrer: s.referrer || location.href,
    suggestedFilename: `${title}.${ext}`,
  };
  if (!detectedMedia.some((m) => m.url === item.url)) {
    detectedMedia = detectedMedia.filter((m) => !String(m.id || "").startsWith("dom-page-vid"));
    detectedMedia.push(item);
    safeSendMessage({ action: "register_page_streams", streams: [item] });
    updateMediaUI();
  }
});

// ── YouTube Native Format Extraction ──────────────────────────────────────────

function extractYouTubeFormats() {
  if (!location.hostname.includes("youtube.com")) return [];

  let data = null;
  const scripts = document.querySelectorAll("script");
  for (const s of scripts) {
    const text = s.textContent || "";
    if (text.includes("ytInitialPlayerResponse =")) {
      const rawJson = extractBalancedJsonObject(text, "ytInitialPlayerResponse");
      if (rawJson) {
        try {
          data = JSON.parse(rawJson);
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
  bg.setAttribute("x", "44");
  bg.setAttribute("y", "44");
  bg.setAttribute("width", "936");
  bg.setAttribute("height", "936");
  bg.setAttribute("rx", "224");
  bg.setAttribute("fill", "#0D0F14");
  bg.setAttribute("stroke", "rgba(255,255,255,0.28)");
  bg.setAttribute("stroke-width", "18");

  const ring = document.createElementNS(ns, "circle");
  ring.setAttribute("cx", "512");
  ring.setAttribute("cy", "512");
  ring.setAttribute("r", "326");
  ring.setAttribute("fill", "none");
  ring.setAttribute("stroke", "rgba(255,255,255,0.12)");
  ring.setAttribute("stroke-width", "10");

  const arrow = document.createElementNS(ns, "polygon");
  arrow.setAttribute("points", "444,200 580,200 580,444 726,444 512,692 298,444 444,444");
  arrow.setAttribute("fill", "#F5F6F8");

  const bolt = document.createElementNS(ns, "polygon");
  bolt.setAttribute("points", "540,224 456,384 516,384 478,518 570,348 508,348");
  bolt.setAttribute("fill", "#0D0F14");

  const tray = document.createElementNS(ns, "rect");
  tray.setAttribute("x", "284");
  tray.setAttribute("y", "746");
  tray.setAttribute("width", "456");
  tray.setAttribute("height", "68");
  tray.setAttribute("rx", "34");
  tray.setAttribute("fill", "#E8EBF1");

  svg.appendChild(bg);
  svg.appendChild(ring);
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

function positionFloatingUI(target) {
  const bar = document.getElementById(BUTTON_ID);
  if (!bar) return;

  const topLayerRoot = getMountRoot();
  if (bar.parentElement !== topLayerRoot) {
    topLayerRoot.appendChild(bar);
  }

  const bw = bar.offsetWidth || 135;
  const bh = bar.offsetHeight || 28;
  let targetLeft;
  let targetTop;

  if (userDraggedPos) {
    const clamped = clampBarPosition(userDraggedPos.left, userDraggedPos.top, bar);
    userDraggedPos = clamped;
    targetLeft = clamped.left;
    targetTop = clamped.top;
  } else if (target && target.rect) {
    // Place in frontmost layer directly ABOVE the video box (upper-right edge), never hidden behind site overlays
    const rawLeft = target.rect.right - bw;
    const rawTop = target.rect.top - bh - 5;
    const maxLeft = Math.max(6, window.innerWidth - bw - 6);
    const maxTop = Math.max(6, window.innerHeight - bh - 6);
    targetLeft = Math.min(maxLeft, Math.max(6, rawLeft));
    targetTop = Math.min(maxTop, Math.max(6, rawTop));
  } else {
    return;
  }

  const rx = Math.round(targetLeft);
  const ry = Math.round(targetTop);
  lastBarPos = { left: rx, top: ry };
  bar.style.setProperty("transform", `translate3d(${rx}px, ${ry}px, 0)`, "important");

  if (panelVisible) {
    positionPanelRelativeToBar();
  }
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

function renderFloatingBar(target) {
  injectStyles();
  const mountRoot = getMountRoot();
  let bar = document.getElementById(BUTTON_ID);
  if (!bar) {
    bar = document.createElement("div");
    bar.id = BUTTON_ID;
    bar.title = "Click for streams • Drag to move • Double-click to re-lock to video";

    const grip = document.createElement("span");
    grip.className = "nf-grip";
    grip.textContent = "⋮⋮";

    const iconWrap = document.createElement("span");
    iconWrap.className = "nf-icon";
    iconWrap.appendChild(createLogoSvg(14));

    const textSpan = document.createElement("span");
    textSpan.className = "nf-text";
    textSpan.textContent = "Download";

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
    dismissBtn.addEventListener("mousedown", (e) => e.stopPropagation());
    dismissBtn.addEventListener("mouseup", (e) => e.stopPropagation());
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
    bar.addEventListener("mousedown", (e) => e.stopPropagation());
    bar.addEventListener("mouseup", (e) => e.stopPropagation());

    bar.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      isDraggingBar = true;
      suppressNextClick = false;
      startX = e.clientX;
      startY = e.clientY;
      const r = bar.getBoundingClientRect();
      origLeft = Number.isFinite(r.left) ? r.left : lastBarPos.left;
      origTop = Number.isFinite(r.top) ? r.top : lastBarPos.top;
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
      const curTarget = pickActiveVideoAndAnchor();
      if (curTarget) positionFloatingUI(curTarget);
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

  if (target?.videoEl && target.videoEl !== activeVideoEl) {
    activeVideoEl = target.videoEl;
    if (typeof ResizeObserver !== "undefined") {
      if (!videoResizeObserver) {
        videoResizeObserver = new ResizeObserver(() => schedulePositionSync());
      } else {
        videoResizeObserver.disconnect();
      }
      videoResizeObserver.observe(activeVideoEl);
    }
  }

  positionFloatingUI(target);
  currentAnchor = mountRoot;
}

function renderPanel() {
  const mountRoot = getMountRoot();
  let panel = document.getElementById(PANEL_ID);
  if (!panel) {
    panel = document.createElement("div");
    panel.id = PANEL_ID;
  }
  if (!outsideClickInstalled) {
    outsideClickInstalled = true;
    document.addEventListener("click", (e) => {
      const activePanel = document.getElementById(PANEL_ID);
      if (!activePanel) return;
      if (!activePanel.contains(e.target) && e.target.id !== BUTTON_ID && !e.target.closest?.("#" + BUTTON_ID)) {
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
  if (videoResizeObserver) {
    videoResizeObserver.disconnect();
  }
  if (scrollLockRafId) {
    cancelAnimationFrame(scrollLockRafId);
    scrollLockRafId = 0;
  }
  panelVisible = false;
  currentAnchor = null;
  activeVideoEl = null;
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

  // If running inside an embedded player iframe, delegate positioning above the iframe to top frame unless in fullscreen
  if (window !== window.top && !document.fullscreenElement) {
    const now = performance.now();
    if (now - iframeAnnounceTime > 800) {
      iframeAnnounceTime = now;
      try {
        window.top.postMessage(
          { source: "novafetch-iframe-active", href: location.href, streams: detectedMedia },
          "*"
        );
      } catch {}
    }
    if (topFrameClaimed) {
      hideMediaUI();
      return;
    }
  }

  if (detectedMedia.length === 0) {
    hideMediaUI();
    return;
  }
  const target = pickActiveVideoAndAnchor();
  if (!target && !userDraggedPos) {
    hideMediaUI();
    return;
  }
  renderFloatingBar(target);
  renderPanel();
  if (panelVisible) {
    const panel = document.getElementById(PANEL_ID);
    if (panel) panel.classList.add("nf-open");
    positionPanelRelativeToBar();
  }
}

function schedulePositionSync() {
  if (isDraggingBar) return;
  if (detectedMedia.length === 0 || !hasAnyVideoOnPage()) {
    hideMediaUI();
    return;
  }
  const target = pickActiveVideoAndAnchor();
  if (!target && !userDraggedPos) {
    hideMediaUI();
    return;
  }
  if (target?.videoEl) {
    activeVideoEl = target.videoEl;
  }
  if (document.getElementById(BUTTON_ID)) {
    positionFloatingUI(target);
  } else {
    updateMediaUI();
  }
}

function startScrollLockBurst() {
  scrollBurstUntil = performance.now() + 260;
  schedulePositionSync();
  if (scrollLockRafId) return;

  const tick = () => {
    scrollLockRafId = 0;
    if (isDraggingBar || !document.getElementById(BUTTON_ID)) return;
    if (!userDraggedPos && activeVideoEl && document.contains(activeVideoEl)) {
      const r = activeVideoEl.getBoundingClientRect();
      const visH = Math.max(0, Math.min(window.innerHeight, r.bottom) - Math.max(0, r.top));
      if (visH >= 40) {
        positionFloatingUI({ videoEl: activeVideoEl, rect: r });
      } else {
        schedulePositionSync();
      }
    }
    if (performance.now() < scrollBurstUntil) {
      scrollLockRafId = requestAnimationFrame(tick);
    } else {
      schedulePositionSync();
    }
  };
  scrollLockRafId = requestAnimationFrame(tick);
}

window.addEventListener("scroll", startScrollLockBurst, { passive: true, capture: true });
window.addEventListener("wheel", startScrollLockBurst, { passive: true, capture: true });
window.addEventListener("touchmove", startScrollLockBurst, { passive: true, capture: true });
window.addEventListener("resize", schedulePositionSync, { passive: true });
document.addEventListener("loadedmetadata", () => updateMediaUI(), true);
document.addEventListener("playing", () => updateMediaUI(), true);
document.addEventListener("fullscreenchange", () => updateMediaUI(), true);

// Periodic heartbeat for lazy-initialized players & Shadow DOM videos
const nfHeartbeat = setInterval(() => {
  if (!isContextValid()) {
    clearInterval(nfHeartbeat);
    hideMediaUI();
    return;
  }
  if (hasAnyVideoOnPage() || activeIframeWindows.size > 0) {
    updateMediaUI();
  }
}, 1200);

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
  "iso","img","bin","png","jpg","jpeg","webp","torrent"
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
    if (!absUrl.startsWith("http://") && !absUrl.startsWith("https://") && !absUrl.startsWith("magnet:?")) return;
    if (seen.has(absUrl)) return;
    seen.add(absUrl);

    let ext = "";
    let filename = "";
    if (absUrl.startsWith("magnet:?")) {
      ext = "torrent";
      try {
        const dn = new URLSearchParams(absUrl.slice(8)).get("dn");
        filename = dn ? decodeURIComponent(dn) : "Magnet Torrent";
      } catch {
        filename = "Magnet Torrent";
      }
    } else {
      try {
        const p = new URL(absUrl).pathname;
        filename = decodeURIComponent(p.split("/").filter(Boolean).pop() || "");
        const dot = filename.lastIndexOf(".");
        ext = dot !== -1 ? filename.slice(dot + 1).toLowerCase() : "";
      } catch {}
    }

    links.push({
      url: absUrl,
      label: (text || filename || absUrl).trim().slice(0, 80),
      filename,
      ext,
      tag: absUrl.startsWith("magnet:?") ? "torrent" : tagHint,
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

// Route magnet:? clicks to NovaFetch Desktop (hold Alt/Delete to bypass)
document.addEventListener("click", (e) => {
  if (bypassKeyHeld || e.altKey || e.button !== 0) return;
  const anchor = e.target?.closest ? e.target.closest("a[href]") : null;
  if (!anchor) return;
  const href = anchor.getAttribute("href") || "";
  if (href.toLowerCase().startsWith("magnet:?")) {
    e.preventDefault();
    safeSendMessage({
      action: "download_media_item",
      url: href,
      referrer: location.href,
    });
  }
}, true);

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
      map.set(getStreamDedupKey(item), item);
    }
    for (const item of msg.mediaList) {
      if (bestTitle && !isGenericTitle(bestTitle)) {
        const isGenericName = !item.suggestedFilename ||
          item.suggestedFilename.startsWith("Media") ||
          item.suggestedFilename.startsWith("Video") ||
          item.suggestedFilename.startsWith("video");
        if (isGenericName) {
          const ext = getOutputExtension(item);
          const qSuffix = item.quality ? ` [${item.quality}]` : "";
          item.suggestedFilename = `${bestTitle}${qSuffix}.${ext}`;
        }
      }
      map.set(getStreamDedupKey(item), item);
    }
    detectedMedia = Array.from(map.values());
    updateMediaUI();
    return false;
  }
  return false;
});

// Initial load check
safeSendMessage({ action: "get_tab_media" }, (resp) => {
  if (resp?.ok && Array.isArray(resp.mediaList) && resp.mediaList.length > 0) {
    const bestTitle = extractBestPageTitle();
    detectedMedia = resp.mediaList;
    if (bestTitle && !isGenericTitle(bestTitle)) {
      for (const item of detectedMedia) {
        const isGenericName = !item.suggestedFilename ||
          item.suggestedFilename.startsWith("Media") ||
          item.suggestedFilename.startsWith("Video") ||
          item.suggestedFilename.startsWith("video");
        if (isGenericName) {
          const ext = getOutputExtension(item);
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
