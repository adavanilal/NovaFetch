/**
 * NovaFetch Extension — Popup Script
 * Displays live detected media streams on active tab & dispatches to NovaFetch.
 */
"use strict";

const hostDot     = document.getElementById("hostDot");
const hostStatus  = document.getElementById("hostStatus");
const mediaListEl = document.getElementById("mediaList");
const streamCount = document.getElementById("streamCount");
const urlInput    = document.getElementById("urlInput");
const enqueueBtn  = document.getElementById("enqueueBtn");
const result      = document.getElementById("result");

let activeTabId = null;
let currentItems = [];
let activeFilter = "all";

function showResult(text, isOk) {
  result.textContent = text;
  result.className   = `result ${isOk ? "ok" : "err"}`;
  result.style.display = "block";
}

// ── Filter Tabs ───────────────────────────────────────────────────────────────
document.querySelectorAll(".filter-tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".filter-tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    activeFilter = tab.getAttribute("data-type") || "all";
    renderStreams();
  });
});

function getItemType(m) {
  if (m.type === "subtitle" || m.format === "vtt" || m.format === "srt" || m.format === "ttml") {
    return "subtitle";
  }
  if (
    m.type === "audio" ||
    m.format === "mp3" ||
    m.format === "m4a" ||
    m.format === "aac" ||
    m.format === "wav" ||
    m.itag === "140" ||
    m.itag === "251" ||
    m.itag === "250" ||
    m.itag === "249"
  ) {
    return "audio";
  }
  return "video";
}

// ── 1. Ping Native Host ───────────────────────────────────────────────────────
chrome.runtime.sendMessage({ action: "ping_host" }, (resp) => {
  if (chrome.runtime.lastError || !resp?.ok) {
    hostDot.className      = "dot red";
    hostStatus.textContent = "Native bridge offline — install.py";
  } else {
    hostDot.className      = "dot green";
    hostStatus.textContent = `Connected (Host v${resp.hostVersion ?? "1"})`;
  }
});

// ── 2. Load Streams for Active Tab ────────────────────────────────────────────
chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
  if (!tabs || !tabs[0]) return;
  activeTabId = tabs[0].id;
  loadTabStreams(activeTabId);
});

function loadTabStreams(tabId) {
  chrome.tabs.sendMessage(tabId, { action: "get_page_title" }, (titleResp) => {
    const realTitle = titleResp?.ok && titleResp.title ? titleResp.title : null;

    chrome.runtime.sendMessage({ action: "get_tab_media", tabId: tabId }, (resp) => {
      if (resp?.ok && Array.isArray(resp.mediaList) && resp.mediaList.length > 0) {
        currentItems = resp.mediaList;
        if (realTitle) {
          currentItems.forEach((m) => {
            const itemType = getItemType(m);
            let ext = "mp4";
            if (itemType === "subtitle") ext = m.format || "vtt";
            else if (itemType === "audio") ext = m.format === "mp3" ? "mp3" : "m4a";

            const qSuffix = m.quality ? ` [${m.quality}]` : "";
            m.suggestedFilename = `${realTitle}${qSuffix}.${ext}`;
          });
        }
        renderStreams();
      } else {
        currentItems = [];
        mediaListEl.innerHTML = `<div class="empty-media">Play the video on this page to detect streams (.m3u8, .mp4, audio, subtitles).</div>`;
        streamCount.textContent = "0 found";
      }
    });
  });
}

function renderStreams() {
  const filtered = currentItems.filter((m) => {
    if (activeFilter === "all") return true;
    return getItemType(m) === activeFilter;
  });

  streamCount.textContent = `${filtered.length} found`;

  if (filtered.length === 0) {
    mediaListEl.innerHTML = `<div class="empty-media">No ${activeFilter === "all" ? "media" : activeFilter} streams detected on this page.</div>`;
    return;
  }

  let html = "";
  filtered.forEach((m, idx) => {
    const itemType = getItemType(m);
    let icon = "🎬";
    let badgeClass = "media-badge";
    if (itemType === "subtitle") {
      icon = "💬";
      badgeClass = "media-badge vtt";
    } else if (itemType === "audio") {
      icon = "🎵";
      badgeClass = "media-badge audio";
    }

    const badgeText = m.quality || (m.format ? m.format.toUpperCase() : itemType.toUpperCase());

    html += `
      <div class="media-item">
        <div class="media-info">
          <div class="media-name">
            <span>${icon}</span>
            <span>${m.label || m.quality || "Media Stream"}</span>
            <span class="${badgeClass}">${badgeText}</span>
          </div>
          <div class="media-url" title="${m.url}">${m.suggestedFilename || m.url}</div>
        </div>
        <button class="media-btn" data-idx="${idx}">
          ⬇ Download
        </button>
      </div>
    `;
  });

  mediaListEl.innerHTML = html;

  mediaListEl.querySelectorAll(".media-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.getAttribute("data-idx"), 10);
      const item = filtered[idx];
      if (!item) return;

      btn.textContent = "Sending…";
      btn.disabled = true;

      chrome.runtime.sendMessage(
        {
          action: "download_media_item",
          url: item.url,
          formatId: item.itag || (getItemType(item) === "audio" ? "bestaudio" : ""),
          referrer: item.referrer,
          filename: item.suggestedFilename,
        },
        (resp) => {
          if (resp?.ok) {
            btn.textContent = "✓ Queued";
            btn.classList.add("done");
            showResult(`✓ Queued in NovaFetch Desktop: ${item.label || item.quality}`, true);
          } else {
            btn.textContent = "Failed";
            btn.disabled = false;
            showResult(`✗ ${resp?.error ?? "Failed to queue"}`, false);
          }
        }
      );
    });
  });
}

// ── 3. Manual Enqueue ─────────────────────────────────────────────────────────
enqueueBtn.addEventListener("click", () => {
  const url = urlInput.value.trim();
  if (!url.startsWith("http://") && !url.startsWith("https://")) {
    showResult("Please enter an http:// or https:// URL", false);
    return;
  }
  enqueueBtn.disabled    = true;
  enqueueBtn.textContent = "Sending…";
  result.style.display   = "none";

  chrome.runtime.sendMessage({ action: "manual_enqueue", url }, (resp) => {
    enqueueBtn.disabled    = false;
    enqueueBtn.textContent = "Send to NovaFetch";
    if (resp?.ok) {
      showResult("✓ Queued in NovaFetch Desktop!", true);
      urlInput.value = "";
    } else {
      showResult(`✗ ${resp?.error ?? "Unknown error"}`, false);
    }
  });
});

urlInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") enqueueBtn.click();
});
