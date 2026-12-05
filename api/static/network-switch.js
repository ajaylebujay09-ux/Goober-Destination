// Shared switch: "Practice network" or "My trip" (the last trip planned on the map page).
// Usage: const sw = await NetworkSwitch.init("net_switch", (network, info) => {...});
//        sw.network  -> "practice" | "trip"     sw.current() -> info for that network
window.NetworkSwitch = (() => {
  const KEY = "collective-routing-network";
  const read = () => { try { return localStorage.getItem(KEY); } catch (e) { return null; } };
  const write = (v) => { try { localStorage.setItem(KEY, v); } catch (e) { /* storage unavailable */ } };
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  async function init(containerId, onChange) {
    const res = await fetch("/networks");
    const info = await res.json();
    const fromUrl = new URLSearchParams(location.search).get("network");
    let network = fromUrl || read() || "practice";
    if (network === "trip" && !info.trip) network = "practice";
    write(network);

    const box = document.getElementById(containerId);
    const tripText = info.trip
      ? `${esc(info.trip.label)} <span class="ns-sub">(${info.trip.day}, ${info.trip.depart})</span>`
      : `<span class="ns-sub">none yet: plan one on the <a href="/map">Any trip</a> page</span>`;
    box.innerHTML = `
      <span class="ns-label">Network:</span>
      <button type="button" class="ns-btn" data-net="practice">Practice: ${esc(info.practice.label)}</button>
      <button type="button" class="ns-btn" data-net="trip" ${info.trip ? "" : "disabled"}>My trip: ${tripText}</button>`;

    const api = {
      network, info,
      current() { return info[api.network]; },
      query() { return `network=${api.network}`; },
    };
    function paint() {
      box.querySelectorAll(".ns-btn").forEach((b) => b.classList.toggle("on", b.dataset.net === api.network));
    }
    box.querySelectorAll(".ns-btn").forEach((b) => b.addEventListener("click", () => {
      if (b.disabled || b.dataset.net === api.network) return;
      api.network = b.dataset.net;
      write(api.network);
      const url = new URL(location.href); url.searchParams.set("network", api.network);
      history.replaceState(null, "", url);
      paint();
      onChange(api.network, api.current());
    }));
    paint();
    return api;
  }
  return { init };
})();
