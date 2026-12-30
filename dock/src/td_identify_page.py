"""Self-contained loopback HTML/CSS/JS UI for TagSmith identification proposal review.

Renders a single-page review console with an album queue sidebar, pre-selected candidate
badge, score/reasons, candidate radio switcher, per-track before -> after diff table,
MBID/URL paste + Fetch control, and Apply / Dismiss / Next / Close buttons. Every dynamic
value is inserted via ``textContent`` (never ``innerHTML``) so untrusted ID3 tags, folder
names, or remote release metadata cannot inject markup or script. Every POST carries the
per-session ``X-CSRF-Token`` header.

Entry point assumptions: pure string builder; importable alone.
"""

from __future__ import annotations

import html
from typing import Final

_PAGE_CSS: Final = """\
:root { color-scheme: light dark; font-family: -apple-system, BlinkMacSystemFont, sans-serif; }
* { box-sizing: border-box; }
body { margin: 0; padding: 18px; line-height: 1.45; }
header { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; border-bottom: 1px solid #8884; padding-bottom: 10px; margin-bottom: 16px; }
h1 { margin: 0; font-size: 1.3rem; }
h2 { margin: 0 0 8px; font-size: 1.1rem; }
h3 { margin: 14px 0 6px; font-size: 0.95rem; }
.layout { display: grid; grid-template-columns: 270px 1fr; gap: 18px; align-items: start; }
@media (max-width: 780px) { .layout { grid-template-columns: 1fr; } }
.sidebar { border: 1px solid #8884; border-radius: 8px; padding: 10px; }
.queue-list { display: flex; flex-direction: column; gap: 6px; margin-top: 8px; }
.queue-item { text-align: left; width: 100%; border: 1px solid #8884; border-radius: 6px; background: transparent; padding: 8px; cursor: pointer; font: inherit; }
.queue-item[aria-current="true"] { border-color: #0a84ff; background: #0a84ff18; }
.queue-meta { font-size: 0.78rem; opacity: 0.8; margin-top: 2px; }
.main { border: 1px solid #8884; border-radius: 8px; padding: 14px; min-width: 0; }
.badge { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; margin-right: 6px; border: 1px solid #8886; }
.badge.auto { background: #28a74522; border-color: #28a745; }
.badge.review { background: #f0ad4e22; border-color: #f0ad4e; }
.badge.warn { background: #dc354522; border-color: #dc3545; }
.banner { padding: 8px 10px; border-radius: 6px; margin: 8px 0; font-size: 0.88rem; }
.banner.warn { background: #f0ad4e22; border: 1px solid #f0ad4e; }
.banner.err { background: #dc354522; border: 1px solid #dc3545; }
.candidate-list { display: flex; flex-direction: column; gap: 8px; margin-top: 6px; }
.candidate { display: flex; gap: 8px; align-items: flex-start; border: 1px solid #8884; border-radius: 6px; padding: 8px; cursor: pointer; }
.candidate.selected { border-color: #0a84ff; background: #0a84ff10; }
.cand-title { font-weight: 600; }
.cand-meta { font-size: 0.82rem; opacity: 0.85; }
.mono { font-family: ui-monospace, SFMono-Regular, monospace; font-size: 0.8rem; }
.table-wrap { overflow-x: auto; margin-top: 6px; }
table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #8883; vertical-align: top; }
tr.changed td.after { font-weight: 600; color: #0a84ff; }
.fetch-row { display: flex; gap: 8px; margin-top: 10px; }
.fetch-row input { flex: 1; padding: 6px 8px; font: inherit; border: 1px solid #8886; border-radius: 5px; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; padding-top: 12px; border-top: 1px solid #8884; }
button.primary { background: #0a84ff; color: #fff; border: 1px solid #0a84ff; padding: 7px 14px; border-radius: 6px; cursor: pointer; font: inherit; }
button.secondary { background: transparent; border: 1px solid #8886; padding: 7px 12px; border-radius: 6px; cursor: pointer; font: inherit; }
button:disabled { opacity: 0.45; cursor: not-allowed; }
#status { margin-top: 12px; padding: 8px 12px; border-radius: 6px; font-size: 0.88rem; display: none; }
#status.ok { display: block; background: #28a74522; border: 1px solid #28a745; }
#status.err { display: block; background: #dc354522; border: 1px solid #dc3545; }
.muted { opacity: 0.75; font-size: 0.9rem; }
"""

_PAGE_JS: Final = """\
(() => {
  const csrfToken = document.querySelector('meta[name="tagsmith-csrf"]').content;
  const diffFields = [
    ["title", "Title"], ["artist", "Artist"], ["album", "Album"],
    ["track_number", "Track"], ["disc_number", "Disc"], ["date", "Date"], ["genre", "Genre"]
  ];
  let queue = [];
  let activeIndex = 0;
  let selectedCandidate = 0;
  let busy = false;
  let sessionClosed = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showStatus(message, ok) {
    const box = document.getElementById("status");
    box.textContent = message;
    box.className = ok ? "ok" : "err";
  }

  async function postJson(endpoint, payload) {
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken },
        body: JSON.stringify(payload)
      });
      let data = {};
      try { data = await res.json(); } catch (_err) { data = { error: "Unexpected server response" }; }
      return { ok: res.ok, data };
    } catch (err) {
      return { ok: false, data: { error: "Could not reach local review server: " + String(err) } };
    }
  }

  function clampSelection(preserveAlbumPath) {
    if (!queue.length) {
      activeIndex = 0;
      selectedCandidate = 0;
      return;
    }
    if (activeIndex >= queue.length) activeIndex = queue.length - 1;
    if (activeIndex < 0) activeIndex = 0;
    const item = queue[activeIndex];
    const count = (item.candidates || []).length;
    if (preserveAlbumPath && item.album_path === preserveAlbumPath && selectedCandidate >= 0 && selectedCandidate < count) {
      return;
    }
    const base = typeof item.selected_index === "number" ? item.selected_index : 0;
    selectedCandidate = base >= 0 && base < count ? base : 0;
  }

  function renderQueue() {
    const container = document.getElementById("album-queue");
    container.replaceChildren();
    document.getElementById("queue-count").textContent = String(queue.length);
    if (!queue.length) {
      container.appendChild(el("p", "muted", "No pending identification proposals."));
      return;
    }
    queue.forEach((item, idx) => {
      const btn = el("button", "queue-item");
      btn.type = "button";
      btn.setAttribute("aria-current", idx === activeIndex ? "true" : "false");
      btn.appendChild(el("div", "cand-title", item.album));
      const meta = el("div", "queue-meta");
      if (item.error) {
        meta.appendChild(el("span", "badge warn", "Error"));
      } else if (item.auto_pick_mbid) {
        meta.appendChild(el("span", "badge auto", "Auto-pick"));
      } else if ((item.candidates || []).length) {
        meta.appendChild(el("span", "badge review", "Review"));
      } else {
        meta.appendChild(el("span", "badge warn", "No match"));
      }
      meta.appendChild(document.createTextNode((item.candidates || []).length + " candidate(s)"));
      btn.appendChild(meta);
      btn.addEventListener("click", () => {
        activeIndex = idx;
        clampSelection();
        render();
      });
      container.appendChild(btn);
    });
  }

  function renderDiffs(item) {
    const body = document.getElementById("diff-body");
    body.replaceChildren();
    const note = document.getElementById("diff-note");
    const byCand = item.candidate_diffs || [];
    const diffs = Array.isArray(byCand[selectedCandidate])
      ? byCand[selectedCandidate]
      : (selectedCandidate === item.selected_index ? (item.diffs || []) : []);
    if (!(item.candidates || []).length) {
      note.textContent = "No candidate selected.";
      return;
    }
    if (!diffs.length) {
      note.textContent = "No track diff available (track count mismatch or unreadable tracks).";
      return;
    }
    note.textContent = "";
    diffs.forEach(diff => {
      let emitted = 0;
      diffFields.forEach(([key, label]) => {
        const before = diff[key + "_before"] || "";
        const after = diff[key + "_after"] || "";
        if (before === after) return;
        const tr = el("tr", "changed");
        tr.appendChild(el("td", "mono", diff.path));
        tr.appendChild(el("td", "", label));
        tr.appendChild(el("td", "", before || "(empty)"));
        tr.appendChild(el("td", "after", after || "(empty)"));
        body.appendChild(tr);
        emitted += 1;
      });
      const extras = Array.isArray(diff.extra_fields) ? diff.extra_fields : [];
      extras.forEach(entry => {
        const sep = String(entry).indexOf(": ");
        const fieldName = sep === -1 ? "Extra" : String(entry).slice(0, sep);
        const fieldVal = sep === -1 ? String(entry) : String(entry).slice(sep + 2);
        const tr = el("tr", "changed");
        tr.appendChild(el("td", "mono", diff.path));
        tr.appendChild(el("td", "", fieldName));
        tr.appendChild(el("td", "muted", "(set)"));
        tr.appendChild(el("td", "after", fieldVal));
        body.appendChild(tr);
        emitted += 1;
      });
      if (emitted === 0) {
        const tr = el("tr", "");
        tr.appendChild(el("td", "mono", diff.path));
        tr.appendChild(el("td", "", "All core tags"));
        tr.appendChild(el("td", "muted", "Unchanged"));
        tr.appendChild(el("td", "muted", "Unchanged"));
        body.appendChild(tr);
      }
    });
  }

  function renderCandidates(item) {
    const list = document.getElementById("candidate-list");
    list.replaceChildren();
    const badgeBox = document.getElementById("selected-summary");
    badgeBox.replaceChildren();
    const cands = item.candidates || [];
    if (!cands.length) {
      list.appendChild(el("p", "muted", "No candidate releases found. Paste a MusicBrainz release MBID or URL below to fetch one."));
      return;
    }
    const pre = cands[selectedCandidate] || cands[0];
    if (item.auto_pick_mbid && pre.mbid === item.auto_pick_mbid) {
      badgeBox.appendChild(el("span", "badge auto", "Auto-pick"));
    } else if (selectedCandidate === item.selected_index) {
      badgeBox.appendChild(el("span", "badge review", "Pre-selected"));
    } else {
      badgeBox.appendChild(el("span", "badge", "Switched"));
    }
    badgeBox.appendChild(el("span", "", "Score " + Number(pre.score || 0).toFixed(3)));
    if ((pre.reasons || []).length) {
      badgeBox.appendChild(el("span", "muted", " · " + pre.reasons.join(", ")));
    }
    cands.forEach((cand, idx) => {
      const label = el("label", idx === selectedCandidate ? "candidate selected" : "candidate");
      const radio = el("input");
      radio.type = "radio";
      radio.name = "candidate";
      radio.value = String(idx);
      radio.checked = idx === selectedCandidate;
      radio.addEventListener("change", () => {
        selectedCandidate = idx;
        renderCandidates(item);
        renderDiffs(item);
      });
      const info = el("div");
      const titleLine = el("div", "cand-title");
      titleLine.appendChild(document.createTextNode((cand.artist || "?") + " - " + (cand.title || "?") + " "));
      if (item.auto_pick_mbid && cand.mbid === item.auto_pick_mbid) {
        titleLine.appendChild(el("span", "badge auto", "Auto-pick"));
      } else if (idx === item.selected_index) {
        titleLine.appendChild(el("span", "badge review", "Pre-selected"));
      }
      info.appendChild(titleLine);
      const edition = [cand.date || "?", cand.country || "?", cand.media_format || "?"].join(" / ");
      const count = cand.track_count || (cand.tracks || []).length;
      info.appendChild(el("div", "cand-meta", "Score " + Number(cand.score || 0).toFixed(3) + " · " + edition + " · " + count + " tracks"));
      if ((cand.reasons || []).length) {
        info.appendChild(el("div", "cand-meta", "Reasons: " + cand.reasons.join(", ")));
      }
      info.appendChild(el("div", "mono muted", cand.mbid));
      label.appendChild(radio);
      label.appendChild(info);
      list.appendChild(label);
    });
  }

  function render() {
    renderQueue();
    const title = document.getElementById("album-title");
    const banners = document.getElementById("banners");
    banners.replaceChildren();
    const hasItem = queue.length > 0;
    const item = hasItem ? queue[activeIndex] : null;
    title.textContent = item ? item.album : "All caught up";
    if (item && item.degraded_reason) {
      banners.appendChild(el("div", "banner warn", "Degraded identification: " + item.degraded_reason));
    }
    if (item && item.error) {
      banners.appendChild(el("div", "banner err", "Proposal error: " + item.error));
    }
    renderCandidates(item || { candidates: [] });
    renderDiffs(item || { candidates: [] });
    const hasCands = Boolean(item && (item.candidates || []).length > 0 && !item.error);
    const locked = busy || sessionClosed;
    document.getElementById("btn-apply").disabled = locked || !hasCands;
    document.getElementById("btn-dismiss").disabled = locked || !hasItem;
    document.getElementById("btn-fetch-mbid").disabled = locked || !hasItem;
    document.getElementById("btn-next").disabled = locked || queue.length < 2;
    document.getElementById("btn-close").disabled = locked;
  }

  function setBusy(flag) {
    busy = flag;
    render();
  }

  document.getElementById("btn-apply").addEventListener("click", async () => {
    const item = queue[activeIndex];
    if (busy || !item) return;
    setBusy(true);
    try {
      const { ok, data } = await postJson("/api/apply", { album: item.album_path, candidate_index: selectedCandidate });
      if (Array.isArray(data.queue)) { queue = data.queue; clampSelection(ok ? null : item.album_path); }
      showStatus(ok ? "Applied match to " + item.album + "." : "Apply failed: " + (data.error || "unknown error"), ok);
    } finally {
      setBusy(false);
    }
  });

  document.getElementById("btn-fetch-mbid").addEventListener("click", async () => {
    const item = queue[activeIndex];
    const mbid = document.getElementById("mbid-input").value.trim();
    if (busy || !item) return;
    if (!mbid) {
      showStatus("Enter a MusicBrainz release MBID or URL first.", false);
      return;
    }
    setBusy(true);
    try {
      const { ok, data } = await postJson("/api/fetch-mbid", { album: item.album_path, mbid });
      if (Array.isArray(data.queue)) { queue = data.queue; clampSelection(); }
      if (ok) {
        document.getElementById("mbid-input").value = "";
        showStatus("Fetched candidate release for " + item.album + ".", true);
      } else {
        showStatus("Fetch failed: " + (data.error || "unknown error"), false);
      }
    } finally {
      setBusy(false);
    }
  });

  document.getElementById("btn-dismiss").addEventListener("click", async () => {
    const item = queue[activeIndex];
    if (busy || !item) return;
    setBusy(true);
    try {
      const { ok, data } = await postJson("/api/dismiss", { album: item.album_path });
      if (Array.isArray(data.queue)) { queue = data.queue; clampSelection(ok ? null : item.album_path); }
      showStatus(ok ? "Dismissed proposal for " + item.album + "." : "Dismiss failed: " + (data.error || "unknown error"), ok);
    } finally {
      setBusy(false);
    }
  });

  document.getElementById("btn-next").addEventListener("click", () => {
    if (queue.length < 2) return;
    activeIndex = (activeIndex + 1) % queue.length;
    clampSelection();
    render();
  });

  document.getElementById("btn-close").addEventListener("click", async () => {
    sessionClosed = true;
    render();
    const { ok, data } = await postJson("/api/close", {});
    if (ok) {
      showStatus("Review session closed. You may close this browser tab.", true);
    } else {
      sessionClosed = false;
      render();
      showStatus("Could not close session: " + (data.error || "unknown error"), false);
    }
  });

  function beaconClose(ev) {
    if (sessionClosed || (ev && ev.persisted) || !navigator.sendBeacon) return;
    sessionClosed = true;
    navigator.sendBeacon(
      "/api/close",
      new Blob([JSON.stringify({ token: csrfToken, reason: "pagehide" })], { type: "text/plain" })
    );
  }
  if (typeof window !== "undefined") {
    window.addEventListener("pagehide", beaconClose);
  }

  fetch("/api/queue").then(async res => {
    let data = {};
    try { data = await res.json(); } catch (_err) { data = { error: "Unexpected response" }; }
    if (!res.ok) {
      showStatus("Failed to load queue: " + (data.error || res.status), false);
      return;
    }
    queue = Array.isArray(data.queue) ? data.queue : [];
    clampSelection();
    render();
  }).catch(err => {
    showStatus("Could not reach local review server: " + String(err), false);
  });
})();
"""


def render_identify_page(
    csrf_token: str,
    *,
    nonce: str = "",
    title: str = "Tagsmith Identify Review",
) -> str:
    """Return the complete HTML review page with escaped *csrf_token* and CSP *nonce*."""
    safe_token = html.escape(csrf_token, quote=True)
    safe_nonce = html.escape(nonce, quote=True)
    safe_title = html.escape(title, quote=True)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="tagsmith-csrf" content="{safe_token}">
<title>{safe_title}</title>
<style nonce="{safe_nonce}">{_PAGE_CSS}</style>
</head>
<body>
<header>
  <h1>{safe_title}</h1>
  <button type="button" id="btn-close" class="secondary">Close</button>
</header>
<div class="layout">
  <aside class="sidebar" aria-label="Pending albums">
    <strong>Queue (<span id="queue-count">0</span>)</strong>
    <div id="album-queue" class="queue-list"></div>
  </aside>
  <main class="main">
    <h2 id="album-title">Loading…</h2>
    <div id="banners"></div>
    <div id="selected-summary"></div>
    <h3>Candidates</h3>
    <div id="candidate-list" class="candidate-list"></div>
    <div class="fetch-row">
      <input type="text" id="mbid-input" placeholder="Paste MusicBrainz release MBID or URL" autocomplete="off">
      <button type="button" id="btn-fetch-mbid" class="secondary">Fetch</button>
    </div>
    <h3>Track tag diff</h3>
    <p id="diff-note" class="muted"></p>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Track</th><th>Field</th><th>Before</th><th>After</th></tr></thead>
        <tbody id="diff-body"></tbody>
      </table>
    </div>
    <div class="actions">
      <button type="button" id="btn-apply" class="primary">Apply</button>
      <button type="button" id="btn-dismiss" class="secondary">Dismiss</button>
      <button type="button" id="btn-next" class="secondary">Next</button>
    </div>
    <div id="status" role="status" aria-live="polite"></div>
  </main>
</div>
<script nonce="{safe_nonce}">{_PAGE_JS}</script>
</body>
</html>
"""
