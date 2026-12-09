// Tags: server, cli
// Links: triad/pwa/index.html, triad/server.py
// Queries: "how does the Triad PWA talk to the daemon APIs safely without XSS"

const VIEW_TITLES = {
  overview: "System Overview",
  route: "Zero-PAYG Route Studio",
  efficiency: "Efficiency & Ledger",
  strikes: "Strikes & Decision Log",
  doctor: "Profiles & Strict Doctor",
};

const TOKEN_STORAGE_KEY = "triad_server_token";
let activeView = "overview";
let deferredInstallPrompt = null;

function byId(id) {
  return document.getElementById(id);
}

function getToken() {
  try {
    return sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function setToken(token) {
  try {
    if (token) {
      sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  } catch (err) {
    console.warn("sessionStorage unavailable", err);
  }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined && text !== null) {
    node.textContent = String(text);
  }
  return node;
}

function clearNode(node) {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

async function apiRequest(path, options) {
  const headers = Object.assign({ Accept: "application/json" }, (options && options.headers) || {});
  const token = getToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  const resp = await fetch(path, Object.assign({}, options || {}, { headers }));
  const payload = await resp.json().catch(() => ({}));
  return { ok: resp.ok, status: resp.status, data: payload };
}

function makeBadge(label, tone) {
  return el("span", `badge badge-${tone || "muted"}`, label);
}

function renderKpiCards(container, cards) {
  clearNode(container);
  cards.forEach((item) => {
    const card = el("div", "kpi-card");
    card.appendChild(el("div", "kpi-label", item.label));
    card.appendChild(el("div", "kpi-value", item.value));
    if (item.sub) {
      card.appendChild(el("div", "kpi-sub", item.sub));
    }
    container.appendChild(card);
  });
}

function renderListRow(title, subtitle, rightNode) {
  const row = el("div", "list-row");
  const left = el("div");
  left.appendChild(el("div", "row-title", title));
  if (subtitle) {
    left.appendChild(el("div", "row-sub", subtitle));
  }
  row.appendChild(left);
  if (rightNode) {
    row.appendChild(rightNode);
  }
  return row;
}

function advisorTone(adv, circuits) {
  if (!adv.enabled) {
    return { label: "disabled", tone: "muted" };
  }
  const cState = (circuits[adv.name] && circuits[adv.name].state) || "closed";
  if (cState === "open") {
    return { label: "cooldown", tone: "warn" };
  }
  return { label: "ready", tone: "ok" };
}

function renderOverview(health) {
  byId("service-version").textContent = `v${health.version || "0.0.0"}`;
  const pill = byId("connection-pill");
  pill.textContent = health.auth_required ? (getToken() ? "Locked · Token Set" : "Locked · Auth Needed") : "Connected · Loopback";

  const advisors = health.advisors || [];
  const enabledCount = advisors.filter((a) => a.enabled).length;
  const subs = health.subsystems || {};
  const onlineSubs = Object.values(subs).filter(Boolean).length;
  const circuits = (health.circuits && health.circuits.advisors) || {};
  const openCircuits = Object.values(circuits).filter((c) => c && c.state === "open").length;

  renderKpiCards(byId("overview-kpis"), [
    { label: "Enabled Advisors", value: `${enabledCount}/${advisors.length}`, sub: "Zero-PAYG schema v3" },
    { label: "Subsystems Online", value: `${onlineSubs}/${Object.keys(subs).length}`, sub: "Loopback probes" },
    { label: "Open Circuits", value: String(openCircuits), sub: "Auto-failover armed" },
    { label: "Daemon Auth", value: health.auth_required ? "Bearer Token" : "Loopback Open", sub: health.service || "triad" },
  ]);

  const advList = byId("advisors-list");
  clearNode(advList);
  advisors.forEach((adv) => {
    const badgeInfo = advisorTone(adv, circuits);
    const meta = [adv.vendor || "custom", adv.billing || "unset", (adv.roles || []).join("/")].filter(Boolean).join(" · ");
    advList.appendChild(renderListRow(adv.display_name || adv.name, meta, makeBadge(badgeInfo.label, badgeInfo.tone)));
  });

  const subList = byId("subsystems-list");
  clearNode(subList);
  Object.entries(subs).forEach(([key, isUp]) => {
    subList.appendChild(renderListRow(key, isUp ? "Reachable on 127.0.0.1" : "Not listening", makeBadge(isUp ? "online" : "offline", isUp ? "ok" : "muted")));
  });
}

function showAuthNeeded(container, message) {
  clearNode(container);
  container.appendChild(el("div", "empty-state", message || "Unlock with TRIAD_SERVER_TOKEN to inspect local telemetry and reports."));
}

function renderStatsRows(container, rowsMap, totalCalls) {
  clearNode(container);
  const entries = Object.entries(rowsMap || {});
  if (!entries.length) {
    container.appendChild(el("div", "empty-state", "No recorded calls matching filter."));
    return;
  }
  entries.forEach(([name, stats]) => {
    const pct = totalCalls > 0 ? Math.max(4, Math.round((stats.calls / totalCalls) * 100)) : 4;
    const sub = `calls=${stats.calls} ok=${stats.ok} strikes=${stats.strikes} tokens=${stats.tokens.total}`;
    const row = renderListRow(name, sub, makeBadge(`${Math.round(stats.success_rate * 100)}% ok`, stats.failures ? "warn" : "ok"));
    const progress = document.createElement("progress");
    progress.className = "bar-progress";
    progress.max = 100;
    progress.value = pct;
    row.firstChild.appendChild(progress);
    container.appendChild(row);
  });
}

async function refreshEfficiency() {
  const params = new URLSearchParams({ format: "markdown" });
  const repoVal = byId("filter-repo").value.trim();
  const daysVal = byId("filter-days").value.trim();
  if (repoVal) {
    params.set("repo", repoVal);
  }
  if (daysVal) {
    params.set("days", daysVal);
  }
  const res = await apiRequest(`/efficiency?${params.toString()}`);
  const kpiBox = byId("efficiency-kpis");
  if (!res.ok) {
    showAuthNeeded(kpiBox, `Efficiency unavailable (${res.status}): ${res.data.error || "auth required"}`);
    clearNode(byId("eff-advisors"));
    clearNode(byId("eff-lanes"));
    byId("ledger-markdown").textContent = "";
    return;
  }
  const rep = res.data.report;
  const tot = rep.totals;
  const tok = tot.tokens;
  renderKpiCards(kpiBox, [
    { label: "Total Calls", value: String(tot.calls), sub: `${Math.round(tot.success_rate * 100)}% success · ${tot.cache_hits} cache hits` },
    { label: "Reported Tokens", value: String(tok.reported.input + tok.reported.output), sub: `cached=${tok.reported.cached}` },
    { label: "Estimated Tokens", value: String(tok.estimated.input + tok.estimated.output), sub: `${tok.not_metered.calls} not_metered, ${(tok.unavailable && tok.unavailable.calls) || 0} unavailable` },
    { label: "Task Strikes", value: String(rep.strikes.total), sub: `stopped=${rep.strikes.stopped_tasks}` },
  ]);
  renderStatsRows(byId("eff-advisors"), rep.by_advisor, tot.calls);
  renderStatsRows(byId("eff-lanes"), rep.by_lane, tot.calls);
  byId("ledger-markdown").textContent = res.data.markdown || "";
}

async function refreshStrikesAndDecisions() {
  const [sRes, dRes, vRes] = await Promise.all([
    apiRequest("/strikes"),
    apiRequest("/decision-log?limit=15"),
    apiRequest("/verdicts?limit=10"),
  ]);
  const sBox = byId("strikes-list");
  if (!sRes.ok) {
    showAuthNeeded(sBox, `Strikes locked (${sRes.status}).`);
  } else {
    clearNode(sBox);
    const items = sRes.data.strikes || [];
    if (!items.length) {
      sBox.appendChild(el("div", "empty-state", "Zero active or stopped task strikes."));
    }
    items.forEach((st) => {
      const tone = st.status === "stopped" ? "fail" : "warn";
      sBox.appendChild(renderListRow(st.prompt_preview || st.fingerprint, `${st.repo} · strikes=${st.strikes} · ${st.last_kind || ""}`, makeBadge(st.status, tone)));
    });
  }

  const dBox = byId("decisions-list");
  if (!dRes.ok) {
    showAuthNeeded(dBox, `Decision log locked (${dRes.status}).`);
    return;
  }
  clearNode(dBox);
  const blocks = dRes.data.entries || [];
  if (!blocks.length) {
    dBox.appendChild(el("div", "empty-state", "No recent decision log blocks."));
  }
  blocks.forEach((b) => {
    const tone = b.status === "failed" ? "fail" : b.status === "done" ? "ok" : "muted";
    dBox.appendChild(renderListRow(b.intent || b.id, `${b.project || "global"} · ${b.agent || ""}`, makeBadge(b.status, tone)));
  });

  if (vRes && vRes.ok && Array.isArray(vRes.data && vRes.data.verdicts)) {
    vRes.data.verdicts.forEach((v) => {
      const verdict = v.verdict || "INCONCLUSIVE";
      const tone = verdict === "APPROVED" ? "ok" : verdict === "REJECTED" ? "fail" : "warn";
      const meta = `${v.repo || "repo"} · ${v.lane || "coding"} · files=${v.total_files || 0}${v.omitted_count ? ` · omitted=${v.omitted_count}` : ""}`;
      dBox.appendChild(renderListRow(v.warning || `Review ${verdict}`, meta, makeBadge(verdict, tone)));
    });
  }
}

async function refreshDoctorAndProfiles() {
  const [docRes, profRes] = await Promise.all([apiRequest("/doctor?probe=0&strict=1"), apiRequest("/profiles")]);
  const docBox = byId("doctor-summary");
  if (!docRes.ok) {
    showAuthNeeded(docBox, `Doctor report locked (${docRes.status}).`);
  } else {
    clearNode(docBox);
    const rep = docRes.data;
    const strictBadge = byId("strict-badge");
    strictBadge.textContent = rep.strict_ok ? "STRICT OK" : "VIOLATION";
    strictBadge.className = `chip ${rep.strict_ok ? "badge-ok" : "badge-fail"}`;
    docBox.appendChild(renderListRow("Usable Advisors", (rep.usable_advisors || []).join(", ") || "None", makeBadge(rep.healthy ? "healthy" : "degraded", rep.healthy ? "ok" : "warn")));
    (rep.warnings || []).forEach((w) => {
      docBox.appendChild(renderListRow("Warning", w, makeBadge("warn", "warn")));
    });
  }

  const pBox = byId("profiles-list");
  if (!profRes.ok) {
    showAuthNeeded(pBox, `Profiles check locked (${profRes.status}).`);
    return;
  }
  clearNode(pBox);
  const prof = profRes.data;
  byId("profiles-badge").textContent = String(prof.status || "unknown").toUpperCase();
  const advMap = prof.advisors || {};
  Object.entries(advMap).forEach(([advName, info]) => {
    const tone = info.status === "up_to_date" || info.status === "synchronized" ? "ok" : "warn";
    pBox.appendChild(renderListRow(advName, `${info.dir || ""} · drifted=${info.drifted_count || 0}`, makeBadge(info.status, tone)));
  });
  (prof.drifted_items || []).forEach((item) => {
    pBox.appendChild(renderListRow(item.advisor || "profile", item.path || "", makeBadge(item.reason || "drift", "warn")));
  });
  if (prof.detail && !Object.keys(advMap).length && !(prof.drifted_items || []).length) {
    pBox.appendChild(el("div", "empty-state", prof.detail));
  }
}

function renderRouteResult(plan) {
  const box = byId("route-result");
  clearNode(box);
  const sel = plan.selected;
  if (!sel) {
    box.appendChild(el("div", "empty-state", `No advisor selected (${(plan.reasons || []).join("; ")})`));
    return;
  }
  box.appendChild(renderListRow(`Canonical Lane: ${plan.lane}`, (plan.reasons || []).join(" · "), makeBadge(plan.high_stakes ? "high_stakes" : "standard", plan.high_stakes ? "warn" : "ok")));
  box.appendChild(renderListRow(`Selected: ${sel.name}`, `vendor=${sel.vendor} · billing=${sel.billing} · effort=${sel.effort} · model=${sel.model || "default"}`, makeBadge(sel.probe_status || "default", "ok")));
  if (plan.blind_reviewers && plan.blind_reviewers.length) {
    const names = plan.blind_reviewers.map((r) => `${r.name} (${r.vendor})`).join(", ");
    box.appendChild(renderListRow("Blind Cross-Vendor Reviewers", names, makeBadge(`${plan.blind_reviewers.length} distinct`, "ok")));
  }
}

async function handleRouteSubmit(event) {
  event.preventDefault();
  const prompt = byId("route-prompt").value.trim();
  if (!prompt) {
    showAuthNeeded(byId("route-result"), "Enter a prompt to preview routing.");
    return;
  }
  const body = {
    prompt,
    role: byId("route-role").value,
    lane: byId("route-lane").value || null,
    strike: Number(byId("route-strike").value || 0),
  };
  const res = await apiRequest("/dispatch/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    showAuthNeeded(byId("route-result"), `Route preview failed (${res.status}): ${res.data.error || "check auth"}`);
    return;
  }
  renderRouteResult(res.data);
}

async function refreshActiveData() {
  const healthRes = await apiRequest("/health");
  if (healthRes.ok) {
    renderOverview(healthRes.data);
  }
  if (activeView === "efficiency") {
    await refreshEfficiency();
  } else if (activeView === "strikes") {
    await refreshStrikesAndDecisions();
  } else if (activeView === "doctor") {
    await refreshDoctorAndProfiles();
  }
}

function triggerRefresh() {
  void refreshActiveData().catch((err) => {
    console.warn("Refresh failed:", err);
  });
}

function switchView(viewName) {
  activeView = VIEW_TITLES[viewName] ? viewName : "overview";
  byId("active-view-title").textContent = VIEW_TITLES[activeView];
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${activeView}`);
  });
  document.querySelectorAll("[data-view]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-view") === activeView);
  });
  triggerRefresh();
}

function updateNetworkBadge() {
  byId("offline-banner").classList.toggle("hidden", navigator.onLine);
}

function initPwa() {
  document.querySelectorAll("[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.getAttribute("data-view")));
  });
  byId("refresh-btn").addEventListener("click", triggerRefresh);
  byId("auth-btn").addEventListener("click", () => byId("auth-panel").classList.toggle("hidden"));
  byId("save-token-btn").addEventListener("click", () => {
    setToken(byId("token-input").value.trim());
    byId("token-input").value = "";
    byId("auth-panel").classList.add("hidden");
    triggerRefresh();
  });
  byId("clear-token-btn").addEventListener("click", () => {
    setToken("");
    triggerRefresh();
  });
  byId("route-form").addEventListener("submit", (ev) => {
    void handleRouteSubmit(ev).catch((err) => console.warn("Route preview failed:", err));
  });
  byId("apply-eff-btn").addEventListener("click", () => {
    void refreshEfficiency().catch((err) => console.warn("Efficiency load failed:", err));
  });
  byId("copy-ledger-btn").addEventListener("click", () => {
    const text = byId("ledger-markdown").textContent || "";
    if (!text || !navigator.clipboard) {
      return;
    }
    void navigator.clipboard
      .writeText(text)
      .then(() => {
        byId("copy-status").textContent = "Copied!";
      })
      .catch((err) => console.warn("Copy failed:", err));
  });

  window.addEventListener("beforeinstallprompt", (ev) => {
    ev.preventDefault();
    deferredInstallPrompt = ev;
    byId("install-btn").classList.remove("hidden");
  });
  byId("install-btn").addEventListener("click", () => {
    if (!deferredInstallPrompt) {
      return;
    }
    const promptEv = deferredInstallPrompt;
    deferredInstallPrompt = null;
    byId("install-btn").classList.add("hidden");
    void Promise.resolve(promptEv.prompt()).catch((err) => console.warn("Install prompt error:", err));
  });

  window.addEventListener("online", updateNetworkBadge);
  window.addEventListener("offline", updateNetworkBadge);
  updateNetworkBadge();

  if ("serviceWorker" in navigator) {
    void navigator.serviceWorker.register("/sw.js").catch((err) => {
      console.warn("Service worker registration skipped:", err);
    });
  }
  triggerRefresh();
}

document.addEventListener("DOMContentLoaded", initPwa);
