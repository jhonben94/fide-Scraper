"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const state = {key: "", jobs: [], active: null, timer: null, noticeTimer: null, busy: false, generation: 0, controller: new AbortController()};
  const titles = {estado: "Estado", cobertura: "Cobertura", acciones: "Acciones", cache: "Caché"};
  const types = {"import-history": "Backfill histórico", "daily-change-sync": "Sincronización diaria", import: "Lista actual", "import-modality-flags": "Flags por modalidad"};
  const statuses = {queued: "En cola", running: "En curso", success: "Completado", failed: "Con errores"};
  const live = job => job && ["queued", "running"].includes(job.status);
  const count = number => Number(number || 0).toLocaleString("es-PY");
  const dateTime = value => value && !Number.isNaN(Date.parse(value)) ? new Date(value).toLocaleString("es-PY", {dateStyle: "short", timeStyle: "short"}) : "—";
  const monthName = value => new Date(value + "T12:00:00").toLocaleDateString("es-PY", {month: "short", year: "numeric"});
  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined && text !== null) element.textContent = text;
    if (className) element.className = className;
    return element;
  }
  const badge = (text, tone = "neutral") => node("span", text, "badge " + tone);
  function metric(target, label, value, note) {
    const card = node("article", null, "metric");
    card.append(node("p", label, "metric-label"), node("p", value, "metric-number"));
    if (note) card.append(node("p", note, "metric-note"));
    $(target).append(card);
  }
  function notice(message, failure = false) {
    clearTimeout(state.noticeTimer);
    $("notice").textContent = message;
    $("notice").className = "notice" + (failure ? " failure" : "");
    $("notice").hidden = false;
    state.noticeTimer = setTimeout(() => { $("notice").hidden = true; }, failure ? 12000 : 6000);
  }
  function stopPolling() { clearTimeout(state.timer); state.timer = null; }
  function controls() {
    document.querySelectorAll(".job-action").forEach(button => { button.disabled = Boolean(state.busy || state.active); });
    $("actions-busy").hidden = !state.active;
  }
  function endSession(message = "") {
    stopPolling();
    state.generation += 1;
    state.controller.abort();
    state.controller = new AbortController();
    state.key = ""; state.jobs = []; state.active = null; state.busy = false;
    try { sessionStorage.removeItem("fide-admin-key"); } catch (_) { /* Sin almacenamiento disponible. */ }
    $("dashboard").hidden = true; $("login-screen").hidden = false;
    $("api-key").value = ""; $("app-version").textContent = "";
    ["status-metrics", "active-job", "jobs-list", "coverage-rows", "coverage-metrics", "cache-list", "cache-metrics"].forEach(id => $(id).replaceChildren());
    $("coverage-warning").hidden = true; $("coverage-context").textContent = "";
    $("notice").hidden = true; $("login-error").textContent = message;
    if ($("confirm-dialog").open) $("confirm-dialog").close("cancel");
    $("api-key").focus();
  }
  async function api(path, {method = "GET", body} = {}, candidate = null) {
    const generation = state.generation;
    const key = candidate === null ? state.key : candidate;
    let response;
    try {
      response = await fetch("/admin" + path, {method, headers: {"X-API-Key": key, ...(body !== undefined ? {"Content-Type": "application/json"} : {})}, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store", credentials: "omit", signal: state.controller.signal});
    } catch (error) {
      if (error.name === "AbortError") throw error;
      throw new Error("No se pudo conectar con el servicio. Revisá la conexión e intentá de nuevo.");
    }
    let data;
    try { data = await response.json(); } catch (_) { throw new Error("El servicio devolvió una respuesta inesperada."); }
    if (generation !== state.generation || (candidate === null && key !== state.key)) throw new DOMException("Sesión cerrada", "AbortError");
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail.map(item => item.msg).join(" · ") : data.detail;
      const message = response.status + " · " + (typeof detail === "string" ? detail : "No se pudo completar la operación");
      if ([401, 403].includes(response.status) && candidate === null) endSession(message);
      const error = new Error(message); error.status = response.status; throw error;
    }
    return data;
  }
  function failure(error) { if (error.name !== "AbortError") notice(error.message, true); }
  function showSection() {
    const section = Object.hasOwn(titles, location.hash.slice(1)) ? location.hash.slice(1) : "estado";
    document.querySelectorAll(".page-section").forEach(element => { element.hidden = element.id !== "section-" + section; });
    document.querySelectorAll("[data-section]").forEach(link => {
      if (link.dataset.section === section) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
    });
    $("breadcrumb").textContent = titles[section];
  }
  function duration(job) {
    const seconds = Math.max(0, Math.round(((job.finished_at ? Date.parse(job.finished_at) : Date.now()) - Date.parse(job.started_at || job.created_at)) / 1000));
    if (!Number.isFinite(seconds)) return "—";
    return seconds < 60 ? seconds + " s" : seconds < 3600 ? Math.floor(seconds / 60) + " min " + seconds % 60 + " s" : Math.floor(seconds / 3600) + " h " + Math.floor(seconds % 3600 / 60) + " min";
  }
  function resultRow(parent, label, value) {
    const row = node("div", null, "job-result-row");
    row.append(node("span", label, "job-result-label"), node("span", value, "job-periods")); parent.append(row);
  }
  function renderStatus() {
    $("status-metrics").replaceChildren();
    metric("status-metrics", "SERVICIO", "Conectado", "Autenticación validada");
    metric("status-metrics", "PROCESOS ACTIVOS", state.active ? "1" : "0", "Una ejecución a la vez");
    metric("status-metrics", "ÚLTIMAS EJECUCIONES", count(state.jobs.length), "Desde el último reinicio");
    const errors = state.jobs.filter(job => job.status === "failed").length;
    metric("status-metrics", "CON ERRORES", count(errors), "En las últimas 20 ejecuciones");
    $("active-job").replaceChildren();
    $("active-badge").textContent = state.active ? statuses[state.active.status] : "Disponible";
    $("active-badge").className = "badge " + (state.active ? "warning" : "good");
    if (!state.active) {
      const idle = node("div", null, "active-idle");
      const copy = node("div"); copy.append(node("h3", "Todo listo para la próxima importación"), node("p", "Podés revisar la cobertura o iniciar un nuevo proceso desde Acciones.", "muted"));
      idle.append(node("span", "✓", "idle-symbol"), copy); $("active-job").append(idle);
    } else {
      const job = state.active, progress = job.progress;
      const heading = node("div", null, "active-title");
      heading.append(node("strong", types[job.type] || job.type), node("span", duration(job), "muted"));
      $("active-job").append(heading);
      const bar = node("progress"); bar.setAttribute("aria-label", "Progreso del proceso activo");
      if (progress && progress.total > 0) {
        bar.max = progress.total; bar.value = progress.processed + progress.skipped;
        $("active-job").append(bar, node("p", count(bar.value) + " de " + count(progress.total) + " meses revisados · " + count(progress.completed) + " confirmados · " + count(progress.skipped) + " omitidos · " + count(progress.failed) + " con error", "active-periods"));
        if (progress.active_periods.length) $("active-job").append(node("p", "En curso: " + progress.active_periods.join(", "), "muted small"));
      } else {
        $("active-job").append(bar, node("p", "El servicio está procesando la solicitud. El estado se actualiza cada 3 segundos.", "active-periods"));
      }
      $("active-job").append(node("p", "Inicio: " + dateTime(job.started_at || job.created_at), "muted small"));
    }
    const expanded = new Set([...$("jobs-list").querySelectorAll("details[open]")].map(element => element.dataset.jobId));
    $("jobs-list").replaceChildren();
    if (!state.jobs.length) $("jobs-list").append(node("p", "Todavía no hay procesos en esta sesión del servicio.", "empty"));
    state.jobs.forEach(job => {
      const card = node("details", null, "job-card"); card.dataset.jobId = job.job_id; card.open = expanded.has(job.job_id);
      const summary = node("summary"), heading = node("div", null, "job-heading");
      heading.append(node("strong", types[job.type] || job.type), node("span", dateTime(job.created_at) + " · " + duration(job), "muted"));
      summary.append(heading, badge(statuses[job.status] || job.status, job.status === "success" ? "good" : job.status === "failed" ? "bad" : "warning"), node("span", "⌄", "job-chevron"));
      const content = node("div", null, "job-content");
      resultRow(content, "Identificador", job.job_id);
      resultRow(content, "Parámetros", JSON.stringify(job.request || {}));
      if (job.result) {
        [["periods_imported", "Importados"], ["periods_failed", "Fallidos"], ["periods_not_published", "No publicados"], ["periods_skipped", "Omitidos"]].forEach(([key, label]) => {
          if (key in job.result) resultRow(content, label, job.result[key].map(item => typeof item === "object" ? item.period + ": " + item.error : item).join(", ") || "Ninguno");
        });
        const full = node("details"); full.append(node("summary", "Ver resultado completo"), node("pre", JSON.stringify(job.result, null, 2))); content.append(full);
      }
      if (job.error) content.append(node("p", job.error, "job-error"));
      if (job.type === "import-history" && (job.result?.periods_failed?.length || job.status === "failed")) {
        const retry = node("button", "Reintentar meses pendientes →", "secondary job-action"); retry.type = "button";
        retry.addEventListener("click", () => runOperation(async () => {
          const body = {...job.request, skip_completed: true};
          if (await confirmAction("Reintentar meses pendientes", historySummary(body) + "\nSe omitirán los meses con checkpoint confirmado.")) await launch("/import-history", body);
        })); content.append(retry);
      }
      card.append(summary, content); $("jobs-list").append(card);
    }); controls();
  }
  function schedulePoll() {
    stopPolling();
    if (state.key && state.active) state.timer = setTimeout(poll, 3000);
  }
  async function poll() {
    const id = state.active?.job_id;
    if (!state.key || !id) return;
    try {
      const job = await api("/jobs/" + encodeURIComponent(id));
      state.jobs = [job, ...state.jobs.filter(item => item.job_id !== id)].slice(0, 20);
      state.active = live(job) ? job : null;
      renderStatus();
      if (!state.active) {
        notice(job.status === "success" ? "Proceso completado." : "El proceso terminó con errores. Revisá su resultado.", job.status === "failed");
        await refreshAll();
      }
    } catch (error) {
      if (error.status === 404) { state.active = null; await refreshStatus().catch(failure); }
      else failure(error);
    } finally { schedulePoll(); }
  }
  async function refreshStatus() {
    const data = await api("/jobs?limit=20");
    state.jobs = data.jobs;
    state.active = data.jobs.find(job => job.job_id === data.active_job_id && live(job)) || null;
    renderStatus(); schedulePoll();
  }
  function coverageAlerts(row, previous) {
    const alerts = [];
    if (!row.players) alerts.push("Sin filas");
    if (!row.checkpoint) alerts.push("Sin checkpoint");
    if (previous?.players > 0 && row.players < previous.players * 0.9) alerts.push("Caída >10 %");
    if (row.players) [["with_games", "STD"], ["with_rapid_games", "RPD"], ["with_blitz_games", "BLZ"]].forEach(([key, name]) => { if (row[key] < row.players / 2) alerts.push(name + " <50 %"); });
    return alerts;
  }
  async function refreshCoverage() {
    const country = $("coverage-country").value.trim().toUpperCase(), since = $("coverage-since").value;
    const include_club_affiliates = $("coverage-clubs").checked ? "true" : "false";
    const data = await api("/history/coverage?" + new URLSearchParams({country, since, include_club_affiliates}));
    $("coverage-context").textContent = "Federación actual: " + data.country + " · Checkpoints del filtro " + (data.include_club_affiliates ? data.country + " + afiliados a clubes" : data.country) + " · Desde " + data.since;
    $("coverage-metrics").replaceChildren();
    metric("coverage-metrics", "MESES CONSULTADOS", count(data.months.length), "Hasta el mes actual");
    metric("coverage-metrics", "SIN FILAS", count(data.totals.months_without_rows), "Pendientes de importar");
    metric("coverage-metrics", "SIN CHECKPOINT", count(data.totals.months_without_checkpoint), "Sin confirmación del filtro");
    metric("coverage-metrics", "FECHAS FUERA DEL DÍA 1", count(data.totals.rows_not_day_one), "Todas las filas del historial");
    $("coverage-warning").hidden = data.totals.rows_not_day_one === 0;
    $("coverage-warning").textContent = "Atención: hay " + count(data.totals.rows_not_day_one) + " filas con fecha fuera del primer día del mes. Revisá la migración V54 antes de reprocesar.";
    $("coverage-rows").replaceChildren(); $("coverage-empty").hidden = data.months.length > 0;
    // Se compara en orden cronológico y se presenta el mes más reciente primero.
    const alerts = data.months.map((row, index) => coverageAlerts(row, data.months[index - 1]));
    [...data.months].reverse().forEach((row, reverseIndex) => {
      const warnings = alerts[data.months.length - reverseIndex - 1];
      const tr = node("tr", null, !row.players ? "row-danger" : warnings.length ? "row-warning" : "");
      tr.append(node("td", monthName(row.period)), node("td", count(row.players)));
      ["with_games", "with_rapid_games", "with_blitz_games"].forEach(key => tr.append(node("td", count(row[key]) + " / " + count(row.players))));
      const cp = node("td");
      if (row.checkpoint) {
        cp.append(badge("Confirmado", "good"), node("span", count(row.checkpoint.rows_upserted) + " upserts · " + count(row.checkpoint.rows_parsed) + " leídos", "checkpoint-details"), node("span", dateTime(row.checkpoint.completed_at), "checkpoint-details"), node("span", row.checkpoint.period_scope, "checkpoint-details"));
      } else cp.append(badge("Pendiente", "warning"));
      const cache = node("td"); cache.append(node("span", row.cache.map(kind => ({standard: "STD", rapid: "RPD", blitz: "BLZ"}[kind] || kind)).join(" · ") || "—", "muted"));
      const review = node("td"); const labels = node("div", null, "badge-row");
      warnings.forEach(text => labels.append(badge(text, text === "Sin filas" ? "bad" : "warning")));
      if (!warnings.length) labels.append(badge("Completo", "good"));
      review.append(labels); tr.append(cp, cache, review); $("coverage-rows").append(tr);
    });
  }
  const size = bytes => bytes >= 1024 * 1024 * 1024 ? (bytes / 1024 ** 3).toFixed(2) + " GB" : (bytes / 1024 ** 2).toFixed(2) + " MB";
  async function refreshCache() {
    const data = await api("/cache");
    $("cache-metrics").replaceChildren();
    metric("cache-metrics", "MESES EN CACHÉ", count(data.months.length), "Listas históricas descargadas");
    metric("cache-metrics", "ESPACIO UTILIZADO", size(data.size_bytes), "Archivos ZIP");
    metric("cache-metrics", "ARCHIVOS DISPONIBLES", count(data.months.reduce((sum, month) => sum + month.files.length, 0)), "Estándar, rápidas y blitz");
    $("cache-list").replaceChildren();
    if (!data.months.length) $("cache-list").append(node("p", "Todavía no hay ZIP históricos en caché.", "empty"));
    data.months.forEach(month => {
      const row = node("article", null, "cache-row"), info = node("div"), title = node("div", null, "cache-title");
      title.append(node("strong", monthName(month.period)), badge(count(month.files.length) + " ZIP", "good"));
      const kinds = node("div", null, "badge-row");
      month.files.forEach(file => { const item = badge(({standard: "Estándar", rapid: "Rápidas", blitz: "Blitz"}[file.kind] || file.kind) + " · " + size(file.size_bytes)); item.title = "Descarga: " + dateTime(file.downloaded_at); kinds.append(item); });
      info.append(title, kinds, node("p", "Última descarga: " + dateTime(month.downloaded_at), "cache-meta"));
      const actions = node("div", null, "cache-controls"), remove = node("button", "Borrar mes", "secondary danger-button job-action"); remove.type = "button";
      remove.addEventListener("click", () => runOperation(async () => {
        if (await confirmAction("Borrar caché de " + monthName(month.period), "Se eliminarán " + count(month.files.length) + " ZIP (" + size(month.size_bytes) + ").\nEl historial y sus checkpoints se conservan.")) {
          await api("/cache/" + encodeURIComponent(month.period), {method: "DELETE"});
          await Promise.all([refreshCache(), refreshCoverage()]); notice("Caché del mes eliminada.");
        }
      }));
      actions.append(node("span", size(month.size_bytes)), remove); row.append(info, actions); $("cache-list").append(row);
    }); controls();
  }
  async function refreshAll() {
    const results = await Promise.allSettled([refreshStatus(), refreshCoverage(), refreshCache()]);
    results.filter(result => result.status === "rejected").forEach(result => failure(result.reason));
  }
  async function openSession(candidate) {
    $("login-button").disabled = true; $("login-error").textContent = "";
    try {
      const ping = await api("/ping", {}, candidate);
      try { sessionStorage.setItem("fide-admin-key", candidate); } catch (_) { throw new Error("Habilitá el almacenamiento de sesión del navegador para ingresar."); }
      state.key = candidate; $("api-key").value = "";
      $("app-version").textContent = "Versión " + ping.version;
      $("login-screen").hidden = true; $("dashboard").hidden = false;
      showSection(); await refreshAll();
    } catch (error) {
      if (error.name !== "AbortError") {
        try { sessionStorage.removeItem("fide-admin-key"); } catch (_) { /* Sin almacenamiento. */ }
        $("login-error").textContent = error.message;
      }
    } finally { $("login-button").disabled = false; }
  }
  function confirmAction(title, summary, phrase = null) {
    $("confirm-title").textContent = title; $("confirm-summary").textContent = summary;
    $("confirm-phrase-field").hidden = !phrase; $("confirm-phrase").value = "";
    $("confirm-phrase-label").textContent = phrase ? "Escribí exactamente: " + phrase : "";
    $("confirm-accept").disabled = Boolean(phrase);
    $("confirm-phrase").oninput = () => { $("confirm-accept").disabled = $("confirm-phrase").value !== phrase; };
    const dialog = $("confirm-dialog"); dialog.returnValue = "cancel"; dialog.showModal();
    if (phrase) $("confirm-phrase").focus();
    return new Promise(resolve => dialog.addEventListener("close", () => resolve(dialog.returnValue === "accept" && (!phrase || $("confirm-phrase").value === phrase)), {once: true}));
  }
  async function runOperation(operation) {
    if (state.busy || state.active) return;
    state.busy = true; controls();
    try { await operation(); }
    catch (error) { failure(error); if (error.status === 409 && state.key) await refreshStatus().catch(failure); }
    finally { state.busy = false; controls(); }
  }
  const country = id => $(id).value.trim().toUpperCase();
  function historySummary(body) {
    return "Federación: " + (body.countries || []).join(", ") + (body.include_club_affiliates ? " + afiliados a clubes" : "") +
      "\nPeríodo: " + (body.since ? "desde " + body.since.slice(0, 7) + " hasta hoy" : body.period ? body.period.slice(0, 7) : "según la corrida anterior") +
      "\nMeses en paralelo: " + (body.workers || 1) + "\n" + (body.skip_completed ? "Se omiten los meses completados." : "Se reprocesan también los meses completados.") +
      "\nCaché: " + (body.no_cache ? "descargar nuevamente" : "reutilizar descargas disponibles");
  }
  async function launch(path, body) {
    const job = await api(path, {method: "POST", body});
    state.active = job; state.jobs = [job, ...state.jobs.filter(item => item.job_id !== job.job_id)].slice(0, 20);
    renderStatus(); schedulePoll(); location.hash = "estado"; notice("Proceso encolado. Podés seguir su avance aquí.");
  }
  function form(id, handler) { $(id).addEventListener("submit", event => { event.preventDefault(); runOperation(handler); }); }
  $("login-form").addEventListener("submit", event => { event.preventDefault(); openSession($("api-key").value.trim()); });
  $("logout").addEventListener("click", () => endSession());
  $("refresh-status").addEventListener("click", () => refreshStatus().catch(failure));
  $("refresh-cache").addEventListener("click", () => refreshCache().catch(failure));
  $("coverage-form").addEventListener("submit", event => { event.preventDefault(); refreshCoverage().catch(failure); });
  $("history-mode").addEventListener("change", () => { $("history-month-label").textContent = $("history-mode").value === "since" ? "Desde" : "Mes específico"; });
  form("history-form", async () => {
    const body = {countries: [country("history-country")], include_club_affiliates: $("history-clubs").checked, skip_completed: $("history-skip").checked, workers: Number($("history-workers").value), no_cache: $("history-no-cache").checked};
    body[$("history-mode").value] = $("history-month").value + "-01";
    if (await confirmAction("Iniciar backfill histórico", historySummary(body))) await launch("/import-history", body);
  });
  form("daily-form", async () => {
    const body = {countries: [country("daily-country")], include_club_affiliates: $("daily-clubs").checked};
    if (await confirmAction("Iniciar sincronización diaria", "Se actualizará el historial del mes actual para " + body.countries[0] + (body.include_club_affiliates ? " y afiliados a clubes." : ".") + "\nSe descargarán las tres listas actuales de FIDE.")) await launch("/sync-daily", body);
  });
  form("catalog-form", async () => {
    const body = {countries: [country("catalog-country")], include_club_affiliates: $("catalog-clubs").checked, export_json: true, export_csv: true};
    if (await confirmAction("Importar lista actual", "Se actualizará el catálogo de jugadores para " + body.countries[0] + (body.include_club_affiliates ? " y afiliados a clubes." : ".") + "\nSe generarán las exportaciones JSON y CSV.")) await launch("/import", body);
  });
  form("reset-form", async () => {
    const body = {country: country("reset-country"), since: $("reset-since").value, include_club_affiliates: $("reset-clubs").checked};
    const preview = await api("/history/checkpoints/reset", {method: "POST", body: {...body, dry_run: true}});
    if (!preview.count) { notice("No hay checkpoints para borrar con ese filtro."); return; }
    if (await confirmAction("Borrar " + count(preview.count) + " checkpoints", "Federación: " + preview.country + (preview.include_club_affiliates ? " + afiliados a clubes" : "") + "\nDesde: " + preview.since + "\nLos datos del historial y los checkpoints diarios se conservan.", preview.confirmation)) {
      const result = await api("/history/checkpoints/reset", {method: "POST", body: {...body, dry_run: false, confirm: preview.confirmation}});
      notice("Se borraron " + count(result.count) + " checkpoints."); await refreshCoverage();
    }
  });
  const now = new Date(), maxMonth = now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0");
  document.querySelectorAll('input[type="month"]').forEach(input => { input.min = "2000-01"; input.max = maxMonth; });
  window.addEventListener("hashchange", showSection);
  window.addEventListener("pagehide", () => { stopPolling(); state.controller.abort(); });
  window.addEventListener("pageshow", event => { if (event.persisted && state.key) { state.controller = new AbortController(); refreshAll(); } });
  let stored = null;
  try { stored = sessionStorage.getItem("fide-admin-key"); } catch (_) { /* El ingreso mostrará cómo habilitar la sesión. */ }
  if (stored) openSession(stored); else $("api-key").focus();
})();
