"use strict";

const $ = id => document.getElementById(id);
const enabled = document.body.dataset.evalEnabled === "true";
const origin = {lat: 17.385, lng: 78.4867};
const state = {
  actors: null, order: null, snapshot: null, position: null, moving: false,
  offers: [], busy: false, generation: 0, pinging: false, polling: false,
  stream: null, retry: null, creation: null, timelineRevision: 0,
};
let map, tileLayer, pickupMarker, deliveryMarker, riderMarker, mappedOrder;
const terminal = status => ["DELIVERED", "CANCELLED"].includes(status);
const short = id => id ? id.slice(0, 8) + "…" : "—";
const label = value => value ? value.replaceAll("_", " ") : "—";
const date = value => value ? new Date(value).toLocaleTimeString() : "—";
const coords = (lat, lng) => lat != null && lng != null ? lat.toFixed(5) + ", " + lng.toFixed(5) : "—";
const role = name => state.actors?.[name];
const status = () => state.snapshot?.status ?? state.order?.status;
const payment = () => state.snapshot?.payment_status ?? state.order?.payment_status;
const assigned = () => state.snapshot ? state.snapshot.rider_id : state.order?.assigned_rider_id;
const isOurRider = () => !!role("rider") && assigned() === role("rider").id;
function say(message, type = "success") {
  $("feedback").hidden = false;
  $("feedback").className = "feedback " + type;
  $("feedback").textContent = message;
}
function set(id, value) { $(id).textContent = value; }
function disable(id, disabled) { $(id).disabled = disabled; }
function errorText(data, response) {
  const detail = data?.error;
  const fields = detail?.details;
  return (detail?.message || "Request failed (" + response.status + ").") +
    (fields && Object.keys(fields).length ? " " + JSON.stringify(fields) : "");
}
async function api(path, {actor, method = "GET", body, headers = {}, signal} = {}) {
  const response = await fetch(path, {
    method, signal, cache: "no-store", credentials: "omit",
    headers: {...headers, ...(actor ? {Authorization: "Bearer " + actor.token} : {}),
      ...(body !== undefined ? {"Content-Type": "application/json"} : {})},
    ...(body !== undefined ? {body: JSON.stringify(body)} : {}),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(errorText(data, response));
    error.status = response.status;
    throw error;
  }
  if (!data) throw new Error("API returned an unreadable response.");
  return data;
}
function render() {
  const exists = !!state.order, current = status(), paid = payment() === "PAID", ready = current === "READY";
  const busy = state.busy;
  disable("create-actors", !enabled || busy || (exists && !terminal(current)));
  disable("create-order", !role("customer") || busy || (exists && !terminal(current)));
  disable("pay", busy || !exists || current !== "PLACED" || paid);
  disable("cancel", busy || current !== "PLACED");
  disable("accept-order", busy || current !== "PLACED" || !paid);
  disable("ready", busy || current !== "ACCEPTED");
  disable("pickup", busy || !ready || !isOurRider());
  disable("deliver", busy || current !== "PICKED_UP" || !isOurRider());
  disable("toggle-movement", !role("rider") || busy);
  disable("refresh", !exists || busy);
  disable("ask", !exists || busy);
  set("toggle-movement", state.moving ? "Pause movement" : "Start movement");
  set("restaurant-order", short(state.order?.id));
  set("restaurant-status", label(current));
  set("restaurant-payment", label(payment()));
  set("order-status", label(current));
  set("payment-status", label(payment()));
  set("order-id", exists ? "Order " + state.order.id : "No order selected");
  set("assigned-rider", assigned() || "—");
  set("eta", etaText(state.snapshot?.eta_seconds));
  set("last-update", date(state.snapshot?.last_updated ?? state.order?.updated_at));
  set("tracked-coords", coords(state.snapshot?.latitude, state.snapshot?.longitude));
  renderOffers();
  updateMap();
}
function etaText(seconds) {
  if (seconds == null) return "—";
  if (seconds === 0) return "0 min";
  return seconds < 60 ? Math.ceil(seconds) + " sec" : Math.ceil(seconds / 60) + " min";
}
async function act(action) {
  if (state.busy) return;
  state.busy = true; render();
  try { await action(); }
  catch (error) { say(error.message || "Request failed.", "error"); }
  finally { state.busy = false; render(); }
}
function acceptOrderData(order) {
  if (state.order?.id !== order.id) {
    state.snapshot = null;
  } else if (state.snapshot && Date.parse(order.updated_at) < Date.parse(state.snapshot.order_updated_at)) {
    return; // A status event arrived while the GET was in flight.
  } else if (state.order && Date.parse(order.updated_at) < Date.parse(state.order.updated_at)) {
    return;
  } else if (state.snapshot && Date.parse(order.updated_at) > Date.parse(state.snapshot.order_updated_at)) {
    state.snapshot = null;
  }
  state.order = order;
  render();
}
async function refreshOrder() {
  if (!state.order) return;
  const id = state.order.id, generation = state.generation;
  const data = await api("/api/orders/" + id, {actor: role("customer")});
  if (generation === state.generation && state.order?.id === id) acceptOrderData(data);
}
async function timeline() {
  if (!state.order) return;
  const id = state.order.id, generation = state.generation, revision = ++state.timelineRevision;
  try {
    const result = await api("/api/demo/orders/" + id + "/timeline", {actor: role("customer")});
    if (generation !== state.generation || id !== state.order?.id || revision !== state.timelineRevision) return;
    $("timeline").replaceChildren();
    for (const step of result.history) {
      const li = document.createElement("li"), name = document.createElement("strong"), time = document.createElement("time");
      name.textContent = label(step.to_status); time.dateTime = step.created_at;
      time.textContent = new Date(step.created_at).toLocaleString();
      li.append(name, time); $("timeline").append(li);
    }
    if (!result.history.length) timelineMessage("No recorded transitions.");
  } catch (error) {
    if (generation === state.generation && revision === state.timelineRevision) timelineMessage("Unable to load history: " + error.message);
  }
}
function timelineMessage(message) {
  const item = document.createElement("li"); item.className = "empty"; item.textContent = message;
  $("timeline").replaceChildren(item);
}
function renderOffers() {
  const container = $("offers");
  container.replaceChildren();
  if (!state.actors || !state.offers.length) {
    container.textContent = !state.actors ? "Create actors to begin polling." : "No pending offers.";
    return;
  }
  for (const offer of state.offers) {
    const row = document.createElement("div"), info = document.createElement("span"), button = document.createElement("button");
    row.className = "offer"; info.textContent = "Order " + short(offer.order_id);
    button.textContent = "Accept"; button.className = "primary";
    button.disabled = state.busy || state.order?.id !== offer.order_id;
    button.addEventListener("click", () => act(async () => {
      await api("/api/riders/" + role("rider").id + "/offers/" + offer.offer_id + "/accept",
        {actor: role("rider"), method: "POST"});
      say("Offer accepted by the rider.");
      await refreshOrder(); await pollOffers();
    }));
    row.append(info, button); container.append(row);
  }
}
async function pollOffers() {
  if (!role("rider") || state.polling) return;
  const generation = state.generation;
  state.polling = true;
  try {
    const result = await api("/api/riders/" + role("rider").id + "/offers", {actor: role("rider")});
    if (generation === state.generation) { state.offers = result.offers; renderOffers(); }
  } catch (error) {
    if (generation === state.generation) {
      state.offers = []; set("offers", "Polling failed: " + error.message);
    }
  } finally { if (generation === state.generation) state.polling = false; }
}
async function ping() {
  if (!role("rider") || !state.moving || state.pinging) return;
  const generation = state.generation, rider = role("rider");
  state.pinging = true;
  try {
    const previous = state.position || origin;
    const target = state.order && !terminal(status()) ? (status() === "PICKED_UP" ? state.order.delivery : state.order.pickup) : previous;
    const next = {lat: previous.lat + (target.lat - previous.lat) * 0.20, lng: previous.lng + (target.lng - previous.lng) * 0.20};
    const result = await api("/api/riders/" + rider.id + "/location", {actor: rider, method: "POST", body: next});
    if (generation !== state.generation) return;
    state.position = {lat: result.lat, lng: result.lng};
    set("ping-status", (result.online ? "Online · " : "Offline · ") + date(result.last_seen_ms));
    set("rider-coords", coords(result.lat, result.lng));
  } catch (error) {
    if (generation === state.generation) {
      set("ping-status", "Ping failed: " + error.message);
      if (error.status === 401) { state.moving = false; render(); }
    }
  } finally { if (generation === state.generation) state.pinging = false; }
}
function stopStream() {
  clearTimeout(state.retry); state.retry = null;
  state.stream?.abort(); state.stream = null;
}
function streamLabel(text, live = false) {
  set("stream-status", text); $("stream-status").classList.toggle("live", live);
}
async function connectTracking() {
  stopStream();
  if (!state.order || !role("customer")) return;
  const id = state.order.id, generation = state.generation, controller = new AbortController();
  state.stream = controller; streamLabel("Connecting…");
  let reconnect = true;
  try {
    const response = await fetch("/api/orders/" + id + "/track", {
      headers: {Authorization: "Bearer " + role("customer").token, Accept: "text/event-stream"},
      credentials: "omit", cache: "no-store", signal: controller.signal,
    });
    if (!response.ok) {
      if ([401, 403, 404].includes(response.status)) reconnect = false;
      throw new Error("Tracking returned HTTP " + response.status);
    }
    if (!response.body) throw new Error("Streaming is unavailable in this browser.");
    let buffer = "";
    const reader = response.body.getReader(), decoder = new TextDecoder();
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, {stream: true}); buffer = buffer.replaceAll("\r\n", "\n");
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) !== -1) {
          const frame = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2);
          const event = frame.split("\n").find(line => line.startsWith("event:"))?.slice(6).trim();
          const body = frame.split("\n").filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
          if (!body || generation !== state.generation || state.order?.id !== id || controller.signal.aborted) continue;
          const data = JSON.parse(body);
          if (data.order_id !== id) continue;
          streamLabel("Live", true);
          if (event === "heartbeat") continue;
          if (!data.status || (state.snapshot && Date.parse(data.order_updated_at) < Date.parse(state.snapshot.order_updated_at))
              || Date.parse(data.order_updated_at) < Date.parse(state.order.updated_at)) continue;
          const previous = status();
          state.snapshot = data; render();
          if (previous !== data.status || event === "snapshot") await timeline();
        }
      }
    } finally { reader.releaseLock(); }
    streamLabel("Disconnected");
  } catch (error) {
    if (!controller.signal.aborted) {
      streamLabel(reconnect ? "Reconnecting…" : "Access expired");
      if (!reconnect) say(error.message + ". Create new actors or reload.", "error");
    }
  } finally {
    if (state.stream === controller && !controller.signal.aborted && reconnect) {
      state.retry = setTimeout(connectTracking, 3000);
    }
  }
}
function initMap() {
  if (!window.L) {
    set("map-empty", "Map library unavailable. Live coordinates are shown below.");
    return;
  }
  $("map").replaceChildren();
  map = L.map("map").setView([origin.lat, origin.lng], 13);
  tileLayer = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
    referrerPolicy: "strict-origin-when-cross-origin",
  }).on("tileerror", () => set("map-message", "Map tiles unavailable; API coordinates and ETA remain available."))
    .addTo(map);
  disable("toggle-tiles", false);
  $("toggle-tiles").addEventListener("click", () => {
    if (map.hasLayer(tileLayer)) {
      map.removeLayer(tileLayer);
      set("toggle-tiles", "Show map tiles");
      set("map-message", "Base map hidden. Markers use real backend coordinates; ETA is a distance-based estimate.");
    } else {
      tileLayer.addTo(map);
      set("toggle-tiles", "Hide map tiles");
      set("map-message", "ETA is a backend distance-based estimate, not live traffic.");
    }
  });
}
function updateMap() {
  if (!map || !state.order) return;
  const order = state.order;
  function mark(point, color, title) {
    return L.circleMarker([point.lat, point.lng], {radius: 9, color: "#fff", weight: 3, fillColor: color, fillOpacity: 1})
      .addTo(map).bindTooltip(title);
  }
  if (mappedOrder !== order.id) {
    for (const marker of [pickupMarker, deliveryMarker, riderMarker]) if (marker) marker.remove();
    riderMarker = null;
    pickupMarker = mark(order.pickup, "#d93632", "Restaurant");
    deliveryMarker = mark(order.delivery, "#2366a7", "Delivery");
    map.fitBounds([pickupMarker.getLatLng(), deliveryMarker.getLatLng()], {padding: [40, 40], maxZoom: 16});
    mappedOrder = order.id;
  }
  const lat = state.snapshot?.latitude, lng = state.snapshot?.longitude;
  if (lat != null && lng != null) {
    if (!riderMarker) riderMarker = mark({lat, lng}, "#18774e", "Assigned rider");
    else riderMarker.setLatLng([lat, lng]);
  } else if (riderMarker) { riderMarker.remove(); riderMarker = null; }
}
$("create-actors").addEventListener("click", () => act(async () => {
  const actors = await api("/api/eval/actors", {method: "POST", body: {
    riders: 1, restaurants: 1, customers: 1, near: origin, rider_capacity: 2,
  }});
  stopStream(); state.generation++;
  Object.assign(state, {actors: {customer: actors.customers[0], restaurant: actors.restaurants[0], rider: actors.riders[0]},
    order: null, snapshot: null, position: null, moving: true, offers: [], creation: null, pinging: false, polling: false});
  for (const marker of [pickupMarker, deliveryMarker, riderMarker]) if (marker) marker.remove();
  pickupMarker = deliveryMarker = riderMarker = mappedOrder = null;
  for (const name of ["customer", "restaurant", "rider"]) set(name + "-id", role(name).id);
  set("capacity", role("rider").capacity);
  set("session-info", "Demo session created · tokens expire in 30 minutes");
  $("support-result").hidden = true; timelineMessage("Status history will appear here."); streamLabel("Not connected");
  say("Demo actors created. Place an order to begin.");
  render(); await Promise.all([ping(), pollOffers()]);
}));
$("order-form").addEventListener("submit", event => {
  event.preventDefault();
  act(async () => {
    const body = {restaurant_id: role("restaurant").id, items: [{name: $("item").value, quantity: 1}],
      total: $("total").value, delivery: {lat: Number($("delivery-lat").value), lng: Number($("delivery-lng").value)}};
    const fingerprint = JSON.stringify(body);
    if (state.creation?.fingerprint !== fingerprint) {
      const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
      state.creation = {fingerprint, key};
    }
    const result = await api("/api/orders", {actor: role("customer"), method: "POST", body,
      headers: {"Idempotency-Key": state.creation.key}});
    stopStream(); state.creation = null; state.snapshot = null; state.order = result; $("support-result").hidden = true;
    say("Order created. Simulate payment before restaurant acceptance.");
    render(); await timeline(); connectTracking();
  });
});
$("pay").addEventListener("click", () => act(async () => {
  const result = await api("/api/demo/orders/" + state.order.id + "/pay", {actor: role("customer"), method: "POST"});
  say("Mock payment " + result.status + ".");
  await refreshOrder();
}));
function transition(button, actor, target) {
  $(button).addEventListener("click", () => act(async () => {
    const data = await api("/api/orders/" + state.order.id + "/status",
      {actor: role(actor), method: "POST", body: {status: target}});
    acceptOrderData(data);
    say("Order status updated to " + label(data.status) + ".");
    await timeline(); await pollOffers();
  }));
}
transition("cancel", "customer", "CANCELLED");
transition("accept-order", "restaurant", "ACCEPTED");
transition("ready", "restaurant", "READY");
transition("pickup", "rider", "PICKED_UP");
transition("deliver", "rider", "DELIVERED");
$("toggle-movement").addEventListener("click", () => {
  state.moving = !state.moving; render();
  if (state.moving) ping(); else set("ping-status", "Paused · goes offline after 60s");
});
$("refresh").addEventListener("click", () => act(async () => { await refreshOrder(); await timeline(); }));
$("support-form").addEventListener("submit", event => {
  event.preventDefault();
  act(async () => {
    $("support-result").hidden = true;
    const data = await api("/api/support/ask", {actor: role("customer"), method: "POST",
      body: {order_id: state.order.id, question: $("question").value}});
    set("support-mode", data.mode ? label(data.mode) : "Provider mode unavailable");
    set("support-answer", data.answer); set("support-delay", "Delay: " + label(data.delay_reason));
    $("support-result").hidden = false;
  });
});
api("/health").then(data => {
  set("health", data.status === "ok" ? "● API online" : "API status: " + data.status);
  $("health").classList.toggle("ok", data.status === "ok");
}).catch(() => { set("health", "API unavailable"); $("health").classList.add("bad"); });
setInterval(ping, 5000);
setInterval(pollOffers, 2500);
window.addEventListener("pagehide", stopStream);
initMap(); render();
