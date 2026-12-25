const app = document.querySelector("#app");
const loginView = document.querySelector("#login-view");
const loginForm = document.querySelector("#login-form");
const loginError = document.querySelector("#login-error");
const commandButtons = [...document.querySelectorAll("[data-action]")];
const powerButtons = [...document.querySelectorAll("[data-power]")];
const settingButtons = [...document.querySelectorAll("[data-setting]")];
const resetButtons = [...document.querySelectorAll("[data-reset-part]")];
const remoteStick = document.querySelector("#remote-stick");
const remoteKnob = document.querySelector("#remote-knob");
const volumeInput = document.querySelector("#volume");
const volumeValue = document.querySelector("#volume-value");
const connectionNote = document.querySelector("#connection-note");
const toast = document.querySelector("#toast");
const lifetimes = { mainBrush: 300, sideBrush: 200, filter: 150 };
const vacuumMap = new VacuumMap(document.querySelector("#map-canvas"), handleMapTap, handleZoneDraw);
const historyMap = new VacuumMap(document.querySelector("#history-map-canvas"));
const historyDialog = document.querySelector("#history-dialog");
const scheduleMap = new VacuumMap(
  document.querySelector("#schedule-map-canvas"), handleScheduleMapTap, handleScheduleZoneDraw
);
const scheduleDialog = document.querySelector("#schedule-map-dialog");
const restrictionMap = new VacuumMap(
  document.querySelector("#restriction-map-canvas"), null, handleRestrictionDraw
);
const restrictionDialog = document.querySelector("#restriction-dialog");
const roomNameDialog = document.querySelector("#room-name-dialog");
const geometryMap = new VacuumMap(
  document.querySelector("#room-geometry-canvas"), handleGeometryMapTap, handleGeometryLineDraw
);
const geometryDialog = document.querySelector("#room-geometry-dialog");
const savedMapsDialog = document.querySelector("#saved-maps-dialog");
const themeToggle = document.querySelector("#theme-toggle");
const themedMaps = [vacuumMap, historyMap, scheduleMap, restrictionMap, geometryMap];
let vacuumMap3D;
let map3DEnabled = false;

function syncTheme() {
  const preference = window.vacuumTheme.preference;
  const label = preference[0].toUpperCase() + preference.slice(1);
  const next = { system: "light", light: "dark", dark: "system" }[preference];
  document.querySelector("#theme-label").textContent = label;
  themeToggle.setAttribute("aria-label", `Theme: ${label}. Activate for ${next} theme.`);
  themeToggle.title = `Theme: ${label} · Click for ${next}`;
  themedMaps.forEach(map => map.setTheme(window.vacuumTheme.theme));
  if (vacuumMap3D) vacuumMap3D.setTheme(window.vacuumTheme.theme);
}

themeToggle.addEventListener("click", () => window.vacuumTheme.cycle());
window.addEventListener("vacuumthemechange", syncTheme);
syncTheme();

const appViews = [...document.querySelectorAll("[data-view]")];
const navigationButtons = [...document.querySelectorAll("[data-nav-view]")];
const devicePanels = [...document.querySelectorAll("[data-device-view]")];
const validViews = new Set(appViews.map(view => view.dataset.view));
const validDevicePanels = new Set(devicePanels.map(panel => panel.dataset.deviceView));

function navigate(view, panel) {
  const hash = `#${view}${view === "device" && panel ? `/${panel}` : ""}`;
  if (window.location.hash === hash) renderRoute();
  else window.location.hash = hash;
}

function renderRoute() {
  document.querySelectorAll("dialog[open]").forEach(dialog => dialog.close());
  const [requestedView, requestedPanel] = window.location.hash.slice(1).split("/");
  const view = validViews.has(requestedView) ? requestedView : "clean";
  const panel = validDevicePanels.has(requestedPanel) ? requestedPanel : null;
  appViews.forEach(item => { item.hidden = item.dataset.view !== view; });
  navigationButtons.forEach(button => {
    if (button.dataset.navView === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  document.querySelector("#device-overview").hidden = view !== "device" || Boolean(panel);
  devicePanels.forEach(item => { item.hidden = view !== "device" || item.dataset.deviceView !== panel; });
  if (view === "clean") requestAnimationFrame(() => {
    if (map3DEnabled && vacuumMap3D) vacuumMap3D.start();
    else vacuumMap.fit();
  });
  if (view !== "clean" && vacuumMap3D) vacuumMap3D.stop();
  if (view !== "clean" && remoteSession) toggleRemoteControl();
  window.scrollTo({ top: 0, behavior: "instant" });
}

navigationButtons.forEach(button => {
  button.addEventListener("click", () => navigate(button.dataset.navView));
});
document.querySelectorAll("[data-device-panel]").forEach(button => {
  button.addEventListener("click", () => navigate("device", button.dataset.devicePanel));
});
document.querySelectorAll("[data-device-back]").forEach(button => {
  button.addEventListener("click", () => navigate("device"));
});
document.querySelector("#open-map-options").addEventListener("click", () => navigate("device", "map"));
window.addEventListener("hashchange", renderRoute);

let activeHistory;
let selectedRooms = [];
let selectedZone = null;
let scheduleRooms = [];
let scheduleZone = null;
let scheduleSpot = null;
let scheduleDraftRooms = [];
let scheduleDraftZone = null;
let restrictionDrafts = [];
let restrictionMode = "forbid";
let restrictionSaving = false;
let roomNameSaving = false;
let geometryMode = "split";
let geometryRooms = [];
let geometryLine = null;
let geometrySaving = false;
let savedMapsLoading = false;
let loadedSavedMapsAt = 0;
let cleaningMode = null;
let eventSource;
let toastTimer;
let latestSnapshot;
let commandPending = false;
let quietSaving = false;
let resetPending = null;
let remoteSession;
let remoteOrder = 0;
let remotePosition = null;
let remoteMoveTimer;
let remoteMoveSending = false;
let remotePending = false;
let loadedMapAt;
let mapRequested = false;
let mapLoading = false;
let historyRequested = false;
let historyLoading = false;
let loadedHistoryAt;
let schedulesRequested = false;
let schedulesLoading = false;
let loadedSchedulesAt;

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
  resetRemoteControl();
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

function formatDateTime(date) {
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium", timeStyle: "short", hourCycle: "h23"
  }).format(date);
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
    const resetButton = row.querySelector("[data-reset-part]");
    resetButton.disabled = !latestSnapshot?.online || commandPending || resetPending !== null;
    resetButton.textContent = resetPending === part ? "Resetting…" : "Reset";
    const seconds = number(consumables[part]);
    if (seconds === null) return;
    const consumedHours = Math.max(0, seconds / 3600);
    const remainingHours = Math.max(0, lifetimeHours - consumedHours);
    const percentage = Math.max(0, Math.min(100, Math.round(remainingHours / lifetimeHours * 100)));
    row.querySelector("strong").textContent = `${percentage}%`;
    row.querySelector("progress").value = percentage;
    row.querySelector(".consumable-time").textContent = `${Math.round(remainingHours)} hours remaining`;
    row.classList.toggle("low", percentage <= 15);
  });
}

function hasCleaningTarget() {
  return cleaningMode === "rooms" ? selectedRooms.length > 0 : Boolean(selectedZone);
}

function update3DFollowButton(following) {
  const button = document.querySelector("#map-3d-follow");
  button.setAttribute("aria-pressed", String(following));
  button.textContent = following ? "Following robot" : "Follow robot";
}

function setMap3D(enabled) {
  if (enabled) {
    try {
      if (!vacuumMap3D) {
        vacuumMap3D = new VacuumMap3D(document.querySelector("#map-3d-canvas"), update3DFollowButton);
        vacuumMap3D.setTheme(window.vacuumTheme.theme);
      }
      if (vacuumMap.document) vacuumMap3D.setData(vacuumMap.document);
      else throw new Error("Wait for the robot to send a map first");
      vacuumMap3D.updateStatus(latestSnapshot?.status, latestSnapshot?.track);
    } catch (error) {
      showToast(error.message);
      return;
    }
  }
  map3DEnabled = enabled;
  document.querySelector("#map-view-toggle").textContent = enabled ? "2D view" : "3D view";
  document.querySelector("#map-view-toggle").setAttribute("aria-pressed", String(enabled));
  document.querySelector("#map-view").hidden = enabled || !vacuumMap.document;
  document.querySelector("#map-3d-view").hidden = !enabled;
  if (enabled) {
    vacuumMap3D.start();
    document.querySelector("#map-note").textContent = "3D view · Drag to orbit · Double-click to follow the robot";
  } else {
    if (vacuumMap3D) vacuumMap3D.stop();
    vacuumMap.fit();
  }
  updateRoomControls();
}

function updateRoomControls() {
  const rooms = vacuumMap.getRooms();
  const available = new Set(rooms.map(room => room.id));
  selectedRooms = selectedRooms.filter(id => available.has(id));
  document.querySelector("#room-controls").hidden = rooms.length === 0 || map3DEnabled;
  document.querySelector("#room-selection").hidden = !cleaningMode;
  ["room", "zone", "spot"].forEach(mode => {
    document.querySelector(`#${mode}-select-toggle`).setAttribute(
      "aria-pressed", String(cleaningMode === `${mode}${mode === "room" ? "s" : ""}`)
    );
  });
  const selectingRooms = cleaningMode === "rooms";
  document.querySelector("#room-list").hidden = !selectingRooms;
  document.querySelector("#zone-instructions").hidden = selectingRooms;
  document.querySelector("#selection-title").textContent = selectingRooms
    ? "Cleaning order" : cleaningMode === "zone" ? "Custom zone" : "Spot cleaning";
  document.querySelector("#room-selection-note").textContent = selectingRooms
    ? "Tap rooms on the map or below"
    : "Choose how many times to clean the target";
  document.querySelector("#room-clear").disabled = !hasCleaningTarget();
  const instructions = document.querySelector("#zone-instructions");
  if (cleaningMode === "zone") {
    instructions.textContent = selectedZone
      ? `Zone ready: ${zoneDimensions(selectedZone)}. Drag again to replace it.`
      : "Drag a rectangle over the area you want to clean.";
  } else if (cleaningMode === "spot") {
    instructions.textContent = selectedZone
      ? "1.5 × 1.5 m spot ready. Tap the map to move it."
      : "Tap the map to place a 1.5 × 1.5 m cleaning area.";
  }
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
  cleanButton.textContent = selectingRooms
    ? selectedRooms.length
      ? `Clean ${selectedRooms.length} room${selectedRooms.length === 1 ? "" : "s"}`
      : "Clean selected rooms"
    : cleaningMode === "zone" ? "Clean zone" : "Clean spot";
  cleanButton.disabled = !latestSnapshot?.online || commandPending || !hasCleaningTarget();
  vacuumMap.setRoomSelection(selectedRooms, selectingRooms);
  vacuumMap.setCleaningTarget(cleaningMode, selectedZone);
  const notes = {
    rooms: "Tap rooms in cleaning order · Drag elsewhere to pan",
    zone: "Drag on the map to draw a cleaning zone",
    spot: "Tap a location to place a 1.5 × 1.5 m cleaning spot"
  };
  document.querySelector("#map-note").textContent = map3DEnabled
    ? "3D view · Drag to orbit · Double-click to follow the robot"
    : notes[cleaningMode] || "Choose Rooms, Draw zone, or Spot for targeted cleaning · Drag to pan";
}

function zoneDimensions(zone) {
  return `${(Math.abs(zone[2] - zone[0]) / 1000).toFixed(1)} × ${(Math.abs(zone[3] - zone[1]) / 1000).toFixed(1)} m`;
}

function setCleaningMode(mode) {
  cleaningMode = cleaningMode === mode ? null : mode;
  updateRoomControls();
}

function handleZoneDraw(zone) {
  selectedZone = zone;
  cleaningMode = "zone";
  updateRoomControls();
}

function handleMapTap(roomId, position) {
  if (cleaningMode === "spot") {
    if (!position) return;
    selectedZone = [position[0] - 750, position[1] - 750, position[0] + 750, position[1] + 750];
    updateRoomControls();
    return;
  }
  if (!Number.isInteger(roomId)) return;
  if (cleaningMode !== "rooms") {
    cleaningMode = "rooms";
    selectedRooms = [];
  }
  toggleRoom(roomId);
}

function toggleRoom(roomId) {
  const index = selectedRooms.indexOf(roomId);
  if (index >= 0) selectedRooms.splice(index, 1);
  else selectedRooms.push(roomId);
  cleaningMode = "rooms";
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
    const previous = vacuumMap.document;
    const preserveView = previous && previous.mapId === documentData.mapId
      && previous.cleanId === documentData.cleanId;
    document.querySelector("#map-empty").hidden = true;
    document.querySelector("#map-view").hidden = map3DEnabled;
    document.querySelector("#map-3d-view").hidden = !map3DEnabled;
    vacuumMap.setData(documentData, Boolean(preserveView));
    vacuumMap.updateStatus(latestSnapshot?.status, latestSnapshot?.track);
    if (map3DEnabled && vacuumMap3D) {
      vacuumMap3D.setData(documentData, true);
      vacuumMap3D.updateStatus(latestSnapshot?.status, latestSnapshot?.track);
    }
    loadedMapAt = latestSnapshot?.mapUpdatedAt || Date.now();
    note.textContent = "Tap a room for selective cleaning · Drag to pan";
    updateRoomControls();
    updateScheduleTargetControls();
    document.querySelector("#room-name-controls").hidden = vacuumMap.getRooms().length === 0;
    updateRestrictionControls();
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
    history.forEach(record => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "history-item";
      item.setAttribute("aria-label", `Open cleaning map from ${formatDateTime(new Date(record.startedAt))}`);
      item.addEventListener("click", () => openHistory(record.id, item));
      const details = document.createElement("div");
      const date = document.createElement("time");
      date.dateTime = new Date(record.startedAt).toISOString();
      date.textContent = formatDateTime(new Date(record.startedAt));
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

function updateRoomNameControls() {
  const inputs = [...document.querySelectorAll("#room-name-list input")];
  const invalid = inputs.some(input => !input.value.trim());
  const save = document.querySelector("#room-name-save");
  save.disabled = roomNameSaving || !latestSnapshot?.online || invalid;
  save.textContent = roomNameSaving ? "Saving…" : "Save room names";
  document.querySelector("#room-name-cancel").disabled = roomNameSaving;
  document.querySelector("#room-name-close").disabled = roomNameSaving;
}

function openRoomNameEditor() {
  const rooms = vacuumMap.getRooms();
  if (!rooms.length) return;
  roomNameSaving = false;
  document.querySelector("#room-name-error").textContent = "";
  const list = document.querySelector("#room-name-list");
  list.replaceChildren();
  rooms.forEach(room => {
    const label = document.createElement("label");
    label.className = "room-name-field";
    const title = document.createElement("span");
    title.textContent = `Room ${room.id + 1}`;
    const input = document.createElement("input");
    input.type = "text";
    input.value = room.name;
    input.maxLength = 60;
    input.required = true;
    input.autocomplete = "off";
    input.dataset.roomId = String(room.id);
    input.setAttribute("aria-label", `Name for room ${room.id + 1}`);
    input.addEventListener("input", updateRoomNameControls);
    label.append(title, input);
    list.append(label);
  });
  roomNameDialog.showModal();
  updateRoomNameControls();
}

async function saveRoomNames(event) {
  event.preventDefault();
  if (roomNameSaving) return;
  const rooms = [...document.querySelectorAll("#room-name-list input")].map(input => ({
    id: Number(input.dataset.roomId), name: input.value.trim()
  }));
  roomNameSaving = true;
  document.querySelector("#room-name-error").textContent = "";
  updateRoomNameControls();
  try {
    await api("api/rooms", { method: "POST", body: JSON.stringify({ rooms }) });
    await loadMap();
    roomNameDialog.close();
    showToast("Room names saved");
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else document.querySelector("#room-name-error").textContent = error.message;
  } finally {
    roomNameSaving = false;
    updateRoomNameControls();
  }
}

function setGeometryMode(mode) {
  geometryMode = mode;
  geometryRooms = [];
  geometryLine = null;
  document.querySelector("#room-geometry-error").textContent = "";
  updateGeometryControls();
}

function updateGeometryControls() {
  const splitting = geometryMode === "split";
  ["split", "merge"].forEach(mode => {
    document.querySelector(`#geometry-mode-${mode}`).setAttribute("aria-pressed", String(mode === geometryMode));
  });
  const names = geometryRooms.map(id => geometryMap.getRooms().find(room => room.id === id)?.name || `Room ${id + 1}`);
  document.querySelector("#room-geometry-instructions").textContent = splitting
    ? "Select one room, then drag a line across it. The cut must produce exactly two connected areas."
    : "Select two rooms that share a boundary. The first room’s name and cleaning settings are kept.";
  document.querySelector("#room-geometry-selection").textContent = splitting
    ? `${names.length ? names[0] : "No room selected"}${geometryLine ? " · Cut line ready" : ""}`
    : names.length ? names.join(" + ") : "No rooms selected";
  geometryMap.setRoomSelection(geometryRooms, true);
  geometryMap.setCleaningTarget(splitting ? "line" : null, geometryLine);
  const ready = splitting ? geometryRooms.length === 1 && geometryLine : geometryRooms.length === 2;
  const apply = document.querySelector("#room-geometry-apply");
  apply.textContent = geometrySaving ? "Sending…" : splitting ? "Apply split" : "Apply merge";
  apply.disabled = geometrySaving || !latestSnapshot?.online || !ready;
  document.querySelector("#room-geometry-clear").disabled = geometrySaving;
  document.querySelector("#room-geometry-close").disabled = geometrySaving;
}

function openGeometryEditor() {
  if (!vacuumMap.document) return;
  geometrySaving = false;
  geometryDialog.showModal();
  geometryMap.setData(vacuumMap.document);
  setGeometryMode("split");
  requestAnimationFrame(() => geometryMap.fit());
}

function handleGeometryMapTap(roomId) {
  if (geometrySaving || !Number.isInteger(roomId)) return;
  if (geometryMode === "split") {
    if (geometryRooms[0] !== roomId) geometryLine = null;
    geometryRooms = [roomId];
  } else {
    const index = geometryRooms.indexOf(roomId);
    if (index >= 0) geometryRooms.splice(index, 1);
    else if (geometryRooms.length < 2) geometryRooms.push(roomId);
    else geometryRooms = [geometryRooms[1], roomId];
  }
  updateGeometryControls();
}

function handleGeometryLineDraw(line) {
  if (geometrySaving || geometryMode !== "split" || geometryRooms.length !== 1) return;
  geometryLine = line;
  updateGeometryControls();
}

async function applyRoomGeometry() {
  if (geometrySaving) return;
  geometrySaving = true;
  document.querySelector("#room-geometry-error").textContent = "";
  updateGeometryControls();
  try {
    await api("api/rooms/geometry", {
      method: "POST",
      body: JSON.stringify({ action: geometryMode, roomIds: geometryRooms, line: geometryLine })
    });
    geometryDialog.close();
    await loadMap();
    showToast(geometryMode === "split" ? "Room split sent to the robot" : "Room merge sent to the robot");
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else document.querySelector("#room-geometry-error").textContent = error.message;
  } finally {
    geometrySaving = false;
    updateGeometryControls();
  }
}

async function loadSavedMaps() {
  if (savedMapsLoading) return;
  savedMapsLoading = true;
  document.querySelector("#saved-maps-error").textContent = "";
  try {
    const { maps } = await api("api/maps");
    loadedSavedMapsAt = latestSnapshot?.savedMapsUpdatedAt || 0;
    const list = document.querySelector("#saved-map-list");
    list.replaceChildren();
    document.querySelector("#saved-map-empty").hidden = maps.length > 0;
    maps.forEach(map => {
      const item = document.createElement("article");
      item.className = "saved-map-item";
      const heading = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = map.name;
      const date = document.createElement("span");
      date.textContent = formatDateTime(new Date(map.createdAt));
      heading.append(title, date);
      const actions = document.createElement("div");
      actions.className = "saved-map-actions";
      const addAction = (label, handler, disabled = false) => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        button.disabled = disabled;
        button.addEventListener("click", handler);
        actions.append(button);
      };
      addAction("Restore", () => restoreSavedMap(map), !latestSnapshot?.online);
      addAction("Rename", async () => {
        const name = window.prompt("Saved map name", map.name)?.trim();
        if (!name) return;
        try {
          await api(`api/map?id=${encodeURIComponent(map.id)}`, { method: "PUT", body: JSON.stringify({ name }) });
          await loadSavedMaps();
        } catch (error) { document.querySelector("#saved-maps-error").textContent = error.message; }
      });
      addAction("Export", () => { window.location.href = `api/map/export?id=${encodeURIComponent(map.id)}`; });
      addAction("Delete", async () => {
        if (!window.confirm(`Delete saved map “${map.name}”?`)) return;
        try {
          await api(`api/map?id=${encodeURIComponent(map.id)}`, { method: "DELETE" });
          await loadSavedMaps();
        } catch (error) { document.querySelector("#saved-maps-error").textContent = error.message; }
      });
      item.append(heading, actions);
      list.append(item);
    });
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else document.querySelector("#saved-maps-error").textContent = error.message;
  } finally {
    savedMapsLoading = false;
  }
}

function openSavedMaps() {
  savedMapsDialog.showModal();
  loadSavedMaps();
}

async function saveCurrentMap() {
  const button = document.querySelector("#save-current-map");
  button.disabled = true;
  document.querySelector("#saved-maps-error").textContent = "";
  try {
    await api("api/maps", {
      method: "POST",
      body: JSON.stringify({ name: document.querySelector("#saved-map-name").value.trim() })
    });
    document.querySelector("#saved-map-name").value = "";
    await loadSavedMaps();
    showToast("Current map saved locally");
  } catch (error) {
    document.querySelector("#saved-maps-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function restoreSavedMap(map) {
  if (!window.confirm(`Restore “${map.name}”? The current map will be archived locally first.`)) return;
  document.querySelector("#saved-maps-error").textContent = "";
  try {
    await api("api/map/restore", { method: "POST", body: JSON.stringify({ id: map.id }) });
    savedMapsDialog.close();
    showToast("Map restore sent to the robot");
  } catch (error) {
    document.querySelector("#saved-maps-error").textContent = error.message;
  }
}

async function importBackup(file) {
  if (!file) return;
  document.querySelector("#saved-maps-error").textContent = "";
  try {
    const documentData = JSON.parse(await file.text());
    const result = await api("api/backup", { method: "POST", body: JSON.stringify(documentData) });
    await Promise.all([loadSavedMaps(), loadHistory()]);
    showToast(`Imported ${result.maps} maps and ${result.history} cleaning runs`);
  } catch (error) {
    document.querySelector("#saved-maps-error").textContent = error instanceof SyntaxError
      ? "Choose a valid 360 Local backup JSON file" : error.message;
  }
}

function updateRestrictionControls() {
  const restrictions = vacuumMap.getRestrictions();
  document.querySelector("#restriction-controls").hidden = !vacuumMap.document;
  document.querySelector("#restriction-count").textContent = restrictions.length
    ? `${restrictions.length} active` : "None";
  if (!restrictionDialog.open) return;
  ["forbid", "line"].forEach(mode => {
    document.querySelector(`#restriction-mode-${mode}`).setAttribute(
      "aria-pressed", String(restrictionMode === mode)
    );
  });
  document.querySelector("#restriction-instructions").textContent = restrictionMode === "forbid"
    ? "Drag a rectangle over an area the robot should avoid."
    : "Drag a line where the robot should not cross.";
  restrictionMap.setCleaningTarget(restrictionMode, null);
  restrictionMap.setRestrictions(restrictionDrafts);
  document.querySelector("#restriction-empty").hidden = restrictionDrafts.length > 0;
  const list = document.querySelector("#restriction-list");
  list.replaceChildren();
  restrictionDrafts.forEach((restriction, index) => {
    const item = document.createElement("div");
    item.className = "restriction-item";
    const label = document.createElement("span");
    if (restriction.type === "forbid") {
      label.textContent = `No-go zone ${index + 1} · ${zoneDimensions(restriction.zone)}`;
    } else {
      const length = Math.hypot(
        restriction.points[2] - restriction.points[0], restriction.points[3] - restriction.points[1]
      ) / 1000;
      label.textContent = `Virtual wall ${index + 1} · ${length.toFixed(1)} m`;
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", `Remove ${restriction.type === "forbid" ? "no-go zone" : "virtual wall"} ${index + 1}`);
    remove.disabled = restrictionSaving;
    remove.addEventListener("click", () => {
      restrictionDrafts.splice(index, 1);
      updateRestrictionControls();
    });
    item.append(label, remove);
    list.append(item);
  });
  document.querySelector("#restriction-save").disabled = restrictionSaving || !latestSnapshot?.online;
  document.querySelector("#restriction-save").textContent = restrictionSaving ? "Saving…" : "Save restrictions";
  document.querySelector("#restriction-cancel").disabled = restrictionSaving;
}

function openRestrictionEditor() {
  if (!vacuumMap.document) return;
  restrictionDrafts = vacuumMap.getRestrictions();
  restrictionMode = "forbid";
  restrictionSaving = false;
  document.querySelector("#restriction-error").textContent = "";
  restrictionDialog.showModal();
  restrictionMap.setData(vacuumMap.document);
  restrictionMap.updateStatus(latestSnapshot?.status, []);
  updateRestrictionControls();
}

function handleRestrictionDraw(coordinates) {
  if (restrictionDrafts.length >= 30) {
    document.querySelector("#restriction-error").textContent = "A maximum of 30 restrictions is supported.";
    return;
  }
  restrictionDrafts.push(restrictionMode === "forbid"
    ? { type: "forbid", zone: coordinates }
    : { type: "line", points: coordinates });
  document.querySelector("#restriction-error").textContent = "";
  updateRestrictionControls();
}

async function saveRestrictions() {
  if (restrictionSaving) return;
  restrictionSaving = true;
  document.querySelector("#restriction-error").textContent = "";
  updateRestrictionControls();
  try {
    await api("api/restrictions", {
      method: "POST", body: JSON.stringify({ restrictions: restrictionDrafts })
    });
    restrictionDialog.close();
    showToast("Map restrictions saved");
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else document.querySelector("#restriction-error").textContent = error.message;
  } finally {
    restrictionSaving = false;
    updateRestrictionControls();
  }
}

function updateScheduleTargetControls() {
  const type = document.querySelector("#schedule-target").value;
  const rooms = vacuumMap.getRooms();
  const available = new Set(rooms.map(room => room.id));
  scheduleRooms = scheduleRooms.filter(id => available.has(id));
  document.querySelector("#schedule-target-selection").hidden = type === "all";
  document.querySelector("#schedule-choose").disabled = !vacuumMap.document;
  const titles = { rooms: "Rooms", zone: "Custom zone", spot: "Spot" };
  document.querySelector("#schedule-selection-title").textContent = titles[type] || "Cleaning target";
  let summary = "";
  if (type === "rooms") {
    const names = scheduleRooms.map(id => rooms.find(room => room.id === id)?.name || `Room ${id + 1}`);
    summary = names.length ? names.join(", ") : "No rooms selected";
  } else if (type === "zone") {
    summary = scheduleZone ? `${zoneDimensions(scheduleZone)} selected` : "No zone drawn";
  } else if (type === "spot") {
    summary = scheduleSpot ? "1.5 × 1.5 m spot selected" : "No spot selected";
  }
  document.querySelector("#schedule-selection-summary").textContent = summary;
  document.querySelector("#schedule-choose").textContent = type === "rooms"
    ? "Choose rooms" : type === "zone" ? "Draw zone" : "Place spot";
}

function updateScheduleMapControls() {
  const type = document.querySelector("#schedule-target").value;
  const selectingRooms = type === "rooms";
  const hasSelection = selectingRooms ? scheduleDraftRooms.length > 0 : Boolean(scheduleDraftZone);
  const titles = { rooms: "Select rooms", zone: "Draw a custom zone", spot: "Place a cleaning spot" };
  const instructions = {
    rooms: "Tap rooms in cleaning order. Tap a selected room again to remove it.",
    zone: "Drag a rectangle over the area to clean.",
    spot: "Tap the map to place a 1.5 × 1.5 m cleaning area."
  };
  document.querySelector("#schedule-map-title").textContent = titles[type];
  document.querySelector("#schedule-map-instructions").textContent = instructions[type];
  document.querySelector("#schedule-map-clear").disabled = !hasSelection;
  document.querySelector("#schedule-map-apply").disabled = !hasSelection;
  document.querySelector("#schedule-map-apply").textContent = selectingRooms
    ? `Use ${scheduleDraftRooms.length || ""} room${scheduleDraftRooms.length === 1 ? "" : "s"}`.trim()
    : type === "zone" ? "Use zone" : "Use spot";
  scheduleMap.setCleaningTarget(selectingRooms ? null : type, scheduleDraftZone);
  scheduleMap.setRoomSelection(scheduleDraftRooms, selectingRooms);
  const list = document.querySelector("#schedule-map-room-list");
  list.hidden = !selectingRooms;
  list.replaceChildren();
  if (!selectingRooms) return;
  scheduleMap.getRooms().forEach(room => {
    const order = scheduleDraftRooms.indexOf(room.id);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "room-chip";
    button.classList.toggle("selected", order >= 0);
    button.setAttribute("aria-pressed", String(order >= 0));
    const badge = document.createElement("span");
    badge.textContent = order >= 0 ? String(order + 1) : "";
    const name = document.createElement("span");
    name.textContent = room.name;
    button.append(badge, name);
    button.addEventListener("click", () => {
      handleScheduleMapTap(room.id);
    });
    list.append(button);
  });
}

function openScheduleMap() {
  if (!vacuumMap.document) return;
  const type = document.querySelector("#schedule-target").value;
  scheduleDraftRooms = [...scheduleRooms];
  const selection = type === "spot" ? scheduleSpot : scheduleZone;
  scheduleDraftZone = selection ? [...selection] : null;
  scheduleDialog.showModal();
  scheduleMap.setData(vacuumMap.document);
  scheduleMap.updateStatus(latestSnapshot?.status, []);
  updateScheduleMapControls();
}

function handleScheduleMapTap(roomId, position) {
  const type = document.querySelector("#schedule-target").value;
  if (type === "spot") {
    if (!position) return;
    scheduleDraftZone = [position[0] - 750, position[1] - 750, position[0] + 750, position[1] + 750];
  } else if (type === "rooms" && Number.isInteger(roomId)) {
    const index = scheduleDraftRooms.indexOf(roomId);
    if (index >= 0) scheduleDraftRooms.splice(index, 1);
    else scheduleDraftRooms.push(roomId);
  } else {
    return;
  }
  updateScheduleMapControls();
}

function handleScheduleZoneDraw(zone) {
  if (document.querySelector("#schedule-target").value !== "zone") return;
  scheduleDraftZone = zone;
  updateScheduleMapControls();
}

function applyScheduleMapSelection() {
  const type = document.querySelector("#schedule-target").value;
  if (type === "rooms") scheduleRooms = [...scheduleDraftRooms];
  if (type === "zone" && scheduleDraftZone) scheduleZone = [...scheduleDraftZone];
  if (type === "spot" && scheduleDraftZone) scheduleSpot = [...scheduleDraftZone];
  scheduleDialog.close();
  updateScheduleTargetControls();
}

function scheduleTargetLabel(target) {
  const passes = `${target.repeats || 1} pass${target.repeats === 2 ? "es" : ""}`;
  if (target.type === "all") return `Whole home · ${passes}`;
  if (target.type === "rooms") {
    const available = vacuumMap.getRooms();
    const names = target.roomIds.map(id => available.find(room => room.id === id)?.name || `Room ${id + 1}`);
    return `${names.join(", ")} · ${passes}`;
  }
  const dimensions = target.zones.map(zoneDimensions).join(", ");
  return `${target.zones.length} zone${target.zones.length === 1 ? "" : "s"} (${dimensions}) · ${passes}`;
}

async function loadSchedules() {
  if (schedulesLoading) return;
  schedulesLoading = true;
  schedulesRequested = true;
  try {
    const { schedules, timezone } = await api("api/schedules");
    loadedSchedulesAt = latestSnapshot?.schedulesUpdatedAt || Date.now();
    document.querySelector("#schedule-timezone").textContent = timezone;
    const list = document.querySelector("#schedule-list");
    list.replaceChildren();
    document.querySelector("#schedule-empty").hidden = schedules.length > 0;
    const dayNames = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    schedules.forEach(schedule => {
      const item = document.createElement("article");
      item.className = "schedule-item";
      const details = document.createElement("div");
      const title = document.createElement("h3");
      title.textContent = `${schedule.time} · ${schedule.name || "Cleaning"}`;
      const recurrence = document.createElement("p");
      recurrence.textContent = `${schedule.days.map(day => dayNames[day]).join(", ")} · ${scheduleTargetLabel(schedule.target)}`;
      details.append(title, recurrence);
      if (schedule.lastRunAt) {
        const result = document.createElement("p");
        result.className = "schedule-result";
        const date = formatDateTime(new Date(schedule.lastRunAt));
        result.textContent = `${date}: ${schedule.lastRunStatus}`;
        details.append(result);
      }
      const actions = document.createElement("div");
      actions.className = "schedule-item-actions";
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "schedule-toggle";
      toggle.textContent = schedule.enabled ? "On" : "Off";
      toggle.setAttribute("aria-pressed", String(schedule.enabled));
      toggle.setAttribute("aria-label", `${schedule.enabled ? "Disable" : "Enable"} ${schedule.name || schedule.time} schedule`);
      toggle.addEventListener("click", async () => {
        toggle.disabled = true;
        try {
          await api(`api/schedule?id=${encodeURIComponent(schedule.id)}`, {
            method: "PUT", body: JSON.stringify({ enabled: !schedule.enabled })
          });
          await loadSchedules();
        } catch (error) {
          showToast(error.message);
          toggle.disabled = false;
        }
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "schedule-delete";
      remove.textContent = "Delete";
      remove.addEventListener("click", async () => {
        if (!window.confirm(`Delete the ${schedule.time} cleaning schedule?`)) return;
        remove.disabled = true;
        try {
          await api(`api/schedule?id=${encodeURIComponent(schedule.id)}`, { method: "DELETE" });
          await loadSchedules();
        } catch (error) {
          showToast(error.message);
          remove.disabled = false;
        }
      });
      actions.append(toggle, remove);
      item.append(details, actions);
      list.append(item);
    });
  } catch (error) {
    schedulesRequested = false;
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else document.querySelector("#schedule-error").textContent = error.message;
  } finally {
    schedulesLoading = false;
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
    document.querySelector("#history-dialog-title").textContent = formatDateTime(date);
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
  if (!online && remoteSession) resetRemoteControl();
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
  if (map3DEnabled && vacuumMap3D) vacuumMap3D.updateStatus(status, snapshot.track);
  if (!mapRequested || (snapshot.mapUpdatedAt && snapshot.mapUpdatedAt !== loadedMapAt)) {
    loadMap();
  }
  if (!historyRequested || (snapshot.historyUpdatedAt && snapshot.historyUpdatedAt !== loadedHistoryAt)) {
    loadHistory();
  }
  if (!schedulesRequested || (snapshot.schedulesUpdatedAt && snapshot.schedulesUpdatedAt !== loadedSchedulesAt)) {
    loadSchedules();
  }
  commandButtons.forEach(button => {
    button.disabled = !online || commandPending || Boolean(remoteSession);
  });
  const power = status.workNoisy;
  const knownPower = powerButtons.some(button => button.dataset.power === power);
  document.querySelector("#power-current").textContent = knownPower
    ? `${power[0].toUpperCase()}${power.slice(1)}` : "Not reported";
  powerButtons.forEach(button => {
    button.disabled = !online || commandPending;
    button.setAttribute("aria-pressed", String(button.dataset.power === power));
  });
  const volume = number(status.vol);
  if (volume !== null) {
    volumeInput.value = String(volume);
    volumeValue.textContent = `${volume} / 10`;
  }
  volumeInput.disabled = !online || commandPending;
  const settingFields = {
    led: "led", carpetBoost: "autoBoost", softAlongWall: "soft",
    avoidFallingDown: "avoidFallingDown", batteryProtection: "BPSwitch",
    carpetAutoRecognize: "carpetAutoRecognize", carpetDepthClean: "carpetDepthClean",
    carpetMop: "mopCarpet", hallwayDoubleClean: "hallwaySweepTwoCount",
    kitchenBathroomLast: "kitchenToiletLastSweep", roomMaterial: "roomMaterial"
  };
  settingButtons.forEach(button => {
    const field = settingFields[button.dataset.setting];
    const supported = Object.prototype.hasOwnProperty.call(status, field);
    if (button.closest("[data-preference-row]")) button.closest("[data-preference-row]").hidden = !supported;
    const enabled = Number(status[field]) === 1;
    button.disabled = !online || commandPending || !supported;
    button.textContent = enabled ? "On" : "Off";
    button.setAttribute("aria-pressed", String(enabled));
  });
  const quietForm = document.querySelector("#quiet-hours-form");
  if (snapshot.quietHours && !quietSaving && !quietForm.contains(document.activeElement)) {
    document.querySelector("#quiet-enabled").checked = snapshot.quietHours.enabled;
    document.querySelector("#quiet-start").value = snapshot.quietHours.start;
    document.querySelector("#quiet-end").value = snapshot.quietHours.end;
  }
  document.querySelector("#quiet-save").disabled = !online || quietSaving;
  document.querySelector("#quiet-save").textContent = quietSaving ? "Saving…" : "Save";
  document.querySelector("#room-clean").disabled = !online || commandPending || !hasCleaningTarget();
  if (restrictionDialog.open) {
    document.querySelector("#restriction-save").disabled = restrictionSaving || !online;
  }
  if (roomNameDialog.open) updateRoomNameControls();
  if (geometryDialog.open) updateGeometryControls();
  if (savedMapsDialog.open && snapshot.savedMapsUpdatedAt !== loadedSavedMapsAt) loadSavedMaps();
  updateRemoteControls();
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

document.querySelector("#edit-room-names").addEventListener("click", openRoomNameEditor);
document.querySelector("#room-name-form").addEventListener("submit", saveRoomNames);
document.querySelector("#room-name-close").addEventListener("click", () => roomNameDialog.close());
document.querySelector("#room-name-cancel").addEventListener("click", () => roomNameDialog.close());
roomNameDialog.addEventListener("click", event => {
  if (event.target === roomNameDialog && !roomNameSaving) roomNameDialog.close();
});

document.querySelector("#edit-room-geometry").addEventListener("click", openGeometryEditor);
document.querySelector("#geometry-mode-split").addEventListener("click", () => setGeometryMode("split"));
document.querySelector("#geometry-mode-merge").addEventListener("click", () => setGeometryMode("merge"));
document.querySelector("#room-geometry-clear").addEventListener("click", () => setGeometryMode(geometryMode));
document.querySelector("#room-geometry-apply").addEventListener("click", applyRoomGeometry);
document.querySelector("#room-geometry-close").addEventListener("click", () => geometryDialog.close());
geometryDialog.addEventListener("click", event => {
  if (event.target === geometryDialog && !geometrySaving) geometryDialog.close();
});
document.querySelector("#open-map-library").addEventListener("click", openSavedMaps);
document.querySelector("#saved-maps-close").addEventListener("click", () => savedMapsDialog.close());
document.querySelector("#save-current-map").addEventListener("click", saveCurrentMap);
document.querySelector("#backup-file").addEventListener("change", event => {
  importBackup(event.target.files[0]);
  event.target.value = "";
});
savedMapsDialog.addEventListener("click", event => {
  if (event.target === savedMapsDialog) savedMapsDialog.close();
});

document.querySelector("#edit-restrictions").addEventListener("click", openRestrictionEditor);
document.querySelector("#restriction-close").addEventListener("click", () => restrictionDialog.close());
document.querySelector("#restriction-cancel").addEventListener("click", () => restrictionDialog.close());
document.querySelector("#restriction-save").addEventListener("click", saveRestrictions);
["forbid", "line"].forEach(mode => {
  document.querySelector(`#restriction-mode-${mode}`).addEventListener("click", () => {
    restrictionMode = mode;
    updateRestrictionControls();
  });
});
restrictionDialog.addEventListener("click", event => {
  if (event.target === restrictionDialog && !restrictionSaving) restrictionDialog.close();
});

[
  ["#schedule-hour", 24, 9],
  ["#schedule-minute", 60, 0]
].forEach(([selector, count, selected]) => {
  const input = document.querySelector(selector);
  for (let value = 0; value < count; value++) {
    const option = document.createElement("option");
    option.value = String(value).padStart(2, "0");
    option.textContent = option.value;
    option.selected = value === selected;
    input.append(option);
  }
});
updateScheduleTargetControls();
document.querySelector("#schedule-target").addEventListener("change", updateScheduleTargetControls);
document.querySelector("#schedule-choose").addEventListener("click", openScheduleMap);
document.querySelector("#schedule-map-close").addEventListener("click", () => scheduleDialog.close());
document.querySelector("#schedule-map-clear").addEventListener("click", () => {
  scheduleDraftRooms = [];
  scheduleDraftZone = null;
  updateScheduleMapControls();
});
document.querySelector("#schedule-map-apply").addEventListener("click", applyScheduleMapSelection);
scheduleDialog.addEventListener("click", event => {
  if (event.target === scheduleDialog) scheduleDialog.close();
});

document.querySelector("#map-view-toggle").addEventListener("click", () => setMap3D(!map3DEnabled));
document.querySelector("#map-3d-follow").addEventListener("click", () => {
  if (vacuumMap3D) vacuumMap3D.setFollow(!vacuumMap3D.follow);
});
document.querySelector("#map-3d-reset").addEventListener("click", () => {
  if (vacuumMap3D) vacuumMap3D.resetView();
});
window.addEventListener("resize", () => {
  if (map3DEnabled && vacuumMap3D) vacuumMap3D.requestRender();
});

document.querySelector("#room-select-toggle").addEventListener("click", () => setCleaningMode("rooms"));
document.querySelector("#zone-select-toggle").addEventListener("click", () => setCleaningMode("zone"));
document.querySelector("#spot-select-toggle").addEventListener("click", () => setCleaningMode("spot"));
document.querySelector("#room-clear").addEventListener("click", () => {
  if (cleaningMode === "rooms") selectedRooms = [];
  else selectedZone = null;
  updateRoomControls();
});
document.querySelector("#room-clean").addEventListener("click", async () => {
  if (!hasCleaningTarget()) return;
  const repeats = Number(document.querySelector("#clean-passes").value);
  const roomCount = selectedRooms.length;
  commandPending = true;
  document.querySelector("#room-clean").disabled = true;
  try {
    const rooms = cleaningMode === "rooms";
    await api(rooms ? "api/clean-rooms" : "api/clean-zones", {
      method: "POST",
      body: JSON.stringify(rooms ? { roomIds: selectedRooms, repeats } : { zones: [selectedZone], repeats })
    });
    showToast(rooms
      ? `Cleaning ${roomCount} room${roomCount === 1 ? "" : "s"} requested`
      : `${cleaningMode === "zone" ? "Zone" : "Spot"} cleaning requested`);
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else showToast(error.message);
  } finally {
    commandPending = false;
    if (latestSnapshot) render(latestSnapshot);
    updateRoomControls();
  }
});
const scheduleEditorDialog = document.querySelector("#schedule-editor-dialog");
document.querySelector("#open-schedule-editor").addEventListener("click", () => {
  document.querySelector("#schedule-error").textContent = "";
  scheduleEditorDialog.showModal();
});
document.querySelector("#schedule-editor-close").addEventListener("click", () => scheduleEditorDialog.close());

document.querySelector("#schedule-form").addEventListener("submit", async event => {
  event.preventDefault();
  const targetType = document.querySelector("#schedule-target").value;
  const repeats = Number(document.querySelector("#schedule-repeats").value);
  const target = { type: targetType === "spot" ? "zone" : targetType, repeats };
  if (targetType === "rooms") target.roomIds = [...scheduleRooms];
  if (targetType === "zone") target.zones = scheduleZone ? [scheduleZone] : [];
  if (targetType === "spot") target.zones = scheduleSpot ? [scheduleSpot] : [];
  const days = [...document.querySelectorAll(".schedule-days input:checked")].map(input => Number(input.value));
  const error = document.querySelector("#schedule-error");
  error.textContent = "";
  if (targetType === "rooms" && !target.roomIds.length) {
    error.textContent = "Choose one or more rooms on the map first.";
    return;
  }
  if ((targetType === "zone" || targetType === "spot") && !target.zones.length) {
    error.textContent = `Choose a ${targetType} on the map first.`;
    return;
  }
  const submit = document.querySelector("#schedule-add");
  submit.disabled = true;
  try {
    await api("api/schedules", {
      method: "POST",
      body: JSON.stringify({
        name: document.querySelector("#schedule-name").value,
        time: `${document.querySelector("#schedule-hour").value}:${document.querySelector("#schedule-minute").value}`,
        days, target
      })
    });
    document.querySelector("#schedule-name").value = "";
    document.querySelectorAll(".schedule-days input:checked").forEach(input => { input.checked = false; });
    await loadSchedules();
    scheduleEditorDialog.close();
    showToast("Cleaning schedule added");
  } catch (exception) {
    if (exception.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else error.textContent = exception.message;
  } finally {
    submit.disabled = false;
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

function clearRemoteMovement() {
  clearInterval(remoteMoveTimer);
  remoteMoveTimer = undefined;
  remotePosition = null;
  remoteKnob.style.transform = "";
}

function updateRemoteControls() {
  const online = Boolean(latestSnapshot?.online);
  const active = Boolean(remoteSession);
  const toggle = document.querySelector("#remote-toggle");
  toggle.disabled = !online || remotePending || commandPending;
  toggle.textContent = active ? "Stop" : "Start";
  toggle.classList.toggle("active", active);
  toggle.setAttribute("aria-pressed", String(active));
  document.querySelector("#remote-pad").hidden = !active;
  document.body.classList.toggle("driving", active && map3DEnabled);
  document.querySelector("#remote-status").textContent = remotePending
    ? active ? "Stopping remote mode…" : "Starting remote mode…"
    : active ? "Remote mode active" : "Remote mode is off";
}

function resetRemoteControl() {
  clearRemoteMovement();
  remoteSession = undefined;
  remotePending = false;
  if (vacuumMap3D) vacuumMap3D.chase = false;
  updateRemoteControls();
}

function remoteMovementError(error) {
  clearRemoteMovement();
  if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
  else {
    if (error.status === 409) resetRemoteControl();
    else updateRemoteControls();
    showToast(error.message);
  }
}

async function sendRemoteMove() {
  // one move at a time: queued ones would hold back the release in the browser's connection pool
  if (!remoteSession || !remotePosition || remoteMoveSending) return;
  const session = remoteSession;
  remoteMoveSending = true;
  try {
    await api("api/remote", {
      method: "POST",
      signal: AbortSignal.timeout(900),
      body: JSON.stringify({ action: "move", session, ...remotePosition, order: ++remoteOrder })
    });
  } catch (error) {
    if (error.status && session === remoteSession && remotePosition) remoteMovementError(error);
  } finally {
    remoteMoveSending = false;
  }
}

function moveRemote(x, y) {
  if (!remoteSession || remotePending) return;
  const length = Math.hypot(x, y);
  const scale = length > 1 ? 1 / length : 1;
  const travel = (remoteStick.clientWidth - remoteKnob.offsetWidth) / 2;
  remoteKnob.style.transform = `translate(${x * scale * travel}px, ${-y * scale * travel}px)`;
  remotePosition = length < 0.2 ? { x: 0, y: 0 } : { x: x * scale, y: y * scale };
  if (!remoteMoveTimer) {
    remoteMoveTimer = setInterval(sendRemoteMove, 200);
    sendRemoteMove();
  }
}

function releaseRemote() {
  if (!remotePosition) return;
  const session = remoteSession;
  clearRemoteMovement();
  if (!session) return;
  api("api/remote", { method: "POST", body: JSON.stringify({ action: "release", session, order: ++remoteOrder }) })
    .catch(remoteMovementError);
}

async function toggleRemoteControl() {
  if (remotePending) return;
  if (remoteSession) {
    const session = remoteSession;
    remotePending = true;
    clearRemoteMovement();
    updateRemoteControls();
    try {
      await api("api/remote", { method: "POST", body: JSON.stringify({ action: "stop", session }) });
      showToast("Remote control stopped");
    } catch (error) {
      if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
      else showToast(error.message);
    } finally {
      resetRemoteControl();
    }
    return;
  }
  remotePending = true;
  updateRemoteControls();
  try {
    const response = await api("api/remote", { method: "POST", body: JSON.stringify({ action: "start" }) });
    remoteSession = response.session;
    remoteOrder = 0;
    setMap3D(true);
    if (map3DEnabled && vacuumMap3D) {
      vacuumMap3D.chase = true;
      vacuumMap3D.setFollow(true);
    }
    showToast("Remote control active");
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else showToast(error.message);
  } finally {
    remotePending = false;
    updateRemoteControls();
  }
}

document.querySelector("#remote-toggle").addEventListener("click", toggleRemoteControl);
let remotePointer = null;
function dragRemoteStick(event) {
  const bounds = remoteStick.getBoundingClientRect();
  const travel = (bounds.width - remoteKnob.offsetWidth) / 2;
  moveRemote((event.clientX - bounds.left - bounds.width / 2) / travel,
    -(event.clientY - bounds.top - bounds.height / 2) / travel);
}
remoteStick.addEventListener("pointerdown", event => {
  if (remotePointer !== null) return;
  event.preventDefault();
  remotePointer = event.pointerId;
  remoteStick.setPointerCapture(event.pointerId);
  dragRemoteStick(event);
});
remoteStick.addEventListener("pointermove", event => {
  if (event.pointerId === remotePointer) dragRemoteStick(event);
});
["pointerup", "pointercancel", "lostpointercapture"].forEach(type => {
  remoteStick.addEventListener(type, event => {
    if (event.pointerId !== remotePointer) return;
    remotePointer = null;
    releaseRemote();
  });
});
remoteStick.addEventListener("contextmenu", event => event.preventDefault());

const remoteKeys = {
  ArrowUp: [0, 1], KeyW: [0, 1], ArrowDown: [0, -1], KeyS: [0, -1],
  ArrowLeft: [-1, 0], KeyA: [-1, 0], ArrowRight: [1, 0], KeyD: [1, 0]
};
const remoteKeysHeld = new Set();
function driveWithKeys() {
  if (!remoteKeysHeld.size) return releaseRemote();
  const vectors = [...remoteKeysHeld].map(code => remoteKeys[code]);
  moveRemote(vectors.reduce((sum, vector) => sum + vector[0], 0), vectors.reduce((sum, vector) => sum + vector[1], 0));
}
document.addEventListener("keydown", event => {
  if (!remoteSession || !remoteKeys[event.code] || event.metaKey || event.ctrlKey || event.altKey
      || /^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName)) return;
  event.preventDefault();
  if (event.repeat) return;
  remoteKeysHeld.add(event.code);
  driveWithKeys();
});
document.addEventListener("keyup", event => {
  if (remoteKeysHeld.delete(event.code)) driveWithKeys();
});
function dropRemoteInput() {
  remoteKeysHeld.clear();
  remotePointer = null;
  releaseRemote();
}
window.addEventListener("blur", dropRemoteInput);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) dropRemoteInput();
});
window.addEventListener("pagehide", () => {
  if (remoteSession) {
    const body = JSON.stringify({ action: "stop", session: remoteSession });
    navigator.sendBeacon("api/remote", new Blob([body], { type: "application/json" }));
  }
  resetRemoteControl();
});

async function sendDeviceSetting(setting, value) {
  commandPending = true;
  if (latestSnapshot) render(latestSnapshot);
  try {
    await api("api/settings", { method: "POST", body: JSON.stringify({ setting, value }) });
    const names = { led: "Robot LED", carpetBoost: "Carpet boost", softAlongWall: "Gentle wall following" };
    const label = names[setting] || document.querySelector(`[data-setting="${setting}"]`)?.getAttribute("aria-label") || setting;
    showToast(setting === "volume" ? `Voice volume set to ${value}` : `${label} turned ${value ? "on" : "off"}`);
  } catch (error) {
    if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else showToast(error.message);
  } finally {
    commandPending = false;
    if (latestSnapshot) render(latestSnapshot);
  }
}

volumeInput.addEventListener("input", () => {
  volumeValue.textContent = `${volumeInput.value} / 10`;
});
volumeInput.addEventListener("change", () => sendDeviceSetting("volume", Number(volumeInput.value)));
document.querySelector("#quiet-hours-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (quietSaving) return;
  quietSaving = true;
  const error = document.querySelector("#quiet-hours-error");
  error.textContent = "";
  document.querySelector("#quiet-save").disabled = true;
  document.querySelector("#quiet-save").textContent = "Saving…";
  try {
    const result = await api("api/quiet-hours", {
      method: "POST",
      body: JSON.stringify({
        enabled: document.querySelector("#quiet-enabled").checked,
        start: document.querySelector("#quiet-start").value,
        end: document.querySelector("#quiet-end").value
      })
    });
    latestSnapshot.quietHours = result.quietHours;
    showToast("Quiet hours saved");
  } catch (requestError) {
    if (requestError.status === 401) showLogin("Your session has expired. Enter the access token again.");
    else error.textContent = requestError.message;
  } finally {
    quietSaving = false;
    document.querySelector("#quiet-save").disabled = !latestSnapshot?.online;
    document.querySelector("#quiet-save").textContent = "Save";
  }
});

settingButtons.forEach(button => {
  button.addEventListener("click", () => {
    sendDeviceSetting(button.dataset.setting, button.getAttribute("aria-pressed") === "true" ? 0 : 1);
  });
});

resetButtons.forEach(button => {
  button.addEventListener("click", async () => {
    const part = button.dataset.resetPart;
    const name = button.closest(".consumable").querySelector(".consumable-heading > span").textContent;
    if (!window.confirm(`Reset the ${name.toLowerCase()} lifetime? Use this after replacing or cleaning the part.`)) {
      return;
    }
    commandPending = true;
    resetPending = part;
    if (latestSnapshot) render(latestSnapshot);
    try {
      await api("api/consumables/reset", { method: "POST", body: JSON.stringify({ part }) });
      showToast(`${name} reset requested`);
    } catch (error) {
      if (error.status === 401) showLogin("Your session has expired. Enter the access token again.");
      else showToast(error.message);
    } finally {
      commandPending = false;
      resetPending = null;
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
  if (!document.querySelector("#clean-view").hidden && !document.querySelector("#map-view").hidden) vacuumMap.fit();
  if (historyDialog.open) historyMap.fit();
  if (scheduleDialog.open) scheduleMap.fit();
  if (restrictionDialog.open) restrictionMap.fit();
  if (geometryDialog.open) geometryMap.fit();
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
  if (remoteSession) await toggleRemoteControl();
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

renderRoute();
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
