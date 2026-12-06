"use strict";
/* CineRig Animation Studio front end: one page, three tabs, no framework, no build step.

   All state lives in S. The storyboard edits S.doc (the project JSON) in place
   through data-path bindings, so settings this UI does not show (lip-sync
   overrides, music volume...) survive a save untouched. Typing never re-renders
   (it would steal focus and swallow the next click); only structural changes do. */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const clone = o => JSON.parse(JSON.stringify(o));
const icon = n => `<svg class="i" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const isActive = j => j.state === "queued" || j.state === "running";

const S = {
  tab: "vault", status: null, options: { choices: {}, uploads: {} }, assets: null, scanning: false, uploads: [],
  projects: [], slug: null, doc: null, dirty: false, errors: [],
  renders: { stills: {}, videos: {} }, video: null, jobs: [],
  open: new WeakSet(),  // expanded shot cards, keyed by the shot object
};

const NICE = {
  wide_establish: "Wide establishing", over_shoulder: "Over the shoulder", closeup_85mm: "Close-up, 85 mm",
  slow_dolly_in: "Slow dolly in", orbit_hero: "Orbit around the hero", handheld_tension: "Handheld tension",
  EEVEE: "EEVEE (fast)", CYCLES: "Cycles (path traced, slow)", three_point_soft: "Soft three-point",
  studio_soft: "Soft studio", day_clear: "Clear day", noir_hard: "Hard noir",
  kokoro: "Kokoro (offline)", edge: "Edge (online)", sapi: "Windows (built in)", tone: "Placeholder tones",
  PREVIEW_STILLS: "Shot stills", DRAFT_VIDEO: "Draft video", FINAL_CINEMA: "Final cinema MP4",
};
const nice = v => NICE[v] || String(v).replace(/_/g, " ").replace(/^./, c => c.toUpperCase());
const STAGE = {
  audio: "Recording the dialogue", inspect: "Checking the assets", plan: "Planning the shots",
  scene: "Starting Blender", sets: "Building the set", cast: "Animating the cast", cameras: "Placing the cameras",
  lighting: "Lighting the shots", render: "Rendering", master: "Mixing sound and encoding the MP4", done: "Finishing",
};
const STATE = { queued: "Waiting", running: "Rendering", done: "Done", error: "Failed", cancelled: "Cancelled" };
const ZONES = {
  characters: { title: "Characters", noun: "rigged characters", hint: "Rigged characters. A skeleton is needed to animate them, face shape keys to lip-sync." },
  sets: { title: "Environments", noun: "sets or Gaussian splats", hint: "Rooms, landscapes and Gaussian splats to stage your shots in." },
  animations: { title: "Animation clips", noun: "motion files", hint: "Motion files such as Mixamo exports. Every character can use them." },
  audio: { title: "Music and recorded lines", noun: "audio files", hint: "A music bed, or your own recorded dialogue.", minor: true },
  hdri: { title: "Sky images", noun: "HDRI files", hint: "HDRI panoramas that light a set.", minor: true },
};
const FACE = {
  rhubarb: ["ok", "Shape-key lip-sync ready"], arkit: ["ok", "Shape-key lip-sync ready"],
  oculus: ["ok", "Shape-key lip-sync ready"], vrm: ["ok", "Shape-key lip-sync ready"],
  jaw_bone: ["mid", "Jaw lip-sync"], none: ["off", "No face rig"],
};
const RIG = { mixamo: "Mixamo rig", rigify: "Rigify rig", custom: "Custom rig", none: "No skeleton" };

// ---------------------------------------------------------------- plumbing
const painted = new WeakMap();
/** innerHTML, but only when it changed: keeps focus, <video> playback and scroll during polling. */
function paint(el, html) {
  if (el && painted.get(el) !== html) { el.innerHTML = html; painted.set(el, html); }
}

async function api(method, url, body) {
  let res;
  try {
    res = await fetch(url, {
      method, headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw { detail: "CineRig Animation Studio is not responding. Is the launcher window still open?" };
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw { status: res.status, detail: data.detail || `Request failed (${res.status}).`, errors: data.errors || [] };
  return data;
}

function toast(message, kind = "info") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), kind === "error" ? 10000 : 5000);
}

/** Modal question. Resolves true / the typed text, or null when dismissed. */
function ask({ title, text = "", input = null, ok = "OK", danger = false }) {
  const dlg = $("#ask"), field = $("#ask-input"), okBtn = $("#ask-ok");
  $("#ask-title").textContent = title;
  $("#ask-text").textContent = text;
  field.hidden = input === null;
  field.required = input !== null;
  field.value = input ?? "";
  okBtn.textContent = ok;
  okBtn.className = `btn ${danger ? "danger solid" : "primary"}`;
  dlg.returnValue = "";
  dlg.showModal();
  if (input !== null) field.select();
  return new Promise(resolve => dlg.addEventListener("close", () =>
    resolve(dlg.returnValue !== "ok" ? null : input === null ? true : field.value.trim()), { once: true }));
}

const fmtTime = s => {
  s = Math.max(0, Math.round(s));
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, "0")} s`;
};
const fmtSize = b => b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;
const cleanName = v => v.trim().replace(/[^A-Za-z0-9_-]+/g, "_").slice(0, 40);
const slugify = t => t.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60) || "project";
const choices = () => S.options.choices;
const aspect = () => (S.doc?.project.aspect_ratio === "9:16" ? "9 / 16" : "16 / 9");

// ---------------------------------------------------------------- header
function renderChips() {
  const s = S.status;
  if (!s) return;
  const voices = s.tts.filter(e => e !== "tone");
  const chips = [
    [s.blender ? `Blender ${s.blender.version}` : "Blender missing", s.blender ? "ok" : "bad", "Blender",
      s.blender ? `Found at ${s.blender.path}. Blender builds and renders every shot.`
        : "Blender 4.2 or newer was not found, so nothing can be rendered yet. Install it from blender.org, then close CineRig Animation Studio and start it again."],
    [s.ffmpeg ? "FFmpeg" : "FFmpeg missing", s.ffmpeg ? "ok" : "bad", "FFmpeg",
      s.ffmpeg ? "Found. FFmpeg prepares the voices and turns rendered frames into the MP4."
        : "FFmpeg was not found. Shot stills without dialogue still work, but voices and video need it. Install FFmpeg (on Windows: run \"winget install ffmpeg\"), then start CineRig Animation Studio again."],
    [s.rhubarb ? "Rhubarb lip-sync" : "Lip-sync: amplitude fallback", s.rhubarb ? "ok" : "mid", "Lip-sync",
      s.rhubarb ? "Rhubarb Lip Sync is installed: mouths follow the actual sounds of each line."
        : "Rhubarb Lip Sync is not installed, so mouths open and close with the loudness of the voice. It works, just less precisely. For accurate mouth shapes, download Rhubarb Lip Sync, unzip it into the \"tools\" folder next to run.py and start CineRig Animation Studio again."],
    [voices.length ? `Voice: ${nice(voices[0]).replace(/ \(.*/, "")}${voices.length > 1 ? ` +${voices.length - 1}` : ""}` : "Voice: placeholder tones",
      voices.length ? "ok" : "mid", "Voices",
      voices.length ? `Dialogue can be spoken by: ${voices.map(nice).join(", ")}. Pick one under Film settings, or leave it on Automatic.`
        : "No speech engine was found, so dialogue is voiced with placeholder tones. Timing and lip-sync still work. For real voices install kokoro-onnx (offline) or edge-tts (online) with pip, then start CineRig Animation Studio again."],
  ];
  paint($("#chips"), chips.map(([label, tone, title, help], i) =>
    `<button type="button" class="chip ${tone}" popovertarget="pop-${i}"><i></i>${esc(label)}</button>
     <div class="pop" popover id="pop-${i}"><strong>${title}</strong><p>${esc(help)}</p></div>`).join(""));
}

function renderProjectBar() {
  const options = S.projects.map(p =>
    `<option value="${esc(p.slug)}" ${p.slug === S.slug ? "selected" : ""}>${esc(p.title)}</option>`).join("");
  paint($("#projectbar"), `
    <label class="pick"><span>Project</span>
      <select id="project-pick" ${S.projects.length ? "" : "disabled"}>
        ${S.slug ? "" : `<option value="">${S.projects.length ? "Open a project" : "No projects yet"}</option>`}${options}
      </select></label>
    <button type="button" class="btn" data-act="project-new">${icon("plus")}New</button>
    ${S.doc ? `<button type="button" class="btn quiet" data-act="project-delete">Delete</button>` : ""}
    <span class="grow"></span>
    ${S.doc ? `<span class="save-state ${S.dirty ? "dirty" : ""}"><i></i>${S.dirty ? "Unsaved changes" : "Saved"}</span>
      <button type="button" class="btn ${S.dirty ? "primary" : ""}" data-act="project-save" ${S.dirty ? "" : "disabled"} title="Ctrl+S">Save</button>` : ""}
    <button type="button" class="btn demo" data-act="demo">Build Demo 3D Short</button>`);
}

function setTab(tab) {
  S.tab = tab;
  for (const name of ["vault", "storyboard", "render"]) {
    $(`#tab-${name}`).hidden = name !== tab;
    $(`.tabs [data-tab="${name}"]`).toggleAttribute("aria-current", name === tab);
  }
  if (location.hash !== `#${tab}`) history.replaceState(null, "", `#${tab}`);
  ({ vault: renderVault, storyboard: renderStoryboard, render: renderRenderTab })[tab]();
}

// ---------------------------------------------------------------- asset vault
function thumb(asset, fallback) {
  return asset?.thumbnail ? `<img src="${esc(asset.thumbnail)}" alt="" loading="lazy">`
    : `<svg class="ph" aria-hidden="true"><use href="#i-${fallback}"/></svg>`;
}

function faceBadge(a) {
  const [tone, label] = FACE[a.face] || FACE.none;
  return `<span class="badge ${tone}">${tone === "ok" ? icon("check") : ""}${label}</span>`;
}

function assetCard(a) {
  const del = `<button type="button" class="icon danger" data-act="asset-del" data-rel="${esc(a.rel)}" aria-label="Delete ${esc(a.name)}" title="Delete">${icon("trash")}</button>`;
  const notes = [...a.errors];
  if (a.missing_textures.length) notes.push(`${plural(a.missing_textures.length, "texture")} missing, so parts may render pink or grey: ${a.missing_textures.join(", ")}`);
  const problems = notes.map(e => `<li>${icon("warn")}${esc(e)}</li>`).join("");
  if (ZONES[a.category].minor) {
    return `<li class="filerow"><span class="name">${esc(a.name)}</span><span class="dim">${fmtSize(a.size)}</span>${del}</li>`;
  }
  const shown = a.actions.slice(0, 6), more = a.actions.length - shown.length;
  const facts = a.category === "characters"
    ? [RIG[a.rig_type] || nice(a.rig_type), a.bone_count ? plural(a.bone_count, "bone") : "", fmtSize(a.size)]
    : [a.kind && a.kind !== a.category ? nice(a.kind) : "", fmtSize(a.size)];
  return `<li class="card">
    <div class="card-img">${thumb(a, { characters: "figure", sets: "set", animations: "motion" }[a.category])}</div>
    <div class="card-body">
      <div class="card-title"><h3 title="${esc(a.name)}">${esc(a.name)}</h3>${del}</div>
      <p class="facts">${facts.filter(Boolean).map(f => `<span>${esc(f)}</span>`).join("")}</p>
      ${a.category === "characters" ? `<p class="badges">${faceBadge(a)}${a.rig_type === "none" ? `<span class="badge bad">${icon("warn")}Cannot be animated</span>` : ""}</p>` : ""}
      ${a.actions.length ? `<div class="anims"><span class="dim">${plural(a.actions.length, "animation")}</span>
        <ul>${shown.map(n => `<li title="${esc(n)}">${esc(n.split("|").pop())}</li>`).join("")}${more > 0 ? `<li class="more">+${more} more</li>` : ""}</ul></div>`
        : a.category !== "sets" ? `<p class="dim">No animations inside this file.</p>` : ""}
      ${problems ? `<ul class="problems-list">${problems}</ul>` : ""}
    </div></li>`;
}

function zoneHTML(category) {
  const z = ZONES[category], items = S.assets?.[category], exts = S.options.uploads[category] || [];
  const list = !items ? `<p class="empty">${S.scanning ? "Inspecting the library with Blender. Each new file can take up to a minute." : ""}</p>`
    : items.length ? `<ul class="${z.minor ? "filerows" : "cards"}">${items.map(assetCard).join("")}</ul>`
    : `<p class="drop-hint">${icon("upload")}Drop ${z.noun} here, or use Add files.</p>`;
  return `<section class="zone ${z.minor ? "minor" : ""}" data-zone="${category}">
    <div class="zone-head"><div><h2>${z.title}</h2><p>${z.hint} <span class="exts">Accepts ${exts.join(" ")}</span></p></div>
      <label class="btn">${icon("upload")}Add files<input type="file" class="sr" multiple accept="${exts.join(",")}" data-upload="${category}"></label></div>
    <div class="uploads" id="up-${category}"></div>${list}</section>`;
}

function renderVault() {
  paint($("#tab-vault"), `
    <div class="tab-head"><div><h1>Asset Vault</h1>
      <p class="lede">Everything a storyboard can use. Drop files onto a section, and each one is inspected for its skeleton, animations and face rig.</p></div>
      <button type="button" class="btn" data-act="rescan" ${S.scanning ? "disabled" : ""}>${icon("refresh")}${S.scanning ? "Inspecting" : "Rescan library"}</button></div>
    ${["characters", "sets", "animations"].map(zoneHTML).join("")}
    <div class="minor-zones">${["audio", "hdri"].map(zoneHTML).join("")}</div>`);
  renderUploads();
}

function renderUploads() {
  for (const category of Object.keys(ZONES)) {
    paint($(`#up-${category}`), S.uploads.filter(u => u.category === category).map(u => `
      <div class="upload ${u.state}"><span class="name">${esc(u.name)}</span>
        ${u.state === "error" ? `<span class="msg">${icon("warn")}${esc(u.msg)}</span>`
          : `<span class="bar" role="progressbar" aria-label="Uploading ${esc(u.name)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${u.pct}"><i style="width:${u.pct}%"></i></span>
             <span class="dim">${u.state === "done" ? "Uploaded" : u.state === "waiting" ? "Waiting" : `${u.pct}%`}</span>`}
      </div>`).join(""));
  }
}

function putFile(category, file, overwrite, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();  // fetch() cannot report upload progress
    x.open("PUT", `/api/assets/upload?category=${category}&name=${encodeURIComponent(file.name)}${overwrite ? "&overwrite=true" : ""}`);
    x.upload.onprogress = e => e.lengthComputable && onProgress(Math.round(e.loaded / e.total * 100));
    x.onload = () => {
      let data = {};
      try { data = JSON.parse(x.responseText); } catch { /* non-JSON error body */ }
      x.status < 300 ? resolve(data) : reject({ detail: data.detail || `The upload failed (${x.status}).` });
    };
    x.onerror = () => reject({ detail: "The upload was interrupted." });
    x.send(file);
  });
}

async function uploadFiles(category, files) {
  const exts = S.options.uploads[category] || [];
  S.uploads = S.uploads.filter(u => u.state !== "error" || u.category !== category);
  const batch = [...files].map(file => {
    const ext = (file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
    const u = { category, name: file.name, pct: 0, state: "waiting", msg: "" };
    if (!exts.includes(ext)) Object.assign(u, { state: "error", msg: `${ZONES[category].title} accepts ${exts.join(", ")} files.` });
    S.uploads.push(u);
    return [u, file];
  });
  renderUploads();
  for (const [u, file] of batch) {
    if (u.state === "error") continue;
    const exists = S.assets?.[category]?.some(a => a.name === file.name);
    if (exists && !(await ask({ title: `Replace ${file.name}?`, ok: "Replace",
        text: "A file with this name is already in the vault. Storyboards that use it will get the new version." }))) {
      Object.assign(u, { state: "error", msg: "Skipped: a file with this name is already in the vault." });
      renderUploads();
      continue;
    }
    u.state = "uploading";
    renderUploads();
    try {
      await putFile(category, file, exists, pct => { u.pct = pct; renderUploads(); });
      Object.assign(u, { state: "done", pct: 100 });
    } catch (e) {
      Object.assign(u, { state: "error", msg: e.detail });
    }
    renderUploads();
  }
  if (batch.some(([u]) => u.state === "done")) await loadAssets(true);
  S.uploads = S.uploads.filter(u => u.state === "error");
  renderUploads();
}

async function loadAssets(rescan = false) {
  S.scanning = true;
  renderVault();
  try {
    S.assets = await api(rescan ? "POST" : "GET", rescan ? "/api/assets/rescan" : "/api/assets");
  } catch (e) {
    toast(e.detail, "error");
  }
  S.scanning = false;
  renderVault();
  // dropdowns depend on the library; refresh them unless someone is mid-edit there
  if (S.tab === "storyboard" && !$("#tab-storyboard").contains(document.activeElement)) renderStoryboard();
}

// ---------------------------------------------------------------- storyboard: fields
const val = path => path.split(".").reduce((o, k) => (o == null ? o : o[k]), S.doc);
function setVal(path, value) {
  const keys = path.split("."), last = keys.pop();
  keys.reduce((o, k) => o[k], S.doc)[last] = value;
}
function readField(el) {
  const kind = el.dataset.kind;
  if (kind === "bool") return el.checked;
  if (kind === "num") return el.value === "" ? null : Number(el.value);
  if (kind === "strnull") return el.value || null;
  return el.value;
}

/** One labelled control bound to S.doc at `path`. o.options -> select; o.type: num | check | area. */
function F(label, path, o = {}) {
  const v = val(path), id = `f-${path.replace(/[^\w-]/g, "-")}`;
  const err = S.errors.find(e => e.path === path)?.message;
  const bind = `id="${id}" data-path="${esc(path)}" ${o.re ? "data-re" : ""} ${o.attrs || ""}
    ${err ? `aria-invalid="true" aria-describedby="${id}-e"` : ""}`;
  if (o.type === "check") {
    return `<label class="check" for="${id}"><input type="checkbox" ${bind} data-kind="bool" ${v ? "checked" : ""}>${esc(label)}</label>`;
  }
  let control;
  if (o.options) {
    const opts = o.options.map(x => (Array.isArray(x) ? x : [x, nice(x)]));
    if (v != null && v !== "" && !opts.some(([x]) => String(x) === String(v))) opts.push([v, `${v} (${o.unknown || "not found"})`]);
    control = `<select ${bind} data-kind="${o.kind || "str"}">${opts.map(([x, text]) =>
      `<option value="${esc(x ?? "")}" ${String(x ?? "") === String(v ?? "") ? "selected" : ""}>${esc(text)}</option>`).join("")}</select>`;
  } else if (o.type === "area") {
    control = `<textarea ${bind} data-kind="str" rows="2" maxlength="2000" placeholder="${esc(o.ph || "")}">${esc(v)}</textarea>`;
  } else if (o.type === "num") {
    control = `<input type="number" ${bind} data-kind="num" value="${esc(v)}" step="${o.step || "any"}" inputmode="decimal"
      ${o.min != null ? `min="${o.min}"` : ""} ${o.max != null ? `max="${o.max}"` : ""} placeholder="${esc(o.ph || "")}">`;
  } else {
    control = `<input type="text" ${bind} data-kind="${o.kind || "str"}" value="${esc(v)}" placeholder="${esc(o.ph || "")}" autocomplete="off">`;
  }
  return `<div class="f ${o.type === "num" ? "n" : ""} ${o.cls || ""}"><label for="${id}">${esc(label)}</label>
    <span class="ctl">${control}${o.unit ? `<span class="unit">${o.unit}</span>` : ""}</span>
    ${o.hint ? `<small>${esc(o.hint)}</small>` : ""}${err ? `<em class="err" id="${id}-e">${esc(err)}</em>` : ""}</div>`;
}

function markDirty() {
  if (!S.dirty) { S.dirty = true; renderProjectBar(); }
}

/** Re-render the storyboard after a structural change, keeping keyboard focus where it was. */
function rerender(focusSelector) {
  const a = document.activeElement;
  const selector = focusSelector || (a && a !== document.body && Object.keys(a.dataset).length
    ? Object.entries(a.dataset).map(([k, v]) => `[data-${k.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`)}="${CSS.escape(v)}"]`).join("") : null);
  renderStoryboard();
  if (selector) $(`#tab-storyboard ${selector}`)?.focus();
}

// ---------------------------------------------------------------- storyboard: panels
function emptyProject() {
  return `<div class="blank">
    <h1>No project is open</h1>
    <p>A project is one film: its cast, its sets and a list of shots. Build the demo to watch the whole pipeline work,
       from a sample character and studio to a 12-second film with a spoken line. The first run takes about four minutes.</p>
    <div class="blank-actions">
      <button type="button" class="btn primary big" data-act="demo">Build Demo 3D Short</button>
      <button type="button" class="btn big" data-act="project-new">Start a new project</button>
    </div></div>`;
}

function errorSummary() {
  if (!S.errors.length) return "";
  return `<div class="problems" role="alert"><h2>${icon("warn")}${S.errors.length === 1 ? "One thing" : `${S.errors.length} things`} to fix before this can be saved</h2>
    <ul>${S.errors.map(e => `<li>${e.path ? `<button type="button" class="link" data-act="err-focus" data-path="${esc(e.path)}">${esc(e.where)}</button> ` : ""}${esc(e.message)}</li>`).join("")}</ul></div>`;
}

function settingsPanel() {
  const C = choices(), audio = (S.assets?.audio || []).map(a => [a.rel, a.name]);
  const engines = [["auto", "Automatic (best available)"], ...(S.status?.tts || []).map(e => [e, nice(e)])];
  return `<section class="panel"><h2>Film settings</h2><div class="grid2">
    ${F("Title", "project.title", { cls: "span2", attrs: 'maxlength="120"' })}
    ${F("Frame shape", "project.aspect_ratio", { options: [["16:9", "16:9 widescreen"], ["9:16", "9:16 vertical"]] })}
    ${F("Frames per second", "project.fps", { options: [[24, "24"], [30, "30"]], kind: "num" })}
    ${F("Final render engine", "project.render_engine", { options: C.render_engine || [] })}
    ${F("Color look", "project.color_look", { options: C.color_look || [] })}
    ${F("Voice engine", "project.tts_engine", { options: engines, cls: "span2" })}
    ${F("Music", "project.music", { options: [[null, "No music"], ...audio], kind: "strnull", cls: "span2", unknown: "missing from the vault" })}
    ${F("Burn in subtitles", "project.subtitles", { type: "check" })}
  </div></section>`;
}

function castPanel() {
  const chars = S.assets?.characters || [];
  const members = Object.entries(S.doc.cast).map(([name, m]) => {
    const a = chars.find(c => c.rel === m.asset), p = `cast.${name}`;
    return `<article class="member">
      <div class="member-head"><span class="avatar">${thumb(a, "figure")}</span><h3>${esc(name)}</h3>
        <button type="button" class="icon" data-act="cast-rename" data-name="${esc(name)}" aria-label="Rename ${esc(name)}" title="Rename">${icon("pen")}</button>
        <button type="button" class="icon danger" data-act="cast-del" data-name="${esc(name)}" aria-label="Remove ${esc(name)} from the cast" title="Remove">${icon("trash")}</button></div>
      <div class="grid2">
        ${F("Character file", `${p}.asset`, { options: chars.map(c => [c.rel, c.name]), re: 1, cls: "span2", unknown: "missing from the vault" })}
        ${F("Height", `${p}.height_m`, { type: "num", min: 0.05, max: 20, unit: "m" })}
        ${F("Rig type", `${p}.rig_type`, { options: choices().rig_type || [] })}
        ${F("Voice", `${p}.voice`, { kind: "strnull", ph: "Default voice", cls: "span2", hint: "A voice name of the chosen engine, such as af_heart or en-US-GuyNeural." })}
      </div>
      ${a ? `<p class="badges">${faceBadge(a)}<span class="badge">${plural(a.actions.length, "animation")}</span></p>` : ""}
    </article>`;
  });
  return `<section class="panel"><div class="panel-head"><h2>Cast</h2>
    <button type="button" class="btn small" data-act="cast-add">${icon("plus")}Add</button></div>
    ${members.join("") || `<p class="empty">Nobody is cast yet. Add a character from the Asset Vault.</p>`}</section>`;
}

function setsPanel() {
  const C = choices(), envs = (S.assets?.sets || []).map(a => [a.rel, a.name]);
  const skies = (S.assets?.hdri || []).map(a => [a.rel, a.name]);
  const only = Object.keys(S.doc.sets).length === 1;
  const sets = Object.entries(S.doc.sets).map(([name, s]) => {
    const p = `sets.${name}`;
    return `<article class="member">
      <div class="member-head"><h3>${esc(name)}</h3>
        <button type="button" class="icon" data-act="set-rename" data-name="${esc(name)}" aria-label="Rename ${esc(name)}" title="Rename">${icon("pen")}</button>
        <button type="button" class="icon danger" data-act="set-del" data-name="${esc(name)}" ${only ? "disabled" : ""} aria-label="Remove set ${esc(name)}" title="${only ? "A film needs at least one set" : "Remove"}">${icon("trash")}</button></div>
      <div class="grid2">
        ${F("Environment", `${p}.asset`, { options: [[null, "Built-in studio"], ...envs], kind: "strnull", cls: "span2", unknown: "missing from the vault" })}
        ${F("Sky", `${p}.sky`, { options: C.sky || [] })}
        ${F("Lighting", `${p}.lighting`, { options: C.lighting || [] })}
        ${F("Fog", `${p}.fog_density`, { type: "num", min: 0, max: 1, step: 0.01, hint: "0 is clear air, 1 is thick haze." })}
        ${skies.length || s.hdri ? F("Sky image", `${p}.hdri`, { options: [[null, "Use the sky preset"], ...skies], kind: "strnull", unknown: "missing from the vault" }) : ""}
      </div></article>`;
  });
  return `<section class="panel"><div class="panel-head"><h2>Sets</h2>
    <button type="button" class="btn small" data-act="set-add">${icon("plus")}Add</button></div>${sets.join("")}</section>`;
}

// ---------------------------------------------------------------- storyboard: shots
function actionSelect(path, member) {
  const asset = (S.assets?.characters || []).find(a => a.rel === member?.asset);
  const own = asset?.actions || [];
  const groups = [
    ["This character's animations", own],
    ["Standard moves", (choices().action || []).filter(n => !own.includes(n))],
    ["Animation clips from the vault", (S.assets?.animations || []).map(a => a.name.replace(/\.[^.]+$/, ""))],
  ];
  const v = val(path), id = `f-${path.replace(/[^\w-]/g, "-")}`;
  if (!groups.some(([, names]) => names.includes(v))) groups.push(["Not found", [v]]);
  return `<div class="f grow"><label for="${id}">Animation</label><span class="ctl"><select id="${id}" data-path="${path}" data-kind="str">
    ${groups.filter(([, names]) => names.length).map(([title, names]) => `<optgroup label="${title}">${names.map(n =>
      `<option value="${esc(n)}" ${n === v ? "selected" : ""}>${esc(n.split("|").pop())}</option>`).join("")}</optgroup>`).join("")}
  </select></span></div>`;
}

function xy(legend, path) {
  return `<fieldset class="xy"><legend>${legend}</legend>${["x", "y"].map((axis, n) => {
    const p = `${path}.${n}`;
    return `<label>${axis}<input type="number" step="any" inputmode="decimal" data-path="${p}" data-kind="num" value="${esc(val(p))}"
      aria-label="${legend} ${axis} in metres" ${S.errors.some(e => e.path === p) ? 'aria-invalid="true"' : ""}></label>`;
  }).join("")}<span class="unit">m</span></fieldset>`;
}

function characterBlock(sh, i, c, j) {
  const p = `shots.${i}.characters.${j}`, taken = sh.characters.map(x => x.name);
  const free = Object.keys(S.doc.cast).filter(n => n === c.name || !taken.includes(n));
  const clips = c.clips.map((_, k) => `<li class="clip"><span class="num">${k + 1}</span>
    ${actionSelect(`${p}.clips.${k}.action`, S.doc.cast[c.name])}
    ${F("Blend in", `${p}.clips.${k}.blend_frames`, { type: "num", min: 0, max: 60, step: 1, unit: "frames" })}
    ${F("Length", `${p}.clips.${k}.duration_s`, { type: "num", min: 0.1, ph: "auto", unit: "s" })}
    <span class="tools">
      <button type="button" class="icon" data-act="clip-up" data-i="${i}" data-j="${j}" data-k="${k}" ${k ? "" : "disabled"} aria-label="Play clip ${k + 1} earlier" title="Earlier">${icon("up")}</button>
      <button type="button" class="icon" data-act="clip-down" data-i="${i}" data-j="${j}" data-k="${k}" ${k < c.clips.length - 1 ? "" : "disabled"} aria-label="Play clip ${k + 1} later" title="Later">${icon("down")}</button>
      <button type="button" class="icon danger" data-act="clip-del" data-i="${i}" data-j="${j}" data-k="${k}" ${c.clips.length > 1 ? "" : "disabled"} aria-label="Remove clip ${k + 1}" title="Remove">${icon("x")}</button>
    </span></li>`).join("");
  return `<div class="char">
    <div class="row">
      ${F("Character", `${p}.name`, { options: free.map(n => [n, n]), re: 1 })}
      ${xy("Starts at", `${p}.start`)}
      <label class="check"><input type="checkbox" data-toggle="walk" data-i="${i}" data-j="${j}" ${c.end ? "checked" : ""}>Walks to</label>
      ${c.end ? xy("Ends at", `${p}.end`) : ""}
      ${F("Facing", `${p}.facing_deg`, { type: "num", ph: "auto", unit: "&deg;", attrs: 'title="Empty is automatic. 0 faces the camera, 90 faces screen right, -90 screen left."' })}
      ${F("Mood", `${p}.emotion`, { options: [[null, "Same as shot"], ...(choices().emotion || []).map(e => [e, nice(e)])], kind: "strnull" })}
      <button type="button" class="icon danger end" data-act="char-del" data-i="${i}" data-j="${j}" aria-label="Take ${esc(c.name)} out of this shot" title="Take out of this shot">${icon("x")}</button>
    </div>
    <ol class="clips">${clips}</ol>
    <button type="button" class="btn small quiet" data-act="clip-add" data-i="${i}" data-j="${j}">${icon("plus")}Add a clip after this</button>
  </div>`;
}

const shotSummary = sh => [sh.set, sh.duration_s ? `${sh.duration_s} s` : "auto length", nice(sh.camera.move),
  sh.dialogue?.text ? `“${sh.dialogue.text.slice(0, 48)}${sh.dialogue.text.length > 48 ? "…" : ""}”` : ""].filter(Boolean).join("   ");

function shotCard(sh, i) {
  const open = S.open.has(sh), p = `shots.${i}`, C = choices(), last = S.doc.shots.length - 1;
  const onStage = sh.characters.map(c => c.name), auto = sh.duration_s == null;
  const audio = (S.assets?.audio || []).map(a => [a.rel, a.name]);
  const body = !open ? "" : `<div class="shot-body" id="shot-body-${i}">
    <div class="row">
      ${F("Shot name", `${p}.id`, { attrs: 'maxlength="40" data-clean' })}
      ${F("Set", `${p}.set`, { options: Object.keys(S.doc.sets).map(n => [n, n]) })}
      ${F("Mood", `${p}.emotion`, { options: C.emotion || [] })}
      ${auto ? "" : F("Length", `${p}.duration_s`, { type: "num", min: 0.1, max: 600, unit: "s" })}
      <label class="check" ${sh.dialogue ? "" : 'title="Add a dialogue line first"'}><input type="checkbox" data-toggle="auto-length" data-i="${i}" ${auto ? "checked" : ""} ${sh.dialogue ? "" : "disabled"}>Auto from dialogue</label>
    </div>
    <div class="part"><h3>On stage</h3><div>
      ${sh.characters.map((c, j) => characterBlock(sh, i, c, j)).join("")}
      ${onStage.length < Object.keys(S.doc.cast).length ? `<button type="button" class="btn small" data-act="char-add" data-i="${i}">${icon("plus")}Add a character</button>`
        : `<p class="hint">${onStage.length ? "The whole cast is in this shot." : "Add someone to the cast first."}</p>`}
      ${onStage.length ? `<p class="hint">Positions are floor metres from the centre of the set. x runs left (&minus;) to right (+) as the camera sees it, y runs toward the camera (&minus;) or away from it (+).</p>` : ""}
    </div></div>
    <div class="part"><h3>Dialogue</h3><div>
      ${sh.dialogue ? `<div class="row">
          ${F("Speaker", `${p}.dialogue.speaker`, { options: onStage.map(n => [n, n]) })}
          ${F("Line", `${p}.dialogue.text`, { type: "area", cls: "grow" })}
          ${audio.length || sh.dialogue.audio_file ? F("Voice", `${p}.dialogue.audio_file`, { options: [[null, "Speak it with the voice engine"], ...audio], kind: "strnull", unknown: "missing from the vault" }) : ""}
          <button type="button" class="btn small quiet end" data-act="line-del" data-i="${i}">Remove the line</button></div>`
        : onStage.length ? `<button type="button" class="btn small" data-act="line-add" data-i="${i}">${icon("plus")}Add a line</button>`
        : `<p class="hint">Put a character on stage to give them a line.</p>`}
    </div></div>
    <div class="part"><h3>Camera</h3><div>
      <div class="row">
        ${F("Move", `${p}.camera.move`, { options: C.move || [], cls: "wide" })}
        ${F("Lens", `${p}.camera.lens_mm`, { options: [[null, "Automatic"], ...[24, 35, 50, 85].map(mm => [mm, `${mm} mm`])], kind: "num" })}
        ${F("Aperture", `${p}.camera.fstop`, { type: "num", min: 0.6, max: 32, ph: "auto", unit: "f", attrs: 'title="Empty is automatic. A lower number blurs the background more."' })}
        ${F("Handheld shake", `${p}.camera.handheld`, { type: "check" })}
      </div>
      <div class="row">
        ${F("Focus on", `${p}.camera.target`, { options: [[null, "Automatic"], ...onStage.map(n => [n, n])], kind: "strnull" })}
        ${F("Focus point", `${p}.camera.focus_bone`, { options: [["head", "Head"], ["chest", "Chest"], ["hips", "Hips"]], unknown: "custom" })}
      </div>
    </div></div>
    <div class="shot-foot"><button type="button" class="btn" data-act="render" data-tier="PREVIEW_STILLS" data-shot="${i}">${icon("camera")}Render this shot's still</button></div>
  </div>`;
  return `<li class="shot ${open ? "open" : ""}" data-i="${i}">
    <header draggable="true">
      <span class="grip" title="Drag to reorder">${icon("grip")}</span>
      <button type="button" class="shot-toggle" data-act="shot-toggle" data-i="${i}" aria-expanded="${open}" ${open ? `aria-controls="shot-body-${i}"` : ""}>
        <span class="num">${i + 1}</span><span class="still-thumb"></span>
        <span class="shot-text"><span class="sid"></span><span class="sum"></span></span>${icon("chev")}</button>
      <span class="tools">
        <button type="button" class="icon" data-act="shot-up" data-i="${i}" ${i ? "" : "disabled"} aria-label="Move shot ${i + 1} earlier" title="Move earlier">${icon("up")}</button>
        <button type="button" class="icon" data-act="shot-down" data-i="${i}" ${i < last ? "" : "disabled"} aria-label="Move shot ${i + 1} later" title="Move later">${icon("down")}</button>
        <button type="button" class="icon" data-act="shot-dup" data-i="${i}" aria-label="Duplicate shot ${i + 1}" title="Duplicate">${icon("copy")}</button>
        <button type="button" class="icon danger" data-act="shot-del" data-i="${i}" ${last ? "" : "disabled"} aria-label="Delete shot ${i + 1}" title="${last ? "Delete" : "A film needs at least one shot"}">${icon("trash")}</button>
      </span>
    </header>${body}</li>`;
}

const stillBusy = sh => S.jobs.some(j => isActive(j) && j.project === S.slug && j.tier === "PREVIEW_STILLS"
  && (!j.shots || j.shots.includes(sh.id)) && !j.stills[sh.id]);

function stripHTML() {
  let total = 0, auto = 0;
  const frames = S.doc.shots.map((sh, i) => {
    sh.duration_s ? (total += sh.duration_s) : auto++;
    const still = S.renders.stills[sh.id];
    return `<button type="button" class="frame" data-act="shot-jump" data-i="${i}" title="Go to shot ${i + 1}"
      style="flex-grow:${sh.duration_s || 3};${still ? `background-image:url('${esc(still)}')` : ""}">
      <b>${i + 1}</b><span>${esc(sh.id)}</span><small>${sh.duration_s ? `${sh.duration_s} s` : "auto"}</small></button>`;
  });
  return `<div class="frames">${frames.join("")}</div>
    <p class="strip-total"><b>${plural(S.doc.shots.length, "shot")}</b><span>${total.toFixed(1)} s${auto ? " plus dialogue" : ""}</span></p>`;
}

/** The parts of the storyboard that mirror field values; safe to call on every keystroke. */
function refreshDerived() {
  if (!S.doc || S.tab !== "storyboard") return;
  paint($("#strip"), stripHTML());
  $$("#tab-storyboard .shot").forEach((el, i) => {
    const sh = S.doc.shots[i], still = sh && S.renders.stills[sh.id];
    if (!sh) return;
    $(".sid", el).textContent = sh.id || "(unnamed)";
    $(".sum", el).textContent = shotSummary(sh);
    paint($(".still-thumb", el), still ? `<img src="${esc(still)}" alt="">` : "");
    $(".still-thumb", el).classList.toggle("busy", stillBusy(sh));
  });
}

function renderStoryboard() {
  const root = $("#tab-storyboard");
  if (!S.doc) { root.innerHTML = emptyProject(); return; }
  root.innerHTML = `${errorSummary()}
    <div class="strip" id="strip" aria-label="Shot timeline"></div>
    <div class="board">
      <aside class="setup" aria-label="Film setup">${settingsPanel()}${castPanel()}${setsPanel()}</aside>
      <div class="shots">
        <div class="panel-head"><h2>Shots</h2><button type="button" class="btn small" data-act="shot-add">${icon("plus")}Add a shot</button></div>
        <ol class="shotlist">${S.doc.shots.map(shotCard).join("")}</ol>
      </div>
    </div>`;
  refreshDerived();
}

// ---------------------------------------------------------------- storyboard: edits
const firstFree = (prefix, taken, pad = 0, from = 1) => {
  for (let n = from; ; n++) {
    const name = `${prefix}${String(n).padStart(pad, "0")}`;
    if (!taken.includes(name)) return name;
  }
};
const newStageCharacter = name => ({ name, start: [0, 0], end: null, facing_deg: null, emotion: null,
  clips: [{ action: "idle", blend_frames: 8, duration_s: null }] });
const CAMERA = { move: "wide_establish", lens_mm: null, target: null, focus_bone: "head", handheld: false, fstop: null };
const newShot = () => ({
  id: firstFree("s", S.doc.shots.map(s => s.id), 2, S.doc.shots.length + 1), set: Object.keys(S.doc.sets)[0], duration_s: 3, emotion: "neutral",
  characters: Object.keys(S.doc.cast).slice(0, 1).map(newStageCharacter), dialogue: null, camera: { ...CAMERA },
});
/** A storyboard that failed validation (hand-edited JSON) may lack whole sections: give the editor something to bind to. */
function withStructure(doc) {
  for (const key of ["project", "cast", "sets"]) doc[key] ||= {};
  doc.shots ||= [];
  for (const sh of doc.shots) {
    sh.camera = { ...CAMERA, ...sh.camera };
    sh.characters ||= [];
    for (const c of sh.characters) Object.assign(c, { ...newStageCharacter(c.name), ...c });
  }
  return doc;
}

/** Rename a cast member or set (object key) in place, keeping its position, and fix every reference. */
function renameKey(group, from, to) {
  S.doc[group] = Object.fromEntries(Object.entries(S.doc[group]).map(([k, v]) => [k === from ? to : k, v]));
  for (const sh of S.doc.shots) {
    if (group === "sets") { if (sh.set === from) sh.set = to; continue; }
    replaceCharacter(sh, from, to);
  }
}
function replaceCharacter(sh, from, to) {
  for (const c of sh.characters) if (c.name === from) c.name = to;
  if (sh.dialogue?.speaker === from) sh.dialogue.speaker = to;
  if (sh.camera.target === from) sh.camera.target = to;
}
function dropCharacter(sh, name) {
  sh.characters = sh.characters.filter(c => c.name !== name);
  if (sh.camera.target === name) sh.camera.target = null;
  if (sh.dialogue?.speaker === name) {
    sh.dialogue = null;
    if (sh.duration_s == null) sh.duration_s = 3;  // "auto" needs a line to measure
  }
}
async function askName(title, text, current, taken) {
  const typed = await ask({ title, text, input: current, ok: "Save name" });
  if (typed === null) return null;
  const name = cleanName(typed);
  if (!name) return null;
  if (name !== current && taken.includes(name)) { toast(`The name "${name}" is already used.`, "error"); return null; }
  return name;
}
function moveItem(list, from, to) {
  list.splice(to, 0, list.splice(from, 1)[0]);
}

const ACTIONS = {
  tab: d => setTab(d.tab),
  "ask-cancel": () => $("#ask").close("cancel"),

  // --- projects
  "project-new": async () => {
    if (!(await leaveProject())) return;
    const title = await ask({ title: "Name your film", text: "You can change the title later.", input: "My first film", ok: "Create project" });
    if (!title) return;
    const base = slugify(title), taken = S.projects.map(p => p.slug);
    const slug = taken.includes(base) ? firstFree(`${base.slice(0, 56)}_`, taken) : base;
    const doc = { project: { title: title.slice(0, 120) }, cast: {}, sets: { studio: {} },
      shots: [{ id: "s01", set: "studio", duration_s: 3 }] };
    try {
      openProject(await api("PUT", `/api/projects/${slug}`, doc));
      await loadProjects();
      setTab("storyboard");
    } catch (e) { toast(e.detail, "error"); }
  },
  "project-delete": async () => {
    const title = S.doc.project.title;
    if (!(await ask({ title: `Delete "${title}"?`, ok: "Delete project", danger: true,
        text: "The storyboard and everything rendered for it will be removed from this computer. Assets in the vault are kept." }))) return;
    try {
      await api("DELETE", `/api/projects/${S.slug}`);
      openProject(null);
      await loadProjects();
      toast(`Deleted "${title}".`);
    } catch (e) { toast(e.detail, "error"); }
  },
  "project-save": () => save(),
  demo: () => buildDemo(),
  "open-folder": () => api("POST", `/api/projects/${S.slug}/open-folder`).catch(e => toast(e.detail, "error")),
  "video-pick": d => { S.video = d.tier; renderRenderTab(); },

  // --- vault
  rescan: () => loadAssets(true),
  "asset-del": async d => {
    const name = d.rel.split("/").pop();
    if (!(await ask({ title: `Delete ${name}?`, ok: "Delete file", danger: true,
        text: "The file is removed from the vault. Storyboards that use it will stop rendering until you pick another." }))) return;
    try { await api("DELETE", `/api/assets?rel=${encodeURIComponent(d.rel)}`); } catch (e) { toast(e.detail, "error"); }
    await loadAssets();
  },

  // --- cast and sets
  "cast-add": async () => {
    const files = S.assets?.characters || [];
    if (!files.length) { toast("Add a character to the Asset Vault first, then cast it here.", "error"); return; }
    const name = await askName("Name this character", "A short name used in the shot list, such as hero or villain.",
      firstFree("actor", Object.keys(S.doc.cast)), Object.keys(S.doc.cast));
    if (!name) return;
    const a = files[0];
    S.doc.cast[name] = { asset: a.rel, height_m: 1.7, voice: null, rig_type: ["mixamo", "rigify"].includes(a.rig_type) ? a.rig_type : "custom" };
    markDirty(); rerender(`[data-path="cast.${name}.asset"]`);
  },
  "cast-rename": async d => {
    const name = await askName(`Rename ${d.name}`, "", d.name, Object.keys(S.doc.cast));
    if (!name || name === d.name) return;
    renameKey("cast", d.name, name);
    markDirty(); rerender(`[data-act="cast-rename"][data-name="${name}"]`);
  },
  "cast-del": async d => {
    const used = S.doc.shots.filter(sh => sh.characters.some(c => c.name === d.name)).length;
    if (used && !(await ask({ title: `Remove ${d.name} from the cast?`, ok: "Remove", danger: true,
        text: `${d.name} is in ${plural(used, "shot")} and will be taken out of ${used === 1 ? "it" : "them"}, along with any lines.` }))) return;
    delete S.doc.cast[d.name];
    S.doc.shots.forEach(sh => dropCharacter(sh, d.name));
    markDirty(); rerender('[data-act="cast-add"]');
  },
  "set-add": async () => {
    const name = await askName("Name this set", "A short name used in the shot list, such as studio or street.",
      firstFree("set", Object.keys(S.doc.sets)), Object.keys(S.doc.sets));
    if (!name) return;
    S.doc.sets[name] = { asset: null, sky: "studio_soft", hdri: null, fog_density: 0, lighting: "three_point_soft" };
    markDirty(); rerender(`[data-path="sets.${name}.asset"]`);
  },
  "set-rename": async d => {
    const name = await askName(`Rename ${d.name}`, "", d.name, Object.keys(S.doc.sets));
    if (!name || name === d.name) return;
    renameKey("sets", d.name, name);
    markDirty(); rerender(`[data-act="set-rename"][data-name="${name}"]`);
  },
  "set-del": d => {
    delete S.doc.sets[d.name];
    const fallback = Object.keys(S.doc.sets)[0];
    for (const sh of S.doc.shots) if (sh.set === d.name) sh.set = fallback;
    markDirty(); rerender('[data-act="set-add"]');
  },

  // --- shots
  "shot-toggle": d => {
    const sh = S.doc.shots[d.i];
    S.open.has(sh) ? S.open.delete(sh) : S.open.add(sh);
    rerender();
  },
  "shot-jump": d => {
    S.open.add(S.doc.shots[d.i]);
    rerender(`[data-act="shot-toggle"][data-i="${d.i}"]`);
    $(`.shot[data-i="${d.i}"]`).scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  },
  "shot-add": () => {
    const sh = newShot();
    S.doc.shots.push(sh); S.open.add(sh);
    markDirty(); rerender(`[data-path="shots.${S.doc.shots.length - 1}.id"]`);
  },
  "shot-dup": d => {
    const i = +d.i, copy = clone(S.doc.shots[i]);
    copy.id = firstFree(`${copy.id.slice(0, 35)}_`, S.doc.shots.map(s => s.id));
    S.doc.shots.splice(i + 1, 0, copy); S.open.add(copy);
    markDirty(); rerender(`[data-path="shots.${i + 1}.id"]`);
  },
  "shot-del": async d => {
    const sh = S.doc.shots[d.i];
    if (!(await ask({ title: `Delete shot ${+d.i + 1} (${sh.id})?`, ok: "Delete shot", danger: true }))) return;
    S.doc.shots.splice(d.i, 1);
    markDirty(); rerender(`[data-act="shot-toggle"][data-i="${Math.min(d.i, S.doc.shots.length - 1)}"]`);
  },
  "shot-up": d => { moveItem(S.doc.shots, +d.i, +d.i - 1); markDirty(); rerender(`[data-act="${+d.i > 1 ? "shot-up" : "shot-down"}"][data-i="${+d.i - 1}"]`); },
  "shot-down": d => { moveItem(S.doc.shots, +d.i, +d.i + 1); markDirty(); rerender(`[data-act="${+d.i + 1 < S.doc.shots.length - 1 ? "shot-down" : "shot-up"}"][data-i="${+d.i + 1}"]`); },
  "char-add": d => {
    const sh = S.doc.shots[d.i], on = sh.characters.map(c => c.name);
    sh.characters.push(newStageCharacter(Object.keys(S.doc.cast).find(n => !on.includes(n))));
    markDirty(); rerender(`[data-path="shots.${d.i}.characters.${sh.characters.length - 1}.name"]`);
  },
  "char-del": d => {
    const sh = S.doc.shots[d.i];
    dropCharacter(sh, sh.characters[d.j].name);
    markDirty(); rerender(`[data-act="shot-toggle"][data-i="${d.i}"]`);
  },
  "clip-add": d => {
    const clips = S.doc.shots[d.i].characters[d.j].clips;
    clips.push({ action: "idle", blend_frames: 8, duration_s: null });
    markDirty(); rerender(`[data-path="shots.${d.i}.characters.${d.j}.clips.${clips.length - 1}.action"]`);
  },
  "clip-del": d => { S.doc.shots[d.i].characters[d.j].clips.splice(d.k, 1); markDirty(); rerender(`[data-act="clip-add"][data-i="${d.i}"][data-j="${d.j}"]`); },
  "clip-up": d => { moveItem(S.doc.shots[d.i].characters[d.j].clips, +d.k, +d.k - 1); markDirty(); rerender(`[data-path="shots.${d.i}.characters.${d.j}.clips.${+d.k - 1}.action"]`); },
  "clip-down": d => { moveItem(S.doc.shots[d.i].characters[d.j].clips, +d.k, +d.k + 1); markDirty(); rerender(`[data-path="shots.${d.i}.characters.${d.j}.clips.${+d.k + 1}.action"]`); },
  "line-add": d => {
    const sh = S.doc.shots[d.i];
    sh.dialogue = { speaker: sh.characters[0].name, text: "", audio_file: null };
    markDirty(); rerender(`[data-path="shots.${d.i}.dialogue.text"]`);
  },
  "line-del": d => {
    const sh = S.doc.shots[d.i];
    sh.dialogue = null;
    if (sh.duration_s == null) sh.duration_s = 3;
    markDirty(); rerender(`[data-act="line-add"][data-i="${d.i}"]`);
  },
  "err-focus": d => {
    const m = d.path.match(/^shots\.(\d+)/);
    if (m && S.doc.shots[m[1]]) S.open.add(S.doc.shots[m[1]]);
    rerender(`[data-path="${CSS.escape(d.path)}"]`);
  },

  // --- rendering
  render: d => startRender(d.tier, d.shot != null ? [S.doc.shots[d.shot].id] : null),
  "job-cancel": d => api("POST", `/api/jobs/${d.id}/cancel`).then(poll, e => toast(e.detail, "error")),
};

const TOGGLES = {
  walk: (d, on) => { const c = S.doc.shots[d.i].characters[d.j]; c.end = on ? [...c.start] : null; },
  "auto-length": (d, on) => { S.doc.shots[d.i].duration_s = on ? null : 3; },
};

// ---------------------------------------------------------------- projects
function openProject(payload) {
  S.slug = payload?.slug || null;
  S.errors = payload?.errors || [];
  S.doc = !payload ? null : S.errors.length ? withStructure(payload.project) : payload.project;
  S.renders = payload?.renders || { stills: {}, videos: {} };
  S.dirty = false;
  S.video = null;
  if (S.doc?.shots?.[0]) S.open.add(S.doc.shots[0]);
  try { S.slug ? localStorage.setItem("cinerig.project", S.slug) : localStorage.removeItem("cinerig.project"); } catch { /* private mode */ }
  renderProjectBar();
  setTab(S.tab);
}

async function loadProjects() {
  S.projects = await api("GET", "/api/projects").catch(() => []);
  renderProjectBar();
}

/** True when it is fine to replace the open project (nothing unsaved, or the user chose to drop it). */
async function leaveProject() {
  return !S.dirty || !!(await ask({ title: "Discard unsaved changes?", ok: "Discard changes", danger: true,
    text: `"${S.doc.project.title}" has changes that are not saved yet.` }));
}

let saving = null;
/** Save the open project. Single-flight: a double-click must not send two overlapping writes. */
function save() {
  return (saving ||= writeProject().finally(() => { saving = null; }));
}

async function writeProject() {
  if (!S.doc) return false;
  try {
    const saved = await api("PUT", `/api/projects/${S.slug}`, S.doc);
    const hadErrors = S.errors.length;
    S.dirty = false; S.errors = []; S.renders = saved.renders;
    renderProjectBar();
    if (hadErrors) rerender();
    loadProjects();
    return true;
  } catch (e) {
    S.errors = e.errors || [];
    for (const err of S.errors) {  // open the shots that need attention
      const m = err.path.match(/^shots\.(\d+)/);
      if (m && S.doc.shots[m[1]]) S.open.add(S.doc.shots[m[1]]);
    }
    toast(e.detail, "error");
    if (S.tab === "storyboard") { rerender(); $(".problems")?.scrollIntoView({ block: "nearest" }); } else setTab("storyboard");
    return false;
  }
}

async function buildDemo() {
  if (!(await leaveProject())) return;
  try {
    const demo = await api("POST", "/api/demo");
    openProject(demo);
    await loadProjects();
    // stills first, then the film: the same order you would work in
    for (const tier of ["PREVIEW_STILLS", "DRAFT_VIDEO"]) await api("POST", "/api/render", { project: demo.slug, tier });
    setTab("render");
    toast(demo.job ? "Building the sample character and studio, then rendering the demo. About four minutes."
      : "Rendering the demo: stills first, then a draft film.");
  } catch (e) { toast(e.detail, "error"); }
  poll();
}

// ---------------------------------------------------------------- render tab + jobs
async function startRender(tier, shots) {
  if (S.dirty && !(await save())) return;
  try {
    await api("POST", "/api/render", { project: S.slug, tier, shots });
    toast(`${nice(tier)} added to the render queue.`);
  } catch (e) {
    toast(e.detail, "error");
    if (e.errors?.length) { S.errors = e.errors; setTab("storyboard"); }
  }
  poll();
}

const RENDER_SHELL = `
  <div class="tab-head"><div><h1>Render</h1>
    <p class="lede">Check every shot as a still before spending time on video. Renders run one at a time; anything else waits in the queue.</p></div></div>
  <div class="tiers" id="r-tiers"></div>
  <div id="r-live"></div>
  <section aria-labelledby="h-stills"><h2 id="h-stills">Shot stills</h2><div class="strip big" id="r-stills"></div></section>
  <section id="r-player" aria-label="Film"></section>
  <section aria-labelledby="h-jobs"><h2 id="h-jobs">Queue and history</h2><ul class="jobs" id="r-jobs"></ul></section>`;

function jobTitle(j) {
  const project = S.projects.find(p => p.slug === j.project)?.title || j.project;
  if (j.kind === "demo") return "Building the demo character and studio";
  return `${nice(j.tier)}${j.shots ? ` (${j.shots.join(", ")})` : ""} for ${project}`;
}

function liveHTML(j) {
  if (!j) return "";
  if (!isActive(j)) {  // outcome of the latest job, kept until the next one starts
    if (j.state === "done" && !j.warnings.length) return "";
    const lines = (j.error || "").split("\n");
    return `<div class="outcome ${j.state}">
      <h2>${icon(j.state === "done" ? "check" : "warn")}${j.state === "error" ? "The render failed" : j.state === "cancelled" ? "The render was cancelled" : "Finished, with notes"}</h2>
      <p>${esc(jobTitle(j))}</p>
      ${j.error ? `<p class="first">${esc(lines[0])}</p>${lines.length > 1 ? `<details><summary>Technical details</summary><pre>${esc(j.error)}</pre></details>` : ""}` : ""}
      ${warningsHTML(j)}</div>`;
  }
  return `<div class="live" data-job="${j.id}">
    <div class="live-head"><span class="tally" aria-hidden="true"></span><h2>${esc(jobTitle(j))}</h2>
      <button type="button" class="btn small" data-act="job-cancel" data-id="${j.id}">Cancel</button></div>
    <div class="bar" role="progressbar" aria-label="Render progress" aria-valuemin="0" aria-valuemax="100"><i></i></div>
    <p class="live-meta"><span class="stage"></span><span class="detail"></span><span class="clock"></span></p>
    <div class="live-warnings"></div></div>`;
}
const warningsHTML = j => (j.warnings.length ? `<ul class="warnings">${j.warnings.map(w => `<li>${icon("warn")}${esc(w)}</li>`).join("")}</ul>` : "");

function renderLive() {
  const box = $("#r-live");
  if (!box) return;
  const j = S.jobs.find(x => x.state === "running") || [...S.jobs].reverse().find(isActive) || S.jobs[0];
  // The shell is stable while a job runs; its numbers are updated in place so the Cancel button keeps focus.
  paint(box, liveHTML(j));
  if (!j || !isActive(j)) return;
  const waiting = S.jobs.filter(x => x.state === "queued").length - (j.state === "queued" ? 1 : 0);
  const busy = j.state === "running" && !j.total;
  const bar = $(".bar", box);
  bar.classList.toggle("busy", busy);
  busy ? bar.removeAttribute("aria-valuenow") : bar.setAttribute("aria-valuenow", Math.round(j.percent));
  $("i", bar).style.width = `${busy ? 0 : j.percent}%`;
  $(".stage", box).textContent = j.state === "queued" ? "Waiting for the renderer" : j.cancel_requested ? "Stopping" : STAGE[j.stage] || (j.kind === "demo" ? "Working in Blender, about a minute" : "Starting");
  $(".detail", box).textContent = j.stage === "render" && j.total
    ? `shot ${j.shot} - ${j.tier === "PREVIEW_STILLS" ? "still" : "frame"} ${j.done} of ${j.total}` : j.message || "";
  $(".clock", box).textContent = j.state === "queued" ? "" : `${fmtTime(j.elapsed_s)} elapsed`
    + (j.eta_s != null && j.eta_s > 0 ? `, about ${fmtTime(j.eta_s)} left` : "") + (waiting > 0 ? `, ${waiting} more waiting` : "");
  paint($(".live-warnings", box), warningsHTML(j));
}

function playerHTML() {
  const videos = S.renders.videos, tiers = Object.keys(videos);
  if (!tiers.length) return `<h2>Film</h2><p class="empty">No video yet. Render a draft to watch your film here.</p>`;
  const stamp = t => +new URLSearchParams(videos[t].url.split("?")[1]).get("v");
  if (!videos[S.video]) S.video = tiers.reduce((a, b) => (stamp(b) > stamp(a) ? b : a));
  const v = videos[S.video];
  return `<div class="panel-head"><h2>Film</h2><div class="seg">${tiers.map(t =>
      `<button type="button" data-act="video-pick" data-tier="${t}" ${t === S.video ? 'aria-pressed="true"' : 'aria-pressed="false"'}>${nice(t)}</button>`).join("")}</div></div>
    <video controls preload="auto" src="${esc(v.url)}" style="aspect-ratio:${aspect()}"></video>
    <p class="outpath"><span class="dim">Saved to</span><code>${esc(v.file)}</code>
      <button type="button" class="btn small" data-act="open-folder">${icon("folder")}Open the folder</button></p>`;
}

function renderRenderTab() {
  const root = $("#tab-render");
  if (!S.doc) { paint(root, emptyProject()); return; }
  paint(root, RENDER_SHELL);
  const ready = !S.status || !!S.status.blender, r = S.renders;  // assume the best until the status arrives
  const next = !Object.keys(r.stills).length ? "PREVIEW_STILLS" : !r.videos.DRAFT_VIDEO ? "DRAFT_VIDEO" : "FINAL_CINEMA";
  const tiers = [
    ["PREVIEW_STILLS", "Render Shot Stills", "One frame from the middle of every shot. Framing and lighting in about a minute."],
    ["DRAFT_VIDEO", "Render Draft", "The whole film at 720p with voices and sound. Quick and rough."],
    ["FINAL_CINEMA", "Render Final Cinema MP4", "1080p at full quality with motion blur. Takes much longer."],
  ];
  paint($("#r-tiers"), tiers.map(([tier, title, text], n) =>
    `<button type="button" class="tier ${tier === next ? "next" : ""}" data-act="render" data-tier="${tier}" ${ready ? "" : "disabled"}>
      <span class="num">${n + 1}</span><b>${title}</b><span>${text}</span></button>`).join("")
    + (ready ? "" : `<p class="note bad">${icon("warn")}Blender was not found, so rendering is switched off. See the Blender status at the top of the page.</p>`));
  renderLive();
  paint($("#r-stills"), `<div class="frames ${aspect() === "9 / 16" ? "portrait" : ""}">${S.doc.shots.map((sh, i) => {
    const url = S.renders.stills[sh.id], busy = stillBusy(sh);
    return `<figure class="still ${busy ? "busy" : ""}">
      <div class="still-img" style="aspect-ratio:${aspect()}">${url
        ? `<a href="${esc(url)}" target="_blank" rel="noopener" title="Open full size"><img src="${esc(url)}" alt="Still of shot ${esc(sh.id)}"></a>`
        : `<span>${busy ? "Rendering" : "Not rendered yet"}</span>`}</div>
      <figcaption><span class="num">${i + 1}</span><span class="shot-text"><span class="sid">${esc(sh.id)}</span><span class="dim">${esc(nice(sh.camera.move))}</span></span>
        <button type="button" class="btn small" data-act="render" data-tier="PREVIEW_STILLS" data-shot="${i}" ${ready ? "" : "disabled"}>${url ? "Re-render this shot" : "Render this shot"}</button></figcaption>
    </figure>`;
  }).join("")}</div>`);
  paint($("#r-player"), playerHTML());
  paint($("#r-jobs"), S.jobs.map(j => `<li class="job">
      <span class="state ${j.state}">${STATE[j.state]}</span><span class="what">${esc(jobTitle(j))}</span>
      <span class="dim">${isActive(j) ? "" : fmtTime(j.elapsed_s)}</span>
      ${isActive(j) ? `<button type="button" class="btn small" data-act="job-cancel" data-id="${j.id}">Cancel</button>` : ""}
      ${j.error ? `<details><summary>${esc(j.error.split("\n")[0])}</summary><pre>${esc(j.error)}</pre></details>` : ""}
    </li>`).join("") || `<li class="empty">Nothing has been rendered in this session.</li>`);
}

function renderJobBadge() {
  const j = S.jobs.find(x => x.state === "running") || S.jobs.find(isActive);
  const badge = $("#tab-busy");
  badge.hidden = !j;
  if (j) badge.textContent = j.state === "running" && j.total ? `${Math.round(j.percent)}%` : "busy";
}

async function jobFinished(j) {
  if (j.kind === "demo") { loadStatus(); loadAssets(); }
  if (j.project === S.slug && j.kind === "render") {
    const fresh = await api("GET", `/api/projects/${S.slug}`).catch(() => null);
    if (fresh) S.renders = fresh.renders;
    if (j.state === "done" && j.tier !== "PREVIEW_STILLS") S.video = j.tier;
  }
  if (j.state === "done" && j.kind === "render") toast(`${nice(j.tier)} finished.`);
  if (j.state === "error") toast(`${jobTitle(j)} failed. Details are on the Render tab.`, "error");
}

let pollTimer = 0, polling = false, pollAgain = false;
/** Fetch the job list and refresh everything that shows job state. Keeps itself running while jobs are active. */
async function poll() {
  clearTimeout(pollTimer);
  if (polling) { pollAgain = true; return; }
  polling = true; pollAgain = false;
  try {
    const before = new Map(S.jobs.map(j => [j.id, j.state]));
    S.jobs = await api("GET", "/api/jobs");
    for (const j of S.jobs) {
      if (isActive(j) && j.project === S.slug) Object.assign(S.renders.stills, j.stills);  // stills appear as they finish
      if (!isActive(j) && isActive({ state: before.get(j.id) })) await jobFinished(j);
    }
  } catch { /* server unreachable: keep trying below */ pollAgain = true; }
  polling = false;
  renderJobBadge();
  if (S.tab === "render") renderRenderTab(); else refreshDerived();
  if (pollAgain || S.jobs.some(isActive)) pollTimer = setTimeout(poll, pollAgain && !S.jobs.some(isActive) ? 3000 : 700);
}

// ---------------------------------------------------------------- events
document.addEventListener("click", e => {
  const chip = e.target.closest(".chip");
  if (chip) {  // place the help popover under its chip (it opens right after this handler)
    const pop = $(`#${chip.getAttribute("popovertarget")}`), r = chip.getBoundingClientRect();
    pop.style.top = `${r.bottom + 8}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, innerWidth - 340))}px`;
  }
  const el = e.target.closest("[data-act]");
  if (el && !el.disabled) ACTIONS[el.dataset.act]?.(el.dataset, el);
});

document.addEventListener("input", e => {
  const el = e.target;
  if (el.dataset.clean !== undefined && /[^A-Za-z0-9_-]/.test(el.value)) el.value = el.value.replace(/[^A-Za-z0-9_-]/g, "_");
  if (!el.dataset.path || !S.doc) return;
  const before = val(el.dataset.path);
  setVal(el.dataset.path, readField(el));
  const m = el.dataset.path.match(/^shots\.(\d+)\.characters\.\d+\.name$/);
  if (m) {  // swapping who stands here: their line and the camera follow
    const sh = S.doc.shots[m[1]];
    if (sh.dialogue?.speaker === before) sh.dialogue.speaker = el.value;
    if (sh.camera.target === before) sh.camera.target = el.value;
  }
  const cast = el.dataset.path.match(/^cast\.([^.]+)\.asset$/);
  if (cast) {  // a new character file brings its own rig type
    const rig = S.assets?.characters.find(a => a.rel === el.value)?.rig_type;
    S.doc.cast[cast[1]].rig_type = ["mixamo", "rigify"].includes(rig) ? rig : "custom";
  }
  markDirty();
  refreshDerived();
});

document.addEventListener("change", e => {
  const el = e.target;
  if (el.id === "project-pick") {
    leaveProject().then(async ok => {
      if (!ok || !el.value) { el.value = S.slug || ""; return; }
      openProject(await api("GET", `/api/projects/${el.value}`).catch(err => (toast(err.detail, "error"), null)));
    });
  } else if (el.dataset.upload) {
    uploadFiles(el.dataset.upload, el.files);
    el.value = "";
  } else if (el.dataset.toggle) {
    TOGGLES[el.dataset.toggle](el.dataset, el.checked);
    markDirty(); rerender();
  } else if (el.dataset.re !== undefined) {
    rerender();
  }
});

// Drag and drop: files onto vault sections, shot cards onto each other.
let dragShot = null;
const dropZone = e => (e.dataTransfer?.types.includes("Files") ? e.target.closest?.(".zone") : null);
document.addEventListener("dragstart", e => {
  const card = e.target.closest?.(".shot");
  if (!card) return;
  dragShot = +card.dataset.i;
  e.dataTransfer.effectAllowed = "move";
  e.dataTransfer.setData("text/plain", String(dragShot));
});
document.addEventListener("dragover", e => {
  $$(".drag-over").forEach(el => el.classList.remove("drag-over", "after"));
  const zone = dropZone(e), card = dragShot !== null && e.target.closest?.(".shot");
  if (e.dataTransfer?.types.includes("Files")) e.preventDefault();  // never let a stray drop navigate away
  if (zone) zone.classList.add("drag-over");
  if (card) {
    e.preventDefault();
    const r = card.getBoundingClientRect();
    card.classList.add("drag-over");
    card.classList.toggle("after", e.clientY > r.top + r.height / 2);
  }
});
document.addEventListener("drop", e => {
  const zone = dropZone(e), card = dragShot !== null && e.target.closest?.(".shot");
  if (e.dataTransfer?.types.includes("Files")) e.preventDefault();
  if (zone) uploadFiles(zone.dataset.zone, e.dataTransfer.files);
  if (card) {
    e.preventDefault();
    let to = +card.dataset.i + (card.classList.contains("after") ? 1 : 0);
    if (to > dragShot) to--;
    if (to !== dragShot) { moveItem(S.doc.shots, dragShot, to); markDirty(); rerender(`[data-act="shot-toggle"][data-i="${to}"]`); }
  }
  $$(".drag-over").forEach(el => el.classList.remove("drag-over", "after"));
});
document.addEventListener("dragend", () => {
  dragShot = null;
  $$(".drag-over").forEach(el => el.classList.remove("drag-over", "after"));
});

document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); if (S.dirty) save(); }
});
addEventListener("beforeunload", e => { if (S.dirty) e.preventDefault(); });
addEventListener("hashchange", () => {
  const tab = location.hash.slice(1);
  if (["vault", "storyboard", "render"].includes(tab) && tab !== S.tab) setTab(tab);
});

// ---------------------------------------------------------------- start
new ResizeObserver(([entry]) => document.documentElement.style.setProperty("--chrome-h", `${entry.target.offsetHeight}px`))
  .observe($(".chrome"));  // the header wraps on narrower windows; sticky offsets follow it

async function loadStatus() {
  S.status = await api("GET", "/api/status").catch(e => (toast(e.detail, "error"), S.status));
  renderChips();
  if (S.tab === "render") renderRenderTab();
  if (S.tab === "storyboard" && !$("#tab-storyboard").contains(document.activeElement)) renderStoryboard();  // voice engine list
}

(async function start() {
  const tab = location.hash.slice(1);
  if (["vault", "storyboard", "render"].includes(tab)) S.tab = tab;
  renderProjectBar();
  loadStatus();  // probes Blender and the voices, which can take seconds: never wait for it
  [S.options] = await Promise.all([api("GET", "/api/options").catch(() => S.options), loadProjects()]);
  let last = null;
  try { last = localStorage.getItem("cinerig.project"); } catch { /* private mode */ }
  const slug = S.projects.some(p => p.slug === last) ? last : S.projects[0]?.slug;
  if (slug) openProject(await api("GET", `/api/projects/${slug}`).catch(() => null));
  else setTab(S.tab);
  poll();
  loadAssets();
})();
