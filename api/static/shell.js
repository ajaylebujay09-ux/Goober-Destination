// Goober Dashers app shell: sidebar (desktop) / bottom tab bar (phone), shared by all pages.
// Put <nav class="sidebar" id="shell"></nav> in the page and load this file in <head>.
(() => {
  const TABS = [
    { href: "/map", label: "Map", icon: '<path d="M9 4 3 6v14l6-2 6 2 6-2V4l-6 2-6-2z"/><path d="M9 4v14M15 6v14"/>' },
    { href: "/", label: "Dashboard", icon: '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>' },
    { href: "/predict", label: "Prediction", icon: '<path d="M3 17l5-5 4 3 8-9"/><path d="M15 6h5v5"/>' },
    { href: "/sensors", label: "Sensors", icon: '<path d="M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z"/><path d="M9 15a3 3 0 0 0 3 3"/>' },
    { href: "/docs", label: "API docs", icon: '<path d="M8 6 2 12l6 6M16 6l6 6-6 6"/>' },
  ];

  // Charts follow the theme (Chart.js is loaded before this file on chart pages).
  if (window.Chart) {
    Chart.defaults.font.family = '"IBM Plex Sans", system-ui, sans-serif';
    Chart.defaults.color = "rgba(255,255,255,0.62)";
    Chart.defaults.plugins.tooltip.backgroundColor = "#1F1B4D";
    Chart.defaults.plugins.tooltip.borderColor = "rgba(255,255,255,0.16)";
    Chart.defaults.plugins.tooltip.borderWidth = 1;
    Chart.defaults.plugins.tooltip.cornerRadius = 10;
    Chart.defaults.plugins.tooltip.padding = 10;
  }

  function build() {
    const nav = document.getElementById("shell");
    if (!nav) return;
    const here = location.pathname.replace(/\/$/, "") || "/";
    nav.innerHTML = `
      <a class="brand" href="/map">
        <img class="brand__logo" src="/static/img/icon-192.png" alt="">
        <span class="brand__name">Goober<br>Dashers</span>
      </a>
      <div class="tabs" role="navigation" aria-label="Pages">
        ${TABS.map((t) => `<a class="tabs__item" href="${t.href}" ${(t.href === "/" ? here === "/" : here.startsWith(t.href)) ? 'aria-current="page"' : ""}>
          <svg viewBox="0 0 24 24" aria-hidden="true">${t.icon}</svg><span>${t.label}</span></a>`).join("")}
      </div>
      <div class="sidebar__foot">
        <span class="status" id="shell_status"><span class="status__dot"></span><span>Connecting…</span></span>
        <span class="sidebar__meta">Collective Routing · fair, greener trips</span>
      </div>`;

    // sliding highlight behind the current tab
    const tabs = nav.querySelector(".tabs");
    const place = () => {
      const cur = tabs.querySelector('[aria-current="page"]');
      if (!cur) return;
      tabs.style.setProperty("--ix", cur.offsetLeft + "px");
      tabs.style.setProperty("--iy", cur.offsetTop + "px");
      tabs.style.setProperty("--iw", cur.offsetWidth + "px");
      tabs.style.setProperty("--ih", cur.offsetHeight + "px");
    };
    place();
    requestAnimationFrame(() => tabs.classList.add("is-ready"));
    window.addEventListener("resize", place);

    // server status dot
    const st = document.getElementById("shell_status");
    const check = async () => {
      try {
        const ok = (await fetch("/api/health")).ok;
        st.className = "status " + (ok ? "is-live" : "");
        st.lastElementChild.textContent = ok ? "Server live" : "Server problem";
      } catch (e) {
        st.className = "status";
        st.lastElementChild.textContent = "Server not reachable";
      }
    };
    check();
    setInterval(check, 15000);

    // tap ripple on buttons
    document.addEventListener("pointerdown", (e) => {
      const b = e.target.closest("button, .btn");
      if (!b || b.disabled) return;
      const r = b.getBoundingClientRect();
      const s = Math.max(r.width, r.height) * 2;
      const dot = document.createElement("span");
      dot.className = "ripple";
      dot.style.cssText = `width:${s}px;height:${s}px;left:${e.clientX - r.left - s / 2}px;top:${e.clientY - r.top - s / 2}px`;
      b.appendChild(dot);
      setTimeout(() => dot.remove(), 650);
    });

    document.querySelector(".view, .viz-root")?.classList.add("is-entering");
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", build);
  else build();
})();
