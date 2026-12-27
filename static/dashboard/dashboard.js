(function () {
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const box = $("#overview"), esc = s => String(s ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
  const full = n => Number(n).toLocaleString("en-US");
  const short = n => n >= 1e6 ? +(n / 1e6).toFixed(1) + "M" : n >= 1e3 ? +(n / 1e3).toFixed(1) + "K" : n;
  let chart, metric;

  /* Trend chart: one number at a time, picked with the cards above it */
  function draw() {
    const data = JSON.parse($("#ovData").textContent);
    const m = data.metrics.find(x => x.key === metric) || data.metrics.find(x => x.values.some(Boolean)) || data.metrics[0];
    metric = m.key;
    $$(".ov-kpi").forEach(b => b.setAttribute("aria-pressed", b.dataset.metric === metric));
    $("#ovChartTitle").textContent = m.label + (m.money ? " (RWF)" : "");
    $("#ovTable").innerHTML = `<table class="tbl"><thead><tr><th>Date</th><th>${esc(m.label)}</th></tr></thead><tbody>${data.labels.map((l, i) => `<tr><td>${esc(l)}</td><td>${full(m.values[i])}</td></tr>`).join("")}</tbody></table>`;
    chart?.destroy();
    $("#ovNone").hidden = m.values.some(Boolean);
    if (!window.Chart) return;
    const ink = { color: "#a8b5c8", font: { size: 11, family: "'Instrument Sans', sans-serif" } };
    chart = new Chart($("#ovChart"), {
      type: "bar",
      data: { labels: data.labels, datasets: [{ data: m.values, backgroundColor: "#C6A15B", hoverBackgroundColor: "#e0c287", borderRadius: { topLeft: 4, topRight: 4 }, maxBarThickness: 34, categoryPercentage: .86, barPercentage: .86 }] },
      options: {
        maintainAspectRatio: false, animation: { duration: 250 }, interaction: { mode: "index", intersect: false },
        plugins: { legend: { display: false }, tooltip: { displayColors: false, backgroundColor: "#1e2330", borderColor: "#2e3749", borderWidth: 1, padding: 10, callbacks: { label: c => full(c.parsed.y) + (m.money ? " RWF" : "") } } },
        scales: { x: { grid: { display: false }, border: { color: "#2e3749" }, ticks: { ...ink, maxRotation: 0, autoSkipPadding: 14 } }, y: { beginAtZero: true, suggestedMax: 4, grid: { color: "#252c3a" }, border: { display: false }, ticks: { ...ink, precision: 0, maxTicksLimit: 6, callback: short } } },
      },
    });
  }
  function table(open) {
    $("#ovTable").hidden = !open; $("#ovChartBox").hidden = open;
    const b = $("#ovTableBtn"); b.textContent = open ? "Show as chart" : "Show as table"; b.setAttribute("aria-expanded", open);
  }
  async function load(days, quiet) {
    if (!quiet) box.classList.add("loading");
    const asTable = !$("#ovTable").hidden;
    try {
      const r = await fetch(`${box.dataset.url}?days=${days}`, { headers: { "X-Requested-With": "XMLHttpRequest" } });
      if (!r.ok || r.redirected) throw 0;
      box.innerHTML = await r.text(); box.dataset.days = days; draw(); table(asTable);
    } catch (e) { if (!quiet) { const live = $(".ov-live"); if (live) live.textContent = "Could not refresh. Reload the page."; } }
    box.classList.remove("loading");
  }
  if (box) {
    draw();
    box.addEventListener("click", e => {
      const p = e.target.closest("button[data-days]"), k = e.target.closest("[data-metric]");
      if (p) load(p.dataset.days);
      else if (k) { metric = k.dataset.metric; draw(); }
      else if (e.target.closest("#ovTableBtn")) table($("#ovTable").hidden);
    });
    setInterval(() => { if (!document.hidden && !box.contains(document.activeElement)) load(box.dataset.days, true); }, 60000);
  }

  /* Every titled panel gets an address, a line in the menu and a place in the quick search */
  const slug = s => s.toLowerCase().replace(/&/g, "and").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const sections = [], menu = $("#jumps");
  $$(".page-body .panel").filter(p => !p.closest("#overview")).forEach(p => {
    const t = $(".panel-title", p)?.textContent.trim().replace(/\s+/g, " "); if (!t) return;
    p.id ||= slug(t); if (sections.some(s => s.id === p.id)) return;
    sections.push({ id: p.id, title: t }); menu?.insertAdjacentHTML("beforeend", `<a class="nav-link jump" href="#${esc(p.id)}">${esc(t)}</a>`);
  });
  function go(id) {
    const el = id && document.getElementById(id); if (!el) return;
    for (let x = el; x && x !== document.body; x = x.parentElement) if (x.style.display === "none" && x.id) $$(".tab-btn").find(b => (b.getAttribute("onclick") || "").includes(`'${x.id}'`))?.click();
    el.scrollIntoView({ block: "start" }); el.classList.remove("flash-target"); void el.offsetWidth; el.classList.add("flash-target");
  }
  const fromHash = () => go(decodeURIComponent(location.hash.slice(1)));
  window.addEventListener("hashchange", fromHash); if (location.hash) setTimeout(fromHash, 60);
  document.addEventListener("click", e => {
    const a = e.target.closest('a[href*="#"]');
    if (a && a.pathname === location.pathname && a.hash) { if (a.hash === location.hash) go(a.hash.slice(1)); document.body.classList.remove("nav-open"); }
  });

  /* Phone menu and notifications */
  $(".menu-btn")?.addEventListener("click", () => document.body.classList.toggle("nav-open"));
  $(".veil")?.addEventListener("click", () => document.body.classList.remove("nav-open"));
  const bell = $("#bellBtn"), bellMenu = $("#bellMenu");
  const showBell = on => { bellMenu.hidden = !on; bell.setAttribute("aria-expanded", on); };
  bell?.addEventListener("click", () => showBell(bellMenu.hidden));
  document.addEventListener("click", e => { if (bell && !e.target.closest(".bell")) showBell(false); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") { if (bell) showBell(false); document.body.classList.remove("nav-open"); } });

  /* Quick search */
  const pal = $("#palette"), input = $("#palInput"), list = $("#palList"); let timer, ask = 0;
  const pages = $$(".sidebar .nav-link:not(.jump), .quick a").map(a => ({ title: a.textContent.trim().replace(/\s+/g, " "), url: a.href, note: "Page" }));
  const row = i => `<a href="${esc(i.url)}">${esc(i.title)}<small>${esc(i.note || "")}</small></a>`;
  function show(groups) {
    list.innerHTML = groups.filter(g => g.items.length).map(g => `<h6>${esc(g.label)}</h6>${g.items.map(row).join("")}`).join("") || '<div class="empty">Nothing found.</div>';
    $("a", list)?.classList.add("on");
  }
  async function search() {
    const q = input.value.trim(), low = q.toLowerCase(), mine = ++ask;
    const local = [{ label: "Go to", items: [...pages, ...sections.map(s => ({ title: s.title, url: "#" + s.id, note: "On this page" }))].filter(i => i.title.toLowerCase().includes(low)).slice(0, q ? 5 : 12) }];
    show(local); if (q.length < 2) return;
    try {
      const d = await (await fetch(`${pal.dataset.url}?q=${encodeURIComponent(q)}`)).json();
      if (mine === ask) show([...local, ...d.groups.map(g => ({ label: g.label, items: g.items.map(i => ({ title: i.title, url: i.url, note: [i.badge, i.subtitle].filter(Boolean).join(" · ").slice(0, 70) })) }))]);
    } catch (e) { /* the pages above still work */ }
  }
  const openPal = () => { input.value = ""; pal.showModal(); search(); };
  $("#findBtn")?.addEventListener("click", openPal);
  document.addEventListener("keydown", e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); pal.open ? pal.close() : openPal(); } });
  input?.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 160); });
  input?.addEventListener("keydown", e => {
    const all = $$("a", list), at = all.findIndex(a => a.classList.contains("on"));
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (!all.length) return; all[at]?.classList.remove("on"); const n = all[(at + (e.key === "ArrowDown" ? 1 : -1) + all.length) % all.length]; n.classList.add("on"); n.scrollIntoView({ block: "nearest" }); }
    if (e.key === "Enter") { e.preventDefault(); all[at]?.click(); }
  });
  pal?.addEventListener("click", e => { if (e.target === pal || e.target.closest("a")) pal.close(); });

  /* Tables: filter, sort and download the rows on this page */
  const cell = td => (td?.innerText ?? "").trim().replace(/\s+/g, " ");
  $$(".page-body .tbl").filter(t => !t.closest("#overview")).forEach(t => {
    const body = t.tBodies[0], rows = body ? [...body.rows].filter(r => !$("td[colspan]", r)) : []; if (rows.length < 4) return;
    const head = t.closest(".panel") && $(".panel-head", t.closest(".panel")), heads = [...t.tHead.rows[0].cells];
    const skip = heads.map(h => /action|change|update/i.test(h.textContent) || !h.textContent.trim());
    if (head) {
      const box = document.createElement("div"); box.className = "tools";
      box.innerHTML = '<input type="search" placeholder="Filter this page" aria-label="Filter this page"><button type="button" class="btn btn-ghost btn-xs">Download CSV</button>'; head.append(box);
      box.firstChild.addEventListener("input", e => { const q = e.target.value.toLowerCase(); rows.forEach(r => { r.hidden = !r.textContent.toLowerCase().includes(q); }); });
      box.lastChild.addEventListener("click", () => {
        const safe = s => `"${(/^[=+\-@]/.test(s) && !/^[+-]?[\d\s,.]+$/.test(s) ? "'" + s : s).replace(/"/g, '""')}"`;
        const lines = [heads.map(cell), ...[...body.rows].filter(r => rows.includes(r) && !r.hidden).map(r => [...r.cells].map(cell))].map(c => c.filter((_, i) => !skip[i]).map(safe).join(","));
        const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob(["\ufeff" + lines.join("\r\n")], { type: "text/csv" }));
        a.download = slug($(".panel-title", head).textContent) + ".csv"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      });
    }
    heads.forEach((h, i) => {
      if (skip[i]) return;
      h.innerHTML = `<button type="button">${h.innerHTML}</button>`;
      h.firstChild.addEventListener("click", () => {
        const up = h.getAttribute("aria-sort") !== "ascending"; heads.forEach(x => x.removeAttribute("aria-sort")); h.setAttribute("aria-sort", up ? "ascending" : "descending");
        const num = s => /^[\d,.\s]+(RWF|km|%)?$/i.test(s) ? parseFloat(s.replace(/[^\d.]/g, "")) : NaN, date = s => /\d{4}/.test(s) ? Date.parse(s) : NaN;
        rows.sort((a, b) => { const x = cell(a.cells[i]), y = cell(b.cells[i]), n = num(x) - num(y), d = date(x) - date(y); return (up ? 1 : -1) * (!isNaN(n) ? n : !isNaN(d) ? d : x.localeCompare(y, undefined, { numeric: true })); }).forEach(r => body.append(r));
      });
    });
  });
})();
