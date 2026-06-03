"use strict";

const STATUSES = [
  "Correct", "Overpayment", "Underpayment",
  "Unmatched: instructed not paid", "Unmatched: paid not instructed",
];
const CARD = {
  "Correct": { cls: "correct", short: "Korrekt" },
  "Overpayment": { cls: "over", short: "Überzahlung" },
  "Underpayment": { cls: "under", short: "Unterzahlung" },
  "Unmatched: instructed not paid": { cls: "miss-instr", short: "Nicht gezahlt" },
  "Unmatched: paid not instructed": { cls: "miss-pay", short: "Ohne Instruktion" },
};
const PILL = {
  "Correct": "Correct", "Overpayment": "Overpayment", "Underpayment": "Underpayment",
  "Unmatched: instructed not paid": "miss-instr",
  "Unmatched: paid not instructed": "miss-pay",
};

const $ = (id) => document.getElementById(id);
const nf = (n) => Number(n).toLocaleString("de-DE");
const cf = (n) => n == null ? "–"
  : Number(n).toLocaleString("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

// ---- App-State -------------------------------------------------------
const browse = {
  flow: "dla", status: "all", q: "", sort: "match_key", dir: "asc",
  offset: 0, limit: 50, total: 0,
};
let feedTimer = null;

// ====================================================================
// Status / Boot
// ====================================================================
async function refreshStatus() {
  const r = await fetch("/api/status").then((x) => x.json());
  const dla = r.flows.dla, sp = r.flows.sp;
  const hasData = dla.has_data;
  $("btn-run").disabled = !hasData;
  if (hasData) {
    $("data-status").textContent =
      `Daten bereit · DLA: ${nf(dla.expected_rows)} Soll / ${nf(dla.actual_rows)} Ist` +
      ` · SP: ${nf(sp.actual_rows)} Komponenten`;
  } else {
    $("data-status").textContent = "Keine Daten – bitte erst erzeugen.";
  }
  if (dla.reconciled) {
    loadSummary();
    loadBrowse();
    startFeed();
  }
}

// ====================================================================
// 1) Generierung (SSE)
// ====================================================================
$("btn-generate").addEventListener("click", () => {
  const rows = $("rows").value;
  $("btn-generate").disabled = true;
  $("btn-run").disabled = true;
  $("gen-progress-wrap").hidden = false;
  $("gen-bar").style.width = "0%";
  $("gen-label").textContent = "Starte…";

  const es = new EventSource(`/api/generate?rows=${rows}`);
  es.onmessage = (ev) => {
    const d = JSON.parse(ev.data);
    if (d.phase === "progress") {
      const pct = Math.min(100, (d.done / d.total) * 100);
      $("gen-bar").style.width = pct.toFixed(1) + "%";
      const flow = d.flow === "dla" ? "Flow A (DLA)" : "Flow B (SP/HBS)";
      $("gen-label").textContent =
        `${flow}: ${nf(d.done)} / ${nf(d.total)} Zeilen · ${d.elapsed}s`;
    } else if (d.phase === "done") {
      $("gen-bar").style.width = "100%";
      $("gen-label").textContent = `Fertig in ${d.elapsed}s.`;
      es.close();
      $("btn-generate").disabled = false;
      refreshStatus();
    } else if (d.phase === "error") {
      $("gen-label").textContent = "Fehler: " + d.msg;
      es.close();
      $("btn-generate").disabled = false;
    }
  };
  es.onerror = () => { es.close(); $("btn-generate").disabled = false; };
});

// ====================================================================
// 2) Abgleich (SSE) + Live-Animation
// ====================================================================
$("btn-run").addEventListener("click", () => {
  $("btn-run").disabled = true;
  $("btn-generate").disabled = true;
  renderCards(zeroCounts());
  const combined = { rows: 0, joinSec: 0, counts: zeroCounts() };
  let prevRows = 0;

  const es = new EventSource("/api/run?flow=both");
  es.onmessage = (ev) => {
    const d = JSON.parse(ev.data);
    if (d.phase === "flow_done") {
      combined.rows += d.rows;
      combined.joinSec += d.join_seconds;
      STATUSES.forEach((s) => (combined.counts[s] += d.counts[s] || 0));
      animateCounter(prevRows, combined.rows, 1400);
      prevRows = combined.rows;
      animateCards(combined.counts);
      $("join-time").textContent = combined.joinSec.toFixed(2) + "s";
      $("throughput").textContent = nf(Math.round(combined.rows / combined.joinSec));
    } else if (d.phase === "done") {
      es.close();
      $("btn-run").disabled = false;
      $("btn-generate").disabled = false;
      loadSummary();
      browse.offset = 0;
      loadBrowse();
      startFeed();
    }
  };
  es.onerror = () => {
    es.close();
    $("btn-run").disabled = false;
    $("btn-generate").disabled = false;
  };
});

function zeroCounts() {
  const o = {}; STATUSES.forEach((s) => (o[s] = 0)); return o;
}

let counterRaf = null;
function animateCounter(from, to, ms) {
  cancelAnimationFrame(counterRaf);
  const t0 = performance.now();
  const step = (now) => {
    const p = Math.min(1, (now - t0) / ms);
    const eased = 1 - Math.pow(1 - p, 3);
    $("big-counter").textContent = nf(Math.round(from + (to - from) * eased));
    if (p < 1) counterRaf = requestAnimationFrame(step);
  };
  counterRaf = requestAnimationFrame(step);
}

function renderCards(counts) {
  const html = STATUSES.map((s) => {
    const c = CARD[s];
    return `<div class="scard ${c.cls}">
      <div class="n" data-s="${s}">${nf(counts[s] || 0)}</div>
      <div class="l">${c.short}</div></div>`;
  }).join("");
  $("status-cards").innerHTML = html;
}
function animateCards(counts) {
  if (!$("status-cards").children.length) renderCards(zeroCounts());
  STATUSES.forEach((s) => {
    const el = document.querySelector(`.scard .n[data-s="${CSS.escape(s)}"]`);
    if (el) animateNum(el, counts[s] || 0, 1200);
  });
}
function animateNum(el, to, ms) {
  const from = Number(String(el.textContent).replace(/\D/g, "")) || 0;
  const t0 = performance.now();
  const step = (now) => {
    const p = Math.min(1, (now - t0) / ms);
    const e = 1 - Math.pow(1 - p, 3);
    el.textContent = nf(Math.round(from + (to - from) * e));
    if (p < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

// ====================================================================
// Live-Feed (echte Stichproben aus dem Ergebnis)
// ====================================================================
function startFeed() {
  if (feedTimer) clearInterval(feedTimer);
  tickFeed();
  feedTimer = setInterval(tickFeed, 750);
}
async function tickFeed() {
  try {
    const r = await fetch(`/api/feed?flow=${browse.flow}&n=5`).then((x) => x.json());
    if (!r.rows || !r.rows.length) return;
    const feed = $("feed");
    r.rows.forEach((row) => {
      const li = document.createElement("li");
      const diff = row.difference_gbp;
      const cls = diff == null ? "" : diff > 0 ? "pos" : diff < 0 ? "neg" : "";
      li.innerHTML =
        `<span class="k">${row.match_key}</span>` +
        `<span class="a ${cls}">${row.difference_gbp == null ? row.status : (diff > 0 ? "+" : "") + cf(diff) + " £"}</span>`;
      feed.insertBefore(li, feed.firstChild);
    });
    while (feed.children.length > 9) feed.removeChild(feed.lastChild);
  } catch (e) { /* still */ }
}

// ====================================================================
// Summary (Status-Karten aus persistiertem Ergebnis)
// ====================================================================
async function loadSummary() {
  const r = await fetch(`/api/summary?flow=${browse.flow}`).then((x) => x.json());
  if (!r.ready) return;
  const counts = {};
  STATUSES.forEach((s) => (counts[s] = r.by_status[s].records));
  renderCards(counts);
  const totalJoinRows = r.total;
  $("big-counter").textContent = nf(totalJoinRows);
}

// ====================================================================
// 3) Browse – jeden einzelnen Match
// ====================================================================
function buildChips() {
  const items = [
    ["all", "Alle"], ["exceptions", "Nur Abweichungen"],
    ...STATUSES.map((s) => [s, CARD[s].short]),
  ];
  $("status-chips").innerHTML = items.map(([v, l]) =>
    `<span class="chip${v === browse.status ? " active" : ""}" data-status="${v}">${l}</span>`
  ).join("");
  document.querySelectorAll(".chip").forEach((c) =>
    c.addEventListener("click", () => {
      browse.status = c.dataset.status;
      browse.offset = 0;
      buildChips();
      loadBrowse();
    })
  );
}

document.querySelectorAll(".tab").forEach((t) =>
  t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    t.classList.add("active");
    browse.flow = t.dataset.flow;
    browse.offset = 0;
    loadSummary();
    loadBrowse();
    startFeed();
  })
);

let searchDebounce = null;
$("search").addEventListener("input", (e) => {
  clearTimeout(searchDebounce);
  searchDebounce = setTimeout(() => {
    browse.q = e.target.value;
    browse.offset = 0;
    loadBrowse();
  }, 250);
});

document.querySelectorAll("th[data-sort]").forEach((th) =>
  th.addEventListener("click", () => {
    const col = th.dataset.sort;
    if (browse.sort === col) browse.dir = browse.dir === "asc" ? "desc" : "asc";
    else { browse.sort = col; browse.dir = "asc"; }
    browse.offset = 0;
    loadBrowse();
  })
);

$("prev").addEventListener("click", () => {
  browse.offset = Math.max(0, browse.offset - browse.limit);
  loadBrowse();
});
$("next").addEventListener("click", () => {
  if (browse.offset + browse.limit < browse.total) {
    browse.offset += browse.limit;
    loadBrowse();
  }
});

async function loadBrowse() {
  const p = new URLSearchParams({
    flow: browse.flow, status: browse.status, q: browse.q,
    sort: browse.sort, dir: browse.dir,
    offset: browse.offset, limit: browse.limit,
  });
  const r = await fetch("/api/browse?" + p).then((x) => x.json());
  const body = $("recon-body");
  if (!r.ready) {
    body.innerHTML = `<tr><td colspan="5" class="empty">Noch kein Abgleich ausgeführt.</td></tr>`;
    $("browse-count").textContent = "";
    $("page-info").textContent = "—";
    $("prev").disabled = $("next").disabled = true;
    return;
  }
  browse.total = r.total;
  if (!r.rows.length) {
    body.innerHTML = `<tr><td colspan="5" class="empty">Keine Treffer für den Filter.</td></tr>`;
  } else {
    body.innerHTML = r.rows.map((row) => {
      const d = row.difference_gbp;
      const dcls = d == null ? "" : d > 0 ? "pos" : d < 0 ? "neg" : "";
      const dtxt = d == null ? "–" : (d > 0 ? "+" : "") + cf(d);
      return `<tr>
        <td>${row.match_key}</td>
        <td class="num">${cf(row.expected_gbp)}</td>
        <td class="num">${cf(row.actual_gbp)}</td>
        <td class="num ${dcls}">${dtxt}</td>
        <td><span class="pill ${PILL[row.status]}">${CARD[row.status].short}</span></td>
      </tr>`;
    }).join("");
  }
  $("browse-count").textContent = `${nf(r.total)} Treffer`;
  const from = r.total === 0 ? 0 : browse.offset + 1;
  const to = Math.min(browse.offset + browse.limit, r.total);
  $("page-info").textContent = `${nf(from)}–${nf(to)} von ${nf(r.total)}`;
  $("prev").disabled = browse.offset === 0;
  $("next").disabled = browse.offset + browse.limit >= r.total;
}

// ---- Boot ------------------------------------------------------------
buildChips();
renderCards(zeroCounts());
refreshStatus();
