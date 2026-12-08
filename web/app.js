const state = {
  zones: [],
  items: [],
  matches: [],
  notifications: [],
  logs: [],
  inventoryType: "",
  inventoryQuery: "",
  imageBase64: "",
  imageFilename: "",
  activeMatchId: null,
};

const esc = (str) =>
  String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

const fmtPct = (v) => `${Math.round((Number(v) || 0) * 100)}%`;

const fmtTime = (iso) => {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
};

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}

function switchTab(tabName) {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
}

function renderQrSvg(code) {
  const size = 21;
  const cells = [];
  let seed = 0;
  for (let i = 0; i < code.length; i++) seed = (seed * 31 + code.charCodeAt(i)) >>> 0;
  const isFinder = (r, c) =>
    (r < 7 && c < 7) || (r < 7 && c >= size - 7) || (r >= size - 7 && c < 7);
  for (let r = 0; r < size; r++) {
    for (let c = 0; c < size; c++) {
      let dark = false;
      if (isFinder(r, c)) {
        const lr = r >= size - 7 ? r - (size - 7) : r;
        const lc = c >= size - 7 ? c - (size - 7) : c;
        dark = lr === 0 || lr === 6 || lc === 0 || lc === 6 || (lr >= 2 && lr <= 4 && lc >= 2 && lc <= 4);
      } else {
        seed = (seed * 1664525 + 1013904223) >>> 0;
        dark = (seed >>> 24) % 2 === 0;
      }
      if (dark) cells.push(`<rect x="${c * 3}" y="${r * 3}" width="3" height="3" fill="#0b1020"/>`);
    }
  }
  return `<svg class="qr-pass-svg" width="64" height="64" viewBox="0 0 ${size * 3} ${size * 3}" role="img" aria-label="Pickup QR Code ${esc(code)}">${cells.join("")}</svg>`;
}

async function refreshAll() {
  const [dash, itemsRes, matchesRes, notesRes] = await Promise.all([
    api("/api/dashboard"),
    api(`/api/items?type=${encodeURIComponent(state.inventoryType)}&q=${encodeURIComponent(state.inventoryQuery)}`),
    api("/api/matches"),
    api("/api/notifications"),
  ]);

  state.zones = dash.zones || [];
  state.logs = dash.agent_logs || [];
  state.hotspots = dash.hotspots || [];
  state.items = itemsRes.items || [];
  state.matches = matchesRes.matches || [];
  state.notifications = notesRes.notifications || [];

  populateZones();
  renderDashboard(dash.stats, dash.gemini_enabled);
  renderHotspots();
  renderMatches();
  renderInventory();
  renderAlerts();
}

function renderHotspots() {
  const wrap = document.getElementById("campus-hotspots");
  if (!wrap) return;
  if (!state.hotspots || state.hotspots.length === 0) {
    wrap.innerHTML = `<p class="muted">No location reports yet.</p>`;
    return;
  }
  const maxTotal = Math.max(...state.hotspots.map((h) => h.total_count), 1);
  wrap.innerHTML = state.hotspots
    .map(
      (h) => `
    <div class="hotspot-card">
      <div class="hotspot-top">
        <span>${esc(h.location_zone)}</span>
        <span class="muted">${h.total_count} reports</span>
      </div>
      <div class="bar-track">
        <div class="bar-fill" style="width:${Math.round((h.total_count / maxTotal) * 100)}%"></div>
      </div>
      <div class="muted" style="font-size:0.74rem;margin-top:6px">
        Lost: ${h.lost_count} · Found: ${h.found_count}
      </div>
    </div>`
    )
    .join("");
}

function populateZones() {
  const sel = document.getElementById("select-zone");
  if (!sel || sel.options.length > 0) return;
  state.zones.forEach((z) => {
    const opt = document.createElement("option");
    opt.value = z;
    opt.textContent = z;
    sel.appendChild(opt);
  });
}

function renderDashboard(stats, geminiEnabled) {
  document.getElementById("kpi-lost").textContent = stats.active_lost;
  document.getElementById("kpi-found").textContent = stats.active_found;
  document.getElementById("kpi-matches").textContent = stats.matches_found;
  document.getElementById("kpi-recovered").textContent = stats.verified_or_recovered;
  document.getElementById("badge-matches").textContent = stats.matches_found;
  document.getElementById("badge-alerts").textContent = stats.unread_alerts;

  const pill = document.getElementById("engine-pill");
  pill.textContent = geminiEnabled ? "Gemini 2.5 Flash + Local Vision" : "Local Vision + NLP";

  const preview = document.getElementById("hub-matches-preview");
  const topMatches = state.matches.slice(0, 3);
  if (topMatches.length === 0) {
    preview.innerHTML = `<p class="muted">No autonomous matches yet. Submit a Lost or Found report to trigger matching.</p>`;
  } else {
    preview.innerHTML = topMatches
      .map(
        (m) => `
      <div class="alert-item">
        <div class="match-top">
          <strong>${esc(m.lost_item?.title)} ↔ ${esc(m.found_item?.title)}</strong>
          <span class="score-pill">${fmtPct(m.total_score)}</span>
        </div>
        <p class="muted" style="margin-top:6px">${esc(m.explanation)}</p>
        <div style="margin-top:8px;display:flex;justify-content:space-between;align-items:center">
          <span class="badge ${esc(m.status)}">${esc(m.status)}</span>
          <button class="btn btn-sm btn-primary" data-verify-match="${m.id}">
            ${m.status === "PENDING" || m.status === "VERIFYING" ? "Verify Ownership" : "View Details"}
          </button>
        </div>
      </div>`
      )
      .join("");
  }

  const logFeed = document.getElementById("agent-log-feed");
  logFeed.innerHTML = state.logs
    .map(
      (l) => `
    <div class="log-item">
      <div class="log-meta">
        <span class="log-agent">${esc(l.agent_name)} · ${esc(l.action)}</span>
        <span class="log-time">${fmtTime(l.created_at)}</span>
      </div>
      <div>${esc(l.details)}</div>
    </div>`
    )
    .join("");
}

function renderItemBox(item, label) {
  if (!item) return "";
  const imgHtml = item.image_url
    ? `<img src="${esc(item.image_url)}" alt="${esc(item.title)}" />`
    : `<div style="height:110px;display:grid;place-items:center;background:#11182c;border-radius:6px;margin-bottom:8px;color:#64748b;font-size:0.8rem">No Photo Provided</div>`;
  return `
    <div class="mini-item">
      ${imgHtml}
      <span class="badge ${esc(label.toLowerCase())}">${esc(label)}</span>
      <h4>${esc(item.title)}</h4>
      <p>${esc(item.location_zone)}${item.location_detail ? " · " + esc(item.location_detail) : ""}</p>
      <p>${fmtTime(item.event_time)}</p>
    </div>`;
}

function renderMatches() {
  const container = document.getElementById("matches-list");
  if (state.matches.length === 0) {
    container.innerHTML = `<div class="card"><p class="muted">No match candidates found yet.</p></div>`;
    return;
  }

  container.innerHTML = state.matches
    .map((m) => {
      const rec = m.recovery;
      const recoveryBlock = rec
        ? `<div class="recovery-box">
            <div style="display:flex;align-items:center;gap:12px">
              ${renderQrSvg(rec.pickup_code)}
              <div>
                <div class="pickup-code">Pickup Code: ${esc(rec.pickup_code)}</div>
                <div class="muted">${esc(rec.desk_location)}</div>
              </div>
            </div>
            ${
              rec.status === "READY_FOR_PICKUP"
                ? `<button class="btn btn-sm btn-success" data-complete-recovery="${rec.id}">Mark Recovered</button>`
                : `<span class="badge RECOVERED">COMPLETED</span>`
            }
          </div>`
        : "";

      let actionBtn = "";
      if (m.status === "PENDING" || m.status === "VERIFYING") {
        actionBtn = `<button class="btn btn-primary btn-sm" data-verify-match="${m.id}">Verify Ownership</button>`;
      } else if (m.status === "ADMIN_REVIEW") {
        actionBtn = `
          <button class="btn btn-ghost btn-sm" data-admin-dismiss="${m.id}">Dismiss</button>
          <button class="btn btn-primary btn-sm" data-admin-approve="${m.id}">Admin: Approve &amp; Notify</button>`;
      }

      return `
      <article class="match-card">
        <div class="match-top">
          <div>
            <span class="badge ${esc(m.status)}">${esc(m.status)}</span>
            <span class="muted" style="margin-left:8px">Match #${m.id}</span>
          </div>
          <span class="score-pill">${fmtPct(m.total_score)} Confidence</span>
        </div>

        <div class="pair-grid">
          ${renderItemBox(m.lost_item, "Lost")}
          ${renderItemBox(m.found_item, "Found")}
        </div>

        <div class="bars-grid">
          <div class="bar-box">
            <span>Visual ${fmtPct(m.visual_score)}</span>
            <div class="bar-track"><div class="bar-fill" style="width:${fmtPct(m.visual_score)}"></div></div>
          </div>
          <div class="bar-box">
            <span>Text ${fmtPct(m.text_score)}</span>
            <div class="bar-track"><div class="bar-fill" style="width:${fmtPct(m.text_score)}"></div></div>
          </div>
          <div class="bar-box">
            <span>Spatial ${fmtPct(m.spatial_score)}</span>
            <div class="bar-track"><div class="bar-fill" style="width:${fmtPct(m.spatial_score)}"></div></div>
          </div>
          <div class="bar-box">
            <span>Time ${fmtPct(m.temporal_score)}</span>
            <div class="bar-track"><div class="bar-fill" style="width:${fmtPct(m.temporal_score)}"></div></div>
          </div>
        </div>

        <p class="muted">${esc(m.explanation)}</p>
        ${recoveryBlock}
        <div style="display:flex;justify-content:flex-end;gap:8px">${actionBtn}</div>
      </article>`;
    })
    .join("");
}

function renderInventory() {
  const grid = document.getElementById("inventory-grid");
  if (state.items.length === 0) {
    grid.innerHTML = `<div class="card"><p class="muted">No items match the current filter.</p></div>`;
    return;
  }
  grid.innerHTML = state.items
    .map(
      (it) => `
    <article class="inv-card">
      ${
        it.image_url
          ? `<img src="${esc(it.image_url)}" alt="${esc(it.title)}" />`
          : `<div style="height:140px;display:grid;place-items:center;background:#19223c;border-radius:8px;color:#64748b;font-size:0.82rem">No Photo</div>`
      }
      <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
        <span class="badge ${esc(it.report_type)}">${esc(it.report_type)}</span>
        <span class="badge ${esc(it.status)}">${esc(it.status)}</span>
      </div>
      <h3>${esc(it.title)}</h3>
      <p class="muted">${esc(it.description)}</p>
      <p class="muted" style="font-size:0.78rem">
        📍 ${esc(it.location_zone)} · 🕒 ${fmtTime(it.event_time)}
      </p>
    </article>`
    )
    .join("");
}

function renderAlerts() {
  const list = document.getElementById("alerts-list");
  if (state.notifications.length === 0) {
    list.innerHTML = `<p class="muted">No notifications yet.</p>`;
    return;
  }
  list.innerHTML = state.notifications
    .map(
      (n) => `
    <div class="alert-item ${n.is_read ? "" : "unread"}">
      <div class="log-meta">
        <strong>${esc(n.title)}</strong>
        <span class="log-time">${esc(n.recipient_role)} (${esc(n.recipient_contact)}) · ${fmtTime(n.created_at)}</span>
      </div>
      <p class="muted" style="margin-top:4px">${esc(n.message)}</p>
    </div>`
    )
    .join("");
}

async function openVerificationModal(matchId) {
  state.activeMatchId = matchId;
  const dialog = document.getElementById("verify-dialog");
  const qWrap = document.getElementById("verify-questions");
  const fb = document.getElementById("verify-feedback");
  fb.hidden = true;
  fb.className = "verify-feedback";
  qWrap.innerHTML = `<p class="muted">VerificationAgent is preparing ownership questions...</p>`;
  dialog.showModal();

  try {
    const ver = await api(`/api/matches/${matchId}/verify/start`, { method: "POST", body: "{}" });
    document.getElementById("verify-attempts").textContent = `Attempt ${ver.attempts || 0} / ${ver.max_attempts || 3}`;
    qWrap.innerHTML = ver.questions
      .map(
        (q) => `
      <label class="field">
        <span>${esc(q.prompt)}</span>
        <input type="text" name="${esc(q.id)}" required placeholder="Enter your answer..." />
      </label>`
      )
      .join("");
  } catch (err) {
    qWrap.innerHTML = `<p class="muted">Error: ${esc(err.message)}</p>`;
  }
}

function setupEventListeners() {
  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.addEventListener("click", async (e) => {
    const jump = e.target.closest("[data-jump]");
    if (jump) {
      switchTab(jump.dataset.jump);
      return;
    }
    const verifyBtn = e.target.closest("[data-verify-match]");
    if (verifyBtn) {
      await openVerificationModal(Number(verifyBtn.dataset.verifyMatch));
      return;
    }
    const recBtn = e.target.closest("[data-complete-recovery]");
    if (recBtn) {
      await api(`/api/recoveries/${recBtn.dataset.completeRecovery}/complete`, {
        method: "POST",
        body: "{}",
      });
      await refreshAll();
      return;
    }
    const adminApp = e.target.closest("[data-admin-approve]");
    if (adminApp) {
      await api(`/api/matches/${adminApp.dataset.adminApprove}/admin/approve`, {
        method: "POST",
        body: "{}",
      });
      await refreshAll();
      return;
    }
    const adminDis = e.target.closest("[data-admin-dismiss]");
    if (adminDis) {
      await api(`/api/matches/${adminDis.dataset.adminDismiss}/admin/dismiss`, {
        method: "POST",
        body: "{}",
      });
      await refreshAll();
    }
  });

  // Toggle private clues when report_type === 'found'
  document.querySelectorAll('input[name="report_type"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      const isFound = document.querySelector('input[name="report_type"]:checked').value === "found";
      document.getElementById("private-clues-wrap").hidden = !isFound;
    });
  });

  // Default datetime-local value to now
  const dtInput = document.getElementById("input-event-time");
  const nowLocal = new Date(Date.now() - new Date().getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
  dtInput.value = nowLocal;

  // Image upload preview
  const imgInput = document.getElementById("input-image");
  imgInput.addEventListener("change", () => {
    const file = imgInput.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      state.imageBase64 = reader.result;
      state.imageFilename = file.name;
      document.getElementById("image-preview").src = reader.result;
      document.getElementById("image-preview-wrap").hidden = false;
    };
    reader.readAsDataURL(file);
  });

  document.getElementById("btn-clear-image").addEventListener("click", () => {
    state.imageBase64 = "";
    state.imageFilename = "";
    imgInput.value = "";
    document.getElementById("image-preview-wrap").hidden = true;
  });

  // Submit report
  document.getElementById("report-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const fd = new FormData(form);
    const payload = Object.fromEntries(fd.entries());
    if (payload.event_time && payload.event_time.length === 16) {
      payload.event_time = new Date(payload.event_time).toISOString();
    }
    payload.image_base64 = state.imageBase64;
    payload.image_filename = state.imageFilename;

    const btn = document.getElementById("btn-submit-report");
    btn.disabled = true;
    btn.textContent = "Agents Analyzing...";

    try {
      const res = await api("/api/items", { method: "POST", body: JSON.stringify(payload) });
      const wfBox = document.getElementById("workflow-result");
      wfBox.innerHTML = `
        <div class="alert-item" style="margin-bottom:10px">
          <strong>Workflow ${esc(res.workflow_id)}</strong>
          <p class="muted">Created ${esc(res.item.report_type)} report #${res.item.id}. Matches discovered: <strong>${res.matches_created.length}</strong></p>
        </div>
        <div class="log-feed">
          ${res.agent_logs
            .map(
              (l) => `
            <div class="log-item">
              <div class="log-meta"><span class="log-agent">${esc(l.agent_name)}</span></div>
              <div>${esc(l.details)}</div>
            </div>`
            )
            .join("")}
        </div>`;

      form.reset();
      dtInput.value = nowLocal;
      state.imageBase64 = "";
      state.imageFilename = "";
      document.getElementById("image-preview-wrap").hidden = true;
      document.getElementById("private-clues-wrap").hidden = true;
      await refreshAll();
    } catch (err) {
      alert(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Submit & Run Detective Agents";
    }
  });

  // Verification modal submit & close
  const dialog = document.getElementById("verify-dialog");
  document.getElementById("btn-close-verify").addEventListener("click", () => dialog.close());
  document.getElementById("btn-cancel-verify").addEventListener("click", () => dialog.close());

  document.getElementById("verify-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const inputs = e.currentTarget.querySelectorAll("#verify-questions input");
    const answers = Array.from(inputs).map((inp) => ({ id: inp.name, answer: inp.value }));
    const fb = document.getElementById("verify-feedback");
    try {
      const res = await api(`/api/matches/${state.activeMatchId}/verify/submit`, {
        method: "POST",
        body: JSON.stringify({ answers }),
      });
      document.getElementById("verify-attempts").textContent = `Attempt ${res.attempts || 0} / ${res.max_attempts || 3}`;
      fb.hidden = false;
      fb.className = `verify-feedback ${res.verdict}`;
      fb.innerHTML = `
        <strong>Verdict: ${esc(res.verdict)} (${fmtPct(res.score)})</strong>
        <p style="margin:6px 0 0">${esc(res.reasoning)}</p>
        ${
          res.recovery
            ? `<p style="margin:8px 0 0"><strong>Pickup Code: ${esc(res.recovery.pickup_code)}</strong><br/>Desk: ${esc(res.recovery.desk_location)}</p>`
            : ""
        }`;
      await refreshAll();
    } catch (err) {
      fb.hidden = false;
      fb.className = "verify-feedback REJECTED";
      fb.innerHTML = `<strong>Blocked:</strong> ${esc(err.message)}`;
    }
  });

  // Inventory filters
  document.querySelectorAll(".filter-type").forEach((btn) => {
    btn.addEventListener("click", async () => {
      document.querySelectorAll(".filter-type").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.inventoryType = btn.dataset.type;
      await refreshAll();
    });
  });

  document.getElementById("inventory-search").addEventListener("input", async (e) => {
    state.inventoryQuery = e.target.value;
    await refreshAll();
  });

  // Mark alerts read & reset demo
  document.getElementById("btn-mark-read").addEventListener("click", async () => {
    await api("/api/notifications/read", { method: "POST", body: "{}" });
    await refreshAll();
  });

  document.getElementById("btn-reset-demo").addEventListener("click", async () => {
    await api("/api/demo/reset", { method: "POST", body: "{}" });
    await refreshAll();
  });
}

setupEventListeners();
refreshAll().catch((err) => console.error(err));
