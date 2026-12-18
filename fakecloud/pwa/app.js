const app = document.querySelector("#app");
const loginView = document.querySelector("#login-view");
const loginForm = document.querySelector("#login-form");
const loginError = document.querySelector("#login-error");
const commandButtons = [...document.querySelectorAll("[data-action]")];
const powerButtons = [...document.querySelectorAll("[data-power]")];
const connectionNote = document.querySelector("#connection-note");
const toast = document.querySelector("#toast");
const lifetimes = { mainBrush: 300, sideBrush: 200, filter: 150 };
const vacuumMap = new VacuumMap(document.querySelector("#map-canvas"), toggleRoom);
const historyMap = new VacuumMap(document.querySelector("#history-map-canvas"));
const historyDialog = document.querySelector("#history-dialog");
let activeHistory;
let selectedRooms = [];
let roomSelectionMode = false;
let eventSource;
let toastTimer;
let latestSnapshot;
let commandPending = false;
let loadedMapAt;
let mapRequested = false;
let mapLoading = false;
let historyRequested = false;
let historyLoading = false;
let loadedHistoryAt;

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: { "Content-Type": "application/json", ...options.headers }
  });
  let payload = {};
  try {
    payload = await response.json();
  } catch {
    payload = { error: "Unexpected server response" };
  }
  if (!response.ok) {
    const error = new Error(payload.error || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

function showLogin(message = "") {
  closeEvents();
  app.hidden = true;
  loginView.hidden = false;
  loginError.textContent = message;
  document.querySelector("#token").focus();
}

function showApp() {
  loginView.hidden = true;
  app.hidden = false;
  loginError.textContent = "";
  connectEvents();
}

function showToast(message) {
  clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add("visible");
  toastTimer = setTimeout(() => toast.classList.remove("visible"), 2800);
}

function number(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function duration(seconds, compact = false) {
  const value = number(seconds);
  if (value === null) return "—";
  const totalMinutes = Math.max(0, Math.round(value / 60));
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (compact) return hours ? `${hours}h ${minutes}m` : `${minutes}m`;
  return hours ? `${hours} hr ${minutes} min` : `${minutes} min`;
}

function area(value) {
  const parsed = number(value);
  return parsed === null ? "—" : `${parsed.toLocaleString(undefined, { maximumFractionDigits: 1 })} m²`;
}

function stateLabel(snapshot) {
  const status = snapshot.status || {};
  if (!snapshot.online) return "Robot is offline";
  if (!Object.keys(status).length) return "Connected";
  const errors = Array.isArray(status.errorState) ? status.errorState.filter(Boolean) : [];
  if (errors.length) return "Attention needed";
  const mode = status.mode ?? status.workState ?? status.state;
  if (typeof mode === "string" && mode) {
    return mode.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/^./, letter => letter.toUpperCase());
  }
  const modes = {
    0: "Ready",
    1: "Cleaning",
    2: "Paused",
    3: "Returning to dock",
    4: "Charging",
    5: "Charged"
  };
  return modes[mode] || "Ready";
}

function relativeTime(timestamp) {
  const value = number(timestamp);
  if (!value) return "No status received yet";
  const seconds = Math.max(0, Math.round((Date.now() - value) / 1000));
  if (seconds < 10) return "Updated just now";
  if (seconds < 60) return `Updated ${seconds} seconds ago`;
  return `Updated ${Math.floor(seconds / 60)} min ago`;
}

function updateConsumables(consumables) {
  Object.entries(lifetimes).forEach(([part, lifetimeHours]) => {
    const row = document.querySelector(`[data-part="${part}"]`);
    const seconds = number(consumables[part]);
    if (seconds === null) return;
    const remainingHours = Math.max(0, seconds / 3600);
    const percentage = Math.max(0, Math.min(100, Math.round(remainingHours / lifetimeHours * 100)));
    row.querySelector("strong").textContent = `${percentage}%`;
    row.querySelector("progress").value = percentage;
    row.querySelector(".consumable-time").textContent = `${Math.round(remainingHours)} hours remaining`;
    row.classList.toggle("low", percentage <= 15);
  });
}

function updateRoomControls() {
  const rooms = vacuumMap.getRooms();
  const available = new Set(rooms.map(room => room.id));
  selectedRooms = selectedRooms.filter(id => available.has(id));
  document.querySelector("#room-controls").hidden = rooms.length === 0;
  document.querySelector("#room-selection").hidden = !roomSelectionMode;
  const toggle = document.querySelector("#room-select-toggle");
  toggle.textContent = roomSelectionMode ? "Done" : "Select rooms";
  toggle.setAttribute("aria-pressed", String(roomSelectionMode));
  document.querySelector("#room-clear").disabled = selectedRooms.length === 0;
  const roomList = document.querySelector("#room-list");
  roomList.replaceChildren();
  rooms.forEach(room => {
    const order = selectedRooms.indexOf(room.id);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "room-chip";
    button.classList.toggle("selected", order >= 0);
    button.setAttribute("aria-pressed", String(order >= 0));
    button.setAttribute("aria-label", order >= 0
      ? `${room.name}, cleaning position ${order + 1}. Tap to deselect.`
      : `${room.name}. Tap to select.`);
    const badge = document.createElement("span");
    badge.textContent = order >= 0 ? String(order + 1) : "";
    const name = document.createElement("span");
    name.textContent = room.name;
    button.append(badge, name);
    button.addEventListener("click", () => toggleRoom(room.id));
    roomList.append(button);
  });
  const cleanButton = document.querySelector("#room-clean");
  cleanButton.textContent = selectedRooms.length
    ? `Clean ${selectedRooms.length} room${selectedRooms.length === 1 ? "" : "s"}`
    : "Clean selected rooms";
  cleanButton.disabled = !latestSnapshot?.online || commandPending || selectedRooms.length === 0;
  vacuumMap.setRoomSelection(selectedRooms, roomSelectionMode);
  document.querySelector("#map-note").textContent = roomSelectionMode
    ? "Tap rooms in the order you want them cleaned"
    : "Tap a room for selective cleaning · Drag to pan";
}

function toggleRoom(roomId) {
  if (!roomSelectionMode) {
    roomSelectionMode = true;
    selectedRooms = [roomId];
    updateRoomControls();
    return;
  }
  const index = selectedRooms.indexOf(roomId);
  if (index >= 0) selectedRooms.splice(index, 1);
  else selectedRooms.push(roomId);
  updateRoomControls();
}

async function loadMap() {
  if (mapLoading) return;
  mapLoading = true;
  mapRequested = true;
  const note = document.querySelector("#map-note");
  note.textContent = loadedMapAt ? "Checking for a newer map…" : "Requesting map…";
  try {
    const documentData = await api("api/map");
    vacuumMap.setData(documentData);
    document.querySelector("#map-empty").hidden = true;
    document.querySelector("#map-view").hidden = false;
    vacuumMap.fit();
    vacuumMap.updateStatus(latestSnapshot?.status, latestSnapshot?.track);
    loadedMapAt = latestSnapshot?.mapUpdatedAt || Date.now();
    note.textContent = "Tap a room for selective cleaning · Drag to pan";
    updateRoomControls();
  } catch (error) {
    if (error.status === 401) {
      showLogin("Your session has expired. Enter the access token again.");
    } else {
      note.textContent = error.status === 404
        ? "No map received yet. The robot usually sends one shortly after connecting."
        : error.message;
    }
  } finally {
    mapLoading = false;
  }
}

async function loadHistory() {
  if (historyLoading) return;
  historyLoading = true;
  historyRequested = true;
  try {
    const { history } = await api("api/history");
    loadedHistoryAt = latestSnapshot?.historyUpdatedAt || 0;
    document.querySelector("#history-count").textContent = history.length
      ? `${history.length} recorded run${history.length === 1 ? "" : "s"}` : "";
    const list = document.querySelector("#history-list");
    list.replaceChildren();
    document.querySelector("#history-empty").hidden = history.length > 0;
    const formatter = new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium", timeStyle: "short"
    });
    history.forEach(record => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "history-item";
      item.setAttribute("aria-label", `Open cleaning map from ${formatter.format(new Date(record.startedAt))}`);
      item.addEventListener("click", () => openHistory(record.id, item));
      const details = document.createElement("div");
      const date = document.createElement("time");
      date.dateTime = new Date(record.startedAt).toISOString();
      date.textContent = formatter.format(new Date(record.startedAt));
      const mode = document.createElement("span");
      mode.textContent = record.mode === "smart" ? "Smart cleaning" : "Cleaning completed";
      details.append(date, mode);
      const metrics = document.createElement("div");
      metrics.className = "history-metrics";
      const cleanedArea = document.createElement("strong");
      cleanedArea.textContent = area(record.cleanArea);
      const cleanedTime = document.createElement("span");
      cleanedTime.textContent = duration(record.cleanTime, true);
      metrics.append(cleanedArea, cleanedTime);
      item.append(details, metrics);
      list.append(item);
    });
  } catch (error) {
    historyRequested = false;
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
  } finally {
    historyLoading = false;
  }
}

function historyPlaybackDuration(detail) {
  return Math.min(30000, Math.max(10000, (number(detail.cleanTime) || 0) * 10));
}

async function openHistory(recordId, button) {
  button.disabled = true;
  try {
    const detail = await api(`api/history/detail?id=${encodeURIComponent(recordId)}`);
    activeHistory = detail;
    const track = Array.isArray(detail.track) ? detail.track : [];
    const date = new Date(detail.startedAt);
    document.querySelector("#history-dialog-title").textContent = new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium", timeStyle: "short"
    }).format(date);
    document.querySelector("#history-dialog-area").textContent = area(detail.cleanArea);
    document.querySelector("#history-dialog-time").textContent = duration(detail.cleanTime, true);
    historyMap.setData(detail.map);
    historyMap.updateStatus({ pos: track.at(-1) }, []);
    historyMap.updateStatus({ pos: track.at(-1) }, track, historyPlaybackDuration(detail));
    document.querySelector("#history-replay").disabled = track.length < 2;
    historyDialog.showModal();
    historyMap.fit();
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else showToast(error.message);
  } finally {
    button.disabled = false;
  }
}

function render(snapshot) {
  latestSnapshot = snapshot;
  const status = snapshot.status || {};
  const online = Boolean(snapshot.online);
  const battery = number(status.elecReal ?? status.elec);
  document.querySelector("#robot-name").textContent = snapshot.robot?.model || "360 S7";
  const badge = document.querySelector("#online-badge");
  badge.classList.toggle("online", online);
  badge.innerHTML = `<span></span>${online ? "Online" : "Offline"}`;
  document.querySelector("#state-title").textContent = stateLabel(snapshot);
  document.querySelector("#last-updated").textContent = relativeTime(snapshot.updatedAt);
  document.querySelector("#battery").textContent = battery === null ? "—" : `${Math.round(battery)}%`;
  document.querySelector("#clean-time").textContent = duration(status.cleanTime, true);
  document.querySelector("#clean-area").textContent = area(status.cleanArea);
  document.querySelector("#total-area").textContent = area(status.allArea);
  document.querySelector("#total-time").textContent = duration(status.allTime, true);
  updateConsumables(snapshot.consumables || {});
  vacuumMap.updateStatus(status, snapshot.track);
  if (!mapRequested || (snapshot.mapUpdatedAt && snapshot.mapUpdatedAt !== loadedMapAt)) {
    loadMap();
  }
  if (!historyRequested || (snapshot.historyUpdatedAt && snapshot.historyUpdatedAt !== loadedHistoryAt)) {
    loadHistory();
  }
  commandButtons.forEach(button => {
    button.disabled = !online || commandPending;
  });
  const power = status.workNoisy;
  const knownPower = powerButtons.some(button => button.dataset.power === power);
  document.querySelector("#power-current").textContent = knownPower
    ? `${power[0].toUpperCase()}${power.slice(1)}` : "Not reported";
  powerButtons.forEach(button => {
    button.disabled = !online || commandPending;
    button.setAttribute("aria-pressed", String(button.dataset.power === power));
  });
  document.querySelector("#room-clean").disabled = !online || commandPending || selectedRooms.length === 0;
}

async function refresh() {
  try {
    render(await api("api/status"));
  } catch (error) {
    if (error.status === 401 || error.status === 503) {
      showLogin(error.status === 503 ? error.message : "Your session has expired. Enter the access token again.");
    }
  }
}

function closeEvents() {
  if (eventSource) eventSource.close();
  eventSource = undefined;
}

function connectEvents() {
  closeEvents();
  connectionNote.textContent = "Connecting";
  eventSource = new EventSource("api/events");
  eventSource.addEventListener("open", () => {
    connectionNote.textContent = "Live updates";
  });
  eventSource.addEventListener("status", event => {
    render(JSON.parse(event.data));
    connectionNote.textContent = "Live updates";
  });
  eventSource.addEventListener("error", () => {
    connectionNote.textContent = "Reconnecting";
  });
}

document.querySelector("#room-select-toggle").addEventListener("click", () => {
  roomSelectionMode = !roomSelectionMode;
  updateRoomControls();
});
document.querySelector("#room-clear").addEventListener("click", () => {
  selectedRooms = [];
  updateRoomControls();
});
document.querySelector("#room-clean").addEventListener("click", async () => {
  if (!selectedRooms.length) return;
  const roomCount = selectedRooms.length;
  commandPending = true;
  document.querySelector("#room-clean").disabled = true;
  try {
    await api("api/clean-rooms", {
      method: "POST",
      body: JSON.stringify({ roomIds: selectedRooms })
    });
    showToast(`Cleaning ${roomCount} room${roomCount === 1 ? "" : "s"} requested`);
    roomSelectionMode = false;
    selectedRooms = [];
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else showToast(error.message);
  } finally {
    commandPending = false;
    if (latestSnapshot) render(latestSnapshot);
    updateRoomControls();
  }
});
powerButtons.forEach(button => {
  button.addEventListener("click", async () => {
    const mode = button.dataset.power;
    commandPending = true;
    if (latestSnapshot) render(latestSnapshot);
    try {
      await api("api/power", { method: "POST", body: JSON.stringify({ mode }) });
      showToast(`Suction set to ${mode[0].toUpperCase()}${mode.slice(1)}`);
    } catch (error) {
      if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
      else showToast(error.message);
    } finally {
      commandPending = false;
      if (latestSnapshot) render(latestSnapshot);
    }
  });
});

document.querySelector("#history-close").addEventListener("click", () => historyDialog.close());
document.querySelector("#history-replay").addEventListener("click", () => {
  if (!activeHistory) return;
  const track = activeHistory.track || [];
  historyMap.updateStatus({ pos: track.at(-1) }, []);
  requestAnimationFrame(() => historyMap.updateStatus(
    { pos: track.at(-1) }, track, historyPlaybackDuration(activeHistory)
  ));
});
historyDialog.addEventListener("close", () => {
  if (historyMap.trackAnimation?.frame) cancelAnimationFrame(historyMap.trackAnimation.frame);
  historyMap.trackAnimation = null;
});
historyDialog.addEventListener("click", event => {
  if (event.target === historyDialog) historyDialog.close();
});

window.addEventListener("resize", () => {
  if (!document.querySelector("#map-view").hidden) vacuumMap.fit();
  if (historyDialog.open) historyMap.fit();
});

loginForm.addEventListener("submit", async event => {
  event.preventDefault();
  const submit = loginForm.querySelector("button");
  const token = document.querySelector("#token").value;
  submit.disabled = true;
  loginError.textContent = "";
  try {
    await api("api/session", { method: "POST", body: JSON.stringify({ token }) });
    loginForm.reset();
    showApp();
    await refresh();
  } catch (error) {
    loginError.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
});

document.querySelector("#logout").addEventListener("click", async () => {
  try {
    await api("api/session", { method: "DELETE" });
  } finally {
    showLogin();
  }
});

commandButtons.forEach(button => {
  button.addEventListener("click", async () => {
    const action = button.dataset.action;
    const labels = { start: "Cleaning started", pause: "Pause command sent", dock: "Returning to dock", find: "Location sound requested" };
    commandPending = true;
    commandButtons.forEach(item => { item.disabled = true; });
    try {
      await api("api/command", { method: "POST", body: JSON.stringify({ action }) });
      showToast(labels[action]);
    } catch (error) {
      if (error.status === 401) {
        showLogin("Your session has expired. Enter the access token again.");
      } else {
        showToast(error.message);
        if (latestSnapshot) render(latestSnapshot);
      }
    } finally {
      commandPending = false;
      if (latestSnapshot) render(latestSnapshot);
    }
  });
});

setInterval(() => {
  if (latestSnapshot && !app.hidden) {
    document.querySelector("#last-updated").textContent = relativeTime(latestSnapshot.updatedAt);
  }
}, 10000);

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("sw.js"));
}

api("api/session")
  .then(session => {
    if (session.authenticated) {
      showApp();
      refresh();
    } else {
      showLogin();
    }
  })
  .catch(error => showLogin(error.message));
