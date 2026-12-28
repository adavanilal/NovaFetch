/**
 * NovaFetch Extension — Popup Script
 * Displays live detected media streams, Page Links batch grabber, and settings.
 */
"use strict";

const hostDot = document.getElementById("hostDot");
const hostStatus = document.getElementById("hostStatus");
const mediaListEl = document.getElementById("mediaList");
const streamCount = document.getElementById("streamCount");
const urlInput = document.getElementById("urlInput");
const enqueueBtn = document.getElementById("enqueueBtn");
const refreshBtn = document.getElementById("refreshBtn");
const result = document.getElementById("result");
const thresholdToggle = document.getElementById("thresholdToggle");
const batchControls = document.getElementById("batchControls");
const linkFilterInput = document.getElementById("linkFilterInput");
const selectAllLinksBtn = document.getElementById("selectAllLinksBtn");
const downloadSelectedBtn = document.getElementById("downloadSelectedBtn");

let activeTabId = null;
let activeTabUrl = "";
let currentItems = [];
let pageLinks = [];
let activeFilter = "all";

function showResult(text, isOk) {
  result.textContent = text;
  result.className = `result ${isOk ? "ok" : "err"}`;
  result.style.display = "block";
}

function safeSendMessage(message, callback) {
  try {
    const maybePromise = chrome.runtime.sendMessage(message);
    if (maybePromise && typeof maybePromise.then === "function") {
      maybePromise.then(
        (resp) => {
          if (callback) callback(resp ?? null, null);
        },
        (err) => {
          if (callback) callback(null, err);
        }
      );
    } else if (callback) {
      callback(null, null);
    }
  } catch (err) {
    if (callback) callback(null, err);
  }
}

// ── Settings (>10 MB Threshold) ───────────────────────────────────────────────
chrome.storage.local.get("nfSettings").then((res) => {
  const settings = res?.nfSettings || {};
  thresholdToggle.checked = Boolean(settings.thresholdEnabled);
}).catch(() => {});

thresholdToggle.addEventListener("change", () => {
  chrome.storage.local.get("nfSettings").then((res) => {
    const next = {
      autoCapture: true,
      minSizeMb: 10,
      ...(res?.nfSettings || {}),
      thresholdEnabled: thresholdToggle.checked,
    };
    return chrome.storage.local.set({ nfSettings: next });
  }).catch(() => {});
});

// ── Filter Tabs ───────────────────────────────────────────────────────────────
document.querySelectorAll(".filter-tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".filter-tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    activeFilter = tab.getAttribute("data-type") || "all";

    if (activeFilter === "links") {
      batchControls.classList.add("visible");
      loadPageLinks();
    } else {
      batchControls.classList.remove("visible");
      renderStreams();
    }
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
    ["140", "251", "250", "249"].includes(m.itag)
  ) {
    return "audio";
  }
  return "video";
}

// ── 1. Ping Native Host & Desktop Daemon ──────────────────────────────────────
safeSendMessage({ action: "ping_host" }, (resp, err) => {
  if (err || !resp?.ok) {
    hostDot.className = "dot red";
    hostStatus.textContent = "Native bridge offline — launch NovaFetch";
  } else if (resp.daemonOnline === false) {
    hostDot.className = "dot amber";
    hostStatus.textContent = `Host v${resp.hostVersion ?? "2"} OK — Desktop offline`;
  } else {
    hostDot.className = "dot green";
    hostStatus.textContent = `Connected (Desktop v${resp.daemonVersion ?? "1.2.0"})`;
  }
});

// ── 2. Load Streams for Active Tab ────────────────────────────────────────────
chrome.tabs.query({ active: true, currentWindow: true }).then((tabs) => {
  if (!tabs || !tabs[0]) return;
  activeTabId = tabs[0].id;
  activeTabUrl = tabs[0].url || "";
  loadTabStreams(activeTabId);
}).catch(() => {});

function loadTabStreams(tabId) {
  chrome.tabs.sendMessage(tabId, { action: "get_page_title" }).then((titleResp) => titleResp, () => null).then((titleResp) => {
    const realTitle = titleResp?.ok && titleResp.title ? titleResp.title : null;

    safeSendMessage({ action: "get_tab_media", tabId }, (resp) => {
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
      } else {
        currentItems = [];
      }
      if (activeFilter !== "links") {
        renderStreams();
      }
    });
  });
}

function renderEmpty(text) {
  mediaListEl.textContent = "";
  const empty = document.createElement("div");
  empty.className = "empty-media";
  empty.textContent = text;
  mediaListEl.appendChild(empty);
}

function renderStreams() {
  const filtered = currentItems.filter((m) => {
    if (activeFilter === "all") return true;
    return getItemType(m) === activeFilter;
  });

  streamCount.textContent = `${filtered.length} found`;

  if (filtered.length === 0) {
    renderEmpty(
      activeFilter === "all"
        ? "Play the video on this page to detect streams (.m3u8, .mp4, audio, subtitles)."
        : `No ${activeFilter} streams detected on this page.`
    );
    return;
  }

  mediaListEl.textContent = "";

  filtered.forEach((m) => {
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

    const badgeText = m.quality || (m.format ? String(m.format).toUpperCase() : itemType.toUpperCase());

    const row = document.createElement("div");
    row.className = "media-item";

    const info = document.createElement("div");
    info.className = "media-info";

    const nameRow = document.createElement("div");
    nameRow.className = "media-name";

    const iconSpan = document.createElement("span");
    iconSpan.textContent = icon;
    const labelSpan = document.createElement("span");
    labelSpan.textContent = m.label || m.quality || "Media Stream";
    const badgeSpan = document.createElement("span");
    badgeSpan.className = badgeClass;
    badgeSpan.textContent = badgeText;

    nameRow.appendChild(iconSpan);
    nameRow.appendChild(labelSpan);
    nameRow.appendChild(badgeSpan);

    const urlRow = document.createElement("div");
    urlRow.className = "media-url";
    urlRow.title = m.url || "";
    urlRow.textContent = m.suggestedFilename || m.url || "";

    info.appendChild(nameRow);
    info.appendChild(urlRow);

    const btn = document.createElement("button");
    btn.className = "media-btn";
    btn.textContent = "⬇ Download";
    btn.addEventListener("click", () => {
      btn.textContent = "Sending…";
      btn.disabled = true;

      safeSendMessage(
        {
          action: "download_media_item",
          url: m.url,
          formatId: m.itag || (itemType === "audio" ? "bestaudio" : ""),
          referrer: m.referrer || activeTabUrl,
          filename: m.suggestedFilename,
        },
        (resp) => {
          if (resp?.ok) {
            btn.textContent = "✓ Queued";
            btn.classList.add("done");
            showResult(`✓ Queued in NovaFetch Desktop: ${m.label || m.quality}`, true);
          } else {
            btn.textContent = "Failed";
            btn.disabled = false;
            showResult(`✗ ${resp?.error ?? "Failed to queue"}`, false);
          }
        }
      );
    });

    row.appendChild(info);
    row.appendChild(btn);
    mediaListEl.appendChild(row);
  });
}

// ── 3. Page Links Batch Grabber ───────────────────────────────────────────────

function matchesWildcardFilter(item, filterStr) {
  const raw = filterStr.trim();
  if (!raw) return true;
  const patterns = raw.split(",").map((s) => s.trim()).filter(Boolean);
  return patterns.some((pat) => {
    const escaped = pat.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*");
    const re = new RegExp(escaped, "i");
    return re.test(item.url) || re.test(item.filename || "") || re.test(item.label || "");
  });
}

function loadPageLinks() {
  if (!activeTabId) return;
  chrome.tabs.sendMessage(activeTabId, { action: "scan_page_links" }).then((resp) => {
    if (!resp?.ok) {
      pageLinks = [];
      streamCount.textContent = "0 found";
      renderEmpty("Cannot scan links on this page (try reloading the tab).");
      return;
    }
    pageLinks = resp.links || [];
    renderPageLinks();
  }).catch(() => {
    pageLinks = [];
    streamCount.textContent = "0 found";
    renderEmpty("Cannot scan links on this page (try reloading the tab).");
  });
}

function renderPageLinks() {
  const filterStr = linkFilterInput.value || "";
  const filtered = pageLinks.filter((l) => matchesWildcardFilter(l, filterStr));
  streamCount.textContent = `${filtered.length} links`;

  if (filtered.length === 0) {
    renderEmpty("No matching links found on this page.");
    return;
  }

  mediaListEl.textContent = "";
  filtered.forEach((l) => {
    const row = document.createElement("div");
    row.className = "media-item";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.className = "batch-link-cb";
    cb.checked = Boolean(l.isDownloadable) && !filterStr.trim() ? true : Boolean(filterStr.trim());
    cb.dataset.url = l.url;
    cb.dataset.filename = l.filename || "";
    cb.dataset.referrer = l.referrer || activeTabUrl;

    const info = document.createElement("div");
    info.className = "media-info";

    const nameRow = document.createElement("div");
    nameRow.className = "media-name";
    const lblSpan = document.createElement("span");
    lblSpan.textContent = l.label || l.filename || "Link";
    nameRow.appendChild(lblSpan);

    if (l.ext) {
      const badge = document.createElement("span");
      badge.className = "media-badge";
      badge.textContent = l.ext.toUpperCase();
      nameRow.appendChild(badge);
    }

    const urlRow = document.createElement("div");
    urlRow.className = "media-url";
    urlRow.title = l.url;
    urlRow.textContent = l.url;

    info.appendChild(nameRow);
    info.appendChild(urlRow);

    row.appendChild(cb);
    row.appendChild(info);
    mediaListEl.appendChild(row);
  });
}

linkFilterInput.addEventListener("input", () => {
  if (activeFilter === "links") renderPageLinks();
});

selectAllLinksBtn.addEventListener("click", () => {
  const cbs = mediaListEl.querySelectorAll(".batch-link-cb");
  const allChecked = Array.from(cbs).every((c) => c.checked);
  cbs.forEach((c) => {
    c.checked = !allChecked;
  });
});

downloadSelectedBtn.addEventListener("click", () => {
  const cbs = Array.from(mediaListEl.querySelectorAll(".batch-link-cb:checked"));
  if (cbs.length === 0) {
    showResult("Select at least one link to download.", false);
    return;
  }
  const items = cbs.map((c) => ({
    url: c.dataset.url,
    filename: c.dataset.filename,
    referrer: c.dataset.referrer,
  }));
  downloadSelectedBtn.disabled = true;
  downloadSelectedBtn.textContent = "Sending…";

  safeSendMessage(
    { action: "enqueue_batch", items, referrer: activeTabUrl },
    (resp) => {
      downloadSelectedBtn.disabled = false;
      downloadSelectedBtn.textContent = "Download Selected";
      if (resp?.ok) {
        showResult(`✓ Queued ${resp.count ?? items.length} download(s)!`, true);
      } else {
        showResult(`✗ ${resp?.error ?? "Batch failed"}`, false);
      }
    }
  );
});

// ── 4. Manual Enqueue & Expired Link Refresh ──────────────────────────────────
enqueueBtn.addEventListener("click", () => {
  const url = urlInput.value.trim();
  const low = url.toLowerCase();
  if (!low.startsWith("http://") && !low.startsWith("https://") && !low.startsWith("magnet:?")) {
    showResult("Please enter an http(s):// or magnet:? link", false);
    return;
  }
  enqueueBtn.disabled = true;
  enqueueBtn.textContent = "Sending…";
  result.style.display = "none";

  safeSendMessage({ action: "manual_enqueue", url, referrer: activeTabUrl }, (resp) => {
    enqueueBtn.disabled = false;
    enqueueBtn.textContent = "Send to NovaFetch";
    if (resp?.ok) {
      showResult("✓ Queued in NovaFetch Desktop!", true);
      urlInput.value = "";
    } else {
      showResult(`✗ ${resp?.error ?? "Unknown error"}`, false);
    }
  });
});

refreshBtn.addEventListener("click", () => {
  const url = urlInput.value.trim() || (currentItems[0]?.url || "");
  if (!url.startsWith("http://") && !url.startsWith("https://")) {
    showResult("Paste the fresh stream URL or detect one on this page first.", false);
    return;
  }
  refreshBtn.disabled = true;
  refreshBtn.textContent = "Refreshing…";
  safeSendMessage(
    { action: "refresh_url", url, referrer: activeTabUrl },
    (resp) => {
      refreshBtn.disabled = false;
      refreshBtn.textContent = "↻ Refresh Expired";
      if (resp?.ok) {
        showResult(`✓ Refreshed expired link (${resp.jobId})!`, true);
        urlInput.value = "";
      } else {
        showResult(`✗ ${resp?.error ?? "No matching expired task found"}`, false);
      }
    }
  );
});

urlInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") enqueueBtn.click();
});
