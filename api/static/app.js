// Any-trip page: real routes (OSRM / OpenStreetMap), simulated traffic,
// and how our router would split a group of drivers making this trip.

const COLORS = ["#2D8CF0", "#F06A1C", "#1FAE6E", "#9B7BFF", "#E8338F"];   // Goober route colours (colour-blind checked)
const SOURCE_TIPS = {
  "side point": "The route server gave fewer routes, so we found this one through a side point",
  "looser rules": "Kept with looser rules: a bit more similar to, or slower than, the others",
  "own search": "Found by our own search on the OpenStreetMap roads",
};
const STRATS = [["predictive", "Predictive (ours)"], ["reactive", "Reactive (ours)"], ["selfish", "Selfish (fastest now)"]];

let map;
let markers = { origin: null, destination: null };
let points = { origin: null, destination: null };   // {lat, lng, label}
let lines = [];
let snapMarks = [];
let triedLayer = null;
let lastData = null;
let lastKey = null;
let requestSeq = 0;   // ignore answers to older requests
let corridorMode = null;   // name of a loaded OSMnx corridor (settings changes re-plan it)

const $ = (id) => document.getElementById(id);
// read a server answer; never fail on a non-JSON error page
async function readJson(res) {
  const text = await res.text();
  try { return JSON.parse(text); }
  catch (e) { return { detail: `Server error ${res.status}: ${text.slice(0, 160)}. Look at the terminal running the website for details.` }; }
}
const fmt = (x, d = 0) => Number(x).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d });
const coordText = (p) => `${p.lat.toFixed(5)}, ${p.lng.toFixed(5)}`;
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function setStatus(msg, isError = false) { $("status").textContent = msg; $("status").className = isError ? "error" : ""; }

function initMap() {
  map = L.map("map", { zoomControl: false }).setView([APP_CONFIG.center.lat, APP_CONFIG.center.lng], APP_CONFIG.zoom);
  L.control.zoom({ position: "topright" }).addTo(map);
  L.tileLayer(APP_CONFIG.tileUrl, { maxZoom: 19, attribution: APP_CONFIG.tileAttribution }).addTo(map);
  map.on("click", (e) => {
    const p = { lat: e.latlng.lat, lng: e.latlng.lng };
    if (points.origin && points.destination) clearAll();
    setPoint(!points.origin ? "origin" : "destination", p);
  });
}

function setPoint(which, p, label) {
  points[which] = { lat: p.lat, lng: p.lng, label: label || coordText(p) };
  $(which).value = points[which].label;
  if (markers[which]) markers[which].remove();
  const icon = L.divIcon({ className: "", iconSize: [28, 28], iconAnchor: [14, 14],
    html: `<span class="pin pin--${which}">${which === "origin" ? "A" : "B"}</span>` });
  markers[which] = L.marker([p.lat, p.lng], { icon })
    .bindTooltip(which === "origin" ? "From" : "To", { permanent: true, direction: "top", offset: [0, -16] })
    .addTo(map);
}

function placeFromInput(which) {
  const text = $(which).value.trim();
  if (points[which] && text === points[which].label) return points[which];
  return text;
}

// ---------------------------------------------------------------- address suggestions
function attachAutocomplete(which) {
  const input = $(which), list = $(`${which}_list`);
  let items = [], active = -1, timer = null, seq = 0;

  const close = () => { list.classList.remove("open"); active = -1; };
  const paint = () => {
    [...list.children].forEach((li, i) => li.classList.toggle("active", i === active));
  };
  const choose = (i) => {
    const it = items[i]; if (!it) return false;
    setPoint(which, it, it.label);
    close();
    map.setView([it.lat, it.lng], Math.max(map.getZoom(), 13));
    if (points.origin && points.destination) plan();
    else $(which === "origin" ? "destination" : "origin").focus();
    return true;
  };
  const show = (results, msg) => {
    items = results; active = results.length ? 0 : -1;
    list.innerHTML = results.length
      ? results.map((r, i) => `<li role="option" data-i="${i}">${esc(r.label)}</li>`).join("")
      : `<li class="msg">${esc(msg || "No matches. Try adding the street type and city.")}</li>`;
    list.classList.add("open"); paint();
  };
  async function search() {
    const q = input.value.trim();
    if (q.length < 3 || (points[which] && q === points[which].label)) { close(); return; }
    const mine = ++seq, c = map.getCenter();
    try {
      const res = await fetch(`/geocode/suggest?q=${encodeURIComponent(q)}&lat=${c.lat}&lng=${c.lng}`);
      const data = await readJson(res);
      if (mine !== seq || document.activeElement !== input) return;   // user moved on
      if (!res.ok) { show([], data.detail || "Address search is not available."); return; }
      show(data.results);
    } catch (e) { if (mine === seq) show([], "Address search is not available."); }
  }
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 300); });
  input.addEventListener("keydown", (e) => {
    const open = list.classList.contains("open") && items.length;
    if (e.key === "ArrowDown" && open) { active = (active + 1) % items.length; paint(); e.preventDefault(); }
    else if (e.key === "ArrowUp" && open) { active = (active - 1 + items.length) % items.length; paint(); e.preventDefault(); }
    else if (e.key === "Escape") close();
    else if (e.key === "Enter") {
      e.preventDefault();
      if (open && choose(Math.max(active, 0))) return;
      plan();
    }
  });
  list.addEventListener("mousedown", (e) => {
    const li = e.target.closest("li[data-i]"); if (!li) return;
    e.preventDefault(); choose(Number(li.dataset.i));
  });
  input.addEventListener("blur", () => { clearTimeout(timer); seq++; setTimeout(close, 150); });
}

function clearRoutes() { if (triedLayer) { triedLayer.remove(); triedLayer = null; } lines.forEach((l) => l.remove()); lines = []; snapMarks.forEach((m) => m.remove()); snapMarks = []; $("warnings").innerHTML = ""; $("routes").innerHTML = ""; $("group_result").innerHTML = ""; $("you").innerHTML = ""; $("traffic_alert").innerHTML = ""; $("note").textContent = ""; }

function clearAll() {
  clearTimeout(morePoll);
  clearRoutes();
  for (const w of ["origin", "destination"]) {
    if (markers[w]) markers[w].remove();
    markers[w] = null; points[w] = null; $(w).value = "";
  }
  lastKey = null;
  setStatus("");
}

let morePoll = null;   // timer: ask again while our own route search runs in the background

async function plan(quiet = false) {
  corridorMode = null;
  clearTimeout(morePoll);
  const origin = placeFromInput("origin"), destination = placeFromInput("destination");
  if (!origin || !destination) { setStatus("Enter both From and To.", true); return; }
  const body = {
    origin, destination, day: $("day").value, depart: $("depart").value,
    epsilon: Number($("epsilon").value),
  };
  if (!$("group_auto").checked && Number($("group").value) > 0) body.group_size = Number($("group").value);
  if ($("s_on").checked) {
    body.surge = { route_index: Number($("s_route").value), extra_vph: Number($("s_vph").value),
                   start: $("s_start").value, duration_min: Number($("s_dur").value) };
  }
  const mySeq = ++requestSeq;
  if (!quiet) {
    $("go").disabled = true;
    setStatus("Finding routes and planning…");
  }
  try {
    const res = await fetch("/trip/plan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await readJson(res);
    if (mySeq !== requestSeq) return;          // a newer request was sent meanwhile
    if (!res.ok) {
      const d = data.detail;
      throw new Error(Array.isArray(d) ? d.map((e) => `${e.loc.at(-1)}: ${e.msg}`).join("; ") : (d || res.statusText));
    }
    const key = JSON.stringify([origin, destination]);
    render(data, key !== lastKey);
    lastKey = key;
    $("status").className = "";
    const rep = data.route_search && data.route_search.report;
    const nTried = rep && rep.attempts ? rep.attempts.length : 0;
    $("status").innerHTML = `${data.routes.length} route(s).${data.routes.length === 1 ? " Only one route: nothing to split." : ""}`
      + (data.route_search && data.route_search.text ? `<span class="search">${esc(data.route_search.text)}</span>` : "")
      + (nTried ? `<label class="check inline search"><input type="checkbox" id="show_tried" ${$("show_tried") && $("show_tried").checked ? "checked" : ""}> Show the routes we tried</label>` : "");
    if ($("show_tried")) $("show_tried").addEventListener("change", drawTried);
    drawTried();
    if (data.route_search && data.route_search.pending) {
      $("status").insertAdjacentHTML("beforeend", `<span class="search more"><span class="spinner"></span>More routes are on the way…</span>`);
      morePoll = setTimeout(() => { if (mySeq === requestSeq) plan(true); }, 2500);
    } else if (quiet) {
      $("status").insertAdjacentHTML("beforeend", `<span class="search more done">✓ All routes found</span>`);
    }
  } catch (err) {
    if (!quiet) setStatus(err.message, true);
  } finally {
    if (mySeq === requestSeq) $("go").disabled = false;
  }
}

async function loadCorridors() {
  try {
    const list = await (await fetch("/corridors")).json();
    $("corridor_name").innerHTML = list.map((c) =>
      `<option value="${c.name}">${esc(c.title)}${c.saved ? "" : " (not downloaded yet)"}</option>`).join("");
  } catch (e) { /* optional feature */ }
}

async function planCorridor() {
  clearTimeout(morePoll);
  const name = $("corridor_name").value;
  const body = { origin: "x", destination: "x", day: $("day").value, depart: $("depart").value,
                 epsilon: Number($("epsilon").value) };
  if (!$("group_auto").checked && Number($("group").value) > 0) body.group_size = Number($("group").value);
  if ($("s_on").checked) {
    body.surge = { route_index: Number($("s_route").value), extra_vph: Number($("s_vph").value),
                   start: $("s_start").value, duration_min: Number($("s_dur").value) };
  }
  $("corridor_go").disabled = true;
  setStatus("Loading the real corridor…");
  try {
    const res = await fetch(`/trip/corridor?name=${encodeURIComponent(name)}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await readJson(res);
    if (!res.ok) throw new Error(data.detail || res.statusText);
    setPoint("origin", { lat: data.routes[0].path[0][0], lng: data.routes[0].path[0][1] }, data.corridor.origin_label);
    const end = data.routes[0].path.at(-1);
    setPoint("destination", { lat: end[0], lng: end[1] }, data.corridor.destination_label);
    lastKey = null;                    // settings changes re-plan the corridor, not a typed trip
    corridorMode = name;
    render(data, true);
    $("status").className = "";
    $("status").innerHTML = `${data.routes.length} route(s) · <b>${esc(data.corridor.title)}</b>` +
      `<span class="search">${esc(data.route_search.text)}</span>`;
  } catch (e) { setStatus(e.message, true); }
  finally { $("corridor_go").disabled = false; }
}

function roadMix(mix) {
  const parts = Object.entries(mix).filter(([, km]) => km >= 0.1).map(([k, km]) => `${fmt(km, 1)} km ${k}`);
  return parts.join(" · ");
}

function drawTried() {
  if (triedLayer) { triedLayer.remove(); triedLayer = null; }
  const box = $("show_tried");
  const rep = lastData && lastData.route_search && lastData.route_search.report;
  if (!box || !box.checked || !rep) return;
  triedLayer = L.layerGroup().addTo(map);
  for (const a of rep.attempts) {
    const label = `${a.kind === "via" ? "Side point" : "No highways"}: ${a.result}${a.minutes ? ` (${a.minutes} min)` : ""}`;
    if (a.path && a.path.length > 1 && a.result !== "kept") {
      L.polyline(a.path, { color: "#8D8AB8", weight: 3, opacity: 0.8, dashArray: "6 6" }).bindTooltip(label, { sticky: true }).addTo(triedLayer);
    }
    if (a.via && a.via.lat != null) {
      L.circleMarker([a.via.lat, a.via.lng], { radius: 5, color: "#8D8AB8", weight: 2, fillColor: "#fff", fillOpacity: 1 })
        .bindTooltip(label).addTo(triedLayer);
    }
  }
}

function render(data, fit) {
  lastData = data;
  clearRoutes();
  const p = data.plan, routes = data.routes;
  const ours = p.strategies.predictive;
  const all = [];

  // surge route options
  const sel = $("s_route"), keep = sel.value;
  sel.innerHTML = routes.map((r) => `<option value="${r.index}">${r.index + 1}</option>`).join("");
  if (Number(keep) < routes.length) sel.value = keep;

  routes.forEach((r, i) => {
    const color = COLORS[i % COLORS.length];
    all.push(...r.path);
    const line = L.polyline(r.path, { color, weight: 5, opacity: 0.6 }).addTo(map);
    if (p.traffic && p.traffic.routes && p.traffic.routes[i].traffic_likely) {
      line.bindTooltip(`Route ${i + 1}: traffic likely${p.traffic.routes[i].jam_at ? " from ~" + p.traffic.routes[i].jam_at : ""}`, { sticky: true });
    } else if (p.traffic && p.traffic.recommended === i) {
      line.bindTooltip(`Route ${i + 1}: ★ highly recommended`, { sticky: true });
    }
    line.on("click", () => select(i));
    lines.push(line);
    const li = document.createElement("li");
    li.style.setProperty("--c", color);
    const tr = p.traffic && p.traffic.routes ? p.traffic.routes[i] : null;
    const isRec = p.traffic && p.traffic.recommended === i;
    if (isRec) li.classList.add("recommended");
    if (tr && tr.traffic_likely) li.classList.add("jammed");
    li.innerHTML = `
      <div class="rtitle"><span class="bullet" style="--c:${color}">${i + 1}</span>
        Route ${i + 1}${r.summary ? " · " + esc(r.summary) : ""}
        ${r.extra ? `<span class="tag" title="${esc(SOURCE_TIPS[r.source] || "")}">${esc(r.source || "extra route")}</span>` : ""}</div>
      ${isRec ? `<div class="badge-rec">★ Highly recommended · avoids traffic</div>` : ""}
      ${tr && tr.traffic_likely ? `<div class="badge-jam">Traffic likely${tr.jam_at ? ` from ~${tr.jam_at}` : ""} · +${fmt(tr.loss_min)} min</div>` : ""}
      <div class="rmeta">${fmt(r.distance_km, 1)} km · no traffic ${fmt(r.free_flow_min)} min<br>
        traffic now: <b>${fmt(r.now_min)} min</b> · when you get there: <b>${fmt(r.at_arrival_min)} min</b><br>
        <span class="muted">${roadMix(r.road_mix_km)}${r.narrowest_capacity_vph ? ` · narrowest part ≈ ${fmt(r.narrowest_capacity_vph)} cars/h` : ""}</span><br>
        Our split: <b>${ours.split[i]}</b> of ${fmt(data.group.size)} drivers
        <span class="muted">(selfish: ${p.strategies.selfish.split[i]})</span></div>
      ${r.maps_url ? `<a class="link" href="${r.maps_url}" target="_blank" rel="noopener">Navigate in Google Maps ↗</a>` : ""}`;
    li.addEventListener("click", (e) => { if (e.target.tagName !== "A") select(i); });
    $("routes").appendChild(li);
  });
  if (fit && all.length) {
    // keep the routes clear of the floating planner panel on wide screens
    const wide = window.matchMedia("(min-width: 761px)").matches;
    const left = wide ? $("panel").offsetWidth + 40 : 30;
    map.fitBounds(all, { paddingTopLeft: [left, 40], paddingBottomRight: [40, 40] });
  }

  // where the trip really starts / ends (OSRM moves points to the nearest road)
  if (data.snapped) {
    for (const [which, label] of [["origin", "Route starts here"], ["destination", "Route ends here"]]) {
      const s = data.snapped[which]; if (!s || s.lat == null) continue;
      const m = L.circleMarker([s.lat, s.lng], { radius: 7, color: "#1F1B4D", weight: 3, fillColor: "#FFC531", fillOpacity: 1 })
        .bindTooltip(`${label}${s.road ? ": " + esc(s.road) : ""}`, { direction: "bottom" }).addTo(map);
      snapMarks.push(m);
    }
  }
  $("warnings").innerHTML = (data.warnings || []).map((w) => `<div class="warn">⚠ ${esc(w)}</div>`).join("");

  // road conditions from the ESP32 sensor (wet / flooding / ice), then the traffic alert
  const rc = data.road_conditions;
  const rcIcon = { wet: "🌧", flooding: "🌊", icy: "❄" }[rc && rc.level] || "⚠";
  const rcHtml = rc && rc.message ? `<div class="alert alert--warn"><div class="alert__title">${rcIcon} Road conditions (live sensor)</div>
      <div class="alert__text">${esc(rc.message)}</div></div>` : "";
  const t = p.traffic;
  $("traffic_alert").innerHTML = rcHtml + (t && t.message ? (t.recommended !== null && t.recommended !== undefined
    ? `<div class="alert alert--rec"><div class="alert__title">⚠ Traffic ahead · take Route ${t.recommended + 1}</div>
         <div class="alert__text">${esc(t.message)}</div>
         ${routes[t.recommended].maps_url ? `<a class="btn btn--light btn--block" href="${routes[t.recommended].maps_url}" target="_blank" rel="noopener">Navigate Route ${t.recommended + 1} (recommended) ↗</a>` : ""}</div>`
    : `<div class="alert alert--warn"><div class="alert__title">⚠ Traffic ahead</div><div class="alert__text">${esc(t.message)}</div></div>`) : "");

  // your route
  const y = p.you, yr = routes[y.route];
  const yc = COLORS[y.route % COLORS.length];
  $("you").innerHTML = `<div class="you"><div class="you__top"><span class="bullet bullet--lg" style="--c:${yc}">${y.route + 1}</span>
    <div><div class="label">Your route (next driver)</div>
    <div class="big">Route ${y.route + 1} · ${fmt(y.expected_time_min)} min</div></div></div>
    <div class="muted">${esc(y.reason)}${y.expected_time_min > y.fastest_time_min + 0.05 ? ` (fastest ${fmt(y.fastest_time_min)} min)` : ""}</div>
    ${yr.maps_url ? `<a class="btn btn--light btn--block" href="${yr.maps_url}" target="_blank" rel="noopener">Navigate in Google Maps ↗</a>` : ""}</div>`;
  const yb = $("you").querySelector(".you"); yb.classList.add("is-revealing");
  select(y.route);

  // group size (estimated or yours)
  if (data.group.auto) $("group").value = data.group.size;
  $("group_note").textContent = data.group.auto ? `${data.group.note[0].toUpperCase()}${data.group.note.slice(1)}.` : "";

  // group table
  const n = data.group.size;
  const best = (k) => Math.min(...STRATS.map(([s]) => p.strategies[s][k]));
  const cell = (s, k, d, unit = "") => { const v = p.strategies[s][k];
    return `<td class="${v === best(k) ? "best" : ""}">${fmt(v, d)}${unit}</td>`; };
  $("group_result").innerHTML = `
    <h2>Group of ${fmt(n)} drivers</h2>
    <p class="hint">Leaving within ${p.window_min} min of ${p.depart}. Measured with the traffic that really happens when they get there.</p>
    <table><thead><tr><th>Strategy</th><th>Split</th><th>Avg trip</th><th>Worst delay</th><th>Extra veh-h</th><th>Extra CO₂ kg</th></tr></thead><tbody>
    ${STRATS.map(([s, label]) => `<tr><td>${label}</td><td>${p.strategies[s].split.join("/")}</td>
      ${cell(s, "avg_trip_min", 1, "")}${cell(s, "max_delay_min", 1, "")}${cell(s, "extra_vehicle_hours", 0)}${cell(s, "extra_co2_kg", 0)}</tr>`).join("")}
    </tbody></table>
    <p class="hint">Split = drivers on route 1 / 2 / …  Times in minutes. "Extra veh-h" = extra vehicle-hours for <i>everyone</i> on these roads caused by the group.
    Cars on cut-through side streets: ours ${p.strategies.predictive.cut_through_cars}, selfish ${p.strategies.selfish.cut_through_cars}.</p>`;
  $("note").textContent = data.note + (data.shared_km ? ` Routes share ${fmt(data.shared_km, 1)} km of road.` : "");
}

function select(idx) {
  lines.forEach((l, i) => { l.setStyle({ opacity: i === idx ? 0.95 : 0.4, weight: i === idx ? 8 : 5 }); if (i === idx) l.bringToFront(); });
  [...$("routes").children].forEach((li, i) => li.classList.toggle("selected", i === idx));
}

document.addEventListener("DOMContentLoaded", () => {
  initMap();
  $("go").addEventListener("click", () => plan());
  $("clear").addEventListener("click", clearAll);
  attachAutocomplete("origin");
  attachAutocomplete("destination");
  $("corridor_go").addEventListener("click", planCorridor);
  loadCorridors();
  $("group_auto").addEventListener("change", () => {
    $("group").disabled = $("group_auto").checked;
    if (!$("group_auto").checked) $("group").focus();
  });
  // re-plan automatically when settings change (routes are cached on the server)
  for (const id of ["day", "depart", "epsilon", "group", "group_auto", "s_on", "s_route", "s_start", "s_dur", "s_vph"]) {
    $(id).addEventListener("change", () => { if (corridorMode) planCorridor(); else if (lastKey) plan(); });
  }
});
