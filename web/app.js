// Workplace console: the same page serves the Support Element (one CPC) and
// the Hardware Management Console (many CPCs through their SEs).

const S = {
  session: null,
  cpcs: [],
  sel: new Set(),
  view: "groups",
  group: null,
  taskList: "daily",
  hw: new Map(), hwLoaded: new Set(), hwUnread: new Map(),
  os: new Map(), osLoaded: new Set(), osUnread: new Map(),
  acceptable: {},       // object key -> statuses that count as acceptable (default: Operating)
  listeners: new Set(),
  ws: null, wsOk: false,
  workplace: null,
};

// ------------------------------------------------------------------ server

async function api(method, path, body) {
  const resp = await fetch(path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  let data = null;
  try { data = await resp.json(); } catch { data = {}; }
  if (resp.status === 401 && S.workplace) { location.reload(); throw new Error("Not logged on"); }
  if (!resp.ok) throw new Error((data && data.error) || `Request failed (HTTP ${resp.status})`);
  return data;
}

const imgPath = (cpcId, name, rest) =>
  `/api/cpcs/${encodeURIComponent(cpcId)}/images/${encodeURIComponent(name)}/${rest}`;

function connectEvents() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/api/events");
  S.ws = ws;
  ws.onopen = () => { S.wsOk = true; updateStatusLine(); refreshCpcs(); };
  ws.onclose = () => { S.wsOk = false; updateStatusLine(); setTimeout(connectEvents, 3000); };
  ws.onmessage = (m) => handleEvent(JSON.parse(m.data));
}

function evCpcId(ev) { return ev.se ? `${ev.se}:${ev.cpc}` : ev.cpc; }

function handleEvent(ev) {
  if (ev.type === "inventory") { refreshCpcs(); }
  else if (ev.type === "status") {
    const cpc = S.cpcs.find((c) => c.id === evCpcId(ev));
    if (cpc) {
      const i = cpc.images.findIndex((x) => x.name === ev.image);
      if (i >= 0) {
        const keep = { description: cpc.images[i].description, numcpu: cpc.images[i].numcpu, mainsize: cpc.images[i].mainsize, archmode: cpc.images[i].archmode };
        cpc.images[i] = Object.assign({}, ev.summary, keep);
      }
      cpc.status = cpcStatus(cpc);
    }
    scheduleRender();
  } else if (ev.type === "hwmsg") {
    const key = evCpcId(ev) + "/" + ev.image;
    if (!S.hw.has(key)) S.hw.set(key, []);
    S.hw.get(key).push(ev.msg);
    S.hwUnread.set(key, (S.hwUnread.get(key) || 0) + 1);
    scheduleRender();
  } else if (ev.type === "osmsg") {
    const key = evCpcId(ev) + "/" + ev.image;
    if (!S.os.has(key)) S.os.set(key, []);
    const arr = S.os.get(key);
    arr.push(ev.msg);
    if (arr.length > 5000) arr.splice(0, arr.length - 5000);
    if (!ev.msg.echo && !openOsWindows.has(key)) { S.osUnread.set(key, (S.osUnread.get(key) || 0) + 1); scheduleRender(); }
  }
  for (const fn of S.listeners) { try { fn(ev); } catch (e) { console.error(e); } }
}

function cpcStatus(cpc) {
  if (cpc.se && cpc.se.reachable === false) return "No communication";
  const st = cpc.images.map((i) => i.status);
  if (st.some((s) => s === "Disabled wait" || s === "Check stopped")) return "Exceptions";
  if (st.some((s) => s === "Operating")) return "Operating";
  return "Not operating";
}

async function refreshCpcs() {
  try {
    S.cpcs = await api("GET", "/api/cpcs");
    for (const c of S.cpcs) c.status = cpcStatus(c);
    const keys = new Set(allObjects().map(objKey));
    for (const k of [...S.sel]) if (!keys.has(k)) S.sel.delete(k);
    scheduleRender();
  } catch (e) { console.warn(e); }
}

// ------------------------------------------------------------------ objects

const objKey = (o) => (o.kind === "cpc" ? "C:" + o.cpc.id : "I:" + o.cpc.id + "/" + o.image.name);
const objName = (o) => (o.kind === "cpc" ? o.cpc.name : `${o.cpc.name}.${o.image.name}`);
const imgKey = (o) => o.cpc.id + "/" + o.image.name;

function allObjects() {
  const out = [];
  for (const cpc of S.cpcs) {
    out.push({ kind: "cpc", cpc });
    for (const image of cpc.images) out.push({ kind: "image", cpc, image });
  }
  return out;
}
const findObj = (key) => allObjects().find((o) => objKey(o) === key);
const selected = () => [...S.sel].map(findObj).filter(Boolean);

function objStatus(o) { return o.kind === "cpc" ? o.cpc.status : o.image.status; }
// Statuses an object can have, for the Acceptable Status settings.  Transient
// states (activating, loading...) never count as exceptions.
const IMAGE_STATUSES = ["Operating", "Not operating", "Not activated", "Stopped CPs", "Disabled wait", "Check stopped"];
const CPC_STATUSES = ["Operating", "Not operating", "Exceptions", "No communication"];
const TRANSIENT = ["Activating", "Deactivating", "Loading"];

function acceptableFor(o) { return S.acceptable[objKey(o)] || ["Operating"]; }
function isException(o) {
  const s = objStatus(o);
  if (TRANSIENT.includes(s)) return false;
  return !acceptableFor(o).includes(s);
}
function unreadHw(o) { return expandImages([o]).reduce((n, x) => n + (S.hwUnread.get(imgKey(x)) || 0), 0); }
function unreadOs(o) { return expandImages([o]).reduce((n, x) => n + (S.osUnread.get(imgKey(x)) || 0), 0); }
// Background class of an object or group icon: red for an exception, then
// blue for hardware messages, cyan for operating system messages.
function markClass(objs) {
  if (objs.some(isException)) return "exception";
  if (objs.some((o) => unreadHw(o))) return "hwmark";
  if (objs.some((o) => unreadOs(o))) return "osmark";
  return "";
}

// ------------------------------------------------------------------ setup / logon

async function boot() {
  S.session = await api("GET", "/api/session");
  const product = S.session.mode === "hmc" ? "Hardware Management Console" : "Support Element";
  document.title = `${product}${S.session.console_name ? " - " + S.session.console_name : ""}`;
  if (!S.session.configured) return setupWindow(product);
  if (!S.session.user) return logonWindow(product);
  startWorkplace(product);
}

function brand(product) {
  return h("div", { class: "logo-panel" },
    h("div", { class: "mark", html: S.session.mode === "hmc" ? ICONS.hmc : ICONS.cpc }),
    h("div", { class: "big" }, product),
    h("div", { class: "hint" }, "Hercules System z Emulator Console"));
}

function setupWindow(product) {
  const se = S.session.mode === "se";
  const inp = (id, val = "", type = "text") => h("input", { id, type, value: val, autocomplete: "off" });
  const f = {
    key: inp("su-key"), console: inp("su-console", se ? "" : "HMC1"),
    cpc: inp("su-cpc", "CPC1"), type: inp("su-type", "3906"), model: inp("su-model", "M01"), serial: inp("su-serial", ""),
    user: inp("su-user", "ACSADMIN"), pw: inp("su-pw", "", "password"), pw2: inp("su-pw2", "", "password"),
  };
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: `${product} Initial Setup`, width: 560, height: se ? 600 : 470, noClose: true, noMin: true,
    content: (c) => {
      c.append(brand(product),
        h("p", {}, se
          ? "Set up this Support Element and the CPC it runs. The setup key is printed where the SE server was started."
          : "Set up this Hardware Management Console. The setup key is printed where the HMC server was started."),
        h("div", { class: "form" },
          ...field("Setup key", f.key),
          ...field("Console name", f.console, se ? "e.g. CPC1SE" : "e.g. HMC1"),
          ...(se ? [
            h("div", { class: "full" }, h("b", {}, "Central Processor Complex")),
            ...field("CPC name", f.cpc, "1-8 characters"),
            ...field("Machine type", f.type, "reported in the CPU ID, e.g. 3906"),
            ...field("Model", f.model),
            ...field("Serial number", f.serial, "6 hex digits; blank for random"),
          ] : []),
          h("div", { class: "full" }, h("b", {}, "Access administrator")),
          ...field("User ID", f.user),
          ...field("Password", f.pw),
          ...field("Confirm password", f.pw2)),
        err,
        h("div", { class: "buttons right" }, h("button", { class: "default", onclick: submit }, "Finish setup")));
    },
  });
  async function submit() {
    err.textContent = "";
    if (f.pw.value !== f.pw2.value) { err.textContent = "The passwords do not match."; return; }
    if (f.pw.value.length < 6) { err.textContent = "Use a password of at least 6 characters."; return; }
    try {
      const body = { setup_key: f.key.value, console_name: f.console.value, admin_user: f.user.value, admin_password: f.pw.value };
      if (se) body.cpc = { name: f.cpc.value, type: f.type.value, model: f.model.value, serial: f.serial.value };
      const r = await api("POST", "/api/setup", body);
      win.opts.onClose = null; win.close();
      if (se) {
        await messageBox("Setup Complete",
          "The Support Element is set up.\n\nTo manage this CPC from an HMC, use Add Object Definition there with this SE's address and its API token:\n\n" +
          r.api_token + "\n\nAn administrator can show the token again with Console Actions > SE API Token.", [["OK"]], { width: 520, height: 300 });
      }
      location.reload();
    } catch (e) { err.textContent = e.message; }
  }
}

function logonWindow(product) {
  const user = h("input", { id: "lo-user", type: "text", autocomplete: "username" });
  const pw = h("input", { id: "lo-pw", type: "password", autocomplete: "current-password" });
  const err = h("div", { class: "error" });
  const go = async () => {
    err.textContent = "";
    try { await api("POST", "/api/logon", { user: user.value, password: pw.value }); location.reload(); }
    catch (e) { err.textContent = e.message; pw.value = ""; pw.focus(); }
  };
  pw.addEventListener("keydown", (e) => e.key === "Enter" && go());
  user.addEventListener("keydown", (e) => e.key === "Enter" && pw.focus());
  WM.create({
    title: `${product} Logon${S.session.console_name ? " - " + S.session.console_name : ""}`,
    width: 440, height: 360, noClose: true, noMin: true, noMax: true,
    content: (c) => c.append(brand(product),
      h("div", { class: "form" }, ...field("User ID", user), ...field("Password", pw)),
      err,
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, "Logon"))),
  });
}

// ------------------------------------------------------------------ workplace

const VIEWS = [
  ["groups", "Groups", ICONS.views],
  ["exceptions", "Exceptions", ICONS.exceptions],
  ["active", "Active Tasks", ICONS.active],
  ["console", "Console Actions", ICONS.console],
  ["tasklist", "Task List", ICONS.tasklist],
  ["help", "Help", ICONS.help],
];

let areas = {};

function startWorkplace(product) {
  const v = S.session.version ? ` (Version ${S.session.version})` : "";
  const title = S.session.mode === "se"
    ? `${S.session.console_name || "SE"}: Support Element Workplace${v}`
    : `${S.session.console_name || "HMC"}: Hardware Management Console Workplace${v}`;
  const saved = JSON.parse(localStorage.getItem("workplaceLayout") || "{}");
  S.workplace = WM.create({
    title, noClose: true, status: true, x: 0, y: 0, width: 4000, height: 4000, icon: ICONS.hmc,
    content: (c) => {
      c.classList.add("workplace");
      areas.views = h("div", { class: "area-body" });
      areas.workTitle = h("span");
      areas.work = h("div", { class: "area-body watermarked", onclick: (e) => { if (e.target === areas.work) { S.sel.clear(); render(); } } });
      areas.taskTitle = h("span");
      areas.tasks = h("div", { class: "area-body watermarked" });
      areas.tasks.addEventListener("contextmenu", (e) => { e.preventDefault(); taskListMenu(e); });
      const ring = h("div", { class: "task-ring" },
        h("button", { class: "arrow", title: "Task ring backward", onclick: () => ringStep(-1) }, "\u25C4"),
        h("button", { class: "arrow", title: "Task ring forward", onclick: () => ringStep(1) }, "\u25BA"));
      const left = h("div", { class: "wp-left" },
        h("div", { class: "area views sunken", style: { height: (saved.views || 190) + "px" } },
          h("div", { class: "area-title" }, h("span", {}, "Views")), areas.views),
        h("div", { class: "splitter h" }),
        h("div", { class: "area work sunken" }, h("div", { class: "area-title" }, areas.workTitle), areas.work));
      const tasks = h("div", { class: "area tasks sunken", style: { width: (saved.tasks || 380) + "px" } },
        h("div", { class: "area-title" }, areas.taskTitle), areas.tasks, ring);
      c.append(left, h("div", { class: "splitter v" }), tasks);
      // The borders between the three areas can be dragged.
      const viewsArea = left.firstChild;
      dragSplit(left.querySelector(".splitter.h"), (dx, dy, st) => { viewsArea.style.height = Math.max(90, st.h + dy) + "px"; },
        () => ({ h: viewsArea.offsetHeight }));
      dragSplit(c.querySelector(".splitter.v"), (dx, dy, st) => { tasks.style.width = Math.max(180, st.w - dx) + "px"; },
        () => ({ w: tasks.offsetWidth }));
      // Hover hints in the status line, as on the classic workplace.
      viewsArea.addEventListener("mouseenter", () => setHint("Change the contents of the work area by double-clicking on a view icon."));
      left.lastChild.addEventListener("mouseenter", () => setHint(workHint()));
      tasks.addEventListener("mouseenter", () => setHint("Select objects in the work area, then double-click a task or drag the objects onto it. Right-click for other task lists."));
      function dragSplit(el, move, init) {
        el.addEventListener("mousedown", (e) => {
          e.preventDefault();
          const sx = e.clientX, sy = e.clientY, st = init();
          const mm = (ev) => move(ev.clientX - sx, ev.clientY - sy, st);
          const mu = () => {
            document.removeEventListener("mousemove", mm); document.removeEventListener("mouseup", mu);
            localStorage.setItem("workplaceLayout", JSON.stringify({ views: viewsArea.offsetHeight, tasks: tasks.offsetWidth }));
          };
          document.addEventListener("mousemove", mm); document.addEventListener("mouseup", mu);
        });
      }
    },
  });
  S.workplace.el.classList.add("maximized");
  WM.onchange = () => { if (S.view === "active") scheduleRender(); };
  setInterval(updateStatusLine, 1000);
  api("GET", "/api/acceptable-status").then((a) => { S.acceptable = a || {}; scheduleRender(); }).catch(() => {});
  setHint(workHint());
  connectEvents();
  render();
}

let hint = "";
function setHint(text) { hint = text; updateStatusLine(); }
function workHint() {
  return {
    groups: "Open a group by double-clicking on it; select objects, then start a task.",
    exceptions: "Objects whose status is not acceptable. Double-click an image for its details.",
    active: "Double-click a task to bring its window to the front.",
    console: "Double-click a console action to start it.",
    tasklist: "Change the contents of the tasks area by double-clicking on a task list icon.",
  }[S.view] || "";
}

function updateStatusLine() {
  if (!S.workplace) return;
  S.workplace.setStatus(
    h("span", { class: "hintline" }, hint),
    `User: ${S.session.user} (${S.session.role})`,
    S.wsOk ? "Connected" : "No connection to the console server - retrying",
    `${S.cpcs.length} CPC(s)`,
    new Date().toLocaleString());
}

let renderPending = false;
function scheduleRender() {
  if (renderPending) return;
  renderPending = true;
  requestAnimationFrame(() => { renderPending = false; render(); });
}

function iconEl({ key, label, sub, pic, classes = [], onclick, ondblclick, draggable, title }) {
  const el = h("div", { class: ["icon", ...classes].join(" "), title, onclick, ondblclick, draggable: draggable ? "true" : null },
    h("div", { class: "pic", html: pic }), h("div", { class: "label" }, label), sub ? h("div", { class: "sub" }, sub) : null);
  if (draggable) el.addEventListener("dragstart", (e) => {
    if (!S.sel.has(key)) { S.sel.clear(); S.sel.add(key); render(); }
    e.dataTransfer.setData("text/plain", "objects");
  });
  return el;
}

function render() {
  if (!S.workplace) return;
  applyBackground();
  const unread = {
    hw: [...S.hwUnread.values()].reduce((a, b) => a + b, 0),
    os: [...S.osUnread.values()].reduce((a, b) => a + b, 0),
  };
  const anyException = allObjects().some(isException);
  areas.views.classList.toggle("status-bad", anyException);
  areas.views.classList.toggle("status-good", !anyException && S.cpcs.length > 0);
  areas.views.title = anyException ? "One or more objects have an unacceptable status: see the Exceptions view"
    : S.cpcs.length ? "All objects have an acceptable status" : "";
  areas.views.replaceChildren(...VIEWS.map(([id, label, pic]) => iconEl({
    label, pic, classes: [S.view === id ? "selected" : "", id === "exceptions" && allObjects().some(isException) ? "exception" : ""],
    ondblclick: () => setView(id), onclick: () => setView(id),
  })));
  renderWork();
  renderTasks(unread);
  updateStatusLine();
}

function setView(id) {
  if (id === "help") { about(); return; }
  S.view = id;
  if (id === "groups") S.group = null;
  setHint(workHint());
  render();
}

function objectIcon(o) {
  const key = objKey(o);
  const st = objStatus(o);
  const unread = unreadHw(o), unreadO = unreadOs(o);
  return iconEl({
    key, label: o.kind === "cpc" ? o.cpc.name : o.image.name,
    sub: o.kind === "image" ? `${o.cpc.name} - ${st}` : st,
    pic: o.kind === "cpc" ? ICONS.cpc : ICONS.image,
    title: `${objName(o)}\nStatus: ${st}${unread ? `\n${unread} new hardware message(s)` : ""}${unreadO ? `\n${unreadO} new operating system message(s)` : ""}`,
    classes: [S.sel.has(key) ? "selected" : "", markClass([o]),
      st === "Operating" ? "operating" : "", st === "Not activated" || st === "No communication" ? "notact" : ""],
    draggable: true,
    onclick: (e) => {
      if (!(e.ctrlKey || e.metaKey || e.shiftKey)) S.sel.clear();
      if (S.sel.has(key)) S.sel.delete(key); else S.sel.add(key);
      render();
    },
    ondblclick: () => {
      if (o.kind === "cpc") { S.view = "groups"; S.group = "cpc:" + o.cpc.id; S.sel.clear(); render(); }
      else openDetails([o]);
    },
  });
}

function renderWork() {
  let title = "", items = [];
  if (S.view === "groups") {
    const crumb = (label, fn) => h("a", { onclick: fn }, label);
    if (!S.group) {
      title = "Groups Work Area";
      const all = allObjects();
      const cpcs = all.filter((o) => o.kind === "cpc"), imgs = all.filter((o) => o.kind === "image");
      items = [
        iconEl({ label: "Defined CPCs", pic: ICONS.groupCpc, classes: [markClass(cpcs)], ondblclick: () => { S.group = "cpcs"; render(); } }),
        iconEl({ label: "CPC Images", pic: ICONS.groupImg, classes: [markClass(imgs)], ondblclick: () => { S.group = "images"; render(); } }),
        ...S.cpcs.map((c) => iconEl({ label: `${c.name} Images`, pic: ICONS.group, classes: [markClass(imgs.filter((o) => o.cpc.id === c.id))],
          ondblclick: () => { S.group = "cpc:" + c.id; render(); } })),
      ];
    } else {
      let objs = [], label = "";
      if (S.group === "cpcs") { label = "Defined CPCs"; objs = allObjects().filter((o) => o.kind === "cpc"); }
      else if (S.group === "images") { label = "CPC Images"; objs = allObjects().filter((o) => o.kind === "image"); }
      else { const id = S.group.slice(4); const c = S.cpcs.find((x) => x.id === id); label = `${c ? c.name : "?"} Images`; objs = allObjects().filter((o) => o.kind === "image" && o.cpc.id === id); }
      title = h("span", { class: "breadcrumb" }, crumb("Groups", () => { S.group = null; render(); }), " > ", h("b", {}, label));
      items = objs.map(objectIcon);
      if (!objs.length) items = [h("div", { class: "hint" }, S.group === "cpcs"
        ? (S.session.mode === "hmc" ? "No CPCs are defined. Use the Object Definition task list > Add Object Definition." : "No CPC.")
        : "No images. Select the CPC, then use the CPC Operational Customization task list > New Image Profile.")];
    }
  } else if (S.view === "exceptions") {
    title = "Exceptions Work Area";
    items = allObjects().filter(isException).map(objectIcon);
    if (!items.length) items = [h("div", { class: "hint" }, "No objects have an unacceptable status.")];
  } else if (S.view === "active") {
    title = "Active Tasks Work Area";
    items = [...WM.windows].filter((w) => w !== S.workplace).map((w) =>
      iconEl({ label: w.title, pic: w.opts.icon || ICONS.active, ondblclick: () => WM.focus(w) }));
    if (!items.length) items = [h("div", { class: "hint" }, "No tasks are running.")];
  } else if (S.view === "console") {
    title = "Console Actions Work Area";
    items = consoleActions().map(([label, pic, fn]) => iconEl({ label, pic, ondblclick: fn }));
  } else if (S.view === "tasklist") {
    title = "Task List Work Area";
    items = taskLists().map(([id, tl]) => iconEl({
      label: tl.name, pic: ICONS.tasklist, classes: [S.taskList === id ? "selected" : ""],
      onclick: () => { S.taskList = id; render(); }, ondblclick: () => { S.taskList = id; render(); },
    }));
  }
  areas.workTitle.replaceChildren(title);
  areas.work.replaceChildren(...items);
}

function taskLists() {
  return Object.entries(TASK_LISTS[S.session.mode] || TASK_LISTS.se);
}

function renderTasks(unread) {
  const lists = taskLists();
  if (!lists.some(([id]) => id === S.taskList)) S.taskList = lists[0][0];
  const tl = Object.fromEntries(lists)[S.taskList];
  areas.taskTitle.textContent = tl.name;
  const sel = selected();
  areas.tasks.replaceChildren(...tl.tasks.map((id) => {
    const t = TASKS[id];
    const ok = taskApplies(t, sel);
    const el = iconEl({
      label: t.label, pic: t.icon,
      classes: [ok ? "" : "disabled", id === "hwmsg" && unread.hw ? "flash" : "", id === "osmsg" && unread.os ? "flash-os" : ""],
      title: t.help,
      ondblclick: () => runTask(id),
    });
    el.addEventListener("dragover", (e) => { e.preventDefault(); el.classList.add("dragover"); });
    el.addEventListener("dragleave", () => el.classList.remove("dragover"));
    el.addEventListener("drop", (e) => { e.preventDefault(); el.classList.remove("dragover"); runTask(id); });
    return el;
  }));
}

function ringStep(d) {
  const ids = taskLists().map(([id]) => id);
  S.taskList = ids[(ids.indexOf(S.taskList) + d + ids.length) % ids.length];
  render();
}

function taskListMenu(e) {
  const anchor = { getBoundingClientRect: () => ({ left: e.clientX, bottom: e.clientY }) };
  WM.popup(anchor, taskLists().map(([id, tl]) => [tl.name, () => { S.taskList = id; render(); }]));
}

function taskApplies(t, sel) {
  if (t.target === "none" || t.target === "any") return true;
  if (!sel.length) return false;
  return sel.every((o) => t.target === "both" || t.target === o.kind);
}

// ------------------------------------------------------------------ tasks

// Task lists, laid out after the classic workplace.  Every list starts with
// the two message tasks.
const MSG = ["hwmsg", "osmsg"];
const TASK_LISTS = {
  se: {
    daily: { name: "Daily", tasks: [...MSG, "activate", "reset_normal", "deactivate", "start_all", "stop_all", "details", "activity"] },
    recovery: { name: "CPC Recovery", tasks: [...MSG, "load", "reset_normal", "reset_clear", "psw_restart", "interrupt", "start_all", "stop_all"] },
    custom: { name: "CPC Operational Customization", tasks: [...MSG, "profiles", "new_profile"] },
    config: { name: "CPC Configuration", tasks: [...MSG, "details"] },
    toolbox: { name: "CP Toolbox", tasks: [...MSG, "display", "store_status", "hercules", "activity"] },
  },
  hmc: {
    daily: { name: "Daily", tasks: [...MSG, "activate", "reset_normal", "deactivate", "start_all", "stop_all", "details"] },
    recovery: { name: "Recovery", tasks: [...MSG, "console3270", "consoleAscii", "load", "psw_restart", "reset_clear", "reset_normal", "single_object", "start_all", "stop_all", "interrupt"] },
    custom: { name: "Operational Customization", tasks: [...MSG, "profiles", "new_profile"] },
    objdef: { name: "Object Definition", tasks: [...MSG, "add_object", "remove_object"] },
    monitor: { name: "Monitor", tasks: [...MSG, "activity"] },
  },
};

const TASKS = {
  hwmsg: { label: "Hardware Messages", icon: ICONS.hwmsg, target: "any", help: "Messages from the hardware (Hercules) about the selected objects, or all objects" },
  osmsg: { label: "Operating System Messages", icon: ICONS.osmsg, target: "image", help: "The operating system's console (SCLP), with a command line" },
  activate: { label: "Activate", icon: ICONS.power, target: "both", action: "activate", help: "Start the image from its activation profile" },
  deactivate: { label: "Deactivate", icon: ICONS.powerOff, target: "both", action: "deactivate", confirm: true, help: "End the image" },
  reset_normal: { label: "Reset Normal", icon: ICONS.reset, target: "image", action: "reset_normal", confirm: true, help: "System reset" },
  reset_clear: { label: "Reset Clear", icon: ICONS.resetClear, target: "image", action: "reset_clear", confirm: true, help: "System reset with storage cleared" },
  load: { label: "Load", icon: ICONS.load, target: "image", help: "IPL from a device number or a .ins file" },
  start_all: { label: "Start All", icon: ICONS.start, target: "both", action: "start_all", help: "Start all CPs" },
  stop_all: { label: "Stop All", icon: ICONS.stop, target: "both", action: "stop_all", confirm: true, help: "Stop all CPs" },
  psw_restart: { label: "PSW Restart", icon: ICONS.restart, target: "image", action: "psw_restart", confirm: true, help: "Restart interruption" },
  interrupt: { label: "Interrupt", icon: ICONS.interrupt, target: "image", action: "interrupt", help: "External (interrupt key) interruption" },
  single_object: { label: "Single Object Operations", icon: ICONS.console, target: "cpc", help: "Open the selected CPC's Support Element console" },
  add_object: { label: "Add Object Definition", icon: ICONS.addobj, target: "none", help: "Define a CPC by the address of its Support Element" },
  remove_object: { label: "Remove Object Definition", icon: ICONS.removeobj, target: "none", help: "Show or remove the defined Support Elements" },
  console3270: { label: "Integrated 3270 Console", icon: ICONS.console3270, target: "image", hmcOnly: true, help: "A 3270 console for the image's operating system, through the SE (one per image)" },
  consoleAscii: { label: "Integrated ASCII Console", icon: ICONS.consoleAscii, target: "image", hmcOnly: true, help: "A line-mode ASCII console (3215/1052) for the image, through the SE (one per image)" },
  store_status: { label: "Store Status", icon: ICONS.store, target: "image", action: "store_status", help: "Store CP status at the save areas" },
  details: { label: "Details", icon: ICONS.details, target: "both", help: "Status and properties of the selected objects" },
  activity: { label: "System Activity", icon: ICONS.activity, target: "any", help: "CP utilization and MIPS of active images" },
  profiles: { label: "Customize Activation Profiles", icon: ICONS.profile, target: "both", help: "Image profile: processors, storage, load, I/O" },
  new_profile: { label: "New Image Profile", icon: ICONS.addobj, target: "cpc", help: "Define a new image on the selected CPC" },
  display: { label: "Alter/Display", icon: ICONS.display, target: "image", help: "Display PSW, registers and storage" },
  hercules: { label: "Hercules Command", icon: ICONS.command, target: "image", help: "Enter a Hercules panel command (system programmer)" },
};

function expandImages(objs, pred = () => true) {
  const out = [], seen = new Set();
  for (const o of objs) {
    const list = o.kind === "cpc" ? o.cpc.images.map((image) => ({ kind: "image", cpc: o.cpc, image })) : [o];
    for (const x of list) if (!seen.has(objKey(x)) && pred(x)) { seen.add(objKey(x)); out.push(x); }
  }
  return out;
}

async function runTask(id) {
  const t = TASKS[id];
  const sel = selected();
  if (!taskApplies(t, sel)) {
    const what = t.target === "image" ? "one or more images" : t.target === "cpc" ? "a CPC" : "one or more CPCs or images";
    return showError(`Select ${what} in the work area before starting ${t.label}.`, `${t.label}`);
  }
  if (t.action) {
    let objs = expandImages(sel);
    if (t.action === "activate") objs = objs.filter((o) => o.image.state === "not_activated");
    else objs = objs.filter((o) => o.image.state !== "not_activated");
    if (!objs.length) return showError(t.action === "activate" ? "The selected images are already active." : "None of the selected images are active.", t.label);
    if (t.confirm) {
      const ok = await confirmTask(t.label, objs);
      if (!ok) return;
    }
    return progress(t.label, objs, (o) => api("POST", imgPath(o.cpc.id, o.image.name, "actions/" + t.action), {}));
  }
  ({ single_object: singleObject, add_object: addObject, remove_object: objectDefs, hwmsg: openHwMessages, osmsg: openOsMessages, console3270: (s) => openConsoles(s, "3270"), consoleAscii: (s) => openConsoles(s, "ascii"),
     load: openLoad, details: openDetails, activity: openActivity,
     profiles: openProfiles, new_profile: newProfile, display: openDisplay, hercules: openHercules })[id](sel);
}

function singleObject(sel) {
  for (const o of sel) {
    if (!o.cpc.se?.url) { showError(`The Support Element address of ${o.cpc.name} is not known.`, "Single Object Operations"); continue; }
    window.open(o.cpc.se.url + "/", "_blank", "noopener");
  }
}

function confirmTask(label, objs) {
  return new Promise((resolve) => {
    const win = WM.create({
      title: `${label} Task Confirmation`, width: 460, height: 300, noMin: true, onClose: () => resolve(false),
      content: (c) => c.append(
        h("div", { style: { display: "flex", gap: "10px" } }, h("div", { html: ICONS.exceptions }),
          h("div", {}, h("p", {}, `Do you want to perform ${label} on the following objects?`),
            h("p", { class: "hint" }, "This may disrupt work in progress on these images."))),
        h("div", { class: "listbox sunken" }, h("table", { class: "details" },
          h("tr", {}, h("th", {}, "Object"), h("th", {}, "Status")),
          objs.map((o) => h("tr", {}, h("td", {}, objName(o)), h("td", {}, objStatus(o)))))),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: () => { win.opts.onClose = null; win.close(); resolve(true); } }, "Yes"),
          h("button", { onclick: () => win.close() }, "No"))),
    });
  });
}

function progress(label, objs, fn) {
  const rows = new Map();
  const win = WM.create({
    title: `${label} Progress`, width: 560, height: 280, icon: ICONS.active,
    content: (c) => c.append(
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("tr", {}, h("th", {}, "Object"), h("th", {}, "Status"), h("th", {}, "Time")),
        objs.map((o) => { const st = h("td", {}, "Function in progress"), tm = h("td", {}, ""); rows.set(objKey(o), [st, tm]); return h("tr", {}, h("td", {}, objName(o)), st, tm); }))),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  Promise.all(objs.map(async (o) => {
    const [st, tm] = rows.get(objKey(o));
    const t0 = Date.now();
    try { await fn(o); st.textContent = "Success"; }
    catch (e) { st.textContent = "Failed: " + e.message; st.style.color = "#a00000"; }
    tm.textContent = ((Date.now() - t0) / 1000).toFixed(1) + " s";
  })).then(() => win.setTitle(`${label} Progress - Completed`));
  return win;
}

// ---------------------------------------------------------- hardware messages

async function loadHw(o) {
  const key = imgKey(o);
  if (S.hwLoaded.has(key)) return;
  const msgs = await api("GET", imgPath(o.cpc.id, o.image.name, "messages?kind=hw"));
  const have = new Set((S.hw.get(key) || []).map((m) => m.seq));
  S.hw.set(key, [...msgs.filter((m) => !have.has(m.seq)), ...(S.hw.get(key) || [])].sort((a, b) => a.seq - b.seq));
  S.hwLoaded.add(key);
}

async function openHwMessages(sel) {
  let objs = expandImages(sel.length ? sel : allObjects().filter((o) => o.kind === "cpc"));
  const hidden = new Set();
  let chosen = null;
  const body = h("tbody");
  const listbox = h("div", { class: "listbox sunken" }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, h("th", {}, "Date / Time"), h("th", {}, "Object"), h("th", {}, "Message"))), body));
  const win = WM.create({
    title: `Hardware Messages${sel.length ? "" : " - All objects"}`, width: 820, height: 440, icon: ICONS.hwmsg,
    onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(listbox, h("div", { class: "buttons" },
      h("button", { onclick: () => chosen && messageBox("Message Details", `${fmtTime(chosen.m.time)}  ${chosen.obj}\n\n${chosen.m.id} ${chosen.m.text}`, [["OK"]], { width: 600, height: 240 }) }, "Details..."),
      h("button", { onclick: () => { if (chosen) { hidden.add(chosen.obj + chosen.m.seq); chosen = null; fill(); } } }, "Delete"),
      h("button", { onclick: () => { for (const o of objs) for (const m of S.hw.get(imgKey(o)) || []) hidden.add(objName(o) + m.seq); fill(); } }, "Delete All"),
      h("button", { onclick: () => win.close() }, "Close"))),
  });
  for (const o of objs) { try { await loadHw(o); } catch (e) { console.warn(e); } }
  function fill() {
    const rows = [];
    for (const o of objs) {
      S.hwUnread.delete(imgKey(o));
      for (const m of S.hw.get(imgKey(o)) || []) if (!hidden.has(objName(o) + m.seq)) rows.push({ m, obj: objName(o) });
    }
    rows.sort((a, b) => a.m.time - b.m.time);
    const atBottom = listbox.scrollTop + listbox.clientHeight >= listbox.scrollHeight - 30;
    body.replaceChildren(...rows.slice(-1500).map((r) => {
      const tr = h("tr", { class: `sev-${r.m.severity}`, onclick: () => { chosen = r; body.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); } },
        h("td", {}, fmtTime(r.m.time)), h("td", {}, r.obj), h("td", { class: "mono" }, `${r.m.id} ${r.m.text}`));
      return tr;
    }));
    if (atBottom) listbox.scrollTop = listbox.scrollHeight;
    scheduleRender();
  }
  let timer = null;
  const listener = (ev) => {
    if (ev.type === "hwmsg" && objs.some((o) => imgKey(o) === evCpcId(ev) + "/" + ev.image)) {
      clearTimeout(timer); timer = setTimeout(fill, 150);
    } else if (ev.type === "inventory" && !sel.length) {
      setTimeout(() => { objs = expandImages(allObjects().filter((o) => o.kind === "cpc")); fill(); }, 500);
    }
  };
  S.listeners.add(listener);
  fill();
  listbox.scrollTop = listbox.scrollHeight;
}

// ---------------------------------------------------- operating system messages

const openOsWindows = new Map();   // image key -> window

function openOsMessages(sel) {
  for (const o of expandImages(sel)) osWindow(o);
}

async function osWindow(o) {
  const key = imgKey(o);
  if (openOsWindows.has(key)) { WM.focus(openOsWindows.get(key)); return; }
  S.osUnread.delete(key);
  scheduleRender();
  const out = h("div", { class: "console-out" });
  const cmd = h("input", { type: "text", style: { flex: 1 }, placeholder: "Command to the operating system" });
  const prio = h("input", { type: "checkbox" });
  const history = [];
  let hpos = 0;
  const send = async () => {
    const text = cmd.value;
    if (!text) return;
    history.push(text); hpos = history.length;
    cmd.value = "";
    try { await api("POST", imgPath(o.cpc.id, o.image.name, "actions/os_command"), { text, priority: prio.checked }); }
    catch (e) { showError(e.message, "Send Command"); }
  };
  cmd.addEventListener("keydown", (e) => {
    if (e.key === "Enter") send();
    else if (e.key === "ArrowUp" && hpos > 0) { cmd.value = history[--hpos]; e.preventDefault(); }
    else if (e.key === "ArrowDown") { hpos = Math.min(history.length, hpos + 1); cmd.value = history[hpos] || ""; e.preventDefault(); }
  });
  const append = (m) => {
    const atBottom = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
    out.append(h("div", { class: m.echo ? "echo" : "" }, m.text || " "));
    while (out.childElementCount > 3000) out.firstChild.remove();
    if (atBottom) out.scrollTop = out.scrollHeight;
  };
  const listener = (ev) => { if (ev.type === "osmsg" && evCpcId(ev) + "/" + ev.image === key) append(ev.msg); };
  const win = WM.create({
    title: `Operating System Messages - ${objName(o)}`, width: 760, height: 480, icon: ICONS.osmsg,
    onClose: () => { S.listeners.delete(listener); openOsWindows.delete(key); },
    content: (c) => c.append(out,
      h("div", { style: { display: "flex", gap: "6px", alignItems: "center", paddingTop: "6px" } },
        h("label", {}, "Command:"), cmd, h("label", {}, prio, "Priority"),
        h("button", { class: "default", onclick: send }, "Send"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  if (!S.osLoaded.has(key)) {
    try {
      const msgs = await api("GET", imgPath(o.cpc.id, o.image.name, "messages?kind=os"));
      const have = new Set((S.os.get(key) || []).map((m) => m.seq));
      S.os.set(key, [...msgs.filter((m) => !have.has(m.seq)), ...(S.os.get(key) || [])].sort((a, b) => a.seq - b.seq));
      S.osLoaded.add(key);
    } catch (e) { append({ text: "Could not read messages: " + e.message, echo: true }); }
  }
  for (const m of (S.os.get(key) || []).slice(-3000)) append(m);
  out.scrollTop = out.scrollHeight;
  S.listeners.add(listener);
  openOsWindows.set(key, win);
  cmd.focus();
}

// ------------------------------------------------------------------ load

function openLoad(sel) {
  const objs = expandImages(sel);
  if (objs.length !== 1) return showError("Select one image to load.", "Load");
  const o = objs[0];
  api("GET", imgPath(o.cpc.id, o.image.name, "profile")).then((prof) => {
    const ld = prof.load || {};
    const clear = h("input", { type: "radio", name: "ltype", checked: ld.clear !== false });
    const normal = h("input", { type: "radio", name: "ltype", checked: ld.clear === false });
    const addr = h("input", { id: "ld-addr", type: "text", value: ld.address || "", style: { width: "100%" } });
    const lp = h("input", { id: "ld-lp", type: "text", value: ld.loadparm || "", maxlength: 8, style: { width: "9em" } });
    const parm = h("input", { id: "ld-parm", type: "text", value: ld.parm || "", style: { width: "100%" } });
    const save = h("input", { type: "checkbox" });
    const win = WM.create({
      title: `Load - ${objName(o)}`, width: 560, height: 380, icon: ICONS.load,
      content: (c) => c.append(
        h("fieldset", {}, h("legend", {}, "Load type"), h("label", {}, clear, "Clear"), "   ", h("label", {}, normal, "Normal")),
        h("div", { class: "form" },
          ...field("Load address", addr),
          h("div", {}), h("div", { class: "hint" }, "A device number (e.g. 0A80) or the path of a .ins file on the SE"),
          ...field("Load parameter", lp),
          ...field("OS parameter", parm),
          h("div", {}), h("label", {}, save, "Save these values in the activation profile")),
        h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: go }, "OK"),
          h("button", { onclick: () => win.close() }, "Cancel"))),
    });
    async function go() {
      const body = { address: addr.value, loadparm: lp.value, parm: parm.value, clear: clear.checked, save: save.checked };
      if (!(await confirmTask("Load", [o]))) return;
      win.close();
      progress("Load", [o], () => api("POST", imgPath(o.cpc.id, o.image.name, "actions/load"), body));
    }
  }).catch((e) => showError(e.message, "Load"));
}

// ------------------------------------------------------------------ details

function openDetails(sel) {
  for (const o of sel) (o.kind === "cpc" ? cpcDetails : imageDetails)(o);
}

function kv(rows) {
  return h("table", { class: "details" }, rows.map(([k, v]) => h("tr", {}, h("td", { style: { width: "40%" } }, k), h("td", { class: "mono" }, v ?? ""))));
}

function imageDetails(o) {
  const inst = h("div"), procs = h("div");
  const key = imgKey(o);
  const fill = () => {
    const cpc = S.cpcs.find((c) => c.id === o.cpc.id);
    const im = cpc && cpc.images.find((x) => x.name === o.image.name);
    if (!im) return;
    inst.replaceChildren(kv([
      ["Image name", im.name], ["CPC", cpc.name], ["Description", im.description],
      ["Status", im.status], ["Activation profile", im.name],
      ["Defined CPs", im.numcpu], ["Main storage", `${im.mainsize} MB`],
      ["PSW (" + (im.target_cpu || "-") + ")", im.psw || "-"],
      ["Disabled wait PSW", im.disabled_wait || "-"],
      ["MIPS", im.mips?.toFixed?.(2)], ["SIO rate", im.sios],
      ["Activated", im.activated_at ? fmtTime(im.activated_at) : "-"],
      ["Unread hardware messages", S.hwUnread.get(key) || 0],
    ]));
    procs.replaceChildren(h("table", { class: "details" },
      h("tr", {}, h("th", {}, "CP"), h("th", {}, "State"), h("th", {}, "Utilization")),
      Object.entries(im.cpus || {}).map(([cp, v]) => h("tr", {}, h("td", {}, cp), h("td", {}, v.state),
        h("td", {}, h("div", { class: "bar sunken" }, h("div", { style: { width: v.util + "%" } }), h("span", {}, v.util + "%")))))));
  };
  const listener = (ev) => { if (ev.type === "status" && evCpcId(ev) + "/" + ev.image === key) fill(); };
  const nb = notebook([{ title: "Instance Information", tab: "Instance", el: inst }, { title: "Processors", tab: "Processors", el: procs },
    { title: "Acceptable Status", tab: "Acceptable Status", el: acceptablePage(o, IMAGE_STATUSES) }]);
  const win = WM.create({
    title: `${objName(o)} Details`, width: 600, height: 460, icon: ICONS.details, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  S.listeners.add(listener);
  fill();
}

// Notebook page: which statuses count as acceptable for this object.  Any other
// status is an exception (red background, Exceptions view).
function acceptablePage(o, statuses) {
  const current = acceptableFor(o);
  const boxes = statuses.map((st) => [st, h("input", { type: "checkbox", checked: current.includes(st) })]);
  const msg = h("span", { class: "hint" });
  return h("div", {},
    h("p", {}, `Select the statuses that are acceptable for ${objName(o)}. Any other status is shown as an exception.`),
    h("fieldset", {}, h("legend", {}, "Acceptable status"), ...boxes.map(([st, cb]) => h("div", {}, h("label", {}, cb, st)))),
    h("div", { class: "buttons" },
      h("button", { onclick: async () => {
        const chosen = boxes.filter(([, cb]) => cb.checked).map(([st]) => st);
        try {
          await api("PUT", "/api/acceptable-status", { object: objKey(o), name: objName(o), statuses: chosen });
          if (chosen.length === 1 && chosen[0] === "Operating") delete S.acceptable[objKey(o)]; else S.acceptable[objKey(o)] = chosen;
          msg.textContent = "Saved."; scheduleRender();
        } catch (e) { showError(e.message, "Acceptable Status"); }
      } }, "Save"),
      h("button", { onclick: () => boxes.forEach(([st, cb]) => { cb.checked = st === "Operating"; }) }, "Default"), msg));
}

function cpcDetails(o) {
  const c = o.cpc;
  const gen = kv([["CPC name", c.name], ["Machine type", c.type], ["Model", c.model], ["Serial number", c.serial],
    ["Status", c.status], ["Support Element", c.se?.name], ...(c.se?.url ? [["SE address", c.se.url]] : []),
    ...(c.se?.error ? [["Communication error", c.se.error]] : [])]);
  const imgs = h("table", { class: "details" }, h("tr", {}, h("th", {}, "Image"), h("th", {}, "Status"), h("th", {}, "CPs"), h("th", {}, "Storage")),
    c.images.map((i) => h("tr", {}, h("td", {}, i.name), h("td", {}, i.status), h("td", {}, i.numcpu), h("td", {}, i.mainsize + " MB"))));
  const nb = notebook([{ title: "CPC Information", tab: "General", el: gen }, { title: "Images", tab: "Images", el: imgs },
    { title: "Acceptable Status", tab: "Acceptable Status", el: acceptablePage(o, CPC_STATUSES) }]);
  const win = WM.create({
    title: `${c.name} Details`, width: 560, height: 420, icon: ICONS.details,
    content: (cl) => cl.append(nb.el, h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
}

// ------------------------------------------------------------- system activity

function openActivity(sel) {
  const objs = () => sel.length ? expandImages(sel.map((o) => findObj(objKey(o))).filter(Boolean)) : expandImages(allObjects().filter((o) => o.kind === "cpc"));
  const body = h("div", { class: "listbox sunken", style: { padding: "6px" } });
  const fill = () => {
    const rows = [];
    for (const o of objs()) {
      if (o.image.state === "not_activated") continue;
      rows.push(h("tr", {}, h("td", { colspan: 3 }, h("b", {}, objName(o)), `  ${o.image.status}  -  ${(o.image.mips || 0).toFixed(2)} MIPS, ${o.image.sios || 0} SIO/s`)));
      for (const [cp, v] of Object.entries(o.image.cpus || {}))
        rows.push(h("tr", {}, h("td", { style: { paddingLeft: "18px", width: "80px" } }, cp), h("td", { style: { width: "80px" } }, v.state),
          h("td", {}, h("div", { class: "bar sunken" }, h("div", { style: { width: v.util + "%" } }), h("span", {}, v.util + "%")))));
    }
    body.replaceChildren(rows.length ? h("table", { class: "details" }, rows) : h("div", { class: "hint" }, "No active images."));
  };
  let timer = null;
  const listener = (ev) => { if (ev.type === "status" || ev.type === "inventory") { clearTimeout(timer); timer = setTimeout(fill, 200); } };
  const win = WM.create({
    title: "System Activity", width: 560, height: 420, icon: ICONS.activity, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(body, h("div", { class: "buttons right" }, h("button", { onclick: () => win.close() }, "Close"))),
  });
  S.listeners.add(listener);
  fill();
}

// ----------------------------------------------------- activation profiles

function openProfiles(sel) {
  const imgs = expandImages(sel);
  if (!imgs.length) return sel.filter((o) => o.kind === "cpc").forEach((o) => newProfile([o]));
  for (const o of imgs) profileWindow(o.cpc, o.image.name, false);
}

function newProfile(sel) {
  const cpc = sel[0].cpc;
  const name = h("input", { id: "np-name", type: "text", maxlength: 8 });
  const win = WM.create({
    title: `New Image Profile - ${cpc.name}`, width: 400, height: 200, noMin: true,
    content: (c) => c.append(h("div", { class: "form" }, ...field("Image name", name, "1-8 letters/digits")),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => {
          const n = name.value.toUpperCase().trim();
          if (!/^[A-Z0-9][A-Z0-9_]{0,7}$/.test(n)) return showError("Use 1-8 letters or digits.");
          win.close(); profileWindow(cpc, n, true);
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

async function profileWindow(cpc, name, isNew) {
  let prof = {
    description: "", archmode: "z/Arch", mainsize: 1024, numcpu: 1, cpumodel: cpc.type || "3906", lparnum: "01", ostailor: "LINUX",
    devices: ["# devnum devtype arguments", "# 0120 3390 /path/to/disk.cckd", "# 0009 3215-C / noprompt"],
    statements: [], load: { address: "", loadparm: "", parm: "", clear: true }, auto_load: false,
  };
  if (!isNew) {
    try { prof = await api("GET", imgPath(cpc.id, name, "profile")); }
    catch (e) { return showError(e.message, "Customize Activation Profiles"); }
  }
  const T = (id, v, attrs = {}) => h("input", Object.assign({ id, type: "text", value: v ?? "" }, attrs));
  const f = {
    desc: T("p-desc", prof.description, { style: { width: "100%" }, maxlength: 64 }),
    lparnum: T("p-lparnum", prof.lparnum, { maxlength: 2, style: { width: "4em" } }),
    ostailor: h("select", { id: "p-ost" }, ["LINUX", "OS/390", "Z/OS", "VSE", "VM", "Z/VM", "QUIET", "NULL"].map((v) => h("option", { selected: v === prof.ostailor }, v))),
    arch: h("select", { id: "p-arch" }, ["z/Arch", "ESA/390", "S/370"].map((v) => h("option", { selected: v === prof.archmode }, v))),
    numcpu: T("p-cpu", prof.numcpu, { type: "number", min: 1, max: 64, style: { width: "6em" } }),
    model: T("p-model", prof.cpumodel, { maxlength: 4, style: { width: "6em" } }),
    mainsize: T("p-main", prof.mainsize, { type: "number", min: 16, max: 65536, style: { width: "8em" } }),
    ldaddr: T("p-ldaddr", prof.load?.address, { style: { width: "100%" } }),
    ldlp: T("p-ldlp", prof.load?.loadparm, { maxlength: 8, style: { width: "9em" } }),
    ldparm: T("p-ldparm", prof.load?.parm, { style: { width: "100%" } }),
    ldclear: h("input", { type: "checkbox", checked: prof.load?.clear !== false }),
    autoload: h("input", { type: "checkbox", checked: !!prof.auto_load }),
    devices: h("textarea", { rows: 11, style: { width: "100%" } }, (prof.devices || []).join("\n")),
    con3270: T("p-c3270", prof.console3270, { maxlength: 4, style: { width: "6em" } }),
    conAscii: T("p-cascii", prof.console_ascii, { maxlength: 4, style: { width: "6em" } }),
    stmts: h("textarea", { rows: 6, style: { width: "100%" } }, (prof.statements || []).join("\n")),
  };
  const preview = h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", margin: 0, maxHeight: "220px", overflow: "auto", userSelect: "text" } }, prof.generated_config || "(shown after the profile is saved)");
  const nb = notebook([
    { title: "General", el: h("div", { class: "form" }, ...field("Profile name", h("b", {}, name)), ...field("Description", f.desc),
        ...field("Partition number", f.lparnum, "hex, 01-7F"), ...field("Operating system", f.ostailor, "tailors Hercules tracing")) },
    { title: "Processor", el: h("div", { class: "form" }, ...field("Architecture mode", f.arch), ...field("Number of CPs", f.numcpu),
        ...field("CPU model", f.model, "machine type in the CPU ID")) },
    { title: "Storage", el: h("div", { class: "form" }, ...field("Central storage (MB)", f.mainsize)) },
    { title: "Load", el: h("div", { class: "form" }, ...field("Load address", f.ldaddr), h("div", {}), h("div", { class: "hint" }, "Device number or path of a .ins file on the SE"),
        ...field("Load parameter", f.ldlp), ...field("OS parameter", f.ldparm),
        h("div", {}), h("label", {}, f.ldclear, "Clear storage on load"),
        h("div", {}), h("label", {}, f.autoload, "Load during activation")) },
    { title: "I/O Configuration", tab: "I/O", el: h("div", {}, h("p", { class: "hint" }, "Hercules device statements, one per line: device number, device type, arguments."), f.devices,
        h("div", { class: "form", style: { marginTop: "8px" } },
          ...field("Integrated 3270 console device", f.con3270, "blank: the SYSG device, else the first 3270"),
          ...field("Integrated ASCII console device", f.conAscii, "blank: the first 3215 or 1052 (not -C)"))) },
    { title: "Advanced", el: h("div", {}, h("p", { class: "hint" }, "Extra Hercules configuration statements."), f.stmts, h("p", {}, "Generated configuration:"), preview) },
  ]);
  const win = WM.create({
    title: `Customize Image Profile - ${cpc.name}.${name}${isNew ? " (new)" : ""}`, width: 700, height: 540, icon: ICONS.profile,
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" },
      h("button", { class: "default", onclick: save }, "Save"),
      isNew ? null : h("button", { onclick: del }, "Delete"),
      h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function save() {
    const body = {
      description: f.desc.value, lparnum: f.lparnum.value, ostailor: f.ostailor.value, archmode: f.arch.value,
      numcpu: +f.numcpu.value, cpumodel: f.model.value, mainsize: +f.mainsize.value,
      load: { address: f.ldaddr.value, loadparm: f.ldlp.value, parm: f.ldparm.value, clear: f.ldclear.checked },
      auto_load: f.autoload.checked,
      console3270: f.con3270.value, console_ascii: f.conAscii.value,
      devices: f.devices.value.split("\n").filter((l) => l.trim() && !l.trim().startsWith("#")),
      statements: f.stmts.value.split("\n").filter((l) => l.trim()),
    };
    try {
      await api("PUT", imgPath(cpc.id, name, "profile"), body);
      win.close();
      messageBox("Customize Activation Profiles", `Profile ${name} was saved.${isNew ? "" : "\nChanges take effect at the next activation."}`);
      refreshCpcs();
    } catch (e) { showError(e.message, "Save Profile"); }
  }
  async function del() {
    const r = await messageBox("Delete Profile", `Delete the image profile ${name}? The image will no longer be defined.`, [["Yes", true], ["No", false]]);
    if (!r) return;
    try { await api("DELETE", imgPath(cpc.id, name, "profile")); win.close(); refreshCpcs(); }
    catch (e) { showError(e.message, "Delete Profile"); }
  }
}

// ------------------------------------------------------- integrated consoles
// HMC only.  The browser talks to the HMC, the HMC to the image's SE, and the
// SE to the Hercules console port.  One console of each kind per image.

const openConsoleWindows = new Map();

function openConsoles(sel, kind) {
  for (const o of expandImages(sel)) {
    const key = `${kind}|${imgKey(o)}`;
    if (openConsoleWindows.has(key)) { WM.focus(openConsoleWindows.get(key)); continue; }
    consoleWindow(o, kind, key);
  }
}

function consoleWindow(o, kind, key) {
  const is3270 = kind === "3270";
  const label = is3270 ? "Integrated 3270 Console" : "Integrated ASCII Console";
  const host = h("div", { class: is3270 ? "t3270" : "tascii" });
  const status = h("span", {}, "Connecting...");
  let ws = null, term = null;
  const sendBytes = (bytes) => { if (ws && ws.readyState === 1) ws.send(bytes); };

  const keypad = is3270 ? (() => {
    let shift = false;
    const pfRow = h("div", { class: "keypad" });
    const drawPf = () => pfRow.replaceChildren(...Array.from({ length: 12 }, (_, i) =>
      h("button", { class: "pf", onclick: () => { term.aid(AID.PF[i + (shift ? 12 : 0)]); term.screen.focus(); } }, `PF${i + 1 + (shift ? 12 : 0)}`)),
      h("button", { class: "pf", onclick: () => { shift = !shift; drawPf(); } }, shift ? "PF1-12" : "PF13-24"));
    drawPf();
    const k = (lbl, fn) => h("button", { class: "pf", onclick: () => { fn(); term.screen.focus(); } }, lbl);
    return h("div", {},
      h("div", { class: "keypad" },
        k("Enter", () => term.aid(AID.ENTER)), k("Clear", () => term.aid(AID.CLEAR)),
        k("PA1", () => term.aid(AID.PA1)), k("PA2", () => term.aid(AID.PA2)), k("PA3", () => term.aid(AID.PA3)),
        k("Reset", () => { term.locked = false; term.insert = false; term.message = ""; term.render(); }),
        k("Erase EOF", () => term.eraseEOF())),
      pfRow,
      h("div", { class: "hint" }, "Keys: Enter; F1-F12 = PF1-12, Shift+F1-F12 = PF13-24; Page Up/Down = PA1/PA2; Shift+Esc or Pause = Clear; Esc = Reset; End = Erase EOF; Insert toggles insert mode."));
  })() : null;

  const asciiInput = !is3270 ? h("input", { type: "text", style: { flex: 1 }, placeholder: "Input line (Enter sends it)" }) : null;
  if (asciiInput) asciiInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { term.input(asciiInput.value); asciiInput.value = ""; } });

  const win = WM.create({
    title: `${label} - ${objName(o)}`, width: is3270 ? 760 : 720, height: is3270 ? 620 : 480,
    icon: is3270 ? ICONS.console3270 : ICONS.consoleAscii, status: true,
    onClose: () => { openConsoleWindows.delete(key); if (ws) ws.close(); },
    content: (c) => {
      c.append(host);
      if (keypad) c.append(keypad);
      if (asciiInput) c.append(h("div", { style: { display: "flex", gap: "6px", paddingTop: "6px" } }, h("label", {}, "Input:"), asciiInput,
        h("button", { class: "default", onclick: () => { term.input(asciiInput.value); asciiInput.value = ""; asciiInput.focus(); } }, "Send")));
    },
  });
  openConsoleWindows.set(key, win);
  win.setStatus(status);
  term = is3270 ? new Term3270(host, sendBytes) : new TermAscii(host, sendBytes);
  if (is3270) term.screen.focus(); else asciiInput.focus();

  const url = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + imgPath(o.cpc.id, o.image.name, "console/" + kind);
  ws = new WebSocket(url);
  ws.binaryType = "arraybuffer";
  ws.onmessage = (m) => {
    if (typeof m.data === "string") {
      const ev = JSON.parse(m.data);
      if (ev.type === "connected") status.textContent = `Connected to device ${ev.device}`;
      else { status.textContent = ev.text; if (ev.type === "error") showError(ev.text, label); }
      return;
    }
    const bytes = new Uint8Array(m.data);
    if (is3270) term.process(bytes); else term.write(bytes);
  };
  ws.onclose = () => { if (!/^(The |Could|One|A )/.test(status.textContent)) status.textContent = "Disconnected"; if (is3270) { term.locked = true; term.render(); } };
}

// ------------------------------------------------------------ alter/display

function openDisplay(sel) {
  for (const o of expandImages(sel)) {
    const cpus = Object.keys(o.image.cpus || {});
    const cpu = h("select", {}, cpus.length ? cpus.map((c) => h("option", { value: c.slice(2) }, c)) : h("option", { value: "" }, "CP00"));
    const what = h("select", {}, [["psw", "PSW"], ["gpr", "General registers"], ["cr", "Control registers"], ["ar", "Access registers"], ["fpr", "Floating-point registers"], ["storage", "Storage"]]
      .map(([v, l]) => h("option", { value: v }, l)));
    const addr = h("input", { type: "text", value: "0", style: { width: "12em" } });
    const len = h("input", { type: "number", value: 256, min: 1, max: 4096, style: { width: "6em" } });
    const virt = h("input", { type: "checkbox" });
    const out = h("pre", { class: "console-out", style: { margin: 0 } });
    const go = async () => {
      out.textContent = "Working...";
      try {
        const r = await api("POST", imgPath(o.cpc.id, o.image.name, "actions/display"),
          { cpu: cpu.value, what: what.value, address: addr.value, length: +len.value, virtual: virt.checked });
        out.textContent = r.lines.map((l) => l.replace(/^HHC\d{5}[A-Z] /, "")).join("\n") || "(no output)";
      } catch (e) { out.textContent = e.message; }
    };
    WM.create({
      title: `Alter/Display - ${objName(o)}`, width: 760, height: 480, icon: ICONS.display,
      content: (c) => c.append(
        h("div", { style: { display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap", paddingBottom: "6px" } },
          h("label", {}, "CP", cpu), h("label", {}, "Display", what), h("label", {}, "Address", addr), h("label", {}, "Length", len),
          h("label", {}, virt, "Virtual"), h("button", { class: "default", onclick: go }, "Display")),
        out),
    });
  }
}

// --------------------------------------------------------- hercules command

function openHercules(sel) {
  for (const o of expandImages(sel)) {
    const key = imgKey(o);
    const out = h("div", { class: "console-out" });
    const cmd = h("input", { type: "text", style: { flex: 1 }, placeholder: "Hercules command, e.g. devlist" });
    const history = []; let hpos = 0;
    const append = (m) => {
      const atBottom = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
      out.append(h("div", { class: "hw" }, `${m.id} ${m.text}`));
      while (out.childElementCount > 3000) out.firstChild.remove();
      if (atBottom) out.scrollTop = out.scrollHeight;
    };
    const send = async () => {
      const text = cmd.value.trim(); if (!text) return;
      history.push(text); hpos = history.length; cmd.value = "";
      try { await api("POST", imgPath(o.cpc.id, o.image.name, "actions/hercules_command"), { command: text }); }
      catch (e) { append({ id: "", text: "Error: " + e.message }); }
    };
    cmd.addEventListener("keydown", (e) => {
      if (e.key === "Enter") send();
      else if (e.key === "ArrowUp" && hpos > 0) { cmd.value = history[--hpos]; e.preventDefault(); }
      else if (e.key === "ArrowDown") { hpos = Math.min(history.length, hpos + 1); cmd.value = history[hpos] || ""; e.preventDefault(); }
    });
    const listener = (ev) => { if (ev.type === "hwmsg" && evCpcId(ev) + "/" + ev.image === key) append(ev.msg); };
    const win = WM.create({
      title: `Hercules Command - ${objName(o)}`, width: 760, height: 460, icon: ICONS.command, onClose: () => S.listeners.delete(listener),
      content: (c) => c.append(out, h("div", { style: { display: "flex", gap: "6px", alignItems: "center", paddingTop: "6px" } },
        h("label", {}, "Command:"), cmd, h("button", { class: "default", onclick: send }, "Send"), h("button", { onclick: () => win.close() }, "Close"))),
    });
    (async () => { try { await loadHw(o); } catch {} for (const m of (S.hw.get(key) || []).slice(-200)) append(m); S.listeners.add(listener); })();
  }
}

// ------------------------------------------------------------ background

// Tiled watermark text for the work and task areas, chosen when the server is
// started (--background) and overridable per browser.
const BACKGROUNDS = { zseries: "zSeries", s390: "S/390", s370: "S/370" };
let currentBackground = null;

function backgroundChoice() {
  if (S.session.mode === "hmc") return "none";  // the HMC manages several machines: no watermark
  const choice = localStorage.getItem("workplaceBackground") || S.session.background || "auto";
  if (choice !== "auto") return choice;
  const modes = S.cpcs.flatMap((c) => c.images.map((i) => i.archmode));
  if (modes.includes("z/Arch") || !modes.length) return "zseries";
  if (modes.includes("ESA/390")) return "s390";
  return "s370";
}

function watermarkUrl(text) {
  // Two copies per tile, offset like brickwork; each is centred in its own
  // half-tile and rotated about its centre so nothing crosses a tile edge.
  const t = (x, y) => `<text x="${x}" y="${y}" text-anchor="middle" dominant-baseline="middle" transform="rotate(-28 ${x} ${y})">${text}</text>`;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="140" height="104">` +
    `<g font-family="Helvetica, Arial, sans-serif" font-size="17" font-style="italic" fill="none" stroke="#c4c4c4" stroke-width="0.9">` +
    t(35, 26) + t(105, 78) + `</g></svg>`;
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
}

function applyBackground() {
  const choice = backgroundChoice();
  if (choice === currentBackground) return;
  currentBackground = choice;
  const img = BACKGROUNDS[choice] ? watermarkUrl(BACKGROUNDS[choice]) : "none";
  document.documentElement.style.setProperty("--watermark", img);
}

function chooseBackground() {
  const stored = localStorage.getItem("workplaceBackground") || "";
  const opts = [["", `As started (${S.session.background || "auto"})`], ["auto", "Automatic: follow the images' architecture mode"],
    ["zseries", "zSeries"], ["s390", "S/390"], ["s370", "S/370"], ["none", "None"]];
  const radios = opts.map(([v, l]) => [v, h("input", { type: "radio", name: "wpbg", value: v, checked: v === stored }), l]);
  const win = WM.create({
    title: "Workplace Background", width: 440, height: 330, icon: ICONS.views, noMin: true,
    content: (c) => c.append(
      h("fieldset", {}, h("legend", {}, "Background for this browser"),
        ...radios.map(([, r, l]) => h("div", {}, h("label", {}, r, l)))),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => {
          const v = radios.find(([, r]) => r.checked)?.[0] || "";
          if (v) localStorage.setItem("workplaceBackground", v); else localStorage.removeItem("workplaceBackground");
          currentBackground = null; render(); win.close();
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// ------------------------------------------------------------ console actions

function consoleActions() {
  const a = [["View Console Events", ICONS.events, viewEvents]];
  if (S.session.mode === "se") a.push(["SE API Token", ICONS.key, seToken]);
  if (S.session.mode === "se") a.push(["Workplace Background", ICONS.views, chooseBackground]);
  a.push(["User Profiles", ICONS.users, users], ["Logoff", ICONS.logoff, logoff]);
  return a;
}

async function viewEvents() {
  try {
    const ev = await api("GET", "/api/console-events");
    const win = WM.create({
      title: "View Console Events", width: 640, height: 400, icon: ICONS.events,
      content: (c) => c.append(h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("tr", {}, h("th", {}, "Date / Time"), h("th", {}, "User"), h("th", {}, "Event")),
        ev.slice().reverse().map((e) => h("tr", {}, h("td", {}, fmtTime(e.time)), h("td", {}, e.user), h("td", {}, e.text))))),
        h("div", { class: "buttons right" }, h("button", { onclick: () => win.close() }, "Close"))),
    });
  } catch (e) { showError(e.message); }
}

function addObject() {
  const name = h("input", { id: "ao-name", type: "text", maxlength: 16 });
  const url = h("input", { id: "ao-url", type: "text", value: "http://", style: { width: "100%" } });
  const token = h("input", { id: "ao-token", type: "password", style: { width: "100%" } });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: "Add Object Definition", width: 560, height: 300, icon: ICONS.addobj,
    content: (c) => c.append(
      h("p", {}, "Define a CPC by the address of its Support Element. The SE's API token is shown on the SE under Console Actions > SE API Token."),
      h("div", { class: "form" }, ...field("SE address", url, ""), ...field("API token", token), ...field("Name (optional)", name)),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, "Add"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function go() {
    err.textContent = "Contacting the Support Element...";
    try {
      const r = await api("POST", "/api/se-definitions", { url: url.value, token: token.value, name: name.value });
      win.close();
      messageBox("Add Object Definition", `CPC ${r.cpc || ""} was added.`);
      refreshCpcs();
    } catch (e) { err.textContent = e.message; }
  }
}

async function objectDefs() {
  let defs;
  try { defs = await api("GET", "/api/se-definitions"); } catch (e) { return showError(e.message); }
  let chosen = null;
  const body = h("tbody");
  const fill = () => body.replaceChildren(...defs.map((d) => {
    const tr = h("tr", { onclick: () => { chosen = d; body.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); } },
      h("td", {}, d.name), h("td", {}, d.cpc_name), h("td", {}, d.url), h("td", {}, d.reachable ? "Communicating" : "No communication" + (d.error ? `: ${d.error}` : "")));
    return tr;
  }));
  const win = WM.create({
    title: "Object Definitions", width: 700, height: 360, icon: ICONS.removeobj,
    content: (c) => c.append(h("div", { class: "listbox sunken" }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, "CPC"), h("th", {}, "SE address"), h("th", {}, "Status"))), body)),
      h("div", { class: "buttons right" },
        h("button", { onclick: async () => {
          if (!chosen) return;
          if (!(await messageBox("Remove Object Definition", `Remove ${chosen.name} (${chosen.url}) from this HMC? The CPC keeps running.`, [["Yes", true], ["No", false]]))) return;
          try { await api("DELETE", "/api/se-definitions/" + chosen.id); defs = defs.filter((d) => d !== chosen); chosen = null; fill(); refreshCpcs(); }
          catch (e) { showError(e.message); }
        } }, "Remove"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  fill();
}

async function seToken() {
  let tok;
  try { tok = (await api("GET", "/api/se/token")).api_token; } catch (e) { return showError(e.message, "SE API Token"); }
  const field_ = h("input", { type: "text", value: tok, readonly: true, style: { width: "100%" }, class: "mono" });
  const win = WM.create({
    title: "SE API Token", width: 560, height: 230, icon: ICONS.key,
    content: (c) => c.append(h("p", {}, "An HMC uses this token to manage this CPC (Add Object Definition). Keep it secret."), field_,
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { onclick: () => { field_.select(); navigator.clipboard?.writeText(field_.value); } }, "Copy"),
        h("button", { onclick: async () => {
          if (!(await messageBox("New Token", "Generate a new token? HMCs using the old token lose contact until they are given the new one.", [["Yes", true], ["No", false]]))) return;
          try { field_.value = (await api("POST", "/api/se/token")).api_token; } catch (e) { showError(e.message); }
        } }, "Generate New"),
        h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
}

async function users() {
  let list;
  try { list = await api("GET", "/api/users"); } catch (e) { return showError(e.message, "User Profiles"); }
  const body = h("tbody");
  const uid = h("input", { id: "us-id", type: "text", maxlength: 16 });
  const pw = h("input", { id: "us-pw", type: "password" });
  const role = h("select", { id: "us-role" }, ["operator", "sysprog", "admin"].map((r) => h("option", {}, r)));
  const fill = () => body.replaceChildren(...list.map((u) => h("tr", { onclick: () => { uid.value = u.user; role.value = u.role; pw.value = ""; } },
    h("td", {}, u.user), h("td", {}, u.role))));
  const reload = async () => { list = await api("GET", "/api/users"); fill(); };
  const win = WM.create({
    title: "User Profiles", width: 560, height: 420, icon: ICONS.users,
    content: (c) => c.append(
      h("div", { class: "listbox sunken" }, h("table", { class: "details" }, h("thead", {}, h("tr", {}, h("th", {}, "User ID"), h("th", {}, "Role"))), body)),
      h("fieldset", {}, h("legend", {}, "Add or change a user"),
        h("div", { class: "form" }, ...field("User ID", uid), ...field("Password", pw, "blank keeps the current one"), ...field("Role", role))),
      h("div", { class: "buttons right" },
        h("button", { onclick: async () => { try { await api("POST", "/api/users", { user: uid.value, password: pw.value, role: role.value }); pw.value = ""; reload(); } catch (e) { showError(e.message); } } }, "Add/Change"),
        h("button", { onclick: async () => { if (!uid.value) return; try { await api("DELETE", "/api/users/" + encodeURIComponent(uid.value)); reload(); } catch (e) { showError(e.message); } } }, "Remove"),
        h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
  fill();
}

async function logoff() {
  const r = await messageBox("Logoff", "Log off this console?", [["Yes", true], ["No", false]]);
  if (!r) return;
  await api("POST", "/api/logoff", {});
  location.reload();
}

function about() {
  messageBox("Help - Product Information",
    `${S.session.mode === "hmc" ? "Hardware Management Console" : "Support Element"} for the Hercules emulator\n\n` +
    "Select objects in the work area, then double-click a task in the task area, or drag the objects onto the task.\n" +
    "Choose other task lists in the Task List view. A flashing Hardware Messages task means there are unread messages; a red object has an unacceptable status.",
    [["OK"]], { width: 520, height: 260 });
}

loadIconPack.then(boot).catch((e) => showError("The console could not start: " + e.message));
