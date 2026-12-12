/* ═══════════════════════════════════════════════════════════════════════════
   Filmer Administration UI — vanilla JS, no build step, offline-safe.
   Talks to the FastAPI backend under /api/*. No external CDN.
   ═══════════════════════════════════════════════════════════════════════════ */
(function () {
  "use strict";

  const API = {
    health: "/api/health",
    asrGet: "/api/config/asr",
    asrPost: "/api/config/asr",
    settingsGet: "/api/config/settings",
    settingsPost: "/api/config/settings",
    discovered: "/api/models/discovered",
  };

  /* ── Tiny DOM + fetch helpers ───────────────────────────────────────────── */
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const k in attrs) {
        if (k === "class") node.className = attrs[k];
        else if (k === "text") node.textContent = attrs[k];
        else if (k === "html") node.innerHTML = attrs[k];
        else if (k.startsWith("on") && typeof attrs[k] === "function")
          node.addEventListener(k.slice(2), attrs[k]);
        else if (attrs[k] !== null && attrs[k] !== undefined)
          node.setAttribute(k, attrs[k]);
      }
    }
    (children || []).forEach((c) => {
      if (c == null) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function apiErrorVisible(show) {
    $("#api-error-banner").hidden = !show;
  }

  /** JSON fetch with a consistent error shape. Throws on non-OK / network fail. */
  async function req(method, url, body) {
    let res;
    try {
      res = await fetch(url, {
        method: method,
        headers: { "Content-Type": "application/json" },
        body: body !== undefined ? JSON.stringify(body) : undefined,
      });
    } catch (e) {
      apiErrorVisible(true);
      throw new Error("network error: cannot reach the API");
    }
    apiErrorVisible(false);
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-JSON */ }
    if (!res.ok) {
      const detail = (data && (data.detail || data.message)) || ("HTTP " + res.status);
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  /* ── Shared: masked API-key status ──────────────────────────────────────── */
  function renderKeyStatus(set, masked) {
    const box = $("#key-status");
    const text = $("#key-text");
    if (set) {
      box.dataset.state = "set";
      text.textContent = "API key: SET  (" + (masked || "•••") + ")";
    } else {
      box.dataset.state = "unset";
      text.textContent = "API key: NOT SET (env LITELLM_API_KEY)";
    }
    return { set: !!set, masked: masked || "" };
  }

  /* ── Status flash line (per tab) ────────────────────────────────────────── */
  function flashStatus(which, cls, msg) {
    const line = $(which === "asr" ? "#asr-status" : "#settings-status");
    if (!line) return;
    line.className = "save-status " + cls;
    line.textContent = msg;
    if (which === "asr") {
      setTimeout(() => { if (line.textContent === msg) { line.textContent = ""; line.className = "save-status"; } }, 4000);
    }
  }

  /* ══════════════════════════════════════════════════════════════════════════
     TAB SWITCHING
     ══════════════════════════════════════════════════════════════════════════ */
  function switchTab(name) {
    $$(".tab").forEach((t) => {
      const on = t.dataset.tab === name;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", on ? "true" : "false");
    });
    $$(".panel").forEach((p) => { p.hidden = p.id !== "tab-" + name; });
  }

  /* ══════════════════════════════════════════════════════════════════════════
     TAB 1 — ASR SERVICES (failover chain)
     ══════════════════════════════════════════════════════════════════════════ */
  let asrServices = [];
  let asrComment = null;

  function blankService() {
    return {
      name: "new-service",
      base_url: "http://172.30.0.133:4000/v1",
      model: "",
      api_key_env: "LITELLM_API_KEY",
      default_language: "fa",
      timeout: 120.0,
      enabled: true,
      note: "",
    };
  }

  function textInput(value, placeholder) {
    return el("input", { type: "text", value: value == null ? "" : String(value), placeholder: placeholder || "" });
  }
  function numInput(value, step) {
    return el("input", { type: "number", step: step || "1", value: value == null ? "" : String(value) });
  }

  function serviceCard(svc, index, count) {
    const nameIn = textInput(svc.name, "asr-ismc");
    const urlIn = textInput(svc.base_url, "http://172.30.0.133:4000/v1");
    const modelIn = textInput(svc.model, "asr-ismc / whisper-persian-4");
    const langSel = el("select", {}, [
      ["fa", "fa"], ["en", "en"], ["fr", "fr"], ["de", "de"], ["auto", "auto"],
    ].map(([v, l]) => el("option", { value: v, text: l })));
    langSel.value = svc.default_language || "fa";
    const timeoutIn = numInput(svc.timeout, "1");
    const noteIn = textInput(svc.note || "", "optional note (not used by the adapter)");
    const enabledChk = el("input", { type: "checkbox" });
    if (svc.enabled !== false) enabledChk.checked = true;

    function writeBack() {
      svc.name = nameIn.value.trim();
      svc.base_url = urlIn.value.trim();
      svc.model = modelIn.value.trim();
      svc.default_language = langSel.value;
      svc.timeout = parseFloat(timeoutIn.value) || 120.0;
      svc.note = noteIn.value.trim();
      svc.enabled = enabledChk.checked;
    }
    [nameIn, urlIn, modelIn, timeoutIn, noteIn].forEach((i) =>
      i.addEventListener("input", writeBack));
    langSel.addEventListener("change", writeBack);
    enabledChk.addEventListener("change", writeBack);

    const orderLabel = el("div", { class: "order-label" });
    orderLabel.textContent = index === 0 ? "PRIMARY" : "FALLBACK #" + index;
    const upBtn = el("button", { text: "▲", title: "Move up" });
    const downBtn = el("button", { text: "▼", title: "Move down" });
    upBtn.disabled = index === 0;
    downBtn.disabled = index === count - 1;
    upBtn.addEventListener("click", () => {
      if (index > 0) {
        const t = asrServices[index - 1]; asrServices[index - 1] = asrServices[index]; asrServices[index] = t;
        renderServiceList();
      }
    });
    downBtn.addEventListener("click", () => {
      if (index < count - 1) {
        const t = asrServices[index + 1]; asrServices[index + 1] = asrServices[index]; asrServices[index] = t;
        renderServiceList();
      }
    });

    const removeBtn = el("button", { class: "btn btn-remove", text: "🗑 Remove" });
    removeBtn.addEventListener("click", () => {
      if (asrServices.length <= 1) { alert("At least one service is required."); return; }
      asrServices.splice(index, 1);
      renderServiceList();
    });

    return el("div", { class: "service-card" }, [
      el("div", { class: "row" }, [
        el("div", { class: "service-order" }, [orderLabel, el("div", { class: "reorder" }, [upBtn, downBtn])]),
        el("div", {}, [el("label", { text: "name" }), nameIn]),
        el("div", {}, [el("label", { text: "base_url (incl. /v1)" }), urlIn]),
      ]),
      el("div", { class: "row" }, [
        el("div", {}, [el("label", { text: "model id" }), modelIn]),
        el("div", {}, [el("label", { text: "default_language" }), langSel]),
        el("div", {}, [el("label", { text: "timeout (s)" }), timeoutIn]),
      ]),
      el("div", { class: "service-meta" }, [
        el("label", { class: "enabled-toggle" }, [enabledChk, "enabled"]),
        el("div", { class: "note-input" }, [el("label", { text: "note" }), noteIn]),
        removeBtn,
      ]),
    ]);
  }

  function renderServiceList() {
    const list = $("#service-list");
    list.innerHTML = "";
    if (!asrServices.length) {
      list.appendChild(el("p", { class: "muted", text: "No services. Click 'Add service'." }));
      return;
    }
    asrServices.forEach((svc, i) => list.appendChild(serviceCard(svc, i, asrServices.length)));
  }

  function renderAsrKeyNote(keyInfo) {
    const note = $("#asr-key-note");
    if (!note) return;
    if (keyInfo.set) {
      note.innerHTML = "";
      note.appendChild(el("span", { text: "API key: SET → " }));
      note.appendChild(el("span", { class: "mono", text: keyInfo.masked }));
      note.appendChild(el("span", { text: "  (key is masked; read from environment)" }));
    } else {
      note.innerHTML = "API key: <strong>NOT SET</strong> — set <span class='mono'>LITELLM_API_KEY</span> in the environment before running the health check or discovery.";
    }
  }

  async function loadAsr() {
    try {
      const data = await req("GET", API.asrGet);
      asrServices = (data.services || []).map((s) => Object.assign(blankService(), s));
      asrComment = data._comment || null;
      renderServiceList();
    } catch (e) {
      asrServices = [blankService()];
      renderServiceList();
      flashStatus("asr", "err", "Failed to load ASR config: " + e.message);
    }
  }

  async function saveAsr() {
    if (!asrServices.length) return flashStatus("asr", "err", "Add at least one service.");
    for (const s of asrServices) {
      if (!s.name || !s.base_url || !s.model) {
        return flashStatus("asr", "err", "Every service needs a name, base_url and model.");
      }
    }
    try {
      await req("POST", API.asrPost, {
        _comment: asrComment,
        services: asrServices.map((s) => ({
          name: s.name,
          base_url: s.base_url,
          model: s.model,
          api_key_env: s.api_key_env || "LITELLM_API_KEY",
          default_language: s.default_language,
          timeout: s.timeout,
          enabled: s.enabled,
          note: s.note || null,
        })),
      });
      flashStatus("asr", "ok", "✓ ASR config saved to config/asr.json");
    } catch (e) {
      flashStatus("asr", "err", "Save failed: " + e.message);
    }
  }

  async function discoverModels() {
    const box = $("#discover-box");
    const content = $("#discover-content");
    box.hidden = false;
    content.innerHTML = "<p class='muted'>Querying the gateway…</p>";
    try {
      const data = await req("GET", API.discovered);
      content.innerHTML = "";
      if (data.error) {
        content.appendChild(el("div", { class: "discover-error", text: "⚠ " + data.error }));
        if (!data.models || !data.models.length) return;
      }
      if (!data.models.length) {
        content.appendChild(el("p", { class: "muted", text: "No ASR-relevant models returned." }));
        return;
      }
      data.models.forEach((m) => {
        const id = m.id || m.name || "<unknown>";
        const mode = m.mode || "";
        const svc = m.service || "";
        // Flag likely "Whisper Persian 4" candidates (whisper + fa/persian/4).
        const cand = /whisper.*(\bfa\b|persian|4|v4)|(\bfa\b|persian).*whisper/i.test(id);
        const meta = (mode ? "mode=" + mode : "") + (svc ? " · " + svc : "") + (cand ? "  ⭐ CANDIDATE" : "");
        const row = el("div", { class: "model-item" + (cand ? " candidate" : "") }, [
          el("div", {}, [
            el("span", { class: "m-id", text: id }),
            "  ",
            el("span", { class: "m-meta", text: meta }),
          ]),
          el("button", { class: "btn btn-copy", text: "Copy" }),
        ]);
        const copyBtn = row.lastElementChild;
        copyBtn.addEventListener("click", () => {
          (navigator.clipboard ? navigator.clipboard.writeText(id) : Promise.reject())
            .then(() => { copyBtn.textContent = "Copied ✓"; setTimeout(() => (copyBtn.textContent = "Copy"), 1500); })
            .catch(() => { prompt("Copy the model id:", id); });
        });
        content.appendChild(row);
      });
    } catch (e) {
      content.innerHTML = "";
      content.appendChild(el("div", { class: "discover-error", text: "Discovery failed: " + e.message }));
    }
  }

  /* ══════════════════════════════════════════════════════════════════════════
     TAB 2 — KEY SETTINGS
     ══════════════════════════════════════════════════════════════════════════ */
  async function loadSettings() {
    try {
      const data = await req("GET", API.settingsGet);
      const f = $("#settings-form");
      f.embedding_model.value = data.embedding_model || "";
      f.vector_db.value = data.vector_db || "chromadb";
      f.srt_offset.value = data.srt_offset == null ? "" : String(data.srt_offset);
      f.max_duration.value = data.max_duration == null ? "" : String(data.max_duration);
      f.max_scene_repeats.value = data.max_scene_repeats == null ? "2" : String(data.max_scene_repeats);
      f.default_language.value = data.default_language || "fa";
    } catch (e) {
      flashStatus("settings", "err", "Failed to load settings: " + e.message);
    }
  }

  async function saveSettings(e) {
    if (e) e.preventDefault();
    const f = $("#settings-form");
    const body = {
      embedding_model: f.embedding_model.value.trim(),
      vector_db: f.vector_db.value,
      srt_offset: f.srt_offset.value === "" ? null : parseFloat(f.srt_offset.value),
      max_duration: f.max_duration.value === "" ? null : parseFloat(f.max_duration.value),
      max_scene_repeats: (() => {
        const v = parseInt(f.max_scene_repeats.value, 10);
        return isNaN(v) ? null : Math.max(1, v);
      })(),
      default_language: f.default_language.value,
    };
    try {
      await req("POST", API.settingsPost, body);
      flashStatus("settings", "ok", "✓ Settings saved to config/settings.json");
    } catch (err) {
      flashStatus("settings", "err", "Save failed: " + err.message);
    }
  }

  /* ══════════════════════════════════════════════════════════════════════════
     TAB 3 — HEALTH CHECK
     ══════════════════════════════════════════════════════════════════════════ */
  function healthCard(s) {
    const isGreen = s.status === "green";
    const cls = isGreen ? "status-green" : "status-red";
    const badgeText = isGreen ? "✓ GREEN / OK" : "✗ RED / FAIL";
    return el("div", { class: "health-card " + cls }, [
      el("div", { class: "hc-head" }, [
        el("span", { class: "badge", text: badgeText }),
        el("span", { class: "hc-name", text: s.name }),
      ]),
      el("div", { class: "hc-detail", text: s.detail || "(no detail)" }),
      el("div", { class: "hc-facts" }, [
        el("span", {}, ["reachable: ", el("b", { text: String(s.reachable) })]),
        el("span", {}, ["auth_ok: ", el("b", { text: String(s.auth_ok) })]),
        el("span", {}, ["models_found: ", el("b", { text: String(s.models_found) })]),
      ]),
    ]);
  }

  async function runHealth() {
    const results = $("#health-results");
    const note = $("#health-key-note");
    results.innerHTML = "<p class='muted'>Running health check…</p>";
    note.innerHTML = "";
    try {
      const data = await req("GET", API.health);
      const keyInfo = renderKeyStatus(data.api_key_set, data.api_key_masked);
      note.innerHTML = "";
      if (keyInfo.set) {
        note.appendChild(el("span", { text: "API key: SET → " }));
        note.appendChild(el("span", { class: "mono", text: keyInfo.masked }));
        note.appendChild(el("span", { text: "  ·  " + (data.generated_at || "") }));
      } else {
        note.innerHTML = "API key: <strong>NOT SET</strong> — services that need the key will report RED until <span class='mono'>LITELLM_API_KEY</span> is exported.";
      }
      results.innerHTML = "";
      if (!data.services.length) {
        results.appendChild(el("p", { class: "muted", text: "No enabled services to check." }));
        return;
      }
      data.services.forEach((s) => results.appendChild(healthCard(s)));
    } catch (e) {
      results.innerHTML = "";
      results.appendChild(el("div", { class: "health-card status-red" }, [
        el("div", { class: "hc-head" }, [el("span", { class: "badge", text: "✗ RED / FAIL" }), el("span", { class: "hc-name", text: "API" })]),
        el("div", { class: "hc-detail", text: e.message }),
      ]));
    }
  }

  /* ══════════════════════════════════════════════════════════════════════════
     BOOT
     ══════════════════════════════════════════════════════════════════════════ */
  function wire() {
    $$(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));
    $("#btn-add-service").addEventListener("click", () => { asrServices.push(blankService()); renderServiceList(); });
    $("#btn-save-asr").addEventListener("click", saveAsr);
    $("#btn-discover").addEventListener("click", discoverModels);
    $("#settings-form").addEventListener("submit", saveSettings);
    $("#btn-run-health").addEventListener("click", runHealth);
  }

  async function init() {
    wire();
    // Best-effort key status from the health endpoint (also warms the banner).
    try {
      const h = await req("GET", API.health);
      renderKeyStatus(h.api_key_set, h.api_key_masked);
      renderAsrKeyNote({ set: h.api_key_set, masked: h.api_key_masked });
    } catch (e) {
      renderKeyStatus(false, "");
      renderAsrKeyNote({ set: false, masked: "" });
    }
    await Promise.all([loadAsr(), loadSettings()]);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
