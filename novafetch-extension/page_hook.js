/**
 * NovaFetch Page-World Stream Hook (MAIN world)
 * ==============================================
 * Lightweight non-blocking sniffer for fetch/XHR responses that inspects
 * actual Content-Type headers and anchored HLS/DASH magic signatures
 * (#EXTM3U / <MPD) without buffering large JSON/HTML/binary/SSE payloads.
 */
(() => {
  "use strict";
  if (window.__novafetchPageHookInstalled) return;
  window.__novafetchPageHookInstalled = true;

  const MAX_SEEN = 500;
  const MAX_PEEK_BYTES = 512;
  const SEEN = new Set();

  function rememberUrl(url) {
    if (SEEN.has(url)) return false;
    if (SEEN.size >= MAX_SEEN) {
      const first = SEEN.values().next().value;
      if (first !== undefined) SEEN.delete(first);
    }
    SEEN.add(url);
    return true;
  }

  function emitStream(url, kind, format, quality, label) {
    if (!url || typeof url !== "string" || !/^https?:\/\//i.test(url)) return;
    if (!rememberUrl(url)) return;
    const targetOrigin = location.origin && location.origin !== "null" ? location.origin : "*";
    try {
      window.postMessage(
        {
          source: "novafetch-page-hook",
          stream: {
            url,
            type: kind,
            format,
            quality,
            label,
            referrer: location.href,
          },
        },
        targetOrigin
      );
    } catch {}
  }

  function classifyResponseMeta(url, ctype, textSample) {
    const lowUrl = (url || "").toLowerCase();
    const lowType = (ctype || "").toLowerCase();
    const sample = (textSample || "").replace(/^\uFEFF/, "").trimStart();

    if (
      sample.startsWith("#EXTM3U") ||
      lowType.includes("mpegurl") ||
      /\.m3u8(\?|#|$)/i.test(lowUrl)
    ) {
      return { kind: "video", format: "m3u8", quality: "HLS", label: "🎬 Video (HLS Stream)" };
    }
    if (
      /^(<\?xml[^>]*>\s*)?<MPD[\s>]/i.test(sample) ||
      lowType.includes("dash+xml") ||
      /\.mpd(\?|#|$)/i.test(lowUrl)
    ) {
      return { kind: "video", format: "mpd", quality: "DASH", label: "🎬 Video (DASH Stream)" };
    }
    if (sample.startsWith("WEBVTT") || lowType.includes("text/vtt") || /\.(vtt|srt)(\?|#|$)/i.test(lowUrl)) {
      return { kind: "subtitle", format: "vtt", quality: "Subtitles", label: "💬 Subtitles (.vtt)" };
    }
    if (
      (lowType.startsWith("video/") && !lowType.includes("mp2t") && !/\.(ts|m4s)(\?|#|$)/i.test(lowUrl)) ||
      /\.(mp4|webm|mkv)(\?|#|$)/i.test(lowUrl)
    ) {
      return { kind: "video", format: "mp4", quality: "MP4", label: "🎬 Video Stream (MP4)" };
    }
    return null;
  }

  function shouldPeekContentType(lowType, lowUrl) {
    if (/\.(ts|m4s|mp4|webm|mkv|aac|mp3|ogg|flac|wav|woff2?|svg|png|jpe?g|gif|webp|js|css|json|html?|xml|pdf|zip)(\?|#|$)/i.test(lowUrl)) {
      return false;
    }
    if (!lowType) return true;
    // Never peek streaming SSE, JSON APIs, HTML documents, JS/CSS, or binary media
    if (
      lowType.startsWith("image/") ||
      lowType.startsWith("video/") ||
      lowType.startsWith("audio/") ||
      lowType.includes("event-stream") ||
      lowType.includes("json") ||
      lowType.includes("html") ||
      lowType.includes("javascript") ||
      lowType.includes("css") ||
      lowType.includes("multipart/") ||
      lowType.includes("font")
    ) {
      return false;
    }
    return lowType.includes("text/plain") || lowType.includes("octet-stream") || lowType.includes("mpegurl") || lowType.includes("xml");
  }

  async function peekFirstBytes(resp) {
    if (!resp.clone) return "";
    let clone;
    try {
      clone = resp.clone();
    } catch {
      return "";
    }
    const body = clone.body;
    if (!body || typeof body.getReader !== "function") return "";
    const reader = body.getReader();
    try {
      const { value, done } = await reader.read();
      if (done || !value) return "";
      const slice = value.byteLength > MAX_PEEK_BYTES ? value.subarray(0, MAX_PEEK_BYTES) : value;
      return new TextDecoder("utf-8", { fatal: false }).decode(slice);
    } finally {
      reader.cancel().catch(() => {});
    }
  }

  // 1. Hook window.fetch
  const origFetch = window.fetch;
  if (typeof origFetch === "function") {
    window.fetch = async function (...args) {
      const resp = await origFetch.apply(this, args);
      try {
        const reqUrl = resp.url || (typeof args[0] === "string" ? args[0] : args[0]?.url) || "";
        const ctype = resp.headers?.get("content-type") || "";
        const lowType = ctype.toLowerCase();
        const lowUrl = reqUrl.toLowerCase();
        const direct = classifyResponseMeta(reqUrl, ctype, "");
        if (direct) {
          emitStream(reqUrl, direct.kind, direct.format, direct.quality, direct.label);
        } else if (shouldPeekContentType(lowType, lowUrl)) {
          const clen = Number(resp.headers?.get("content-length") || 0);
          if (clen === 0 || clen <= 512 * 1024) {
            peekFirstBytes(resp)
              .then((sample) => {
                if (!sample) return;
                const found = classifyResponseMeta(reqUrl, ctype, sample);
                if (found) {
                  emitStream(reqUrl, found.kind, found.format, found.quality, found.label);
                }
              })
              .catch(() => {});
          }
        }
      } catch {}
      return resp;
    };
  }

  // 2. Hook XMLHttpRequest
  const OrigXHR = window.XMLHttpRequest;
  if (OrigXHR && OrigXHR.prototype) {
    const origOpen = OrigXHR.prototype.open;
    const origSend = OrigXHR.prototype.send;

    OrigXHR.prototype.open = function (method, url, ...rest) {
      try {
        this.__nfUrl = typeof url === "string" ? new URL(url, location.href).href : "";
      } catch {
        this.__nfUrl = typeof url === "string" ? url : "";
      }
      return origOpen.call(this, method, url, ...rest);
    };

    OrigXHR.prototype.send = function (...args) {
      this.addEventListener("load", function () {
        try {
          const finalUrl = this.responseURL || this.__nfUrl || "";
          const ctype = this.getResponseHeader ? (this.getResponseHeader("content-type") || "") : "";
          const lowType = ctype.toLowerCase();
          const lowUrl = finalUrl.toLowerCase();
          const direct = classifyResponseMeta(finalUrl, ctype, "");
          if (direct) {
            emitStream(finalUrl, direct.kind, direct.format, direct.quality, direct.label);
            return;
          }
          if (!shouldPeekContentType(lowType, lowUrl)) return;

          if (!this.responseType || this.responseType === "text") {
            const sample = (this.responseText || "").slice(0, MAX_PEEK_BYTES);
            const found = classifyResponseMeta(finalUrl, ctype, sample);
            if (found) emitStream(finalUrl, found.kind, found.format, found.quality, found.label);
          } else if (this.responseType === "arraybuffer" && this.response && this.response.byteLength <= 512 * 1024) {
            const sample = new TextDecoder().decode(new Uint8Array(this.response, 0, Math.min(MAX_PEEK_BYTES, this.response.byteLength)));
            const found = classifyResponseMeta(finalUrl, ctype, sample);
            if (found) emitStream(finalUrl, found.kind, found.format, found.quality, found.label);
          } else if (this.responseType === "blob" && this.response && this.response.size <= 512 * 1024 && this.response.slice) {
            this.response.slice(0, MAX_PEEK_BYTES).text().then((txt) => {
              const found = classifyResponseMeta(finalUrl, ctype, txt);
              if (found) emitStream(finalUrl, found.kind, found.format, found.quality, found.label);
            }).catch(() => {});
          }
        } catch {}
      });
      return origSend.apply(this, args);
    };
  }
})();
