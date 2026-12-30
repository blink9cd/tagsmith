"""Self-contained visual HTML/CSS/JS page for the Tagsmith ``rules.toml`` editor.

Renders a single-page loopback web UI with structured visual controls for every section of
``rules.toml`` (``[fields]``, ``[characters]``, ``[consistency]``, ``[capitalization]``,
``[art]``, ``[health]``, ``[genres]``, ``[naming]``, and ``[identify]``) plus a Raw TOML
tab, per-session CSP nonces, live real-loader validation, bidirectional Form/Raw tab
synchronization, atomic Save, and Done. Discogs tokens and AcoustID API keys remain
exclusively in the native macOS SwiftUI Secret Entry Sheet (``sources.toml``, mode ``0600``)
and never enter HTML, JavaScript, or loopback HTTP.

Entry point assumptions: pure string builder; importable alone.
"""

from __future__ import annotations

import html
from typing import Final

_PAGE_CSS: Final = """\
:root { color-scheme: light dark; font-family: -apple-system, BlinkMacSystemFont, sans-serif; }
body { margin: 0 auto; max-width: 900px; padding: 20px; line-height: 1.45; }
header { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; border-bottom: 1px solid #8884; padding-bottom: 10px; }
h1 { margin: 0; font-size: 1.35rem; }
.path { font-family: ui-monospace, SFMono-Regular, monospace; font-size: 0.85rem; opacity: 0.8; }
.tabs { display: flex; flex-wrap: wrap; gap: 6px; margin: 16px 0; }
.tab { padding: 6px 12px; border: 1px solid #8886; border-radius: 6px; background: transparent; cursor: pointer; font: inherit; }
.tab[aria-selected="true"] { background: #0a84ff; color: #fff; border-color: #0a84ff; }
.panel { display: none; }
.panel.active { display: block; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }
label { display: block; font-size: 0.9rem; margin-bottom: 8px; }
input[type="text"], input[type="number"], select, textarea { width: 100%; box-sizing: border-box; padding: 6px 8px; margin-top: 4px; font: inherit; border: 1px solid #8886; border-radius: 5px; }
textarea { font-family: ui-monospace, SFMono-Regular, monospace; min-height: 110px; }
#raw-toml { min-height: 360px; }
.row { display: flex; gap: 8px; align-items: center; margin-bottom: 8px; }
.row input { flex: 1; }
.actions { display: flex; gap: 10px; margin-top: 18px; padding-top: 12px; border-top: 1px solid #8884; }
button.primary { background: #0a84ff; color: #fff; border: 1px solid #0a84ff; padding: 8px 16px; border-radius: 6px; cursor: pointer; font: inherit; }
button.secondary { background: transparent; border: 1px solid #8886; padding: 8px 14px; border-radius: 6px; cursor: pointer; font: inherit; }
button:disabled { opacity: 0.45; cursor: not-allowed; }
#status { margin-top: 12px; padding: 10px 12px; border-radius: 6px; font-size: 0.9rem; display: none; }
#status.ok { display: block; background: #28a74522; border: 1px solid #28a745; }
#status.err { display: block; background: #dc354522; border: 1px solid #dc3545; }
"""

_PAGE_JS: Final = """\
(() => {
  const token = document.querySelector('meta[name="tagsmith-token"]').content;
  const checks = [
    ["whitespace", true], ["featuring", true], ["artist_album_artist", true],
    ["track_numbers", true], ["disc_numbers", true], ["numbering", false],
    ["one_album_one_value", false], ["compilation", true], ["sort_fields", true],
    ["filenames", true], ["tag_versions", true], ["capitalization", true]
  ];
  const charKinds = ["compatibility", "curly_quotes", "dashes_ellipsis", "invisible", "accents"];
  const CLOSED_MSG = "Editor session closed. You may close this browser tab.";
  let activeMode = "form";
  let formDirty = false;
  let sessionClosed = false;
  let closedSaveShown = false;
  let busy = false;
  let rulesLoaded = false;
  let genreMapRawOnly = false;

  function showStatus(msg, ok) {
    const el = document.getElementById("status");
    el.textContent = msg;
    el.className = ok ? "ok" : "err";
  }

  function splitLines(id) {
    return document.getElementById(id).value.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
  }

  function readRequiredNumber(id) {
    const raw = document.getElementById(id).value.trim();
    return raw === "" ? null : Number(raw);
  }

  function addRemoveIfRow(key = "", pattern = "") {
    const box = document.getElementById("remove-if-rows");
    const row = document.createElement("div");
    row.className = "row";
    row.innerHTML = '<input type="text" class="rif-key" placeholder="Frame key (e.g. COMM)">' +
      '<input type="text" class="rif-pat" placeholder="Regex pattern">' +
      '<button type="button" class="secondary rif-del">Remove</button>';
    row.querySelector(".rif-key").value = key;
    row.querySelector(".rif-pat").value = pattern;
    row.querySelector(".rif-del").addEventListener("click", () => { row.remove(); formDirty = true; });
    box.appendChild(row);
  }

  function buildControls() {
    const charBox = document.getElementById("char-kinds");
    charKinds.forEach(kind => {
      const lbl = document.createElement("label");
      lbl.innerHTML = kind + '<select id="char-' + kind + '"><option value="fix">fix</option><option value="report">report</option><option value="ignore">ignore</option></select>';
      charBox.appendChild(lbl);
    });
    const conBox = document.getElementById("consistency-checks");
    checks.forEach(([name, canFix]) => {
      const lbl = document.createElement("label");
      const opts = (canFix ? '<option value="fix">fix</option>' : '') +
        '<option value="report">report</option><option value="ignore">ignore</option>';
      lbl.innerHTML = name + '<select id="con-' + name + '">' + opts + '</select>';
      conBox.appendChild(lbl);
    });
  }

  function populateForm(state) {
    document.getElementById("fields-keep").value = (state.fields.keep || []).join("\\n");
    document.getElementById("fields-remove").value = (state.fields.remove || []).join("\\n");
    const rifBox = document.getElementById("remove-if-rows");
    rifBox.innerHTML = "";
    (state.fields.remove_if || []).forEach(r => addRemoveIfRow(r.key, r.pattern));
    document.getElementById("char-preset").value = state.characters.preset || "keys_only";
    charKinds.forEach(k => { document.getElementById("char-" + k).value = state.characters[k] || "report"; });
    document.getElementById("char-keep-values").value = (state.characters.keep_values || []).join("\\n");
    document.getElementById("con-rename").checked = Boolean(state.consistency.rename_tracks);
    checks.forEach(([k]) => { document.getElementById("con-" + k).value = state.consistency[k] || "report"; });
    document.getElementById("cap-exceptions").value = (state.capitalization.exceptions || []).join("\\n");
    const artFix = new Set(state.art.fix || []);
    document.querySelectorAll(".art-fix").forEach(cb => { cb.checked = artFix.has(cb.value); });
    document.getElementById("art-min-px").value = state.art.min_px;
    document.getElementById("art-ask-ratio").value = state.art.ask_ratio;
    document.getElementById("art-max-px").value = state.art.max_px;
    document.getElementById("art-max-bytes").value = state.art.max_bytes;
    document.getElementById("art-sidecar").value = state.art.sidecar_name;
    const health = state.health || {};
    document.getElementById("health-gain-db").value = health.gain_target_db ?? 99.0;
    document.getElementById("health-min-kbps").value = health.fake_320_min_kbps ?? 256;
    document.getElementById("health-cutoff-hz").value = health.fake_320_cutoff_hz ?? 16500;
    const genres = state.genres || {};
    document.getElementById("genres-canonical").value = (genres.canonical || []).join("\\n");
    const genreEntries = Object.entries(genres.map || {});
    genreMapRawOnly = genreEntries.some(([k, v]) => /[=\\r\\n]/.test(k) || /[\\r\\n]/.test(v));
    const gmEl = document.getElementById("genres-map");
    gmEl.disabled = genreMapRawOnly;
    gmEl.value = genreEntries.map(([src, dst]) => src + " = " + dst).join("\\n");
    if (genreMapRawOnly) {
      showStatus("Genre map contains '=' or newline; edit and save in Raw TOML.", false);
    }
    const naming = state.naming || {};
    document.getElementById("naming-track-filename").value = naming.track_filename ?? "{track:02d} - {artist} - {title}.mp3";
    document.getElementById("naming-album-folder").value = naming.album_folder ?? "{album}";
    document.getElementById("naming-artist-folder").value = naming.artist_folder ?? "{artist}";
    document.getElementById("naming-disc-folder").value = naming.disc_folder ?? "Disc {disc}";
    document.getElementById("naming-compilation-artist").value = naming.compilation_artist ?? "Various Artists";
    document.getElementById("naming-fold-typable").checked = naming.fold_typable !== undefined ? Boolean(naming.fold_typable) : true;
    const idf = state.identify || {};
    document.getElementById("identify-auto-apply").checked = Boolean(idf.auto_apply);
    document.getElementById("identify-write-mbids").checked = idf.write_musicbrainz_ids !== undefined ? Boolean(idf.write_musicbrainz_ids) : true;
    document.getElementById("identify-min-score").value = idf.auto_pick_min_score ?? 0.85;
    document.getElementById("identify-margin").value = idf.auto_pick_margin ?? 0.1;
    document.getElementById("identify-genre-policy").value = idf.genre_policy || "keep_existing";
    document.getElementById("identify-countries").value = (idf.preferred_countries || []).join("\\n");
    document.getElementById("identify-formats").value = (idf.preferred_formats || []).join("\\n");
    formDirty = false;
  }

  function parseGenreMap(id) {
    if (genreMapRawOnly) {
      throw new Error("genre map contains '=' or newline; edit in the Raw TOML tab");
    }
    const out = Object.create(null);
    splitLines(id).forEach(line => {
      const idx = line.indexOf("=");
      if (idx === -1) {
        throw new Error("genre rewrite line must use 'source = target': " + line);
      }
      const src = line.slice(0, idx).trim();
      const dst = line.slice(idx + 1).trim();
      if (Object.prototype.hasOwnProperty.call(out, src)) {
        throw new Error("duplicate genre rewrite source: " + src);
      }
      out[src] = dst;
    });
    return out;
  }

  function collectState() {
    const removeIf = Array.from(document.querySelectorAll("#remove-if-rows .row")).map(r => ({
      key: r.querySelector(".rif-key").value.trim(),
      pattern: r.querySelector(".rif-pat").value
    })).filter(r => r.key || r.pattern);
    const chars = { preset: document.getElementById("char-preset").value, keep_values: splitLines("char-keep-values") };
    charKinds.forEach(k => { chars[k] = document.getElementById("char-" + k).value; });
    const con = { rename_tracks: document.getElementById("con-rename").checked };
    checks.forEach(([k]) => { con[k] = document.getElementById("con-" + k).value; });
    const artFix = Array.from(document.querySelectorAll(".art-fix:checked")).map(cb => cb.value);
    return {
      fields: { keep: splitLines("fields-keep"), remove: splitLines("fields-remove"), remove_if: removeIf },
      characters: chars,
      consistency: con,
      capitalization: { exceptions: splitLines("cap-exceptions") },
      art: {
        fix: artFix,
        min_px: readRequiredNumber("art-min-px"),
        ask_ratio: readRequiredNumber("art-ask-ratio"),
        max_px: readRequiredNumber("art-max-px"),
        max_bytes: readRequiredNumber("art-max-bytes"),
        sidecar_name: document.getElementById("art-sidecar").value.trim()
      },
      health: {
        gain_target_db: readRequiredNumber("health-gain-db"),
        fake_320_min_kbps: readRequiredNumber("health-min-kbps"),
        fake_320_cutoff_hz: readRequiredNumber("health-cutoff-hz")
      },
      genres: {
        canonical: splitLines("genres-canonical"),
        map: parseGenreMap("genres-map")
      },
      naming: {
        track_filename: document.getElementById("naming-track-filename").value,
        album_folder: document.getElementById("naming-album-folder").value,
        artist_folder: document.getElementById("naming-artist-folder").value,
        disc_folder: document.getElementById("naming-disc-folder").value,
        compilation_artist: document.getElementById("naming-compilation-artist").value,
        fold_typable: document.getElementById("naming-fold-typable").checked
      },
      identify: {
        auto_apply: document.getElementById("identify-auto-apply").checked,
        auto_pick_min_score: readRequiredNumber("identify-min-score"),
        auto_pick_margin: readRequiredNumber("identify-margin"),
        genre_policy: document.getElementById("identify-genre-policy").value,
        write_musicbrainz_ids: document.getElementById("identify-write-mbids").checked,
        preferred_countries: splitLines("identify-countries"),
        preferred_formats: splitLines("identify-formats")
      }
    };
  }

  async function postJson(endpoint, payload) {
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Tagsmith-Token": token },
        body: JSON.stringify(payload)
      });
      let data = {};
      try { data = await res.json(); } catch (_err) { data = { error: "Unexpected server response" }; }
      return { ok: res.ok, data };
    } catch (err) {
      return { ok: false, data: { error: "Could not reach local editor server: " + String(err) } };
    }
  }

  function currentPayload() {
    return activeMode === "raw" || !formDirty
      ? { mode: "raw", toml: document.getElementById("raw-toml").value }
      : { mode: "form", state: collectState() };
  }

  function activateTab(target) {
    activeMode = target === "raw" ? "raw" : "form";
    document.querySelectorAll(".tab").forEach(b => b.setAttribute("aria-selected", String(b.dataset.tab === target)));
    document.querySelectorAll(".panel").forEach(p => p.classList.toggle("active", p.id === "panel-" + target));
  }

  document.querySelectorAll(".panel:not(#panel-raw)").forEach(panel => {
    panel.addEventListener("input", () => { formDirty = true; });
    panel.addEventListener("change", () => { formDirty = true; });
  });

  document.querySelectorAll(".tab").forEach(btn => {
    btn.addEventListener("click", async () => {
      if (busy || sessionClosed || !rulesLoaded) return;
      const target = btn.dataset.tab;
      const nextMode = target === "raw" ? "raw" : "form";
      if (nextMode !== activeMode) {
        if (nextMode === "raw" && !formDirty) {
          activateTab(target);
          return;
        }
        let payload;
        try { payload = currentPayload(); } catch (err) {
          showStatus("Fix validation error before switching tabs: " + err.message, false);
          return;
        }
        busy = true;
        setMutationDisabled(true);
        try {
          const { ok, data } = await postJson("/api/validate", payload);
          if (sessionClosed) return;
          if (!ok) {
            showStatus("Fix validation error before switching tabs: " + data.error, false);
            return;
          }
          populateForm(data.state);
          document.getElementById("raw-toml").value = data.toml;
        } finally {
          busy = false;
          if (!sessionClosed && rulesLoaded) setMutationDisabled(false);
        }
      }
      activateTab(target);
    });
  });

  function setControlsDisabled(ids, disabled) {
    ids.forEach(id => { const btn = document.getElementById(id); if (btn) btn.disabled = disabled; });
  }
  function setMutationDisabled(disabled) { setControlsDisabled(["btn-validate", "btn-save"], disabled); }
  async function runAction(route, errPrefix, okMsg) {
    if (busy || sessionClosed) return;
    let payload;
    try { payload = currentPayload(); } catch (err) {
      showStatus(errPrefix + err.message, false);
      return;
    }
    busy = true;
    setMutationDisabled(true);
    try {
      const { ok, data } = await postJson(route, payload);
      if (sessionClosed) {
        if (route === "/api/save") { closedSaveShown = true; showStatus(CLOSED_MSG + " " + (ok ? okMsg(data) : errPrefix + data.error), ok); }
        return;
      }
      if (ok) {
        populateForm(data.state);
        document.getElementById("raw-toml").value = data.toml;
        showStatus(okMsg(data), true);
      } else {
        showStatus(errPrefix + data.error, false);
      }
    } finally {
      busy = false;
      if (!sessionClosed && rulesLoaded) setMutationDisabled(false);
    }
  }
  document.getElementById("btn-add-rif").addEventListener("click", () => { addRemoveIfRow(); formDirty = true; });
  document.getElementById("btn-validate").addEventListener("click", () => runAction(
    "/api/validate", "Validation error: ",
    data => "Valid rules.toml (tags digest " + data.tags_digest.slice(0, 12) + ", art digest " + data.art_digest.slice(0, 12) + ")."
  ));
  document.getElementById("btn-save").addEventListener("click", () => runAction(
    "/api/save", "Save refused: ",
    data => "Saved atomically to " + data.path + "."
  ));
  function setActionsDisabled(disabled) {
    setControlsDisabled(["btn-validate", "btn-save", "btn-close", "btn-add-rif"], disabled);
  }

  document.getElementById("btn-close").addEventListener("click", async () => {
    sessionClosed = true;
    setActionsDisabled(true);
    const { ok, data } = await postJson("/api/close", {});
    if (ok) {
      if (!closedSaveShown) showStatus(CLOSED_MSG, true);
    } else {
      sessionClosed = false;
      closedSaveShown = false;
      setControlsDisabled(["btn-close", "btn-add-rif"], false);
      if (!busy && rulesLoaded) setMutationDisabled(false);
      showStatus("Could not close session: " + data.error, false);
    }
  });

  function beaconClose(ev) {
    if (sessionClosed || (ev && ev.persisted) || !navigator.sendBeacon) return;
    sessionClosed = true;
    navigator.sendBeacon("/api/close", new Blob([JSON.stringify({ token, reason: "pagehide" })], { type: "text/plain" }));
  }
  if (typeof window !== "undefined") window.addEventListener("pagehide", beaconClose);

  buildControls();
  fetch("/api/rules").then(async r => {
    let data = {};
    try { data = await r.json(); } catch (_err) { data = { error: "Unexpected response loading rules" }; }
    if (sessionClosed) return;
    if (!r.ok) {
      showStatus("Failed to load rules.toml: " + (data.error || r.status), false);
      return;
    }
    document.getElementById("rules-path").textContent = data.path;
    populateForm(data.state);
    document.getElementById("raw-toml").value = data.toml;
    rulesLoaded = true;
    setMutationDisabled(false);
    if (data.error) {
      activateTab("raw");
      showStatus("Existing rules.toml has a validation error; repair it below and save: " + data.error, false);
    }
  }).catch(err => {
    if (!sessionClosed) showStatus("Could not reach local editor server: " + String(err), false);
  });
})();
"""


def render_editor_html(token: str, *, nonce: str = "") -> str:
    """Return the complete HTML document for the rules editor with *token* and CSP *nonce*."""
    safe_token = html.escape(token, quote=True)
    safe_nonce = html.escape(nonce, quote=True)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="tagsmith-token" content="{safe_token}">
<title>Tagsmith Rules Editor</title>
<style nonce="{safe_nonce}">{_PAGE_CSS}</style>
</head>
<body>
<header>
  <h1>Tagsmith Rules Editor</h1>
  <span id="rules-path" class="path"></span>
</header>
<nav class="tabs" role="tablist" aria-label="Rules sections">
  <button type="button" class="tab" data-tab="fields" aria-selected="true">Fields</button>
  <button type="button" class="tab" data-tab="characters" aria-selected="false">Characters</button>
  <button type="button" class="tab" data-tab="consistency" aria-selected="false">Consistency</button>
  <button type="button" class="tab" data-tab="capitalization" aria-selected="false">Capitalization</button>
  <button type="button" class="tab" data-tab="art" aria-selected="false">Art</button>
  <button type="button" class="tab" data-tab="health" aria-selected="false">Health &amp; Genres</button>
  <button type="button" class="tab" data-tab="naming" aria-selected="false">Naming</button>
  <button type="button" class="tab" data-tab="identify" aria-selected="false">Identify</button>
  <button type="button" class="tab" data-tab="raw" aria-selected="false">Raw TOML</button>
</nav>
<section id="panel-fields" class="panel active">
  <label>Keep patterns (one per line)<textarea id="fields-keep"></textarea></label>
  <label>Remove patterns (one per line)<textarea id="fields-remove"></textarea></label>
  <h3>Conditional removals (remove_if)</h3>
  <div id="remove-if-rows"></div>
  <button type="button" id="btn-add-rif" class="secondary">Add remove_if rule</button>
</section>
<section id="panel-characters" class="panel">
  <label>Preset<select id="char-preset">
    <option value="keys_only">keys_only</option>
    <option value="keys_and_accents">keys_and_accents</option>
    <option value="mac_keyboard">mac_keyboard</option>
  </select></label>
  <div id="char-kinds" class="grid"></div>
  <label>Keep values (one per line)<textarea id="char-keep-values"></textarea></label>
</section>
<section id="panel-consistency" class="panel">
  <label><input type="checkbox" id="con-rename"> Rename track filenames (rename_tracks)</label>
  <div id="consistency-checks" class="grid"></div>
</section>
<section id="panel-capitalization" class="panel">
  <label>Capitalization exceptions (one per line)<textarea id="cap-exceptions"></textarea></label>
</section>
<section id="panel-art" class="panel">
  <fieldset><legend>Safe picture-unchanged fixes</legend>
    <label><input type="checkbox" class="art-fix" value="strip_metadata"> strip_metadata</label>
    <label><input type="checkbox" class="art-fix" value="write_sidecar"> write_sidecar</label>
    <label><input type="checkbox" class="art-fix" value="remove_extra_images"> remove_extra_images</label>
  </fieldset>
  <div class="grid">
    <label>Minimum pixels (min_px)<input type="number" id="art-min-px" min="1"></label>
    <label>Maximum pixels (max_px)<input type="number" id="art-max-px" min="1"></label>
    <label>Aspect ratio tolerance (ask_ratio)<input type="number" id="art-ask-ratio" step="0.005" min="0" max="0.999"></label>
    <label>Maximum bytes (max_bytes)<input type="number" id="art-max-bytes" min="1"></label>
    <label>Sidecar base name (sidecar_name)<input type="text" id="art-sidecar"></label>
  </div>
</section>
<section id="panel-health" class="panel">
  <div class="grid">
    <label>MP3Gain target dB (gain_target_db)<input type="number" id="health-gain-db" step="0.5" min="75" max="105"></label>
    <label>Fake-320 minimum kbps (fake_320_min_kbps)<input type="number" id="health-min-kbps" min="192" max="320"></label>
    <label>Fake-320 cutoff Hz (fake_320_cutoff_hz)<input type="number" id="health-cutoff-hz" min="12000" max="20000"></label>
  </div>
  <label>Canonical genres (one per line)<textarea id="genres-canonical"></textarea></label>
  <label>Genre rewrites (source = target, one per line)<textarea id="genres-map"></textarea></label>
</section>
<section id="panel-naming" class="panel">
  <div class="grid">
    <label>Track filename template (track_filename)<input type="text" id="naming-track-filename"></label>
    <label>Album folder template (album_folder)<input type="text" id="naming-album-folder"></label>
    <label>Artist folder template (artist_folder)<input type="text" id="naming-artist-folder"></label>
    <label>Disc folder template (disc_folder)<input type="text" id="naming-disc-folder"></label>
    <label>Compilation album artist (compilation_artist)<input type="text" id="naming-compilation-artist"></label>
  </div>
  <label><input type="checkbox" id="naming-fold-typable"> Fold untypable characters in filenames and folder names (fold_typable)</label>
</section>
<section id="panel-identify" class="panel">
  <div class="grid">
    <label><input type="checkbox" id="identify-auto-apply"> Auto-apply clear matches (auto_apply)</label>
    <label><input type="checkbox" id="identify-write-mbids"> Write MusicBrainz IDs (write_musicbrainz_ids)</label>
    <label>Auto-pick min score (auto_pick_min_score)<input type="number" id="identify-min-score" step="0.01" min="0" max="1"></label>
    <label>Auto-pick margin (auto_pick_margin)<input type="number" id="identify-margin" step="0.01" min="0" max="1"></label>
    <label>Genre policy (genre_policy)<select id="identify-genre-policy"><option value="keep_existing">keep_existing</option><option value="musicbrainz">musicbrainz</option></select></label>
  </div>
  <label>Preferred countries (one per line)<textarea id="identify-countries"></textarea></label>
  <label>Preferred formats (one per line)<textarea id="identify-formats"></textarea></label>
  <p class="path">Manage the AcoustID API key and Discogs token in Tagsmith Settings (saved natively to sources.toml, mode 0600).</p>
</section>
<section id="panel-raw" class="panel">
  <label>Raw rules.toml<textarea id="raw-toml"></textarea></label>
</section>
<div class="actions">
  <button type="button" id="btn-validate" class="secondary" disabled>Validate</button>
  <button type="button" id="btn-save" class="primary" disabled>Save rules.toml</button>
  <button type="button" id="btn-close" class="secondary">Done</button>
</div>
<div id="status" role="status" aria-live="polite"></div>
<script nonce="{safe_nonce}">{_PAGE_JS}</script>
</body>
</html>
"""
