const KINDS = new Set(["down", "seed", "seed-idle", "queue", "error", "paused", "meta", "check", "stalled"]);

let state = {
  torrents: [],
  global: { down: 0, up: 0 },
  downloadPath: "",
  focus: null,
  engine: "",
  limits: { down: 0, up: 0 },
};
let selectedGid = localStorage.getItem("mt-gid");
let selectedFile = null;
let tab = "files";
let query = "";
let loaded = false;
let dead = false;
let polling = false;
let focusFetchedFor = null;
let partialResolver = null;
let dragDepth = 0;
let sort = { key: "added", dir: -1 };
let toastTimer = 0;

try {
  const saved = JSON.parse(localStorage.getItem("mt-sort") || "null");
  if (saved && typeof saved.key === "string" && (saved.dir === 1 || saved.dir === -1)) sort = saved;
} catch (_err) { /* keep default */ }

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function formatSize(bytes) {
  let value = Number(bytes);
  if (!isFinite(value) || value < 0) value = 0;
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  if (index === 0) return Math.round(value) + " " + units[index];
  const digits = value >= 100 ? 0 : value >= 10 ? 1 : 2;
  return value.toFixed(digits) + " " + units[index];
}

function formatSpeed(bytes, showZero) {
  if (!bytes) return showZero ? "0 Б/с" : "";
  return formatSize(bytes) + "/с";
}

function formatRatio(ratio) {
  if (ratio == null || !isFinite(Number(ratio))) return "∞";
  return Number(ratio).toFixed(3);
}

function formatEta(seconds) {
  if (seconds == null || !isFinite(Number(seconds))) return "∞";
  let sec = Math.max(0, Math.round(Number(seconds)));
  if (sec < 60) return sec + " с";
  const minutes = Math.floor(sec / 60);
  if (minutes < 60) return minutes + " мин";
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return hours + " ч " + (minutes % 60) + " мин";
  return Math.floor(hours / 24) + " дн.";
}

function plural(count, one, few, many) {
  const n = Math.abs(Math.round(count));
  const n10 = n % 10;
  const n100 = n % 100;
  if (n10 === 1 && n100 !== 11) return n + " " + one;
  if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return n + " " + few;
  return n + " " + many;
}

function formatAgo(unix) {
  if (!unix) return "";
  const seconds = Math.max(0, Date.now() / 1000 - unix);
  if (seconds < 45) return "только что";
  const minutes = seconds / 60;
  if (minutes < 60) return plural(minutes, "минуту", "минуты", "минут") + " назад";
  const hours = minutes / 60;
  if (hours < 24) return plural(hours, "час", "часа", "часов") + " назад";
  const days = hours / 24;
  if (days < 14) return plural(days, "день", "дня", "дней") + " назад";
  const weeks = days / 7;
  if (weeks < 8) return plural(weeks, "неделю", "недели", "недель") + " назад";
  const months = days / 30;
  if (months < 18) return plural(months, "месяц", "месяца", "месяцев") + " назад";
  return plural(days / 365, "год", "года", "лет") + " назад";
}

function formatFull(unix) {
  if (!unix) return "";
  return new Date(unix * 1000).toLocaleString("ru-RU");
}

function showingEta(torrent) {
  return torrent.kind === "down" || torrent.kind === "stalled" || torrent.kind === "check"
    || (Number(torrent.progress) < 100 && (torrent.kind === "paused" || torrent.kind === "queue" || torrent.kind === "meta"));
}

function timeCell(torrent) {
  return showingEta(torrent) ? formatEta(torrent.eta) : formatRatio(torrent.ratio);
}

function speedCell(torrent) {
  if (torrent.downSpeed > 0) return formatSpeed(torrent.downSpeed);
  if (torrent.upSpeed > 0) return "↑ " + formatSpeed(torrent.upSpeed);
  return "";
}

function setHtml(el, html) {
  if (!el || el._html === html) return;
  el._html = html;
  el.innerHTML = html;
}

function toast(message) {
  let el = document.getElementById("toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "toast";
    el.className = "toast";
    document.body.appendChild(el);
  }
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2800);
}

function showBanner(text) {
  const el = document.getElementById("banner");
  el.textContent = text;
  el.classList.remove("hidden");
}

function hideBanner() {
  document.getElementById("banner").classList.add("hidden");
}

function modalOpen() {
  return !!document.querySelector(".modal:not(.hidden)");
}

async function api(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  let data;
  try {
    data = await res.json();
  } catch (_err) {
    data = { ok: false, error: "Ошибка ответа" };
  }
  if (!res.ok) data.ok = false;
  if (!data.error && data.ok === false) data.error = "Ошибка запроса";
  return data;
}

function selectedTorrent() {
  return (state.torrents || []).find((item) => item.gid === selectedGid) || null;
}

function focusFiles() {
  if (!state.focus || state.focus.gid !== selectedGid || !Array.isArray(state.focus.files)) return null;
  return state.focus.files;
}

function visibleTorrents() {
  const needle = query.trim().toLowerCase();
  const list = (state.torrents || []).filter((item) => {
    if (!needle) return true;
    return (item.name || "").toLowerCase().includes(needle)
      || (item.infoHash || "").toLowerCase().includes(needle);
  });
  const direction = sort.dir || 1;
  const key = sort.key || "added";
  return list.slice().sort((a, b) => {
    const left = a[key];
    const right = b[key];
    let cmp;
    if (typeof left === "string" || typeof right === "string") {
      cmp = String(left || "").localeCompare(String(right || ""), "ru");
    } else {
      cmp = (Number(left) || 0) - (Number(right) || 0);
    }
    if (!cmp) cmp = String(a.gid).localeCompare(String(b.gid));
    return cmp * direction;
  });
}

function statusHtml(torrent) {
  const kind = KINDS.has(torrent.kind) ? torrent.kind : "paused";
  const progress = Math.max(0, Math.min(100, Number(torrent.progress) || 0));
  return `<div class="status ${kind}" style="--p:${progress}%" title="${esc(torrent.label)}"><span>${esc(torrent.label)}</span></div>`;
}

function torrentRow(torrent, number) {
  const selected = torrent.gid === selectedGid ? " selected" : "";
  const speedTitle = `Загрузка ${formatSpeed(torrent.downSpeed, true)}, отдача ${formatSpeed(torrent.upSpeed, true)}`;
  const timeTitle = showingEta(torrent) ? "Сколько осталось" : "Рейтинг отдачи";
  return `<tr data-gid="${esc(torrent.gid)}" class="${selected.trim()}">
    <td class="num">${number}</td>
    <td class="name" title="${esc(torrent.name)}">${esc(torrent.name)}</td>
    <td class="right">${formatSize(torrent.total)}</td>
    <td class="status-cell">${statusHtml(torrent)}</td>
    <td class="right" title="${esc(speedTitle)}">${esc(speedCell(torrent))}</td>
    <td class="right" title="${esc(timeTitle)}">${esc(timeCell(torrent))}</td>
    <td class="right">${torrent.seeds || 0} / ${torrent.peers || 0}</td>
    <td class="right" title="${esc(formatFull(torrent.added))}">${esc(formatAgo(torrent.added))}</td>
  </tr>`;
}

function fileRow(file) {
  const classes = [];
  if (file.index === selectedFile) classes.push("selected");
  if (!file.selected) classes.push("skipped");
  const progress = Math.max(0, Math.min(100, Number(file.progress) || 0));
  return `<tr data-index="${file.index}" class="${classes.join(" ")}">
    <td class="name" title="${esc(file.path)}&#10;Двойной щелчок — открыть">${esc(file.path)}</td>
    <td class="right">${formatSize(file.length)}</td>
    <td class="right">${formatSize(file.completed)}</td>
    <td><div class="bar" style="--p:${progress}%"><span>${progress.toFixed(1)} %</span></div></td>
    <td class="right">${file.parts || ""}</td>
    <td>${esc(file.priority || "норма.")}</td>
  </tr>`;
}

function infoHtml(torrent) {
  if (!torrent) return `<p class="muted">Выберите раздачу сверху.</p>`;
  const rows = [
    ["Имя", torrent.name],
    ["Хеш", torrent.infoHash || "ещё нет"],
    ["Состояние", torrent.label],
    ["Размер", formatSize(torrent.total)],
    ["Скачано", formatSize(torrent.done)],
    ["Отдано", formatSize(torrent.uploaded)],
    ["Рейтинг", formatRatio(torrent.ratio)],
    ["Скорость", `↓ ${formatSpeed(torrent.downSpeed, true)}   ↑ ${formatSpeed(torrent.upSpeed, true)}`],
    ["Осталось", Number(torrent.progress) >= 100 ? "—" : formatEta(torrent.eta)],
    ["Сиды / пиры", `${torrent.seeds || 0} / ${torrent.peers || 0}`],
    ["Кусков", torrent.numPieces ? String(torrent.numPieces) : "—"],
    ["Размер куска", torrent.pieceLength ? formatSize(torrent.pieceLength) : "—"],
    ["Папка", torrent.dir || "—"],
    ["Добавлено", torrent.added ? formatFull(torrent.added) : "—"],
    ["Создан", torrent.created ? formatFull(torrent.created) : "—"],
    ["Комментарий", torrent.comment || "—"],
  ];
  return `<dl class="info">${rows.map(([key, value]) => `<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join("")}</dl>`;
}

function renderFiles() {
  const body = document.getElementById("file-body");
  const files = focusFiles();
  if (!selectedGid) {
    setHtml(body, `<tr class="empty-row"><td colspan="6">Выберите раздачу сверху</td></tr>`);
    return;
  }
  if (!files) {
    setHtml(body, `<tr class="empty-row"><td colspan="6">Загрузка списка файлов…</td></tr>`);
    return;
  }
  if (!files.length) {
    const torrent = selectedTorrent();
    const message = torrent && torrent.kind === "meta" ? "Метаданные ещё не получены" : "В раздаче нет файлов";
    setHtml(body, `<tr class="empty-row"><td colspan="6">${message}</td></tr>`);
    return;
  }
  if (selectedFile != null && !files.some((file) => file.index === selectedFile)) selectedFile = null;
  setHtml(body, files.map(fileRow).join(""));
}

function renderPeers() {
  const body = document.getElementById("peer-body");
  if (tab !== "peers") return;
  const known = state.focus && state.focus.gid === selectedGid && Array.isArray(state.focus.peers);
  if (!known) {
    setHtml(body, `<tr class="empty-row"><td colspan="5">Загрузка…</td></tr>`);
    return;
  }
  const peers = state.focus.peers;
  if (!peers.length) {
    setHtml(body, `<tr class="empty-row"><td colspan="5">Нет подключённых пиров</td></tr>`);
    return;
  }
  setHtml(body, peers.map((peer) => `<tr>
    <td>${esc(peer.ip)}:${esc(peer.port)}</td>
    <td title="${esc(peer.client)}">${esc(peer.client || "—")}</td>
    <td class="right">${peer.down ? formatSpeed(peer.down) : ""}</td>
    <td class="right">${peer.up ? formatSpeed(peer.up) : ""}</td>
    <td>${peer.seeder ? "да" : ""}</td>
  </tr>`).join(""));
}

function renderTrackers(torrent) {
  const body = document.getElementById("tracker-body");
  if (!torrent) {
    setHtml(body, `<tr class="empty-row"><td>Выберите раздачу сверху</td></tr>`);
    return;
  }
  const list = torrent.trackers || [];
  if (!list.length) {
    setHtml(body, `<tr class="empty-row"><td>В раздаче нет трекеров. Пиры ищутся через DHT.</td></tr>`);
    return;
  }
  setHtml(body, list.map((url) => `<tr><td title="${esc(url)}">${esc(url)}</td></tr>`).join(""));
}

function updateButtons() {
  const hasTorrent = !!selectedTorrent();
  const files = focusFiles() || [];
  const hasFile = hasTorrent && selectedFile != null && files.some((file) => file.index === selectedFile);
  document.getElementById("btn-pause").disabled = !hasTorrent;
  document.getElementById("btn-resume").disabled = !hasTorrent;
  document.getElementById("btn-force").disabled = !hasTorrent;
  document.getElementById("btn-remove").disabled = !hasTorrent;
  document.getElementById("btn-open").disabled = !hasFile;
  document.getElementById("btn-folder").disabled = !hasTorrent;
  document.getElementById("btn-link").disabled = !hasTorrent;
}

function render() {
  const torrentsPane = document.getElementById("torrents");
  const tabbody = document.querySelector(".tabbody");
  const scrollTop = torrentsPane.scrollTop;
  const filesScroll = tabbody.scrollTop;
  const list = visibleTorrents();
  const all = state.torrents || [];
  let html;
  if (!list.length) {
    let message = "Загрузка…";
    if (loaded) message = all.length ? "Ничего не найдено" : "Нет раздач. Добавьте торрент-файл или magnet-ссылку.";
    html = `<tr class="empty-row"><td colspan="8">${esc(message)}</td></tr>`;
  } else {
    html = list.map((torrent, index) => torrentRow(torrent, index + 1)).join("");
  }
  setHtml(document.getElementById("torrent-body"), html);
  renderFiles();
  const torrent = selectedTorrent();
  setHtml(document.getElementById("info-body"), infoHtml(torrent));
  renderPeers();
  renderTrackers(torrent);
  document.querySelectorAll("#torrent-table th[data-key]").forEach((th) => {
    const active = th.dataset.key === sort.key;
    th.classList.toggle("sorted", active);
    th.classList.toggle("asc", active && sort.dir === 1);
    th.classList.toggle("desc", active && sort.dir === -1);
  });
  document.querySelectorAll(".tab").forEach((button) => {
    button.classList.toggle("active", button.dataset.tab === tab);
  });
  document.querySelectorAll(".tabpane").forEach((pane) => {
    pane.classList.toggle("hidden", pane.id !== "tab-" + tab);
  });
  const files = focusFiles();
  document.querySelector('[data-tab="files"]').textContent = files ? `Файлы (${files.length})` : "Файлы";
  const peersKnown = state.focus && state.focus.gid === selectedGid && Array.isArray(state.focus.peers);
  document.querySelector('[data-tab="peers"]').textContent = peersKnown ? `Пиры (${state.focus.peers.length})` : "Пиры";
  updateButtons();
  const global = state.global || {};
  document.getElementById("st-speed").textContent = `↓ ${formatSpeed(global.down, true)}    ↑ ${formatSpeed(global.up, true)}`;
  const pathEl = document.getElementById("st-path");
  pathEl.textContent = state.downloadPath || "";
  pathEl.title = state.downloadPath ? "Открыть папку загрузок\n" + state.downloadPath : "";
  document.getElementById("st-count").textContent = `Раздач: ${all.length}`;
  torrentsPane.scrollTop = scrollTop;
  tabbody.scrollTop = filesScroll;
}

function reconcileSelection() {
  const list = state.torrents || [];
  if (selectedGid && !list.some((item) => item.gid === selectedGid)) {
    selectedGid = null;
    selectedFile = null;
  }
  if (!selectedGid && list.length && !query.trim()) {
    const saved = localStorage.getItem("mt-gid");
    selectedGid = saved && list.some((item) => item.gid === saved) ? saved : list[0].gid;
  }
  if (selectedGid) localStorage.setItem("mt-gid", selectedGid);
}

let autoGid = "";

function applyState(data) {
  state = data;
  loaded = true;
  if (data.focusRequest && data.focusRequest !== autoGid && (data.torrents || []).some((item) => item.gid === data.focusRequest)) {
    autoGid = data.focusRequest;
    selectedGid = data.focusRequest;
    selectedFile = null;
    const search = document.getElementById("search");
    if (search) {
      search.value = "";
      query = "";
    }
    localStorage.setItem("mt-gid", selectedGid);
  }
  reconcileSelection();
  render();
  if (autoGid && selectedGid === autoGid) {
    document.querySelector("#torrent-body tr.selected")?.scrollIntoView({ block: "nearest" });
  }
  if (selectedGid && (!data.focus || data.focus.gid !== selectedGid)) {
    if (focusFetchedFor !== selectedGid) {
      focusFetchedFor = selectedGid;
      setTimeout(poll, 0);
    }
  }
}

async function poll() {
  if (polling || dead) return;
  polling = true;
  try {
    const params = new URLSearchParams();
    if (selectedGid) params.set("gid", selectedGid);
    if (tab === "peers") params.set("peers", "1");
    const res = await fetch("/api/state?" + params.toString());
    let data;
    try {
      data = await res.json();
    } catch (_err) {
      showBanner("Повреждён ответ программы");
      return;
    }
    if (!res.ok || data.ok === false) {
      showBanner(data.error || "Движок недоступен");
      return;
    }
    hideBanner();
    applyState(data);
  } catch (_err) {
    if (!dead) showBanner("Нет связи с mTorrent. Если окно консоли закрыто, запустите start.bat ещё раз.");
  } finally {
    polling = false;
  }
}

function closeMenu() {
  document.getElementById("menu").classList.add("hidden");
}

function showMenu(x, y, items) {
  const menu = document.getElementById("menu");
  menu.innerHTML = items.map((item) => item === "-"
    ? "<hr>"
    : `<button type="button" data-act="${item.id}">${item.label}</button>`).join("");
  menu.classList.remove("hidden");
  const width = menu.offsetWidth;
  const height = menu.offsetHeight;
  menu.style.left = Math.max(4, Math.min(x, window.innerWidth - width - 4)) + "px";
  menu.style.top = Math.max(4, Math.min(y, window.innerHeight - height - 4)) + "px";
  menu.onclick = (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const item = items.find((entry) => entry && entry.id === button.dataset.act);
    closeMenu();
    if (item) item.run();
  };
}

function closePartial(value) {
  document.getElementById("dlg-partial").classList.add("hidden");
  if (!partialResolver) return;
  const resolve = partialResolver;
  partialResolver = null;
  resolve(value);
}

function askPartial(file) {
  document.getElementById("partial-text").textContent =
    `«${file.path}» скачан на ${Number(file.progress).toFixed(1)}%. Открыть всё равно?`;
  document.getElementById("dlg-partial").classList.remove("hidden");
  return new Promise((resolve) => { partialResolver = resolve; });
}

async function openSelectedFile() {
  const file = (focusFiles() || []).find((item) => item.index === selectedFile);
  if (!file) {
    toast("Сначала выберите файл внизу");
    return;
  }
  if (Number(file.progress) < 99.9) {
    const ok = await askPartial(file);
    if (!ok) return;
  }
  const res = await api("/api/open", { gid: selectedGid, index: file.index });
  if (!res.ok) toast(res.error || "Не удалось открыть");
}

async function pauseSelected() {
  if (!selectedGid) return;
  const res = await api("/api/pause", { gid: selectedGid });
  if (!res.ok) toast(res.error || "Не удалось поставить на паузу");
  poll();
}

async function forceSelected() {
  if (!selectedGid) return;
  const res = await api("/api/force", { gid: selectedGid });
  if (!res.ok) {
    toast(res.error || "Не удалось запустить принудительно");
    return;
  }
  poll();
}

async function resumeSelected() {
  if (!selectedGid) return;
  const res = await api("/api/resume", { gid: selectedGid });
  if (!res.ok) {
    toast(res.error || "Не удалось продолжить");
    return;
  }
  if (res.gid) {
    selectedGid = res.gid;
    localStorage.setItem("mt-gid", res.gid);
    focusFetchedFor = null;
  }
  poll();
}

function askRemove(withFiles) {
  const torrent = selectedTorrent();
  if (!torrent) return;
  document.getElementById("delete-text").textContent = `Удалить «${torrent.name}» из списка?`;
  document.getElementById("delete-files").checked = !!withFiles;
  document.getElementById("dlg-delete").classList.remove("hidden");
}

async function showFolder() {
  if (!selectedGid) return;
  const res = selectedFile != null
    ? await api("/api/reveal", { gid: selectedGid, index: selectedFile })
    : await api("/api/folder", { gid: selectedGid });
  if (!res.ok) toast(res.error || "Не удалось открыть папку");
}

async function copyLink() {
  const torrent = selectedTorrent();
  if (!torrent || !torrent.magnet) {
    toast("Ссылка ещё не готова");
    return;
  }
  try {
    await navigator.clipboard.writeText(torrent.magnet);
  } catch (_err) {
    const area = document.createElement("textarea");
    area.value = torrent.magnet;
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast("Ссылка скопирована");
}

function rememberAdded(gid) {
  if (!gid) return;
  selectedGid = gid;
  selectedFile = null;
  localStorage.setItem("mt-gid", gid);
  focusFetchedFor = null;
}

async function addMagnet(text) {
  const magnet = (text || "").trim();
  if (!magnet.startsWith("magnet:?") || !/btih:/i.test(magnet)) {
    toast("Нужна magnet-ссылка с хешем btih");
    return;
  }
  const res = await api("/api/add-magnet", { magnet });
  if (!res.ok) {
    toast(res.error || "Не удалось добавить");
    return;
  }
  if (res.duplicate) toast("Раздача уже в списке");
  rememberAdded(res.gid);
  document.getElementById("dlg-magnet").classList.add("hidden");
  document.getElementById("magnet-text").value = "";
  poll();
}

async function addTorrentFile(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  const res = await api("/api/add-torrent", { name: file.name, data: btoa(binary) });
  if (!res.ok) {
    toast((file.name ? file.name + ": " : "") + (res.error || "Не удалось добавить"));
    return;
  }
  if (res.duplicate) toast("Раздача уже в списке");
  rememberAdded(res.gid);
  poll();
}

async function addTorrentFiles(files) {
  for (const file of files) {
    if (!file.name.toLowerCase().endsWith(".torrent")) {
      toast("Нужен файл .torrent: " + file.name);
      continue;
    }
    await addTorrentFile(file);
  }
}

function openSettings() {
  document.getElementById("set-path").value = state.downloadPath || "";
  document.getElementById("set-down").value = state.limits ? state.limits.down : 0;
  document.getElementById("set-up").value = state.limits ? state.limits.up : 0;
  document.getElementById("set-engine").textContent = state.engine
    ? `Загрузки выполняет aria2 ${state.engine}. Рекламы и поиска по каталогам здесь нет.`
    : "Рекламы и поиска по каталогам здесь нет.";
  document.getElementById("dlg-settings").classList.remove("hidden");
  document.getElementById("set-path").focus();
}

function init() {
  const savedSplit = localStorage.getItem("mt-split");
  if (savedSplit) document.getElementById("torrents").style.flex = savedSplit;

  document.getElementById("file-input").addEventListener("change", (event) => {
    const files = [...event.target.files];
    event.target.value = "";
    addTorrentFiles(files);
  });
  document.getElementById("btn-add-file").addEventListener("click", () => document.getElementById("file-input").click());
  document.getElementById("btn-add-magnet").addEventListener("click", () => {
    document.getElementById("dlg-magnet").classList.remove("hidden");
    const area = document.getElementById("magnet-text");
    area.focus();
    area.select();
  });
  document.getElementById("form-magnet").addEventListener("submit", (event) => {
    event.preventDefault();
    addMagnet(document.getElementById("magnet-text").value);
  });
  document.getElementById("magnet-cancel").addEventListener("click", () => {
    document.getElementById("dlg-magnet").classList.add("hidden");
  });
  document.getElementById("btn-pause").addEventListener("click", pauseSelected);
  document.getElementById("btn-resume").addEventListener("click", resumeSelected);
  document.getElementById("btn-force").addEventListener("click", forceSelected);
  document.getElementById("btn-remove").addEventListener("click", () => askRemove(false));
  document.getElementById("btn-open").addEventListener("click", openSelectedFile);
  document.getElementById("btn-folder").addEventListener("click", showFolder);
  document.getElementById("btn-link").addEventListener("click", copyLink);
  document.getElementById("btn-settings").addEventListener("click", openSettings);
  document.getElementById("btn-quit").addEventListener("click", async () => {
    if (!window.confirm("Остановить mTorrent? Активные загрузки встанут на паузу и продолжатся при следующем запуске.")) return;
    dead = true;
    await api("/api/shutdown");
    showBanner("mTorrent останавливается. Это окно можно закрыть.");
    setTimeout(() => window.close(), 300);
  });

  document.getElementById("search").addEventListener("input", (event) => {
    query = event.target.value;
    render();
  });

  document.querySelector("#torrent-table thead").addEventListener("click", (event) => {
    const th = event.target.closest("th[data-key]");
    if (!th) return;
    if (sort.key === th.dataset.key) sort.dir = -sort.dir;
    else sort = { key: th.dataset.key, dir: th.dataset.key === "name" ? 1 : -1 };
    localStorage.setItem("mt-sort", JSON.stringify(sort));
    render();
  });

  document.querySelector(".tabs").addEventListener("click", (event) => {
    const button = event.target.closest(".tab");
    if (!button) return;
    tab = button.dataset.tab;
    render();
    if (tab === "peers") poll();
  });

  document.getElementById("torrent-body").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-gid]");
    if (!row) return;
    if (selectedGid !== row.dataset.gid) {
      selectedGid = row.dataset.gid;
      selectedFile = null;
      localStorage.setItem("mt-gid", selectedGid);
    }
    render();
    poll();
  });

  document.getElementById("torrent-body").addEventListener("contextmenu", (event) => {
    const row = event.target.closest("tr[data-gid]");
    if (!row) return;
    event.preventDefault();
    selectedGid = row.dataset.gid;
    selectedFile = null;
    localStorage.setItem("mt-gid", selectedGid);
    render();
    showMenu(event.clientX, event.clientY, [
      { id: "force", label: "Запустить принудительно", run: forceSelected },
      { id: "pause", label: "Пауза", run: pauseSelected },
      { id: "resume", label: "Продолжить", run: resumeSelected },
      { id: "folder", label: "Открыть папку", run: showFolder },
      { id: "link", label: "Копировать ссылку", run: copyLink },
      "-",
      { id: "remove", label: "Удалить из списка", run: () => askRemove(false) },
      { id: "remove-files", label: "Удалить вместе с файлами", run: () => askRemove(true) },
    ]);
  });

  function selectFileRow(index) {
    selectedFile = index;
    document.querySelectorAll("#file-body tr[data-index]").forEach((row) => {
      row.classList.toggle("selected", Number(row.dataset.index) === index);
    });
    updateButtons();
  }

  document.getElementById("file-body").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-index]");
    if (!row) return;
    selectFileRow(Number(row.dataset.index));
  });
  document.getElementById("file-body").addEventListener("dblclick", (event) => {
    const row = event.target.closest("tr[data-index]");
    if (!row) return;
    selectFileRow(Number(row.dataset.index));
    openSelectedFile();
  });
  document.getElementById("file-body").addEventListener("contextmenu", (event) => {
    const row = event.target.closest("tr[data-index]");
    if (!row) return;
    event.preventDefault();
    selectFileRow(Number(row.dataset.index));
    showMenu(event.clientX, event.clientY, [
      { id: "open", label: "Открыть", run: openSelectedFile },
      { id: "reveal", label: "Показать в папке", run: showFolder },
    ]);
  });

  document.getElementById("form-delete").addEventListener("submit", async (event) => {
    event.preventDefault();
    const torrent = selectedTorrent();
    if (!torrent) return;
    const res = await api("/api/remove", {
      gid: torrent.gid,
      deleteFiles: document.getElementById("delete-files").checked,
    });
    document.getElementById("dlg-delete").classList.add("hidden");
    if (!res.ok) {
      toast(res.error || "Не удалось удалить");
      return;
    }
    selectedFile = null;
    poll();
  });
  document.getElementById("delete-cancel").addEventListener("click", () => {
    document.getElementById("dlg-delete").classList.add("hidden");
  });
  document.getElementById("form-partial").addEventListener("submit", (event) => {
    event.preventDefault();
    closePartial(true);
  });
  document.getElementById("partial-cancel").addEventListener("click", () => closePartial(false));
  document.getElementById("form-settings").addEventListener("submit", async (event) => {
    event.preventDefault();
    const res = await api("/api/settings", {
      downloadPath: document.getElementById("set-path").value.trim(),
      downLimitKB: Number(document.getElementById("set-down").value || 0),
      upLimitKB: Number(document.getElementById("set-up").value || 0),
    });
    if (!res.ok) {
      toast(res.error || "Не удалось сохранить");
      return;
    }
    document.getElementById("dlg-settings").classList.add("hidden");
    toast("Настройки сохранены");
    poll();
  });
  document.getElementById("set-cancel").addEventListener("click", () => {
    document.getElementById("dlg-settings").classList.add("hidden");
  });
  document.getElementById("set-browse").addEventListener("click", async () => {
    toast("Открываю выбор папки…");
    const res = await api("/api/browse");
    if (!res.ok) {
      toast(res.error || "Не удалось открыть выбор");
      return;
    }
    if (res.path) document.getElementById("set-path").value = res.path;
  });
  document.getElementById("st-path").addEventListener("click", async () => {
    const res = await api("/api/open-root");
    if (!res.ok) toast(res.error || "Не удалось открыть папку");
  });

  document.querySelectorAll(".modal").forEach((modal) => {
    modal.addEventListener("click", (event) => {
      if (event.target !== modal) return;
      modal.classList.add("hidden");
      if (modal.id === "dlg-partial") closePartial(false);
    });
  });

  window.addEventListener("click", (event) => {
    if (!event.target.closest("#menu")) closeMenu();
  });
  document.getElementById("torrents").addEventListener("scroll", closeMenu);
  document.querySelector(".tabbody").addEventListener("scroll", closeMenu);

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeMenu();
      if (modalOpen()) {
        document.querySelectorAll(".modal").forEach((modal) => modal.classList.add("hidden"));
        closePartial(false);
      } else if (document.activeElement === document.getElementById("search") && query) {
        document.getElementById("search").value = "";
        query = "";
        render();
      }
      return;
    }
    if (event.target.matches("input, textarea") || modalOpen()) return;
    if (event.key === "Delete") {
      event.preventDefault();
      askRemove(false);
    } else if (event.key === "Enter") {
      event.preventDefault();
      openSelectedFile();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const list = visibleTorrents();
      if (!list.length) return;
      event.preventDefault();
      let index = list.findIndex((item) => item.gid === selectedGid);
      if (event.key === "ArrowDown") index = Math.min(list.length - 1, Math.max(0, index) + (index < 0 ? 0 : 1));
      else index = Math.max(0, index < 0 ? 0 : index - 1);
      if (list[index] && list[index].gid !== selectedGid) {
        selectedGid = list[index].gid;
        selectedFile = null;
        localStorage.setItem("mt-gid", selectedGid);
        render();
        const row = document.querySelector("#torrent-body tr.selected");
        if (row) row.scrollIntoView({ block: "nearest" });
        poll();
      }
    }
  });

  document.addEventListener("paste", (event) => {
    if (event.target.matches("input, textarea")) return;
    const text = event.clipboardData && event.clipboardData.getData("text");
    if (text && text.trim().startsWith("magnet:?")) {
      event.preventDefault();
      addMagnet(text.trim());
    }
  });

  const drop = document.getElementById("drop");
  window.addEventListener("dragenter", (event) => {
    if (!event.dataTransfer) return;
    dragDepth += 1;
    drop.classList.remove("hidden");
  });
  window.addEventListener("dragover", (event) => event.preventDefault());
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) drop.classList.add("hidden");
  });
  window.addEventListener("dragend", () => {
    dragDepth = 0;
    drop.classList.add("hidden");
  });
  window.addEventListener("drop", (event) => {
    event.preventDefault();
    dragDepth = 0;
    drop.classList.add("hidden");
    const files = [...(event.dataTransfer.files || [])];
    const text = event.dataTransfer.getData("text/plain") || "";
    if (files.length) addTorrentFiles(files);
    else if (text.trim().startsWith("magnet:?")) addMagnet(text.trim());
  });

  const resizer = document.getElementById("resizer");
  const topPane = document.getElementById("torrents");
  const split = document.getElementById("split");
  resizer.addEventListener("mousedown", (event) => {
    event.preventDefault();
    const move = (ev) => {
      const rect = split.getBoundingClientRect();
      let height = ev.clientY - rect.top;
      height = Math.max(90, Math.min(rect.height - 120, height));
      topPane.style.flex = `0 0 ${height}px`;
    };
    const up = () => {
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      localStorage.setItem("mt-split", topPane.style.flex);
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
  });

  setInterval(() => { if (!dead) poll(); }, 1000);
  poll();
  render();
}

init();
