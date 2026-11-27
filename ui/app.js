/* Yandex Scraper UI — talks to the local API in yvs/gui_server.py */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const api = async (path, body) => {
  const r = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-Token": window.TOKEN, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
};

const toast = (msg, isError = false) => {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.toggle("error", isError);
  t.classList.add("show");
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.remove("show"), 2800);
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtDur = (s) => {
  if (!s) return "";
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(x).padStart(2, "0")}` : `${m}:${String(x).padStart(2, "0")}`;
};
const fmtNum = (n) => n == null ? "" : n >= 1e9 ? (n / 1e9).toFixed(1) + "B" : n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "K" : String(n);
const fmtAge = (iso) => {
  if (!iso) return "";
  const d = (Date.now() - new Date(iso)) / 864e5;
  if (d < 1) return "today";
  if (d < 30) return `${Math.round(d)} d ago`;
  if (d < 365) return `${Math.round(d / 30)} mo ago`;
  return `${(d / 365).toFixed(1).replace(".0", "")} yr ago`;
};
const fmtSize = (b) => b > 1e9 ? (b / 1e9).toFixed(2) + " GB" : (b / 1e6).toFixed(0) + " MB";
const fmtSpeed = (b) => b ? (b > 1e6 ? (b / 1e6).toFixed(1) + " MB/s" : (b / 1e3).toFixed(0) + " KB/s") : "";

/* ---------------------------------------------------------------- navigation */
const show = (name) => {
  if (!$(`#view-${name}`)) name = "search";
  if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "library") loadLibrary();
  if (name === "settings") loadSettings();
  if (name === "update") checkUpdate();
};
$$(".nav-item").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
document.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey)) return;
  const v = { 1: "search", 2: "library", 3: "settings", 4: "update" }[e.key];
  if (v) { e.preventDefault(); show(v); }
});

/* ---------------------------------------------------------------- state / sidebar */
let state = {};
const refreshState = async () => {
  try {
    state = await api("/api/state");
  } catch { return; }
  $("#versionLabel").textContent = `Version ${state.version}`;
  $("#outDirHint").textContent = state.output_dir.replace(/^\/Users\/[^/]+/, "~");
  $("#keyStatus").innerHTML =
    `<span class="${state.keys.deepseek ? "on" : ""}">DeepSeek ${state.keys.deepseek ? "connected" : "not set"}</span>`;
  const b = $("#updateBadge");
  b.hidden = !state.update_behind;
  b.textContent = state.update_behind || "";
};

/* ---------------------------------------------------------------- search controls */
const opts = { quality: "720", length: "", max: 5 };
$$(".seg").forEach((seg) => seg.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  $$("button", seg).forEach((x) => x.classList.toggle("on", x === btn));
  opts[seg.dataset.name] = btn.dataset.v;
}));
$$(".stepper button").forEach((b) => b.addEventListener("click", () => {
  opts.max = Math.max(1, Math.min(50, opts.max + Number(b.dataset.step)));
  $("#maxOut").textContent = opts.max;
}));
const syncRunLabel = () => { $("#runBtn").textContent = $("#previewToggle").checked ? "Find videos" : "Find and download"; };
$("#previewToggle").addEventListener("change", syncRunLabel);

$("#loadKwFile").addEventListener("click", async () => {
  const { keywords } = await api("/api/keywords");
  if (!keywords.length) return toast("keywords.txt is empty. Add one keyword per line", true);
  $("#kwInput").value = keywords.join(", ");
  toast(`Loaded ${keywords.length} keyword${keywords.length === 1 ? "" : "s"} from keywords.txt`);
});

$("#searchForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const keywords = $("#kwInput").value.split(/[,\n]/).map((s) => s.trim()).filter(Boolean);
  if (!keywords.length) { $("#kwInput").focus(); return toast("Type at least one keyword", true); }
  try {
    await api("/api/run", { keywords, preview: $("#previewToggle").checked, max: opts.max, quality: opts.quality, length: opts.length });
  } catch (err) { return toast(err.message, true); }
  resetSheet();
  setRunning(true);
  poll();
});
$("#stopBtn").addEventListener("click", async () => {
  await api("/api/stop", {});
  $("#stopBtn").textContent = "Stopping…";
});

const setRunning = (on) => {
  $("#runBtn").disabled = on;
  $("#stopBtn").hidden = !on;
  $("#stopBtn").textContent = "Stop";
  $("#kwInput").disabled = on;
};

/* ---------------------------------------------------------------- live events */
let seq = 0, polling = false;
const frames = new Map();     // video key -> element
const chips = new Map();      // keyword  -> chip element
const logEl = $("#log");

const resetSheet = () => {
  seq = 0; frames.clear(); chips.clear();
  $("#sheet").innerHTML = "";
  $("#runline").innerHTML = ""; $("#runline").hidden = false;
  $("#blockedAlert").hidden = true;
  logEl.textContent = "";
};

const PHASE = { searching: "Searching", ranking: "Ranking", downloading: "Downloading", done: "Done" };
const chipFor = (kw) => {
  if (!chips.has(kw)) {
    const c = document.createElement("span");
    c.className = "kwchip";
    c.innerHTML = `<span class="dot"></span><span class="kw">${esc(kw)}</span><span class="phase"></span>`;
    $("#runline").append(c);
    chips.set(kw, c);
  }
  return chips.get(kw);
};
const setPhase = (kw, phase, extra = "") => {
  const c = chipFor(kw);
  c.dataset.phase = phase;
  $(".phase", c).textContent = extra || PHASE[phase] || phase;
};

const ring = (score) => {
  const r = 14, c = 2 * Math.PI * r, p = Math.max(0, Math.min(10, score || 0)) / 10;
  return `<svg class="ring" viewBox="0 0 34 34" aria-label="Score ${score}">
    <circle cx="17" cy="17" r="17"/>
    <circle class="arc" cx="17" cy="17" r="${r}" stroke-dasharray="${c * p} ${c}"/>
    <text x="17" y="17.5">${(score || 0).toFixed(1).replace(".0", "")}</text></svg>`;
};
const SPARK = `<svg viewBox="0 0 12 12" aria-hidden="true"><path d="M6 0l1.4 4.6L12 6l-4.6 1.4L6 12 4.6 7.4 0 6l4.6-1.4z"/></svg>`;

const renderRanked = (kw, videos) => {
  const block = document.createElement("section");
  block.className = "kw-block";
  block.innerHTML = `<div class="kw-title"><h2>${esc(kw)}</h2><span class="muted">${videos.length} best matches</span></div><div class="frames"></div>`;
  const grid = $(".frames", block);
  videos.forEach((v, i) => {
    const f = document.createElement("article");
    f.className = "frame enter";
    f.style.setProperty("--i", Math.min(i, 16));
    f.dataset.status = "idle";
    const meta = [v.channel && esc(v.channel), v.views != null && `${fmtNum(v.views)} views`, fmtAge(v.date)].filter(Boolean)
      .map((m) => `<span>${m}</span>`).join("");
    f.innerHTML = `
      <div class="shot">
        ${v.thumbnail ? `<img src="${esc(v.thumbnail)}" alt="" loading="lazy" onerror="this.remove()">` : ""}
        ${ring(v.score)}
        <span class="chip"></span>
        ${v.host ? `<span class="host">${esc(v.host)}</span>` : ""}
        ${v.duration ? `<span class="dur">${fmtDur(v.duration)}</span>` : ""}
        <div class="bar"><i></i></div>
      </div>
      <div class="title" title="${esc(v.title)}">${esc(v.title)}</div>
      <div class="meta">${meta}</div>
      ${v.brain_reason ? `<div class="why">${SPARK}<span>${esc(v.brain_reason)}</span></div>` : ""}
      <a class="src" href="${esc(v.url)}" target="_blank" rel="noopener" aria-label="Open ${esc(v.title)}"></a>`;
    grid.append(f);
    frames.set(v.key, f);
  });
  $("#sheet").append(block);
};

const setFrame = (key, status, chipText, pct) => {
  const f = frames.get(key);
  if (!f) return;
  f.dataset.status = status;
  $(".chip", f).textContent = chipText || "";
  if (pct != null) $(".bar i", f).style.width = `${pct}%`;
  return f;
};

const DONE_TEXT = {
  not_hd: (r) => r.height ? `Only ${r.height}p` : "Not HD",
  already_downloaded: () => "Already saved",
  probe_failed: () => "Unavailable",
  download_failed: () => "Failed",
  incomplete: () => "Incomplete",
  skipped_live: () => "Live stream",
  cancelled: () => "Stopped",
};

const handle = (ev) => {
  switch (ev.type) {
    case "log":
      logEl.textContent += ev.msg + "\n";
      logEl.scrollTop = logEl.scrollHeight;
      if (ev.msg.trim()) $("#activityLast").textContent = ev.msg.trim();
      break;
    case "phase": setPhase(ev.keyword, ev.phase); break;
    case "queries": setPhase(ev.keyword, "searching", `Searching ${ev.queries.length} queries`); break;
    case "ranked": renderRanked(ev.keyword, ev.videos); break;
    case "blocked": $("#blockedAlert").hidden = false; break;
    case "dl_start": setFrame(ev.key, "active", "Starting", 0); break;
    case "dl_progress": {
      const pct = ev.pct ?? 0;
      setFrame(ev.key, "active", `${ev.stage === "audio" ? "Audio" : "Video"} ${Math.round(pct)}%  ${fmtSpeed(ev.speed)}`, pct);
      break;
    }
    case "dl_done": {
      if (ev.status === "ok") {
        const f = setFrame(ev.key, "ok", `Saved ${ev.height ? ev.height + "p" : ""}`, 100);
        if (f) {
          const a = $("a.src", f);
          a.removeAttribute("href");
          a.title = "Show in Finder";
          a.onclick = () => api("/api/open", { path: ev.file, reveal: true }).catch((e) => toast(e.message, true));
        }
      } else {
        setFrame(ev.key, "skip", (DONE_TEXT[ev.status] || (() => ev.status))(ev));
      }
      break;
    }
    case "keyword_done":
      setPhase(ev.keyword, "done", ev.found === 0 ? "No results" : `${ev.downloaded} saved`);
      break;
    case "error": toast(ev.msg + ". Copy log has the details", true); break;
    case "all_done":
      setRunning(false);
      toast(ev.cancelled ? "Stopped" : `Finished: ${ev.downloaded} new video${ev.downloaded === 1 ? "" : "s"} saved`);
      if (!frames.size && !$("#sheet").children.length) {
        $("#sheet").innerHTML = `<div class="empty"><h2>Nothing passed your filters</h2><p>Loosen the length or view limits in Settings, or try broader keywords.</p></div>`;
      }
      break;
  }
};

const poll = async () => {
  if (polling) return;
  polling = true;
  try {
    for (;;) {
      const { events, running } = await api(`/api/events?since=${seq}`);
      events.forEach((e) => { handle(e); seq = e.seq + 1; });
      if (!running && !events.length) break;
      await new Promise((r) => setTimeout(r, 600));
    }
  } catch (e) { toast(e.message, true); }
  polling = false;
  setRunning(false);
};

/* ---------------------------------------------------------------- library */
const FILM = `<svg viewBox="0 0 20 20"><rect x="2.5" y="4" width="15" height="12" rx="2.5"/><path d="M8.5 7.5v5l4-2.5z"/></svg>`;
const loadLibrary = async () => {
  const { groups } = await api("/api/library");
  const el = $("#libList");
  if (!groups.length) {
    el.innerHTML = `<div class="lib-empty glass"><h2 style="margin:0 0 6px;font-size:17px">No videos yet</h2><p class="muted" style="margin:0">Downloads from Search show up here, grouped by keyword.</p></div>`;
    return;
  }
  el.innerHTML = groups.map((g) => `
    <div class="lib-group glass">
      <h3>${esc(g.keyword)} <span class="muted">${g.files.length} video${g.files.length === 1 ? "" : "s"}</span></h3>
      ${g.files.map((f) => `
        <div class="lib-row">${FILM}
          <span class="name" title="${esc(f.name)}">${esc(f.name)}</span>
          <span class="meta">${fmtSize(f.size)}</span>
          <button class="btn small ghost" data-open="${esc(f.path)}">Play</button>
          <button class="btn small" data-reveal="${esc(f.path)}">Show in Finder</button>
        </div>`).join("") || `<div class="lib-row"><span></span><span class="muted">Only result lists in this folder</span></div>`}
    </div>`).join("");
};
$("#libList").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const path = b.dataset.open || b.dataset.reveal;
  api("/api/open", { path, reveal: !!b.dataset.reveal }).catch((err) => toast(err.message, true));
});
$("#refreshLib").addEventListener("click", loadLibrary);
$("#openFolder").addEventListener("click", () => api("/api/open", {}).catch((e) => toast(e.message, true)));

/* ---------------------------------------------------------------- settings */
const getPath = (o, p) => p.split(".").reduce((a, k) => (a == null ? a : a[k]), o);
const setPath = (o, p, v) => { const ks = p.split("."); const last = ks.pop(); ks.reduce((a, k) => (a[k] ??= {}), o)[last] = v; };

const loadSettings = async () => {
  const { settings, keys } = await api("/api/settings");
  $$("[data-path]").forEach((el) => {
    let v = getPath(settings, el.dataset.path);
    const t = el.dataset.type;
    if (t === "list") v = (v || []).join(", ");
    else if (t === "minutes") v = v == null ? "" : +(v / 60).toFixed(1);
    else if (t === "range") v = (v || []).join(" – ");
    if (el.type === "checkbox") el.checked = !!v;
    else el.value = v ?? "";
  });
  $$("[data-key]").forEach((el) => {
    el.value = "";
    const set = keys[el.dataset.key];
    el.placeholder = set ? "Saved. Type to replace" : "sk-…";
    el.classList.toggle("saved", set);
  });
};

$("#saveSettings").addEventListener("click", async () => {
  const settings = {}, keys = {};
  $$("[data-path]").forEach((el) => {
    const t = el.dataset.type;
    let v = el.type === "checkbox" ? el.checked : el.value.trim();
    if (t === "list") v = v ? v.split(",").map((s) => s.trim()).filter(Boolean) : [];
    else if (t === "minutes") v = v === "" ? null : Math.round(parseFloat(v) * 60);
    else if (t === "nullable") v = v === "" ? null : Number(v);
    else if (t === "range") {
      const n = v.split(/[^\d.]+/).filter(Boolean).map(Number);
      v = n.length >= 2 ? [n[0], n[1]] : n.length ? [n[0], n[0] * 2] : [2.5, 5];
    } else if (el.type === "number") v = v === "" ? null : Number(v);
    else if (el.tagName === "SELECT" && v === "") v = null;
    setPath(settings, el.dataset.path, v);
  });
  $$("[data-key]").forEach((el) => { if (el.value.trim()) keys[el.dataset.key] = el.value.trim(); });
  try {
    await api("/api/settings", { settings, keys });
    toast("Settings saved");
    loadSettings(); refreshState();
  } catch (e) { toast(e.message, true); }
});

/* ---------------------------------------------------------------- update */
const checkUpdate = async () => {
  $("#updState").textContent = "Checking GitHub…";
  $("#doUpd").disabled = true;
  $("#updOut").hidden = true;
  try {
    const u = await api("/api/update/check");
    $("#updVersion").textContent = `Installed version ${u.version}`;
    if (!u.can_update) {
      $("#updState").textContent = "Updates need a git clone";
      $("#updLog").innerHTML = `<li class="muted">Reinstall with git clone (see README) to turn on one-click updates.</li>`;
    } else if (u.behind > 0) {
      $("#updState").textContent = `${u.behind} update${u.behind === 1 ? "" : "s"} ready to install`;
      $("#updLog").innerHTML = u.log.map((l) => `<li>${esc(l.replace(/^\s*•\s*/, ""))}</li>`).join("");
      $("#doUpd").disabled = false;
    } else if (u.behind < 0) {
      $("#updState").textContent = "Couldn't reach GitHub";
      $("#updLog").innerHTML = `<li class="muted">${esc(u.log[0] || "Check your internet connection and try again.")}</li>`;
    } else {
      $("#updState").textContent = "You're on the latest version";
      $("#updLog").innerHTML = "";
    }
    refreshState();
  } catch (e) { $("#updState").textContent = e.message; }
};
$("#checkUpd").addEventListener("click", checkUpdate);
$("#doUpd").addEventListener("click", async () => {
  $("#doUpd").disabled = true;
  $("#updState").textContent = "Updating…";
  try {
    const r = await api("/api/update", {});
    $("#updOut").hidden = false;
    $("#updOut").textContent = r.output.trim();
    if (r.updated) {
      $("#updState").textContent = "Updated. Restarting…";
      await api("/api/restart", {});
      // wait for the relaunched server, then reload
      for (let i = 0; i < 40; i++) {
        await new Promise((res) => setTimeout(res, 500));
        try { const ok = await fetch("/", { cache: "no-store" }); if (ok.ok) { location.reload(); return; } } catch {}
      }
    } else {
      $("#updState").textContent = "You're on the latest version";
    }
  } catch (e) { $("#updState").textContent = e.message; $("#doUpd").disabled = false; }
});

/* ---------------------------------------------------------------- logs: tabs, technical log, copy */
let logTab = "activity", techSeq = 0, techErrors = 0;
const techEl = $("#techLog");
const HINTS = { activity: "What the app is doing, step by step", tech: "Every request, error and traceback. This is what helps Claude debug" };

$("#logTabs").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  logTab = b.dataset.tab;
  $$("#logTabs button").forEach((x) => x.classList.toggle("on", x === b));
  logEl.hidden = logTab !== "activity";
  techEl.hidden = logTab !== "tech";
  $("#logHint").textContent = HINTS[logTab];
  if (logTab === "tech") { techErrors = 0; $("#tabErrs").hidden = true; $("#errDot").hidden = true; pollTech(); techEl.scrollTop = techEl.scrollHeight; }
});

const lineClass = (l) => / (ERROR|CRITICAL) /.test(l) ? "e" : / WARNING /.test(l) ? "w" : / DEBUG /.test(l) ? "d" : "";
const pollTech = async () => {
  try {
    const { lines, next } = await api(`/api/log?since=${techSeq}`);
    if (next < techSeq) { techEl.textContent = ""; }   // server restarted
    techSeq = next;
    if (!lines.length) return;
    const atBottom = techEl.scrollHeight - techEl.scrollTop - techEl.clientHeight < 40;
    const frag = document.createDocumentFragment();
    for (const l of lines) {
      const s = document.createElement("span");
      const c = lineClass(l);
      if (c) s.className = c;
      if (c === "e") techErrors++;
      s.textContent = l + "\n";
      frag.append(s);
    }
    techEl.append(frag);
    while (techEl.childNodes.length > 3000) techEl.firstChild.remove();
    if (atBottom || logTab === "tech") techEl.scrollTop = techEl.scrollHeight;
    const hiddenTech = logTab !== "tech" || !$("#activity").open;
    if (techErrors && hiddenTech) {
      $("#tabErrs").hidden = false; $("#tabErrs").textContent = techErrors; $("#errDot").hidden = false;
    }
  } catch {}
};
setInterval(() => { if (!document.hidden) pollTech(); }, 1500);

const copyText = async (text) => {
  try { await navigator.clipboard.writeText(text); return true; } catch {}
  const ta = Object.assign(document.createElement("textarea"), { value: text });
  ta.style.cssText = "position:fixed;opacity:0";
  document.body.append(ta); ta.select();
  const ok = document.execCommand("copy");
  ta.remove();
  return ok;
};
$$("[data-copy-log]").forEach((b) => b.addEventListener("click", async (e) => {
  e.preventDefault(); e.stopPropagation();          // don't toggle the drawer
  const label = b.innerHTML;
  try {
    const r = await api("/api/log/copy", {});
    const ok = r.copied || await copyText(r.text);
    toast(ok ? "Log copied. Paste it into your chat with Claude" : "Couldn't copy. Use Save log instead", !ok);
    if (ok && b.classList.contains("btn")) { b.textContent = "Copied"; setTimeout(() => (b.innerHTML = label), 1600); }
  } catch (err) { toast(err.message, true); }
}));
$("#saveLog").addEventListener("click", async () => {
  try { const r = await api("/api/log/save", {}); toast("Log saved to " + r.path.replace(/^\/Users\/[^/]+/, "~")); }
  catch (err) { toast(err.message, true); }
});
$("#clearLog").addEventListener("click", async () => {
  if (logTab === "tech") { await api("/api/log/clear", {}); techEl.textContent = ""; techErrors = 0; }
  else logEl.textContent = "";
});

/* ---------------------------------------------------------------- boot */
(async () => {
  await refreshState();
  if (state.running) { $("#runline").hidden = false; $("#sheet").innerHTML = ""; setRunning(true); poll(); }
  setInterval(refreshState, 60_000);
  if (location.hash.length > 1) show(location.hash.slice(1));
  $("#kwInput").focus();
})();
