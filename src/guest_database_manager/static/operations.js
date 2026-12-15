const interviewForm = document.getElementById("interview-form");
const interviewSubmitButton = document.getElementById("interview-submit-button");
const interviewResetButton = document.getElementById("interview-reset-button");
const interviewCreateTool = document.getElementById("interview-create-tool");
const interviewMessage = document.getElementById("interview-message");
const reminderMessage = document.getElementById("reminder-message");
const reminderList = document.getElementById("reminder-list");
const interviewList = document.getElementById("interview-list");
const reminderSearchInput = document.getElementById("reminder-search");
const reminderResultsMeta = document.getElementById("reminder-results-meta");
const reminderLoadMoreButton = document.getElementById("reminder-load-more");
const reminderPresetButtons = Array.from(document.querySelectorAll("[data-reminder-preset]"));
const interviewSearchInput = document.getElementById("interview-search");
const interviewYearFilter = document.getElementById("interview-year-filter");
const interviewConfirmationFilter = document.getElementById("interview-confirmation-filter");
const interviewSort = document.getElementById("interview-sort");
const interviewResultsMeta = document.getElementById("interview-results-meta");
const interviewLoadMoreButton = document.getElementById("interview-load-more");
const interviewPresetButtons = Array.from(document.querySelectorAll("[data-interview-preset]"));
window.PerformanceUtils?.installSavedViews(document.getElementById("operations-saved-views"), "operations");
const refreshButton = document.getElementById("operations-refresh-button");
const syncCalendarButton = document.getElementById("sync-calendar-button");
const backupDataButton = document.getElementById("backup-data-button");
const operationsWeeklyOutreach = document.getElementById("operations-weekly-outreach");
const operationsAlerts = document.getElementById("operations-alerts");
const workspaceActionQueue = document.getElementById("workspace-action-queue");
const operationsTeamMembers = document.getElementById("operations-team-members");
const outboxHealth = document.getElementById("outbox-health");
const outboxFailures = document.getElementById("outbox-failures");
const outboxDeliveries = document.getElementById("outbox-deliveries");
const outboxMessage = document.getElementById("outbox-message");
const operationsMetrics = document.getElementById("operations-metrics");
const operationsTabButtons = Array.from(document.querySelectorAll("[data-operations-tab]"));
const operationsTabPanels = Array.from(document.querySelectorAll("[data-operations-panel]"));
const IS_FILE_PROTOCOL = window.location.protocol === "file:";

let latestOperationsPayload = { interviews: [], reminder_candidates: [], stats: {} };
let activeReminderPreset = "all";
let activeInterviewPreset = "upcoming";
let activeInterviewEditorId = null;
let activeInterviewFeedback = { id: null, text: "", tone: "" };
let activeInterviewActionFeedback = { id: null, text: "", tone: "" };
let visibleReminderCount = 8;
let visibleInterviewCount = 10;
let activeOperationsTab = "upcoming_interviews";
let calendarReadOnlyMode = false;
const OPERATIONS_PAYLOAD_CACHE_KEY = "mirror-talk-operations-payload";

const REMINDER_PAGE_SIZE = 8;
const INTERVIEW_PAGE_SIZE = 10;

function readCachedPayload(cacheKey) {
  return null;
}

function storeCachedPayload(cacheKey, payload) {
  // Operational records remain in memory only; browser storage is not an
  // appropriate cache for guest contact and scheduling details.
}

function dashboardCsrfToken() {
  const item = document.cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith("dashboard_csrf="));
  return item ? decodeURIComponent(item.split("=", 2)[1] || "") : "";
}

function dashboardRequestHeaders(options = {}, isReadRequest = false) {
  return {
    "Content-Type": "application/json",
    ...(options.headers || {}),
    ...(!isReadRequest ? { "X-CSRF-Token": dashboardCsrfToken() } : {}),
  };
}

function redirectToDashboardLogin() {
  const next = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  window.location.assign(`/dashboard-login?next=${encodeURIComponent(next)}`);
}

const stats = {
  interviewsTotal: document.getElementById("ops-interviews-total"),
  interviewsPending: document.getElementById("ops-interviews-pending"),
  interviewsConfirmed: document.getElementById("ops-interviews-confirmed"),
  remindersDue: document.getElementById("ops-reminders-due"),
};

function buildScopedLink(path, value) {
  return `${path}?q=${encodeURIComponent(value || "")}`;
}

function setOperationsTab(tabName) {
  activeOperationsTab = tabName;
  operationsTabButtons.forEach((button) => {
    const isActive = button.dataset.operationsTab === tabName;
    button.classList.toggle("active", isActive);
    button.setAttribute("aria-selected", isActive ? "true" : "false");
    button.setAttribute("tabindex", isActive ? "0" : "-1");
  });
  operationsTabPanels.forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.operationsPanel === tabName);
  });
}

async function fetchJSON(url, options = {}) {
  const isReadRequest = !options.method || String(options.method).toUpperCase() === "GET";
  let lastError = null;
  const requestTimeoutMs = options.timeoutMs || (isReadRequest ? 20000 : 30000);
  const {timeoutMs, ...fetchOptions} = options;

  for (let attempt = 0; attempt < (isReadRequest ? 2 : 1); attempt += 1) {
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), requestTimeoutMs);
    try {
      const response = await fetch(url, {
        credentials: "same-origin",
        signal: controller.signal,
        ...fetchOptions,
        headers: dashboardRequestHeaders(fetchOptions, isReadRequest),
      });

      const rawText = await response.text();
      let data = {};
      if (rawText) {
        try {
          data = JSON.parse(rawText);
        } catch (error) {
          data = { error: rawText.trim() };
        }
      }
      if (!response.ok) {
        if (response.status === 401) redirectToDashboardLogin();
        throw new Error(data.error || `Request failed (${response.status})`);
      }
      window.clearTimeout(timeoutId);
      return data;
    } catch (error) {
      window.clearTimeout(timeoutId);
      if (error.name === "AbortError") {
        lastError = new Error("This request took too long. Please refresh and try again.");
      } else {
        lastError = error;
      }
      if (!isReadRequest || attempt > 0) {
        break;
      }
      await new Promise((resolve) => window.setTimeout(resolve, 350));
    }
  }

  throw lastError || new Error("Request failed");
}

async function downloadSystemBackup() {
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 120000);
  try {
    const response = await fetch("/api/system/backup", {
      method: "POST",
      credentials: "same-origin",
      headers: dashboardRequestHeaders({}, false),
      body: JSON.stringify({}),
      signal: controller.signal,
    });
    if (!response.ok) {
      let errorText = "Backup request failed";
      try {
        const payload = await response.json();
        errorText = payload.error || errorText;
      } catch (error) {
        // Ignore JSON parse errors and keep default message.
      }
      throw new Error(errorText);
    }

    const blob = await response.blob();
    const disposition = response.headers.get("Content-Disposition") || "";
    const match = disposition.match(/filename=\"([^\"]+)\"/i);
    const filename = (match && match[1]) ? match[1] : `mirror-talk-backup-${new Date().toISOString().replaceAll(":", "-")}.zip`;
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(objectUrl);
    return filename;
  } catch (error) {
    if (error.name === "AbortError") {
      throw new Error("Backup is taking longer than expected. Please try again.");
    }
    throw error;
  } finally {
    window.clearTimeout(timeoutId);
  }
}

function setMessage(node, text, tone = "") {
  if (!node) return;
  node.textContent = text;
  node.className = `message ${tone}`.trim();
}

function enforceHostedMode() {
  if (!IS_FILE_PROTOCOL) {
    return false;
  }
  const warning = "This page is opened as a local file, so interactive actions are unavailable. Please use the live app URL (for example: https://.../operations).";
  setMessage(interviewMessage, warning, "error");
  setMessage(reminderMessage, warning, "error");
  document.querySelectorAll("button, input, select, textarea").forEach((element) => {
    element.disabled = true;
  });
  return true;
}

function confirmCriticalAction(message) {
  return window.confirm(message);
}

function promptExactMatch(label, subject) {
  const typedValue = window.prompt(`Type "${label}" to ${subject}.`);
  if (typedValue === null) {
    return null;
  }
  return typedValue.trim() === label ? typedValue.trim() : false;
}

function normalizeText(value) {
  return String(value || "").trim().toLowerCase();
}

function escapeHtml(value) {
  return String(value || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function renderAuditTimeline(events) {
  if (!events.length) return "<p>No activity has been recorded yet.</p>";
  return `<ol class="activity-timeline">${events.map((event) => `
    <li><strong>${escapeHtml(String(event.event_type || "updated").replaceAll("_", " "))}</strong>
    <span>${escapeHtml(event.created_at || "")}</span>
    <p>${escapeHtml(event.actor || "system")} via ${escapeHtml(event.source || "application")}${event.reason ? ` — ${escapeHtml(event.reason)}` : ""}</p></li>
  `).join("")}</ol>`;
}

function renderLinkedValue(value, fallback = "Not set") {
  const text = String(value || "").trim();
  if (!text) {
    return escapeHtml(fallback);
  }
  if (/^https?:\/\//i.test(text)) {
    return `<a class="inline-link" href="${escapeHtml(text)}" target="_blank" rel="noopener">${escapeHtml(text)}</a>`;
  }
  if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(text)) {
    return `<a class="inline-link" href="mailto:${escapeHtml(text)}">${escapeHtml(text)}</a>`;
  }
  return escapeHtml(text);
}

function formatDateTime(value) {
  if (!value) return "Not set";
  const normalized = String(value).replace(" ", "T");
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("en-GB", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatDateForDateTimeInput(value) {
  if (!value) return "";
  return String(value).replace(" ", "T").slice(0, 16);
}

function formatConfirmationStatus(value) {
  const labels = {
    pending: "Pending reply",
    confirmed: "Confirmed",
    tentative: "Tentative",
    declined: "Declined",
    reschedule_requested: "Reschedule requested",
  };
  return labels[normalizeText(value)] || value || "Pending reply";
}

function formatInterviewStatus(value) {
  const labels = {
    scheduled: "Scheduled",
    cancelled: "Cancelled",
  };
  return labels[normalizeText(value)] || value || "Scheduled";
}

function confirmationSlaLabel(interview) {
  if (normalizeText(interview.confirmation_status) === "confirmed") return "Met";
  const scheduled = parseDate(interview.scheduled_for);
  if (!scheduled) return "Unknown";
  const hoursRemaining = (scheduled.getTime() - Date.now()) / 3600000;
  if (hoursRemaining < 0) return "Breached (interview passed)";
  if (hoursRemaining <= 72) return "At risk (under 72 hours)";
  return "Within SLA";
}

function formatReminderStatus(value) {
  const labels = {
    not_scheduled: "Not sent yet",
    queued: "Queued",
    sent: "Sent",
  };
  return labels[normalizeText(value)] || value || "Not sent yet";
}

function parseDate(value) {
  if (!value) return null;
  const date = new Date(String(value).replace(" ", "T"));
  return Number.isNaN(date.getTime()) ? null : date;
}

function getYearValue(value) {
  const date = parseDate(value);
  return date ? String(date.getFullYear()) : "";
}

function updateResultsMeta(node, matched, total, visible, emptyMessage, filteredMessage) {
  if (!total) {
    node.textContent = emptyMessage;
    return;
  }
  if (matched === total && visible === matched) {
    node.textContent = `Showing all ${total} item${total === 1 ? "" : "s"}.`;
    return;
  }
  const filterText = matched < total ? `${matched} of ${total} items match the current view.` : `${matched} items match the current view.`;
  const visibleText = visible < matched ? ` Displaying ${visible} right now.` : "";
  node.textContent = `${filterText}${visibleText} ${filteredMessage}`.trim();
}

function updatePresetButtons(buttons, activeValue, dataName) {
  buttons.forEach((button) => {
    button.classList.toggle("active", button.dataset[dataName] === activeValue);
  });
}

function createFieldMarkup(label, inputMarkup, fullWidth = false) {
  return `
    <label class="${fullWidth ? "full-width" : ""}">
      <span>${label}</span>
      ${inputMarkup}
    </label>
  `;
}

function actionFeedbackMarkup(feedback) {
  if (!feedback?.text) {
    return "";
  }
  return `<p class="composer-feedback ${feedback.tone || ""}">${feedback.text}</p>`;
}

function renderSkeletonCards(container, count = 3) {
  if (!container) return;
  container.innerHTML = Array.from({ length: count }).map(() => `
    <article class="operations-card skeleton-card" aria-hidden="true">
      <div class="skeleton-line medium"></div>
      <div class="skeleton-line short"></div>
      <div class="skeleton-line long"></div>
      <div class="skeleton-line long"></div>
    </article>
  `).join("");
}

function renderWeeklyOutreachPanel() {
  if (!operationsWeeklyOutreach) {
    return;
  }
  const weeklyOutreach = latestOperationsPayload.weekly_outreach || {};
  const spotlight = weeklyOutreach.spotlight_episode;
  const summary = weeklyOutreach.spotlight_summary;
  const socialFocus = (weeklyOutreach.social_focus || [])
    .map((item) => `<li><strong>${item.day}</strong>: ${item.theme}</li>`)
    .join("");

  operationsWeeklyOutreach.innerHTML = `
    <div class="insight-stack">
      <strong class="insight-label">How to use this panel</strong>
      <ul>
        <li>Use this as a weekly reference while you manage interviews and confirmations.</li>
        <li>Do not try to complete outreach here. The actual episode checklist lives in Release Planning.</li>
        <li>If the spotlight episode is already launching this week, let it guide what Tuesday to Friday promotion should happen around it.</li>
      </ul>
    </div>
    ${spotlight ? `
      <div class="insight-stack">
        <strong class="insight-label">Current release spotlight</strong>
        <p><strong>${spotlight.episode_title || spotlight.topic || "Upcoming episode"}</strong> · ${spotlight.guest_name || "Guest not set"}</p>
        <p>Release: ${formatDateTime(spotlight.release_date)}</p>
        ${summary ? `<p><strong>${summary.progress_label}</strong><br />${summary.next_step || ""}</p>` : ""}
      </div>
    ` : `
      <div class="insight-stack">
        <strong class="insight-label">Current release spotlight</strong>
        <p>No scheduled or newly released episode is active right now, so this week is best used for preparation, guest confirmations, and queue cleanup.</p>
      </div>
    `}
    <div class="insight-stack">
      <strong class="insight-label">Daily social focus</strong>
      <ul>${socialFocus}</ul>
    </div>
  `;
}

function renderOperationsAlerts() {
  if (!operationsAlerts) {
    return;
  }
  const alerts = latestOperationsPayload.booking_alerts || {};
  const doubleBookings = alerts.double_bookings || [];
  const cleanup = alerts.calendar_cleanup || [];
  const missingCalendar = alerts.calendar_missing || [];
  const missingConfirmation = alerts.confirmation_missing || [];

  if (!doubleBookings.length && !cleanup.length && !missingCalendar.length && !missingConfirmation.length) {
    operationsAlerts.innerHTML = `
      <div class="insight-stack">
        <strong class="insight-label">No urgent calendar risks</strong>
        <p>No duplicate future guest bookings or stale cancelled calendar slots are showing right now.</p>
      </div>
    `;
    return;
  }

  operationsAlerts.innerHTML = `
    ${calendarReadOnlyMode ? `
      <div class="insight-stack caution">
        <strong class="insight-label">Google Calendar is read-only</strong>
        <p>Your current Google token can sync interviews, but it cannot remove calendar events. The destructive cleanup buttons are disabled until the token is re-authorized with write permission.</p>
      </div>
    ` : ""}
    ${doubleBookings.length ? `
      <div class="insight-stack caution">
        <strong class="insight-label">Possible duplicate guest bookings</strong>
        <p>Use the <strong>Booking Risks</strong> preset below to jump straight to the affected interview cards.</p>
        <div class="stack-list">
          ${doubleBookings.map((alert) => `
            <div class="mini-card">
              <strong>${alert.guest_name}</strong>
              <p>${Number(alert.count || 0)} future bookings are holding space for the same guest.</p>
              <ul>
                ${alert.interviews.map((item) => `<li>${item.title || "Mirror Talk interview"} · ${formatDateTime(item.scheduled_for)}</li>`).join("")}
              </ul>
            </div>
          `).join("")}
        </div>
      </div>
    ` : ""}
    ${cleanup.length ? `
      <div class="insight-stack caution">
        <strong class="insight-label">Calendar cleanup needed</strong>
        <p>Use the <strong>Booking Risks</strong> preset below to focus on interviews that may still be blocking dates.</p>
        <div class="stack-list">
          ${cleanup.map((item) => `
            <div class="mini-card">
              <strong>${item.guest_name || "Guest"}</strong>
              <p>${escapeHtml(item.title || "Mirror Talk interview")} · ${escapeHtml(formatDateTime(item.scheduled_for))}</p>
              <p>${escapeHtml(item.reason)}</p>
              <button type="button" class="ghost-button small-button" data-alert-action="remove-calendar" data-interview-id="${item.id}">Remove From Google Calendar</button>
            </div>
          `).join("")}
        </div>
      </div>
    ` : ""}
    ${missingCalendar.length ? `
      <div class="insight-stack caution">
        <strong class="insight-label">Guest bookings missing from Google Calendar</strong>
        <p>These bookings were accepted from guest links but are not linked to calendar events. Review each booking before creating the missing event.</p>
        <div class="stack-list">
          ${missingCalendar.map((item) => `
            <div class="mini-card">
              <strong>${escapeHtml(item.guest_name || "Guest")}</strong>
              <p>${escapeHtml(item.title || "Mirror Talk interview")} · ${escapeHtml(formatDateTime(item.scheduled_for))}</p>
              <p>${escapeHtml(item.reason)}</p>
              <button type="button" class="secondary-button small-button" data-alert-action="create-calendar" data-interview-id="${Number(item.id)}">Create Google Calendar Event</button>
            </div>
          `).join("")}
        </div>
      </div>
    ` : ""}
    ${missingConfirmation.length ? `
      <div class="insight-stack caution">
        <strong class="insight-label">Guest bookings missing confirmation records</strong>
        <p>Review these historical bookings before contacting anyone. New bookings are recovered automatically through the outbox.</p>
        <div class="stack-list">
          ${missingConfirmation.map((item) => `
            <div class="mini-card">
              <strong>${escapeHtml(item.guest_name || "Guest")}</strong>
              <p>${escapeHtml(item.title || "Mirror Talk interview")} · ${escapeHtml(formatDateTime(item.scheduled_for))}</p>
              <p>${escapeHtml(item.reason)}</p>
            </div>
          `).join("")}
        </div>
      </div>
    ` : ""}
  `;

  operationsAlerts.querySelectorAll("[data-alert-action='create-calendar']").forEach((button) => {
    button.addEventListener("click", async () => {
      const interviewId = button.dataset.interviewId;
      if (!confirmCriticalAction("Create the missing Google Calendar event for this confirmed guest booking?")) return;
      button.disabled = true;
      button.textContent = "Creating...";
      try {
        await fetchJSON(`/api/interviews/${interviewId}/create-calendar-event`, {
          method: "POST",
          body: JSON.stringify({}),
        });
        setMessage(interviewMessage, "Created and linked the missing Google Calendar event.", "success");
        await loadOperations();
      } catch (error) {
        setMessage(interviewMessage, error.message, "error");
        button.disabled = false;
        button.textContent = "Create Google Calendar Event";
      }
    });
  });

  operationsAlerts.querySelectorAll("[data-alert-action='remove-calendar']").forEach((button) => {
    if (calendarReadOnlyMode) {
      button.disabled = true;
      button.title = "Google Calendar removal is unavailable with the current token permissions.";
      return;
    }
    button.addEventListener("click", async () => {
      const interviewId = button.dataset.interviewId;
      button.disabled = true;
      button.textContent = "Removing...";
      try {
        await fetchJSON(`/api/interviews/${interviewId}/remove-from-calendar`, {
          method: "POST",
          body: JSON.stringify({}),
        });
        setMessage(interviewMessage, "Removed the cancelled booking from Google Calendar.", "success");
        await loadOperations();
      } catch (error) {
        setMessage(interviewMessage, error.message, "error");
        button.disabled = false;
        button.textContent = "Remove From Google Calendar";
      }
    });
  });
}

function renderOutboxConsole() {
  if (!outboxHealth || !outboxFailures) return;
  const outbox = latestOperationsPayload.outbox || {};
  const health = outbox.health || {};
  const failures = outbox.failures || [];
  const deliveries = outbox.deliveries || [];
  const pending = Number(health.pending || 0) + Number(health.retrying || 0);
  const terminal = Number(health.dead_letter || 0) + Number(health.failed || 0) + Number(health.preflight_failed || 0);

  outboxHealth.innerHTML = `
    <div class="delivery-health-grid">
      <div class="mini-card"><span>Waiting</span><strong>${pending}</strong></div>
      <div class="mini-card"><span>Sending</span><strong>${Number(health.sending || 0)}</strong></div>
      <div class="mini-card ${Number(health.overdue || 0) ? "caution" : ""}"><span>Overdue</span><strong>${Number(health.overdue || 0)}</strong></div>
      <div class="mini-card ${terminal ? "caution" : ""}"><span>Needs review</span><strong>${terminal}</strong></div>
    </div>
  `;

  if (!failures.length) {
    outboxFailures.innerHTML = `<div class="insight-stack"><strong class="insight-label">No terminal delivery failures</strong><p>The worker has no messages waiting for manual recovery.</p></div>`;
  } else {
    outboxFailures.innerHTML = failures.map((item) => `
      <article class="mini-card outbox-failure-card">
        <div>
          <strong>${escapeHtml(item.email_type || "Email delivery")}</strong>
          <p>${escapeHtml(item.sent_to || "Recipient unavailable")} · ${escapeHtml(item.failure_source === "preflight" ? "needs recipient details" : (item.status || "failed"))}</p>
          <p>${escapeHtml(item.last_error || "No provider error was recorded.")}</p>
          <small>Attempts: ${Number(item.attempts || 0)} / ${Number(item.max_attempts || 0)} · Correlation: ${escapeHtml(item.correlation_id || "not set")}</small>
        </div>
        ${item.status === "dead_letter" && item.failure_source !== "preflight" ? `<button type="button" class="secondary-button" data-outbox-retry="${Number(item.id)}">Retry reviewed item</button>` : ""}
      </article>
    `).join("");
  }

  if (outboxDeliveries) {
    outboxDeliveries.innerHTML = deliveries.length ? `
      <div class="section-heading"><p class="eyebrow">Recent messages</p><h3>Provider delivery status</h3></div>
      ${deliveries.map((item) => `
        <article class="mini-card outbox-failure-card">
          <div>
            <strong>${escapeHtml(item.subject || item.email_type || "Email")}</strong>
            <p>${escapeHtml(item.sent_to || "Recipient unavailable")} · Queue: ${escapeHtml(item.status || "queued")} · Delivery: ${escapeHtml(item.delivery_status || "queued")}</p>
            <small>Provider ID: ${escapeHtml(item.provider_message_id || "awaiting provider acceptance")}${item.last_event_at ? ` · Updated: ${escapeHtml(item.last_event_at)}` : ""}</small>
            ${item.delivery_detail ? `<p>${escapeHtml(item.delivery_detail)}</p>` : ""}
          </div>
        </article>
      `).join("")}
    ` : "";
  }

  outboxFailures.querySelectorAll("[data-outbox-retry]").forEach((button) => {
    button.addEventListener("click", async () => {
      const outboxId = Number(button.dataset.outboxRetry || 0);
      if (!outboxId || !confirmCriticalAction("Return this reviewed delivery to the automated retry queue?")) return;
      button.disabled = true;
      setMessage(outboxMessage, "Returning delivery to the retry queue...", "pending");
      try {
        await fetchJSON(`/api/outbox/${outboxId}/retry`, { method: "POST", body: JSON.stringify({}) });
        setMessage(outboxMessage, "Delivery returned to the retry queue.", "success");
        await loadOperations();
      } catch (error) {
        button.disabled = false;
        setMessage(outboxMessage, error.message, "error");
      }
    });
  });
}

function renderOperationalMetrics() {
  if (!operationsMetrics) return;
  const metrics = latestOperationsPayload.operational_metrics || {};
  const values = metrics.values || {};
  const definitions = metrics.definitions || {};
  const rows = Object.entries(values).map(([key, value]) => {
    const definition = definitions[key] || {};
    const display = value && typeof value === "object"
      ? `Median ${value.median ?? "—"}; p90 ${value.p90 ?? "—"}; n=${value.count ?? 0}`
      : (value ?? "—");
    return `<div class="mini-card"><strong>${escapeHtml(key.replaceAll("_", " "))}</strong><p>${escapeHtml(display)}</p><small>${escapeHtml(definition.definition || "")} Owner: ${escapeHtml(definition.owner || "Unassigned")}</small></div>`;
  });
  operationsMetrics.innerHTML = `<p>Freshness: ${escapeHtml(metrics.freshness || "unknown")} · Generated ${escapeHtml(metrics.generated_at || "unknown")}</p><div class="stack-list">${rows.join("")}</div>`;
}

function buildBookingRiskReasonMap(alerts = {}) {
  const reasonsById = new Map();
  const addReason = (interviewId, reason) => {
    const numericId = Number(interviewId);
    if (!numericId || !reason) {
      return;
    }
    const existing = reasonsById.get(numericId) || [];
    reasonsById.set(numericId, [...existing, reason]);
  };

  (alerts.double_bookings || []).forEach((group) => {
    const guestLabel = group.guest_name || "this guest";
    const count = Number(group.count || 0);
    (group.interviews || []).forEach((item) => {
      addReason(
        item.id,
        count > 1
          ? `Possible duplicate booking: ${guestLabel} currently has ${count} future interview slots reserved.`
          : `Possible duplicate booking for ${guestLabel}.`
      );
    });
  });

  (alerts.calendar_cleanup || []).forEach((item) => {
    addReason(item.id, item.reason || "This interview may still be blocking a calendar slot.");
  });

  (alerts.calendar_missing || []).forEach((item) => {
    addReason(item.id, item.reason || "This guest booking is missing its Google Calendar event.");
  });

  (alerts.confirmation_missing || []).forEach((item) => {
    addReason(item.id, item.reason || "This guest booking has no confirmation delivery record.");
  });

  return reasonsById;
}

function populateInterviewYearOptions(interviews) {
  const years = Array.from(
    new Set(interviews.map((interview) => getYearValue(interview.scheduled_for)).filter(Boolean)),
  ).sort((a, b) => Number(b) - Number(a));

  const currentValue = interviewYearFilter.value;
  interviewYearFilter.innerHTML = '<option value="">All Years</option>';
  years.forEach((year) => {
    const option = document.createElement("option");
    option.value = year;
    option.textContent = year;
    interviewYearFilter.appendChild(option);
  });
  interviewYearFilter.value = years.includes(currentValue) ? currentValue : "";
}

function resetInterviewForm() {
  interviewForm.reset();
  interviewForm.elements.id.value = "";
  interviewForm.elements.guest_id.value = "";
  interviewForm.elements.timezone.value = "Europe/Berlin";
  interviewForm.elements.guest_timezone.value = "";
  interviewForm.elements.status.value = "scheduled";
  interviewForm.elements.confirmation_status.value = "pending";
  interviewForm.elements.reminder_status.value = "not_scheduled";
  interviewSubmitButton.textContent = "Save Interview";
  interviewResetButton.hidden = true;
  interviewTitleWasEdited = false;
}

function loadInterviewIntoForm(interview) {
  interviewForm.elements.id.value = interview.id || "";
  interviewForm.elements.guest_id.value = interview.guest_id || "";
  interviewForm.elements.row_version.value = interview.row_version || "";
  interviewForm.elements.guest_name.value = interview.guest_name || "";
  interviewForm.elements.guest_email.value = interview.guest_email || "";
  interviewForm.elements.title.value = interview.title || "";
  interviewForm.elements.scheduled_for.value = formatDateForDateTimeInput(interview.scheduled_for);
  interviewForm.elements.timezone.value = interview.timezone || "Europe/Berlin";
  interviewForm.elements.guest_timezone.value = interview.guest_timezone || "";
  interviewForm.elements.owner.value = interview.owner || "";
  interviewForm.elements.calendar_event_id.value = interview.calendar_event_id || "";
  interviewForm.elements.join_url.value = interview.join_url || "";
  interviewForm.elements.status.value = interview.status || "scheduled";
  interviewForm.elements.confirmation_status.value = interview.confirmation_status || "pending";
  interviewForm.elements.reminder_status.value = interview.reminder_status || "not_scheduled";
  interviewForm.elements.notes.value = interview.notes || "";
  interviewSubmitButton.textContent = "Update Interview";
  interviewResetButton.hidden = false;
  interviewTitleWasEdited = Boolean(interview.title);
  interviewForm.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderInterviewInlineEditor(container, interview) {
  container.innerHTML = `
    <div class="inline-editor-title">Quick Edit Interview</div>
    <form class="inline-editor-form" data-inline-interview-form>
      <input name="row_version" type="hidden" value="${Number(interview.row_version || 1)}" />
      ${createFieldMarkup("Guest Name", `<input name="guest_name" type="text" value="${escapeHtml(interview.guest_name || "")}" required />`)}
      ${createFieldMarkup("Guest Email", `<input name="guest_email" type="email" value="${escapeHtml(interview.guest_email || "")}" />`)}
      ${createFieldMarkup("Title", `<input name="title" type="text" value="${escapeHtml(interview.title || "")}" />`, true)}
      ${createFieldMarkup("Scheduled For", `<input name="scheduled_for" type="datetime-local" value="${formatDateForDateTimeInput(interview.scheduled_for)}" required />`)}
      ${createFieldMarkup("Calendar Timezone", `<input name="timezone" type="text" value="${escapeHtml(interview.timezone || "Europe/Berlin")}" />`)}
      ${createFieldMarkup("Guest Email Timezone", `<input name="guest_timezone" type="text" value="${escapeHtml(interview.guest_timezone || "")}" placeholder="e.g. America/Toronto" />`)}
      ${createFieldMarkup("Owner", `<input name="owner" type="text" value="${escapeHtml(interview.owner || "")}" />`)}
      ${createFieldMarkup("Join URL", `<input name="join_url" type="url" value="${escapeHtml(interview.join_url || "")}" />`, true)}
      ${createFieldMarkup("Status", `
        <select name="status">
          <option value="scheduled" ${normalizeText(interview.status) === "scheduled" ? "selected" : ""}>Scheduled</option>
          <option value="cancelled" ${normalizeText(interview.status) === "cancelled" ? "selected" : ""}>Cancelled</option>
        </select>
      `)}
      ${createFieldMarkup("Confirmation", `
        <select name="confirmation_status">
          <option value="pending" ${normalizeText(interview.confirmation_status) === "pending" ? "selected" : ""}>Pending</option>
          <option value="confirmed" ${normalizeText(interview.confirmation_status) === "confirmed" ? "selected" : ""}>Confirmed</option>
          <option value="tentative" ${normalizeText(interview.confirmation_status) === "tentative" ? "selected" : ""}>Tentative</option>
          <option value="declined" ${normalizeText(interview.confirmation_status) === "declined" ? "selected" : ""}>Declined</option>
          <option value="reschedule_requested" ${normalizeText(interview.confirmation_status) === "reschedule_requested" ? "selected" : ""}>Reschedule Requested</option>
        </select>
      `)}
      ${createFieldMarkup("Reminder", `
        <select name="reminder_status">
          <option value="not_scheduled" ${normalizeText(interview.reminder_status) === "not_scheduled" ? "selected" : ""}>Not Sent Yet</option>
          <option value="queued" ${normalizeText(interview.reminder_status) === "queued" ? "selected" : ""}>Queued</option>
          <option value="sent" ${normalizeText(interview.reminder_status) === "sent" ? "selected" : ""}>Sent</option>
        </select>
      `)}
      ${createFieldMarkup("Calendar Event ID", `<input name="calendar_event_id" type="text" value="${escapeHtml(interview.calendar_event_id || "")}" />`, true)}
      ${createFieldMarkup("Notes", `<textarea name="notes" rows="3">${escapeHtml(interview.notes || "")}</textarea>`, true)}
      <div class="inline-editor-actions full-width">
        <button type="submit" class="primary-button">Save Changes</button>
        <button type="button" class="secondary-button" data-inline-interview-confirm>Mark Confirmed</button>
        <button type="button" class="ghost-button" data-inline-interview-cancel>Close</button>
      </div>
      <p class="message" data-inline-interview-message aria-live="polite"></p>
    </form>
  `;

  const form = container.querySelector("[data-inline-interview-form]");
  const messageNode = container.querySelector("[data-inline-interview-message]");
  const confirmButton = container.querySelector("[data-inline-interview-confirm]");
  const cancelButton = container.querySelector("[data-inline-interview-cancel]");
  const saveButton = form.querySelector("button[type='submit']");

  if (activeInterviewFeedback.id === interview.id && activeInterviewFeedback.text) {
    setMessage(messageNode, activeInterviewFeedback.text, activeInterviewFeedback.tone);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(form).entries());
    saveButton.disabled = true;
    saveButton.textContent = "Saving...";
    try {
      await fetchJSON(`/api/interviews/${interview.id}`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      activeInterviewFeedback = {
        id: interview.id,
        text: `Saved ${payload.guest_name || "interview"}.`,
        tone: "success",
      };
      setMessage(interviewMessage, `Updated ${payload.guest_name || "interview"}.`, "success");
      activeInterviewEditorId = interview.id;
      await loadOperations();
    } catch (error) {
      setMessage(messageNode, error.message, "error");
      saveButton.disabled = false;
      saveButton.textContent = "Save Changes";
    }
  });

  confirmButton.addEventListener("click", async () => {
    const payload = Object.fromEntries(new FormData(form).entries());
    payload.confirmation_status = "confirmed";
    confirmButton.disabled = true;
    confirmButton.textContent = "Confirming...";
    try {
      await fetchJSON(`/api/interviews/${interview.id}`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      activeInterviewFeedback = {
        id: interview.id,
        text: `${payload.guest_name || "Interview"} marked confirmed.`,
        tone: "success",
      };
      setMessage(interviewMessage, `Marked ${payload.guest_name || "interview"} as confirmed.`, "success");
      activeInterviewEditorId = interview.id;
      await loadOperations();
    } catch (error) {
      setMessage(messageNode, error.message, "error");
      confirmButton.disabled = false;
      confirmButton.textContent = "Mark Confirmed";
    }
  });

  cancelButton.addEventListener("click", () => {
    activeInterviewEditorId = null;
    activeInterviewFeedback = { id: null, text: "", tone: "" };
    renderOperations();
  });
}

function filterAndSortInterviews(interviews) {
  const searchTerm = normalizeText(interviewSearchInput.value);
  const selectedYear = interviewYearFilter.value;
  const confirmationStatus = interviewConfirmationFilter.value;
  const sortMode = interviewSort.value || "closest";
  const now = new Date();
  const alerts = latestOperationsPayload.booking_alerts || {};
  const riskIds = new Set(
    (alerts.double_bookings || []).flatMap((group) => (group.interviews || []).map((item) => Number(item.id))),
  );
  const cleanupIds = new Set((alerts.calendar_cleanup || []).map((item) => Number(item.id)));
  const missingCalendarIds = new Set((alerts.calendar_missing || []).map((item) => Number(item.id)));
  const missingConfirmationIds = new Set((alerts.confirmation_missing || []).map((item) => Number(item.id)));

  const filtered = interviews.filter((interview) => {
    const haystack = [
      interview.guest_name,
      interview.guest_email,
      interview.title,
      interview.confirmation_status,
    ].map(normalizeText).join(" ");

    if (searchTerm && !haystack.includes(searchTerm)) {
      return false;
    }
    if (selectedYear && getYearValue(interview.scheduled_for) !== selectedYear) {
      return false;
    }
    if (confirmationStatus && normalizeText(interview.confirmation_status) !== confirmationStatus) {
      return false;
    }
    const date = parseDate(interview.scheduled_for);
    const isPast = date ? date < now : false;
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const startOfTomorrow = new Date(startOfToday.getTime() + 86400000);
    const nextSevenDays = new Date(startOfToday.getTime() + (7 * 86400000));
    if (activeInterviewPreset === "today" && (!date || date < startOfToday || date >= startOfTomorrow)) return false;
    if (activeInterviewPreset === "next_7_days" && (!date || date < startOfToday || date >= nextSevenDays)) return false;
    if (activeInterviewPreset === "recently_completed" && (!date || !isPast || date < new Date(now.getTime() - (14 * 86400000)))) return false;
    if (activeInterviewPreset === "upcoming" && isPast) {
      return false;
    }
    if (activeInterviewPreset === "upcoming" && normalizeText(interview.status) === "cancelled") {
      return false;
    }
    if (activeInterviewPreset === "past" && !isPast) {
      return false;
    }
    if (activeInterviewPreset === "past" && interview.planning_episode_id) {
      return false;
    }
    if (activeInterviewPreset === "needs_confirmation" && normalizeText(interview.confirmation_status) !== "pending") {
      return false;
    }
    if (activeInterviewPreset === "booking_risks" && !(riskIds.has(Number(interview.id)) || cleanupIds.has(Number(interview.id)) || missingCalendarIds.has(Number(interview.id)) || missingConfirmationIds.has(Number(interview.id)))) {
      return false;
    }
    return true;
  });

  filtered.sort((left, right) => {
    const leftDate = parseDate(left.scheduled_for);
    const rightDate = parseDate(right.scheduled_for);

    if (sortMode === "name") {
      return normalizeText(left.guest_name).localeCompare(normalizeText(right.guest_name));
    }

    if (sortMode === "recently_updated") {
      return Number(right.id || 0) - Number(left.id || 0);
    }

    if (sortMode === "farthest") {
      if (!leftDate && !rightDate) return Number(right.id || 0) - Number(left.id || 0);
      if (!leftDate) return 1;
      if (!rightDate) return -1;
      return rightDate - leftDate;
    }

    if (!leftDate && !rightDate) return Number(right.id || 0) - Number(left.id || 0);
    if (!leftDate) return 1;
    if (!rightDate) return -1;
    return leftDate - rightDate;
  });

  return filtered;
}

function filterReminderCandidates(interviews) {
  const searchTerm = normalizeText(reminderSearchInput.value);
  return interviews.filter((interview) => {
    const haystack = [
      interview.guest_name,
      interview.guest_email,
      interview.title,
      interview.scheduled_for_display,
    ].map(normalizeText).join(" ");
    if (searchTerm && !haystack.includes(searchTerm)) {
      return false;
    }
    if (activeReminderPreset === "pending" && normalizeText(interview.confirmation_status) !== "pending") {
      return false;
    }
    if (activeReminderPreset === "missing_email" && normalizeText(interview.guest_email)) {
      return false;
    }
    return true;
  });
}

async function updateInterviewStatus(interview, payload, pendingLabel, successLabel, actionFeedbackNode) {
  activeInterviewActionFeedback = {
    id: interview.id,
    text: pendingLabel,
    tone: "pending",
  };
  actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);

  await fetchJSON(`/api/interviews/${interview.id}`, {
    method: "POST",
    body: JSON.stringify(payload),
  });

  activeInterviewActionFeedback = {
    id: interview.id,
    text: successLabel,
    tone: "success",
  };
}

function renderInterviews(interviews, totalCount) {
  interviewList.innerHTML = "";
  const visibleInterviews = interviews.slice(0, visibleInterviewCount);
  updateResultsMeta(
    interviewResultsMeta,
    interviews.length,
    totalCount,
    visibleInterviews.length,
    "",
    "Refine the search, year, or confirmation filters to narrow the calendar."
  );

  if (!interviews.length) {
    interviewList.innerHTML = totalCount
      ? "<p class='guest-summary'>No interviews match the current controls.</p>"
      : "<p class='guest-summary'>No interviews tracked yet. Add one from the collapsed interview editor above.</p>";
    interviewLoadMoreButton.classList.add("hidden");
    return;
  }

  const bookingRiskReasons = buildBookingRiskReasonMap(latestOperationsPayload.booking_alerts || {});
  visibleInterviews.forEach((interview) => {
    const card = document.createElement("article");
    card.className = "operations-card";
    const riskReasons = bookingRiskReasons.get(Number(interview.id)) || [];
    const workflowAction = interview.workflow?.next_action || {};
    const isCancelled = normalizeText(interview.status) === "cancelled";
    const planningButtonLabel = workflowAction.key === "complete_and_plan"
      ? "Complete & Create Episode"
      : interview.planning_episode_id ? "Continue In Planning" : "Create Episode Plan";
    const primaryAction = workflowAction.key === "open_planning"
      ? "open-planning"
      : workflowAction.key === "complete_and_plan"
        ? "move-to-planning"
      : workflowAction.key === "confirm_booking"
        ? "mark-confirmed"
      : workflowAction.key === "reschedule_booking"
        ? "reschedule-booking"
      : workflowAction.key === "prepare_interview"
        ? "prepare"
        : "none";
    const calendarButton = interview.calendar_event_id
      ? `<button type="button" class="secondary-button" data-calendar-action="push">Update Google Calendar Event</button>`
      : "";
    const reminderButtons = isCancelled && interview.guest_email
      ? `
        <button type="button" class="ghost-button" data-interview-action="preview-reschedule-link">Compose Reschedule</button>
        <button type="button" class="secondary-button" data-interview-action="send-reschedule-link">Send Reschedule Options</button>
      `
      : isCancelled
        ? `<button type="button" class="secondary-button" data-interview-action="send-reschedule-link" disabled>Add an email to send reschedule options</button>`
      : interview.guest_email
      ? `
        <button type="button" class="ghost-button" data-interview-action="preview-booking-confirmation">Preview Booking Confirmation</button>
        <button type="button" class="secondary-button" data-interview-action="send-booking-confirmation">Send Booking Confirmation</button>
        <button type="button" class="ghost-button" data-interview-action="preview-reschedule-link">Compose Reschedule</button>
        <button type="button" class="secondary-button" data-interview-action="send-reschedule-link">Reschedule Options</button>
        <button type="button" class="ghost-button" data-interview-action="preview-reminder">Preview Reminder</button>
        <button type="button" class="${primaryAction === "send-reminder" ? "primary-button" : "secondary-button"}" data-interview-action="send-reminder">Send Reminder</button>
        <button type="button" class="ghost-button" data-interview-action="preview-cancellation">Preview Cancellation</button>
        <button type="button" class="secondary-button" data-interview-action="send-cancellation">Cancel & Email</button>
      `
      : `
        <button type="button" class="ghost-button" data-interview-action="preview-booking-confirmation" disabled>Preview Booking Confirmation</button>
        <button type="button" class="primary-button" data-interview-action="send-booking-confirmation" disabled>Send Booking Confirmation</button>
        <button type="button" class="ghost-button" data-interview-action="preview-reschedule-link" disabled>Preview Reschedule Link</button>
        <button type="button" class="secondary-button" data-interview-action="send-reschedule-link" disabled>Send Reschedule Link</button>
        <button type="button" class="ghost-button" data-interview-action="preview-reminder" disabled>Preview Reminder</button>
        <button type="button" class="primary-button" data-interview-action="send-reminder" disabled>Send Reminder</button>
        <button type="button" class="ghost-button" data-interview-action="preview-cancellation" disabled>Preview Cancellation</button>
        <button type="button" class="secondary-button" data-interview-action="send-cancellation" disabled>Cancel & Email</button>
      `;
    const confirmationTone = normalizeText(interview.confirmation_status) === "confirmed"
      ? "success"
      : normalizeText(interview.confirmation_status) === "pending"
        ? "pending"
        : "warning";
    const reminderTone = normalizeText(interview.reminder_status) === "sent" ? "success" : "pending";
    const statusTone = normalizeText(interview.status) === "cancelled" ? "warning" : "success";
    card.innerHTML = `
      <div class="card-header-row">
        <div>
          <h3>${escapeHtml(interview.guest_name || "Unnamed guest")}</h3>
          <p>${escapeHtml(interview.title || "Mirror Talk interview")}</p>
        </div>
        <div class="card-status-chips">
          <span class="status-chip ${statusTone}">${escapeHtml(formatInterviewStatus(interview.status))}</span>
          <span class="status-chip ${confirmationTone}">${escapeHtml(formatConfirmationStatus(interview.confirmation_status))}</span>
          <span class="status-chip ${reminderTone}">${escapeHtml(formatReminderStatus(interview.reminder_status))}</span>
        </div>
      </div>
      <div class="operations-meta">
        <span>Scheduled: ${escapeHtml(formatDateTime(interview.scheduled_for))}</span>
        <span>Calendar timezone: ${escapeHtml(interview.timezone || "Europe/Berlin")}</span>
        <span>Guest email timezone: ${escapeHtml(interview.guest_timezone || interview.timezone || "Europe/Berlin")}</span>
        <span>Owner: ${escapeHtml(interview.owner || "Unassigned")}</span>
        <span>Confirmation SLA: ${escapeHtml(confirmationSlaLabel(interview))}</span>
        <span>Last contact: ${escapeHtml(formatDateTime(interview.reminder_sent_at || interview.event_updated_at || interview.updated_at))}</span>
        <span>Delivery: ${escapeHtml(formatReminderStatus(interview.reminder_status))}</span>
        <span>Email: ${renderLinkedValue(interview.guest_email)}</span>
        <span>Join: ${renderLinkedValue(interview.join_url)}</span>
      </div>
      ${activeInterviewPreset === "booking_risks" && riskReasons.length ? `
        <div class="operations-preview caution">
          <strong class="insight-label">Why this is in Booking Risks</strong>
          <ul>${riskReasons.map((reason) => `<li>${escapeHtml(reason)}</li>`).join("")}</ul>
        </div>
      ` : ""}
      <div class="context-links">
        <a class="context-link" href="${buildScopedLink("/dashboard", interview.guest_name || interview.guest_email)}">View Guest</a>
        <a class="context-link" href="${buildScopedLink("/planning", interview.guest_name || interview.guest_email)}">View Planning</a>
      </div>
      <div class="episode-next-action ${primaryAction === "none" ? "normal" : "high"}">
        <div>
          <span class="insight-label">Next action</span>
          <h4>${escapeHtml(workflowAction.label || "Review interview")}</h4>
          <p>${escapeHtml(workflowAction.reason || "Review the booking details and choose the next approved action.")}</p>
        </div>
        ${primaryAction === "open-planning" ? `<a class="primary-button" href="${escapeHtml(workflowAction.href || buildScopedLink("/planning", interview.guest_name || interview.guest_email))}">Continue In Planning</a>` : primaryAction === "move-to-planning" ? `<button type="button" class="primary-button" data-interview-primary-action="move-to-planning">${escapeHtml(planningButtonLabel)}</button>` : primaryAction === "mark-confirmed" ? `<button type="button" class="primary-button" data-interview-primary-action="mark-confirmed">Mark Confirmed</button>` : primaryAction === "reschedule-booking" ? `<button type="button" class="primary-button" data-interview-primary-action="reschedule-booking">Reschedule Booking</button>` : primaryAction === "prepare" ? `<button type="button" class="primary-button" data-interview-primary-action="prepare">Prepare Interview</button>` : ""}
      </div>
      <div class="operations-actions">
        <div class="action-group">
          <span class="action-group-label">Core Actions</span>
          <button type="button" class="secondary-button" data-interview-action="edit">${activeInterviewEditorId === interview.id ? "Hide Quick Edit" : "Quick Edit"}</button>
          <button type="button" class="ghost-button" data-interview-action="form">Open In Form</button>
          <button type="button" class="ghost-button" data-interview-action="activity">Activity</button>
          <button type="button" class="ghost-button hidden" data-interview-action="move-to-planning">${planningButtonLabel}</button>
          <button type="button" class="ghost-button ${isCancelled || primaryAction === "mark-confirmed" || normalizeText(interview.confirmation_status) === "confirmed" ? "hidden" : ""}" data-interview-action="mark-confirmed">Mark Confirmed</button>
          <button type="button" class="ghost-button ${!isCancelled && normalizeText(interview.confirmation_status) === "confirmed" ? "" : "hidden"}" data-interview-action="mark-pending">Mark Pending</button>
        </div>
        ${isCancelled ? "" : `<div class="action-group interview-preparation-actions">
          <span class="action-group-label">Interview Preparation</span>
          ${interview.guest_id ? `
            <button type="button" class="ai-button" data-interview-action="ai-questions" title="Generate personalized questions from this guest's application">✨ Questions</button>
            <button type="button" class="ai-button" data-interview-action="ai-manuscript" title="Generate a complete, editorially reviewed interview manuscript">✨ Manuscript</button>
          ` : `<a class="context-link" href="${buildScopedLink("/dashboard", interview.guest_name || interview.guest_email)}">Link this interview to a guest to use AI preparation</a>`}
        </div>`}
        <details class="interview-more-actions">
          <summary>Communication, calendar, and record actions</summary>
          <div class="interview-more-actions-body">
        <div class="action-group">
          <span class="action-group-label">Communication</span>
          ${reminderButtons}
          ${isCancelled ? "" : `<button type="button" class="ghost-button" data-interview-action="mark-reminder-unsent">Reminder Not Sent</button>`}
        </div>
        <div class="action-group">
          <span class="action-group-label">Calendar & Record</span>
          ${isCancelled ? "" : `<button type="button" class="ghost-button" data-interview-action="mark-cancelled">Mark Cancelled</button>`}
          ${calendarButton}
          ${interview.calendar_event_id ? `<button type="button" class="ghost-button danger-button" data-calendar-action="remove" ${calendarReadOnlyMode ? "disabled title=\"Google Calendar removal is unavailable with the current token permissions.\"" : ""}>Remove From Google Calendar</button>` : ""}
          <button type="button" class="ghost-button danger-button" data-interview-action="delete">Delete</button>
        </div>
          </div>
        </details>
      </div>
      <div class="card-action-feedback">${activeInterviewActionFeedback.id === interview.id ? actionFeedbackMarkup(activeInterviewActionFeedback) : ""}</div>
      <div class="inline-editor hidden" data-interview-editor></div>
      <div class="operations-preview hidden" data-interview-reminder-preview></div>
    `;

    const editButton = card.querySelector("[data-interview-action='edit']");
    const formButton = card.querySelector("[data-interview-action='form']");
    const activityButton = card.querySelector("[data-interview-action='activity']");
    const aiQuestionsButton = card.querySelector("[data-interview-action='ai-questions']");
    const aiManuscriptButton = card.querySelector("[data-interview-action='ai-manuscript']");
    const moveToPlanningButton = card.querySelector("[data-interview-action='move-to-planning']");
    const markConfirmedButton = card.querySelector("[data-interview-action='mark-confirmed']");
    const markPendingButton = card.querySelector("[data-interview-action='mark-pending']");
    const previewBookingConfirmationButton = card.querySelector("[data-interview-action='preview-booking-confirmation']");
    const sendBookingConfirmationButton = card.querySelector("[data-interview-action='send-booking-confirmation']");
    const previewRescheduleLinkButton = card.querySelector("[data-interview-action='preview-reschedule-link']");
    const sendRescheduleLinkButton = card.querySelector("[data-interview-action='send-reschedule-link']");
    const previewReminderButton = card.querySelector("[data-interview-action='preview-reminder']");
    const sendReminderButton = card.querySelector("[data-interview-action='send-reminder']");
    const previewCancellationButton = card.querySelector("[data-interview-action='preview-cancellation']");
    const sendCancellationButton = card.querySelector("[data-interview-action='send-cancellation']");
    const markReminderUnsentButton = card.querySelector("[data-interview-action='mark-reminder-unsent']");
    const markCancelledButton = card.querySelector("[data-interview-action='mark-cancelled']");
    const calendarPushButton = card.querySelector("[data-calendar-action='push']");
    const calendarRemoveButton = card.querySelector("[data-calendar-action='remove']");
    const deleteButton = card.querySelector("[data-interview-action='delete']");
    const editorNode = card.querySelector("[data-interview-editor]");
    const reminderPreviewNode = card.querySelector("[data-interview-reminder-preview]");
    const actionFeedbackNode = card.querySelector(".card-action-feedback");
    const primaryWorkflowButton = card.querySelector("[data-interview-primary-action]");
    let bookingTemplatePreview = null;
    let reminderTemplatePreview = null;
    let cancellationTemplatePreview = null;
    let bookingAdditionalCc = "";
    let reminderAdditionalCc = "";
    let rescheduleAdditionalCc = "";
    let cancellationAdditionalCc = "";

    const renderTemplatePreview = (preview, kind) => {
      const select = (preview.variants || []).length
        ? `<label class="composer-field"><span>Approved tone</span><select data-template-kind="${kind}">${preview.variants.map((item) => `<option value="${escapeHtml(item.id)}" ${item.id === preview.variant ? "selected" : ""}>${escapeHtml(item.label)}</option>`).join("")}</select></label>`
        : "";
      reminderPreviewNode.classList.remove("hidden");
      const additionalCc = kind === "booking" ? bookingAdditionalCc : reminderAdditionalCc;
      const tailoringStatus = preview.tailored ? `AI tailoring complete. ${preview.tailoring_notice || "Review the updated draft."}` : (preview.tailoring_notice || "Starts from the approved template; review before sending.");
      reminderPreviewNode.innerHTML = `${select}<h4>${escapeHtml(preview.subject)}</h4><p>To: ${renderLinkedValue(interview.guest_email)}</p>${(preview.cc_recipients || []).length ? `<p>Automatic CC: ${escapeHtml(preview.cc_recipients.join(", "))}</p>` : ""}<label class="composer-field"><span>Additional CC</span><input type="text" inputmode="email" autocomplete="off" data-additional-cc="${kind}" value="${escapeHtml(additionalCc)}" placeholder="name@example.com, other@example.com" /><small>Optional. Separate multiple addresses with commas.</small></label><pre>${escapeHtml(preview.body)}</pre><div class="inline-editor-actions"><button type="button" class="secondary-button" data-tailor-template="${kind}" ${aiEnabled ? "" : "disabled"}>Tailor with AI</button><small data-tailor-status aria-live="polite" class="${preview.tailored ? "success" : ""}">${escapeHtml(tailoringStatus)}</small></div>`;
      reminderPreviewNode.querySelector("[data-additional-cc]")?.addEventListener("input", (event) => {
        if (kind === "booking") bookingAdditionalCc = event.target.value;
        else reminderAdditionalCc = event.target.value;
      });
      reminderPreviewNode.querySelector("[data-template-kind]")?.addEventListener("change", async (event) => {
        const selectedKind = event.target.dataset.templateKind;
        const endpoint = selectedKind === "booking" ? "booking-confirmation-template" : "reminder-template";
        try {
          const updated = await fetchJSON(`/api/interviews/${interview.id}/${endpoint}?variant=${encodeURIComponent(event.target.value)}`);
          if (selectedKind === "booking") bookingTemplatePreview = updated;
          else reminderTemplatePreview = updated;
          renderTemplatePreview(updated, selectedKind);
        } catch (error) {
          setMessage(interviewMessage, error.message, "error");
        }
      });
      reminderPreviewNode.querySelector("[data-tailor-template]")?.addEventListener("click", async (event) => {
        const selectedKind = event.currentTarget.dataset.tailorTemplate;
        const endpoint = selectedKind === "booking" ? "booking-confirmation-template" : "reminder-template";
        const button = event.currentTarget;
        const status = reminderPreviewNode.querySelector("[data-tailor-status]");
        button.disabled = true;
        button.textContent = "Tailoring…";
        if (status) { status.textContent = "AI tailoring is working…"; status.className = "pending"; }
        try {
          const updated = await fetchJSON(`/api/interviews/${interview.id}/${endpoint}?variant=${encodeURIComponent(preview.variant || "")}&tailor=true`);
          if (selectedKind === "booking") bookingTemplatePreview = updated;
          else reminderTemplatePreview = updated;
          renderTemplatePreview(updated, selectedKind);
        } catch (error) {
          setMessage(interviewMessage, error.message, "error");
          button.disabled = false;
          button.textContent = "Retry AI tailoring";
          if (status) { status.textContent = `AI tailoring failed: ${error.message}. The current draft was not replaced.`; status.className = "error"; }
        }
      });
    };

    editButton.addEventListener("click", () => {
      activeInterviewEditorId = activeInterviewEditorId === interview.id ? null : interview.id;
      renderOperations();
    });

    formButton.addEventListener("click", () => {
      const formDisclosure = interviewForm.closest("details");
      if (formDisclosure) formDisclosure.open = true;
      loadInterviewIntoForm(interview);
      setMessage(
        interviewMessage,
        `Loaded ${interview.guest_name || "interview"} into the main form. Keep the details accurate here, then move it to planning after the recording.`,
        "success",
      );
    });

    activityButton.addEventListener("click", async () => {
      showAIModal(`Activity: ${interview.guest_name || "Interview"}`, "<p class='loading'>Loading activity…</p>");
      try {
        const activity = await fetchJSON(`/api/audit-events?entity_type=interview&entity_id=${encodeURIComponent(interview.id)}`);
        showAIModal(`Activity: ${interview.guest_name || "Interview"}`, renderAuditTimeline(activity.events || []));
      } catch (error) {
        showAIModal("Activity unavailable", `<p class="error">${escapeHtml(error.message)}</p>`);
      }
    });

    if (aiQuestionsButton) {
      aiQuestionsButton.addEventListener("click", async () => {
        await generateInterviewQuestionsForInterview(interview, aiQuestionsButton);
      });
    }

    if (aiManuscriptButton) {
      aiManuscriptButton.addEventListener("click", async () => {
        await generateInterviewManuscriptForInterview(interview, aiManuscriptButton);
      });
    }

    moveToPlanningButton.addEventListener("click", async () => {
      const guestLabel = interview.guest_name || "guest";
      moveToPlanningButton.disabled = true;
      moveToPlanningButton.textContent = interview.planning_episode_id ? "Updating..." : "Moving...";
      activeInterviewActionFeedback = {
        id: interview.id,
        text: `${interview.planning_episode_id ? "Refreshing" : "Creating"} the planning episode for ${guestLabel}...`,
        tone: "pending",
      };
      actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
      try {
        const episode = await fetchJSON(`/api/interviews/${interview.id}/move-to-planning`, {
          method: "POST",
          body: JSON.stringify({ complete_interview: workflowAction.key === "complete_and_plan" }),
        });
        const successText = interview.planning_episode_id
          ? `Updated the planning episode for ${guestLabel}.`
          : `${guestLabel} is now in episode planning as "${episode.episode_title || guestLabel}".`;
        activeInterviewActionFeedback = { id: interview.id, text: successText, tone: "success" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        setMessage(interviewMessage, successText, "success");
        const planningTarget = `/planning?episode_id=${encodeURIComponent(episode.id)}&source=operations&action=thank_you&q=${encodeURIComponent(
          episode.guest_name || episode.guest_email || episode.episode_title || "",
        )}`;
        window.location.assign(planningTarget);
      } catch (error) {
        activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        setMessage(interviewMessage, error.message, "error");
        moveToPlanningButton.disabled = false;
        moveToPlanningButton.textContent = planningButtonLabel;
      }
    });

    primaryWorkflowButton?.addEventListener("click", () => {
      const action = primaryWorkflowButton.dataset.interviewPrimaryAction;
      if (action === "move-to-planning") moveToPlanningButton.click();
      else if (action === "mark-confirmed") markConfirmedButton.click();
      else if (action === "reschedule-booking") {
        formButton.click();
        setMessage(
          interviewMessage,
          `Loaded ${interview.guest_name || "the cancelled booking"}. Choose a new time and change the status to Scheduled to reopen it.`,
          "success",
        );
      }
      else if (aiQuestionsButton) aiQuestionsButton.click();
      else window.location.assign(buildScopedLink("/dashboard", interview.guest_name || interview.guest_email));
    });

    if (activeInterviewEditorId === interview.id) {
      editorNode.classList.remove("hidden");
      renderInterviewInlineEditor(editorNode, interview);
    }

    markConfirmedButton.addEventListener("click", async () => {
      markConfirmedButton.disabled = true;
      markConfirmedButton.textContent = "Confirming...";
      try {
        await updateInterviewStatus(
          interview,
          { confirmation_status: "confirmed" },
          `Marking ${interview.guest_name || "guest"} confirmed...`,
          `${interview.guest_name || "Guest"} marked confirmed.`,
          actionFeedbackNode,
        );
        setMessage(interviewMessage, `${interview.guest_name || "Guest"} marked confirmed.`, "success");
        await loadOperations();
      } catch (error) {
        activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        setMessage(interviewMessage, error.message, "error");
        markConfirmedButton.disabled = false;
        markConfirmedButton.textContent = "Mark Confirmed";
      }
    });

    markPendingButton.addEventListener("click", async () => {
      markPendingButton.disabled = true;
      markPendingButton.textContent = "Updating...";
      try {
        await updateInterviewStatus(
          interview,
          { confirmation_status: "pending" },
          `Marking ${interview.guest_name || "guest"} as pending reply...`,
          `${interview.guest_name || "Guest"} moved back to pending reply.`,
          actionFeedbackNode,
        );
        setMessage(interviewMessage, `${interview.guest_name || "Guest"} moved back to pending reply.`, "success");
        await loadOperations();
      } catch (error) {
        activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        setMessage(interviewMessage, error.message, "error");
        markPendingButton.disabled = false;
        markPendingButton.textContent = "Mark Pending";
      }
    });

    markCancelledButton?.addEventListener("click", async () => {
      if (!confirmCriticalAction(`Mark ${interview.guest_name || "this guest"} as cancelled?`)) {
        return;
      }
      markCancelledButton.disabled = true;
      markCancelledButton.textContent = "Cancelling...";
      try {
        await updateInterviewStatus(
          interview,
          { status: "cancelled", confirmation_status: normalizeText(interview.confirmation_status) === "confirmed" ? interview.confirmation_status : "declined" },
          `Marking ${interview.guest_name || "guest"} as cancelled...`,
          `${interview.guest_name || "Guest"} marked cancelled.`,
          actionFeedbackNode,
        );
        setMessage(interviewMessage, `${interview.guest_name || "Guest"} marked cancelled.`, "success");
        await loadOperations();
      } catch (error) {
        activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        setMessage(interviewMessage, error.message, "error");
        markCancelledButton.disabled = false;
        markCancelledButton.textContent = "Mark Cancelled";
      }
    });

    if (previewReminderButton) {
      const openRescheduleComposer = () => {
        if (!interview.guest_email) {
          setMessage(interviewMessage, "This interview does not have a guest email yet.", "error");
          return;
        }
        reminderPreviewNode.classList.remove("hidden");
        reminderPreviewNode.innerHTML = `
          <h4>Compose rescheduling email</h4>
          <div class="reschedule-composer">
            <label class="composer-field"><span>Offer type</span><select data-reschedule-mode>
              <option value="open_calendar">Open booking calendar</option>
              <option value="specific">One specific time</option>
              <option value="alternatives">Alternative times</option>
            </select></label>
            <label class="composer-field"><span>Guest timezone</span><input data-reschedule-timezone value="${escapeHtml(interview.timezone || "Europe/Berlin")}" /></label>
            <div data-reschedule-options class="reschedule-options hidden"></div>
            <button type="button" class="ghost-button hidden" data-add-reschedule-option>Add another option</button>
            <div class="operations-actions">
              <button type="button" class="ghost-button" data-preview-reschedule>Preview exact email</button>
              <button type="button" class="secondary-button" data-send-reschedule>Send after confirmation</button>
            </div>
            <div data-reschedule-email-preview></div>
          </div>`;
        const modeNode = reminderPreviewNode.querySelector("[data-reschedule-mode]");
        const optionsNode = reminderPreviewNode.querySelector("[data-reschedule-options]");
        const addNode = reminderPreviewNode.querySelector("[data-add-reschedule-option]");
        const emailPreviewNode = reminderPreviewNode.querySelector("[data-reschedule-email-preview]");
        const addOption = () => {
          if (optionsNode.querySelectorAll("input").length >= 8) return;
          const label = document.createElement("label");
          label.className = "composer-field";
          label.innerHTML = `<span>Proposed date and time</span><input type="datetime-local" data-reschedule-time required />`;
          optionsNode.appendChild(label);
        };
        const syncMode = () => {
          const count = modeNode.value === "specific" ? 1 : modeNode.value === "alternatives" ? 2 : 0;
          optionsNode.classList.toggle("hidden", count === 0);
          addNode.classList.toggle("hidden", modeNode.value !== "alternatives");
          while (optionsNode.querySelectorAll("input").length < count) addOption();
          if (modeNode.value === "specific") {
            [...optionsNode.querySelectorAll("label")].slice(1).forEach((node) => node.remove());
          }
          emailPreviewNode.innerHTML = "";
        };
        const proposalPayload = () => ({
          proposal_mode: modeNode.value,
          proposal_timezone: reminderPreviewNode.querySelector("[data-reschedule-timezone]").value.trim(),
          proposed_times: [...optionsNode.querySelectorAll("input")].map((node) => node.value).filter(Boolean),
        });
        const fetchPreview = async (tailor = false) => {
          const proposal = proposalPayload();
          const params = new URLSearchParams({ mode: proposal.proposal_mode, timezone: proposal.proposal_timezone, times: proposal.proposed_times.join("|") });
          if (tailor) params.set("tailor", "true");
          const preview = await fetchJSON(`/api/interviews/${interview.id}/reschedule-template?${params}`);
          reminderPreviewNode.dataset.rescheduleSubject = preview.subject || "";
          reminderPreviewNode.dataset.rescheduleBody = preview.body || "";
          emailPreviewNode.innerHTML = `<h4>${escapeHtml(preview.subject)}</h4><p>To: ${renderLinkedValue(interview.guest_email)}</p>${(preview.cc_recipients || []).length ? `<p>Automatic CC: ${escapeHtml(preview.cc_recipients.join(", "))}</p>` : ""}<label class="composer-field"><span>Additional CC</span><input type="text" inputmode="email" autocomplete="off" data-reschedule-additional-cc value="${escapeHtml(rescheduleAdditionalCc)}" placeholder="name@example.com, other@example.com" /><small>Optional. Separate multiple addresses with commas.</small></label><pre>${escapeHtml(preview.body)}</pre><button type="button" class="secondary-button" data-tailor-reschedule ${aiEnabled ? "" : "disabled"}>Tailor with AI</button><small data-reschedule-tailor-status aria-live="polite" class="${preview.tailored ? "success" : ""}">${escapeHtml(preview.tailored ? `AI tailoring complete. ${preview.tailoring_notice || "Review the updated draft."}` : (preview.tailoring_notice || "Starts from the approved template; review before sending."))}</small>`;
          emailPreviewNode.querySelector("[data-reschedule-additional-cc]")?.addEventListener("input", (event) => {
            rescheduleAdditionalCc = event.target.value;
          });
          emailPreviewNode.querySelector("[data-tailor-reschedule]")?.addEventListener("click", async (event) => {
            const button = event.currentTarget;
            const status = emailPreviewNode.querySelector("[data-reschedule-tailor-status]");
            button.disabled = true; button.textContent = "Tailoring…";
            if (status) { status.textContent = "AI tailoring is working…"; status.className = "pending"; }
            try { await fetchPreview(true); } catch (error) {
              button.disabled = false; button.textContent = "Retry AI tailoring";
              if (status) { status.textContent = `AI tailoring failed: ${error.message}. The current draft was not replaced.`; status.className = "error"; }
              setMessage(interviewMessage, error.message, "error");
            }
          });
          return { preview, proposal };
        };
        modeNode.addEventListener("change", syncMode);
        addNode.addEventListener("click", addOption);
        reminderPreviewNode.querySelector("[data-preview-reschedule]").addEventListener("click", async () => {
          try { await fetchPreview(); } catch (error) { setMessage(interviewMessage, error.message, "error"); }
        });
        reminderPreviewNode.querySelector("[data-send-reschedule]").addEventListener("click", async (event) => {
          const button = event.currentTarget;
          try {
            const proposal = proposalPayload();
            if (!reminderPreviewNode.dataset.rescheduleSubject || !reminderPreviewNode.dataset.rescheduleBody) {
              await fetchPreview(false);
            }
            const preview = {
              subject: reminderPreviewNode.dataset.rescheduleSubject || "",
              body: reminderPreviewNode.dataset.rescheduleBody || "",
            };
            if (!confirmCriticalAction(`Send these rescheduling details to ${interview.guest_name || interview.guest_email} now?`)) return;
            button.disabled = true;
            button.textContent = "Sending...";
            await fetchJSON(`/api/interviews/${interview.id}/send-reschedule-link`, { method: "POST", body: JSON.stringify({ ...proposal, subject: preview.subject, body: preview.body, additional_recipients: rescheduleAdditionalCc.split(",").map((email) => email.trim()).filter(Boolean) }) });
            emailPreviewNode.innerHTML = `<p class="composer-feedback success">Rescheduling email sent. The proposed times are recorded, but the interview remains unchanged until the guest confirms.</p>`;
            setMessage(interviewMessage, `Rescheduling email sent to ${interview.guest_name || interview.guest_email}.`, "success");
            await loadOperations();
          } catch (error) {
            button.disabled = false;
            button.textContent = "Send after confirmation";
            setMessage(interviewMessage, error.message, "error");
          }
        });
        syncMode();
      };
      previewRescheduleLinkButton?.addEventListener("click", openRescheduleComposer);
      sendRescheduleLinkButton?.addEventListener("click", openRescheduleComposer);

      previewBookingConfirmationButton?.addEventListener("click", async () => {
        if (!interview.guest_email) {
          setMessage(interviewMessage, "This interview does not have a guest email yet.", "error");
          return;
        }

        previewBookingConfirmationButton.disabled = true;
        previewBookingConfirmationButton.textContent = "Loading...";
        activeInterviewActionFeedback = { id: interview.id, text: `Loading booking confirmation preview for ${interview.guest_name || "guest"}...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          const preview = await fetchJSON(`/api/interviews/${interview.id}/booking-confirmation-template`);
          bookingTemplatePreview = preview;
          renderTemplatePreview(preview, "booking");
          activeInterviewActionFeedback = { id: interview.id, text: `Booking confirmation preview ready for ${interview.guest_name || "guest"}.`, tone: "success" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
          setMessage(interviewMessage, error.message, "error");
        } finally {
          previewBookingConfirmationButton.disabled = false;
          previewBookingConfirmationButton.textContent = "Preview Booking Confirmation";
        }
      });

      sendBookingConfirmationButton?.addEventListener("click", async () => {
        if (!interview.guest_email) {
          setMessage(interviewMessage, "This interview does not have a guest email yet.", "error");
          return;
        }
        if (!confirmCriticalAction(`Send the booking confirmation email and calendar invite to ${interview.guest_name || interview.guest_email || "this guest"} now?`)) {
          return;
        }

        sendBookingConfirmationButton.disabled = true;
        sendBookingConfirmationButton.textContent = "Sending...";
        activeInterviewActionFeedback = { id: interview.id, text: `Sending booking confirmation to ${interview.guest_name || interview.guest_email}...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          await fetchJSON(`/api/interviews/${interview.id}/send-booking-confirmation`, {
            method: "POST",
            body: JSON.stringify({
              ...(bookingTemplatePreview ? { subject: bookingTemplatePreview.subject, body: bookingTemplatePreview.body } : {}),
              additional_recipients: bookingAdditionalCc.split(",").map((email) => email.trim()).filter(Boolean),
            }),
          });
          reminderPreviewNode.classList.remove("hidden");
          reminderPreviewNode.innerHTML = `<p class="composer-feedback success">Booking confirmation sent to ${escapeHtml(interview.guest_name || interview.guest_email)}, including the calendar invite.</p>`;
          activeInterviewActionFeedback = { id: interview.id, text: `Booking confirmation sent to ${interview.guest_name || interview.guest_email}.`, tone: "success" };
          setMessage(interviewMessage, `Booking confirmation sent to ${interview.guest_name || interview.guest_email}.`, "success");
          await loadOperations();
        } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          renderOperations();
          setMessage(interviewMessage, error.message, "error");
          sendBookingConfirmationButton.disabled = false;
          sendBookingConfirmationButton.textContent = "Send Booking Confirmation";
        }
      });

      previewReminderButton?.addEventListener("click", async () => {
        if (!interview.guest_email) {
          setMessage(interviewMessage, "This interview does not have a guest email yet.", "error");
          return;
        }

        previewReminderButton.disabled = true;
        previewReminderButton.textContent = "Loading...";
        activeInterviewActionFeedback = { id: interview.id, text: `Loading reminder preview for ${interview.guest_name || "guest"}...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          const preview = await fetchJSON(`/api/interviews/${interview.id}/reminder-template`);
          reminderTemplatePreview = preview;
          renderTemplatePreview(preview, "reminder");
          activeInterviewActionFeedback = { id: interview.id, text: `Reminder preview ready for ${interview.guest_name || "guest"}.`, tone: "success" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
          setMessage(interviewMessage, error.message, "error");
        } finally {
          previewReminderButton.disabled = false;
          previewReminderButton.textContent = "Preview Reminder";
        }
      });
    }

    if (sendReminderButton) {
      sendReminderButton.addEventListener("click", async () => {
        if (!interview.guest_email) {
          setMessage(interviewMessage, "This interview does not have a guest email yet.", "error");
          return;
        }
        if (!confirmCriticalAction(`Send the reminder email to ${interview.guest_name || interview.guest_email || "this guest"} now?`)) {
          return;
        }

        sendReminderButton.disabled = true;
        sendReminderButton.textContent = "Sending...";
        activeInterviewActionFeedback = { id: interview.id, text: `Sending reminder to ${interview.guest_name || interview.guest_email}...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          await fetchJSON(`/api/interviews/${interview.id}/send-reminder`, {
            method: "POST",
            body: JSON.stringify({
              ...(reminderTemplatePreview ? { subject: reminderTemplatePreview.subject, body: reminderTemplatePreview.body } : {}),
              additional_recipients: reminderAdditionalCc.split(",").map((email) => email.trim()).filter(Boolean),
            }),
          });
          reminderPreviewNode.classList.remove("hidden");
          reminderPreviewNode.innerHTML = `<p class="composer-feedback success">Reminder sent to ${escapeHtml(interview.guest_name || interview.guest_email)}.</p>`;
          activeInterviewActionFeedback = { id: interview.id, text: `Reminder sent to ${interview.guest_name || interview.guest_email}.`, tone: "success" };
          setMessage(interviewMessage, `Reminder sent to ${interview.guest_name || interview.guest_email}.`, "success");
          await loadOperations();
        } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          renderOperations();
          setMessage(interviewMessage, error.message, "error");
          sendReminderButton.disabled = false;
          sendReminderButton.textContent = "Send Reminder";
        }
      });
    }

    if (previewCancellationButton) {
      previewCancellationButton.addEventListener("click", async () => {
        if (!interview.guest_email) {
          setMessage(interviewMessage, "This interview does not have a guest email yet.", "error");
          return;
        }

        previewCancellationButton.disabled = true;
        previewCancellationButton.textContent = "Loading...";
        activeInterviewActionFeedback = { id: interview.id, text: `Loading cancellation preview for ${interview.guest_name || "guest"}...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          const preview = await fetchJSON(`/api/interviews/${interview.id}/cancellation-template`);
          cancellationTemplatePreview = preview;
          reminderPreviewNode.classList.remove("hidden");
          reminderPreviewNode.innerHTML = `
            <h4>${escapeHtml(preview.subject)}</h4>
            <p>To: ${renderLinkedValue(interview.guest_email)}</p>
            ${(preview.cc_recipients || []).length ? `<p>Automatic CC: ${escapeHtml(preview.cc_recipients.join(", "))}</p>` : ""}
            <label class="composer-field"><span>Additional CC</span><input type="text" inputmode="email" autocomplete="off" data-cancellation-additional-cc value="${escapeHtml(cancellationAdditionalCc)}" placeholder="name@example.com, other@example.com" /><small>Optional. Separate multiple addresses with commas.</small></label>
            <pre>${escapeHtml(preview.body)}</pre>
            <button type="button" class="secondary-button" data-tailor-cancellation ${aiEnabled ? "" : "disabled"}>Tailor with AI</button>
            <small data-cancellation-tailor-status aria-live="polite">${escapeHtml(preview.tailoring_notice || "Starts from the approved template; review before sending.")}</small>
          `;
          reminderPreviewNode.querySelector("[data-cancellation-additional-cc]")?.addEventListener("input", (event) => {
            cancellationAdditionalCc = event.target.value;
          });
          reminderPreviewNode.querySelector("[data-tailor-cancellation]")?.addEventListener("click", async (event) => {
            const button = event.currentTarget;
            const status = reminderPreviewNode.querySelector("[data-cancellation-tailor-status]");
            button.disabled = true; button.textContent = "Tailoring…";
            status.textContent = "AI tailoring is working…"; status.className = "pending";
            try {
              const tailored = await fetchJSON(`/api/interviews/${interview.id}/cancellation-template?tailor=true`);
              cancellationTemplatePreview = tailored;
              reminderPreviewNode.querySelector("h4").textContent = tailored.subject;
              reminderPreviewNode.querySelector("pre").textContent = tailored.body;
              status.textContent = tailored.tailored ? `AI tailoring complete. ${tailored.tailoring_notice || "Review the updated draft."}` : (tailored.tailoring_notice || "AI did not return a tailored draft.");
              status.className = tailored.tailored ? "success" : "pending";
              button.disabled = false; button.textContent = "Tailor again with AI";
            } catch (error) {
              status.textContent = `AI tailoring failed: ${error.message}. The current draft was not replaced.`; status.className = "error";
              button.disabled = false; button.textContent = "Retry AI tailoring";
            }
          });
          activeInterviewActionFeedback = { id: interview.id, text: `Cancellation preview ready for ${interview.guest_name || "guest"}.`, tone: "success" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
          setMessage(interviewMessage, error.message, "error");
        } finally {
          previewCancellationButton.disabled = false;
          previewCancellationButton.textContent = "Preview Cancellation";
        }
      });
    }

    if (sendCancellationButton) {
      sendCancellationButton.addEventListener("click", async () => {
        if (!interview.guest_email) {
          setMessage(interviewMessage, "This interview does not have a guest email yet.", "error");
          return;
        }
        if (!confirmCriticalAction(`Send the cancellation email to ${interview.guest_name || interview.guest_email || "this guest"} and mark this interview cancelled?`)) {
          return;
        }

        sendCancellationButton.disabled = true;
        sendCancellationButton.textContent = "Sending...";
        activeInterviewActionFeedback = { id: interview.id, text: `Sending cancellation to ${interview.guest_name || interview.guest_email}...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          await fetchJSON(`/api/interviews/${interview.id}/send-cancellation`, {
            method: "POST",
            body: JSON.stringify({
              subject: cancellationTemplatePreview?.subject || "",
              body: cancellationTemplatePreview?.body || "",
              additional_recipients: cancellationAdditionalCc.split(",").map((email) => email.trim()).filter(Boolean),
            }),
          });
          reminderPreviewNode.classList.remove("hidden");
          reminderPreviewNode.innerHTML = `<p class="composer-feedback success">Cancellation email sent to ${escapeHtml(interview.guest_name || interview.guest_email)}. Interview marked cancelled.</p>`;
          activeInterviewActionFeedback = { id: interview.id, text: `Cancellation email sent to ${interview.guest_name || interview.guest_email}.`, tone: "success" };
          setMessage(interviewMessage, `Cancellation email sent to ${interview.guest_name || interview.guest_email}. Interview marked cancelled.`, "success");
          await loadOperations();
        } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          renderOperations();
          setMessage(interviewMessage, error.message, "error");
          sendCancellationButton.disabled = false;
          sendCancellationButton.textContent = "Cancel & Email";
        }
      });
    }

    markReminderUnsentButton?.addEventListener("click", async () => {
      markReminderUnsentButton.disabled = true;
      markReminderUnsentButton.textContent = "Updating...";
      try {
        await updateInterviewStatus(
          interview,
          { reminder_status: "not_scheduled" },
          `Resetting reminder status for ${interview.guest_name || "guest"}...`,
          `${interview.guest_name || "Guest"} marked as not sent yet.`,
          actionFeedbackNode,
        );
        setMessage(interviewMessage, `${interview.guest_name || "Guest"} marked as not sent yet.`, "success");
        await loadOperations();
      } catch (error) {
        activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        setMessage(interviewMessage, error.message, "error");
        markReminderUnsentButton.disabled = false;
        markReminderUnsentButton.textContent = "Reminder Not Sent";
      }
    });

    if (calendarPushButton) {
      calendarPushButton.addEventListener("click", async () => {
        calendarPushButton.disabled = true;
        calendarPushButton.textContent = "Updating...";
        activeInterviewActionFeedback = { id: interview.id, text: `Updating Google Calendar for ${interview.guest_name || "guest"}...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          await fetchJSON(`/api/interviews/${interview.id}/push-to-calendar`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          activeInterviewActionFeedback = { id: interview.id, text: `Google Calendar updated for ${interview.guest_name || "guest"}.`, tone: "success" };
          setMessage(interviewMessage, `Updated Google Calendar for ${interview.guest_name}.`, "success");
          await loadOperations();
        } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
          setMessage(interviewMessage, error.message, "error");
          calendarPushButton.disabled = false;
          calendarPushButton.textContent = "Update Google Calendar Event";
        }
      });
    }

    if (calendarRemoveButton) {
      calendarRemoveButton.addEventListener("click", async () => {
        if (!confirmCriticalAction(`Remove ${interview.guest_name || "this guest"} from Google Calendar?`)) {
          return;
        }
        calendarRemoveButton.disabled = true;
        calendarRemoveButton.textContent = "Removing...";
        activeInterviewActionFeedback = { id: interview.id, text: `Removing ${interview.guest_name || "guest"} from Google Calendar...`, tone: "pending" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        try {
          await fetchJSON(`/api/interviews/${interview.id}/remove-from-calendar`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          activeInterviewActionFeedback = { id: interview.id, text: `${interview.guest_name || "Guest"} removed from Google Calendar.`, tone: "success" };
          setMessage(interviewMessage, `${interview.guest_name || "Guest"} removed from Google Calendar.`, "success");
          await loadOperations();
        } catch (error) {
          if (error.message.includes("read-only mode")) {
            calendarReadOnlyMode = true;
            await loadOperations();
            setMessage(interviewMessage, error.message, "error");
            return;
          }
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
          actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
          setMessage(interviewMessage, error.message, "error");
          calendarRemoveButton.disabled = false;
          calendarRemoveButton.textContent = "Remove From Google Calendar";
        }
      });
    }

    deleteButton.addEventListener("click", async () => {
      const label = interview.guest_name || "this interview";
      const typedLabel = promptExactMatch(label, "delete this interview");
      if (typedLabel === null) {
        return;
      }
      if (typedLabel === false) {
        setMessage(interviewMessage, `Deletion cancelled. Type ${label} exactly to remove this interview.`, "error");
        return;
      }

      deleteButton.disabled = true;
      deleteButton.textContent = "Deleting...";
      activeInterviewActionFeedback = { id: interview.id, text: `Deleting ${label}...`, tone: "pending" };
      actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
      try {
        await fetchJSON(`/api/interviews/${interview.id}`, {
          method: "DELETE",
          body: JSON.stringify({ confirm_label: typedLabel }),
        });
        activeInterviewActionFeedback = { id: interview.id, text: `${label} deleted.`, tone: "success" };
        setMessage(interviewMessage, `Deleted ${label}.`, "success");
        await loadOperations();
      } catch (error) {
          activeInterviewActionFeedback = { id: interview.id, text: error.message, tone: "error" };
        actionFeedbackNode.innerHTML = actionFeedbackMarkup(activeInterviewActionFeedback);
        setMessage(interviewMessage, error.message, "error");
        deleteButton.disabled = false;
        deleteButton.textContent = "Delete";
      }
    });

    interviewList.appendChild(card);
  });

  interviewLoadMoreButton.classList.toggle("hidden", visibleInterviews.length >= interviews.length);
  if (!interviewLoadMoreButton.classList.contains("hidden")) {
    interviewLoadMoreButton.textContent = `Load More Interviews (${interviews.length - visibleInterviews.length} remaining)`;
  }
}

function renderReminderCandidates(interviews, totalCount) {
  reminderList.innerHTML = "";
  const visibleReminders = interviews.slice(0, visibleReminderCount);
  updateResultsMeta(
    reminderResultsMeta,
    interviews.length,
    totalCount,
    visibleReminders.length,
    "No reminder emails are due for this week.",
    "Use search to focus on one guest or conversation."
  );

  if (!interviews.length) {
    reminderLoadMoreButton.classList.add("hidden");
    return;
  }

  visibleReminders.forEach((interview) => {
    const card = document.createElement("article");
    card.className = "operations-card";
    card.innerHTML = `
      <h3>${escapeHtml(interview.guest_name || "Unnamed guest")}</h3>
      <p>${escapeHtml(interview.title || "Soulful Conversation")}</p>
      <div class="operations-meta">
        <span>Scheduled: ${escapeHtml(interview.scheduled_for_display || formatDateTime(interview.scheduled_for))}</span>
        <span>Email: ${renderLinkedValue(interview.guest_email)}</span>
        <span>Confirmation: ${formatConfirmationStatus(interview.confirmation_status)}</span>
      </div>
      <div class="context-links">
        <a class="context-link" href="${buildScopedLink("/dashboard", interview.guest_name || interview.guest_email)}">View Guest</a>
      </div>
      <div class="operations-actions">
        <button type="button" class="ghost-button" data-reminder-action="mark-confirmed">Mark Confirmed</button>
        <button type="button" class="secondary-button" data-reminder-action="preview">Preview Email</button>
        <button type="button" class="primary-button" data-reminder-action="send">Send Reminder</button>
      </div>
      <div class="operations-preview hidden"></div>
    `;

    const previewPanel = card.querySelector(".operations-preview");
    const markConfirmedButton = card.querySelector("[data-reminder-action='mark-confirmed']");
    const previewButton = card.querySelector("[data-reminder-action='preview']");
    const sendButton = card.querySelector("[data-reminder-action='send']");
    let reminderPreview = null;
    let additionalCc = "";

    markConfirmedButton.addEventListener("click", async () => {
      markConfirmedButton.disabled = true;
      markConfirmedButton.textContent = "Confirming...";
      try {
        await fetchJSON(`/api/interviews/${interview.id}`, {
          method: "POST",
          body: JSON.stringify({ confirmation_status: "confirmed" }),
        });
        setMessage(reminderMessage, `${interview.guest_name || "Guest"} marked confirmed.`, "success");
        await loadOperations();
      } catch (error) {
        setMessage(reminderMessage, error.message, "error");
        markConfirmedButton.disabled = false;
        markConfirmedButton.textContent = "Mark Confirmed";
      }
    });

    previewButton.addEventListener("click", async () => {
      try {
        const preview = await fetchJSON(`/api/interviews/${interview.id}/reminder-template`);
        reminderPreview = preview;
        card.classList.add("selected");
        previewPanel.classList.remove("hidden");
        previewPanel.innerHTML = `
          <h4>${escapeHtml(preview.subject)}</h4>
          <p>To: ${renderLinkedValue(interview.guest_email, "No email address")}</p>
          ${(preview.cc_recipients || []).length ? `<p>Automatic CC: ${escapeHtml(preview.cc_recipients.join(", "))}</p>` : ""}
          <label class="composer-field"><span>Additional CC</span><input type="text" inputmode="email" autocomplete="off" data-reminder-additional-cc placeholder="name@example.com, other@example.com" /><small>Optional. Separate multiple addresses with commas.</small></label>
          <pre>${escapeHtml(preview.body)}</pre>
        `;
        previewPanel.querySelector("[data-reminder-additional-cc]")?.addEventListener("input", (event) => {
          additionalCc = event.target.value;
        });
      } catch (error) {
        setMessage(reminderMessage, error.message, "error");
      }
    });

    sendButton.addEventListener("click", async () => {
      if (!confirmCriticalAction(`Send the reminder email to ${interview.guest_name || interview.guest_email || "this guest"} now?`)) {
        return;
      }
      try {
        await fetchJSON(`/api/interviews/${interview.id}/send-reminder`, {
          method: "POST",
          body: JSON.stringify({
            ...(reminderPreview ? { subject: reminderPreview.subject, body: reminderPreview.body } : {}),
            additional_recipients: additionalCc.split(",").map((email) => email.trim()).filter(Boolean),
          }),
        });
        setMessage(reminderMessage, `Reminder sent to ${interview.guest_name}.`, "success");
        await loadOperations();
      } catch (error) {
        setMessage(reminderMessage, error.message, "error");
      }
    });

    reminderList.appendChild(card);
  });

  reminderLoadMoreButton.classList.toggle("hidden", visibleReminders.length >= interviews.length);
  if (!reminderLoadMoreButton.classList.contains("hidden")) {
    reminderLoadMoreButton.textContent = `Load More Reminders (${interviews.length - visibleReminders.length} remaining)`;
  }
}

function renderOperations() {
  const interviews = latestOperationsPayload.interviews || [];
  const reminders = latestOperationsPayload.reminder_candidates || [];
  window.PerformanceUtils?.renderActionQueue(
    workspaceActionQueue,
    latestOperationsPayload.action_queue,
    { activeDomain: "interview" },
  );
  if (operationsTeamMembers) {
    operationsTeamMembers.replaceChildren();
    (latestOperationsPayload.team_members || []).forEach((member) => {
      const option = document.createElement("option");
      option.value = member.username || "";
      option.label = `${member.label || member.username || "Team member"} · ${member.role || "member"}`;
      operationsTeamMembers.appendChild(option);
    });
  }

  updatePresetButtons(reminderPresetButtons, activeReminderPreset, "reminderPreset");
  updatePresetButtons(interviewPresetButtons, activeInterviewPreset, "interviewPreset");
  populateInterviewYearOptions(interviews);
  renderWeeklyOutreachPanel();
  renderOperationsAlerts();
  renderOutboxConsole();
  renderOperationalMetrics();
  renderReminderCandidates(filterReminderCandidates(reminders), reminders.length);
  renderInterviews(filterAndSortInterviews(interviews), interviews.length);
}

async function loadOperations() {
  if (!latestOperationsPayload.interviews?.length && !latestOperationsPayload.reminder_candidates?.length) {
    renderSkeletonCards(interviewList, 4);
    renderSkeletonCards(reminderList, 2);
    const cachedPayload = readCachedPayload(OPERATIONS_PAYLOAD_CACHE_KEY);
    // Only use cache if it has meaningful data (not all zeros)
    const hasData = cachedPayload && (
      (cachedPayload.stats?.interviews_total ?? 0) > 0 ||
      (cachedPayload.interviews?.length ?? 0) > 0 ||
      (cachedPayload.reminder_candidates?.length ?? 0) > 0
    );
    
    if (hasData) {
      latestOperationsPayload = cachedPayload;
      const interviews = cachedPayload.interviews || [];
      stats.interviewsTotal.textContent = cachedPayload.stats?.interviews_total ?? interviews.length ?? 0;
      stats.interviewsPending.textContent = cachedPayload.stats?.interviews_pending_confirmation ?? 0;
      stats.interviewsConfirmed.textContent = interviews.filter((item) => item.confirmation_status === "confirmed").length;
      stats.remindersDue.textContent = cachedPayload.reminder_candidates?.length ?? 0;
      renderOperations();
      setMessage(interviewMessage, "Refreshing interview operations...", "pending");
    } else {
      setMessage(interviewMessage, "Loading interview operations...", "pending");
    }
  }
  const payload = await fetchJSON("/api/operations");
  latestOperationsPayload = payload;
  const interviews = payload.interviews || [];
  stats.interviewsTotal.textContent = payload.stats.interviews_total ?? interviews.length ?? 0;
  stats.interviewsPending.textContent = payload.stats.interviews_pending_confirmation ?? 0;
  stats.interviewsConfirmed.textContent = interviews.filter((item) => item.confirmation_status === "confirmed").length;
  stats.remindersDue.textContent = payload.reminder_candidates?.length ?? 0;
  renderOperations();
  storeCachedPayload(OPERATIONS_PAYLOAD_CACHE_KEY, payload);
  if (interviewMessage.classList.contains("pending")) {
    setMessage(interviewMessage, "", "");
  }
}

const interviewGuestNameInput = interviewForm.elements.guest_name;
const interviewTitleInput = interviewForm.elements.title;
let interviewTitleWasEdited = false;

interviewTitleInput.addEventListener("input", () => {
  interviewTitleWasEdited = Boolean(interviewTitleInput.value.trim());
});

interviewGuestNameInput.addEventListener("input", () => {
  if (!interviewTitleWasEdited && !interviewForm.elements.id.value) {
    const guestName = interviewGuestNameInput.value.trim();
    interviewTitleInput.value = guestName ? `A soulful conversation with ${guestName}` : "";
  }
});

interviewForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(interviewForm).entries());
  const interviewId = payload.id;
  const submitButton = interviewForm.querySelector("button[type='submit']");
  delete payload.id;
  submitButton.disabled = true;
  submitButton.textContent = interviewId ? "Saving..." : "Creating...";
  setMessage(interviewMessage, interviewId ? "Saving interview changes..." : "Saving interview...", "pending");

  try {
    await fetchJSON(interviewId ? `/api/interviews/${interviewId}` : "/api/interviews", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    resetInterviewForm();
    setMessage(interviewMessage, interviewId ? "Interview updated." : "Interview saved.", "success");
    await loadOperations();
  } catch (error) {
    setMessage(interviewMessage, error.message, "error");
  } finally {
    submitButton.disabled = false;
    submitButton.textContent = interviewId ? "Update Interview" : "Save Interview";
  }
});

interviewResetButton.addEventListener("click", () => {
  resetInterviewForm();
  setMessage(interviewMessage, "Back to creating a new interview.", "success");
});

refreshButton.addEventListener("click", async () => {
  refreshButton.disabled = true;
  refreshButton.textContent = "Refreshing...";
  setMessage(interviewMessage, "Refreshing interview operations...", "pending");
  try {
    await loadOperations();
  } catch (error) {
    setMessage(interviewMessage, error.message, "error");
  } finally {
    refreshButton.disabled = false;
    refreshButton.textContent = "Refresh";
  }
});

syncCalendarButton.addEventListener("click", async () => {
  syncCalendarButton.disabled = true;
  syncCalendarButton.textContent = "Syncing...";
  setMessage(interviewMessage, "Syncing Google Calendar...", "pending");
  try {
    const proposalResult = await fetchJSON("/api/google-calendar/sync", {
      method: "POST",
      body: JSON.stringify({}),
    });
    const proposals = proposalResult.proposals || [];
    if (!proposals.length) {
      setMessage(interviewMessage, "Google Calendar is already reconciled; no changes were proposed.", "success");
      return;
    }
    const summary = proposals.slice(0, 8).map((item) => `${item.action.toUpperCase()}: ${item.after?.guest_name || item.after?.title || item.calendar_event_id}`).join("\n");
    const suffix = proposals.length > 8 ? `\n…and ${proposals.length - 8} more.` : "";
    if (!confirmCriticalAction(`Review ${proposals.length} proposed calendar change(s):\n\n${summary}${suffix}\n\nApply these changes to Operations?`)) {
      setMessage(interviewMessage, `${proposals.length} calendar change(s) were proposed and left pending for review.`, "pending");
      return;
    }
    const result = await fetchJSON("/api/google-calendar/sync", {
      method: "POST",
      body: JSON.stringify({ proposal_ids: proposals.map((item) => item.id) }),
    });
    setMessage(
      interviewMessage,
      result.count
        ? `Calendar reconciliation complete. ${result.count} approved change(s) applied.`
        : "No calendar changes were applied.",
      "success",
    );
    await loadOperations();
  } catch (error) {
    setMessage(interviewMessage, error.message, "error");
  } finally {
    syncCalendarButton.disabled = false;
    syncCalendarButton.textContent = "Sync Google Calendar";
  }
});

if (backupDataButton) {
  backupDataButton.addEventListener("click", async () => {
    if (!confirmCriticalAction("Create and download a full backup ZIP now? This includes database snapshots and export files.")) {
      return;
    }
    backupDataButton.disabled = true;
    backupDataButton.textContent = "Creating Backup...";
    setMessage(interviewMessage, "Generating secure full backup archive...", "pending");
    try {
      const filename = await downloadSystemBackup();
      setMessage(interviewMessage, `Backup ready and downloaded: ${filename}`, "success");
    } catch (error) {
      setMessage(interviewMessage, error.message, "error");
    } finally {
      backupDataButton.disabled = false;
      backupDataButton.textContent = "Backup All Data";
    }
  });
}

[reminderSearchInput, interviewSearchInput, interviewYearFilter, interviewConfirmationFilter, interviewSort].forEach((node) => {
  node.addEventListener("input", () => {
    visibleReminderCount = REMINDER_PAGE_SIZE;
    visibleInterviewCount = INTERVIEW_PAGE_SIZE;
    renderOperations();
    window.PerformanceUtils?.updateWorkspaceUrlState({ q: interviewSearchInput.value });
  });
  node.addEventListener("change", () => {
    visibleReminderCount = REMINDER_PAGE_SIZE;
    visibleInterviewCount = INTERVIEW_PAGE_SIZE;
    renderOperations();
  });
});

reminderLoadMoreButton.addEventListener("click", () => {
  visibleReminderCount += REMINDER_PAGE_SIZE;
  renderOperations();
});

interviewLoadMoreButton.addEventListener("click", () => {
  visibleInterviewCount += INTERVIEW_PAGE_SIZE;
  renderOperations();
});

reminderPresetButtons.forEach((button) => {
  button.addEventListener("click", () => {
    activeReminderPreset = button.dataset.reminderPreset || "all";
    visibleReminderCount = REMINDER_PAGE_SIZE;
    renderOperations();
  });
});

interviewPresetButtons.forEach((button) => {
  button.addEventListener("click", () => {
    activeInterviewPreset = button.dataset.interviewPreset || "upcoming";
    window.PerformanceUtils?.updateWorkspaceUrlState({ preset: activeInterviewPreset });
    visibleInterviewCount = INTERVIEW_PAGE_SIZE;
    if (activeInterviewPreset === "needs_confirmation") {
      interviewConfirmationFilter.value = "pending";
    } else if (activeInterviewPreset === "upcoming") {
      interviewConfirmationFilter.value = "";
    }
    renderOperations();
  });
});

function applyUrlState() {
  const params = new URLSearchParams(window.location.search);
  const query = params.get("q");
  const preset = params.get("preset");
  const tab = params.get("tab");
  const createNew = params.get("new") === "1";

  if (query) {
    interviewSearchInput.value = query;
    reminderSearchInput.value = query;
  }
  if (preset && interviewPresetButtons.some((button) => button.dataset.interviewPreset === preset)) {
    activeInterviewPreset = preset;
  }
  if (tab && operationsTabButtons.some((button) => button.dataset.operationsTab === tab)) {
    activeOperationsTab = tab;
  }
  if (createNew) {
    interviewForm.elements.guest_id.value = params.get("guest_id") || "";
    interviewForm.elements.guest_name.value = params.get("guest_name") || "";
    interviewForm.elements.guest_email.value = params.get("guest_email") || "";
    const guestName = interviewForm.elements.guest_name.value.trim();
    interviewForm.elements.title.value = guestName ? `A soulful conversation with ${guestName}` : "";
    interviewTitleWasEdited = false;
    if (interviewCreateTool) interviewCreateTool.open = true;
    window.requestAnimationFrame(() => {
      interviewForm.elements.scheduled_for.focus({ preventScroll: true });
      interviewCreateTool?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
  setOperationsTab(activeOperationsTab);
}

operationsTabButtons.forEach((button) => {
  button.addEventListener("click", () => {
    setOperationsTab(button.dataset.operationsTab || "upcoming_interviews");
    window.PerformanceUtils?.updateWorkspaceUrlState({ tab: activeOperationsTab });
  });
});
window.PerformanceUtils?.installKeyboardTabs(operationsTabButtons, setOperationsTab);

resetInterviewForm();
applyUrlState();
if (!enforceHostedMode()) {
  loadOperations().catch((error) => {
    setMessage(interviewMessage, error.message, "error");
  });
}

// ==================== AI Features ====================

let aiEnabled = false;
const aiModal = document.getElementById("ai-modal");
const aiModalTitle = document.getElementById("ai-modal-title");
const aiModalBody = document.getElementById("ai-modal-body");
const aiModalClose = document.getElementById("ai-modal-close");
const aiModalCopy = document.getElementById("ai-modal-copy");
const aiModalDone = document.getElementById("ai-modal-done");
const aiStatusIndicator = document.getElementById("ai-status-indicator");
let currentAIContent = "";
let aiModalReturnFocus = null;

async function checkAIStatus() {
  try {
    const data = await fetchJSON("/api/ai/status");
    aiEnabled = data.configured || false;
    
    if (aiEnabled) {
      aiStatusIndicator.innerHTML = `<span class="status-badge success">✅ AI Enabled (${escapeHtml(data.model || 'GPT-4')})</span>`;
      // Show all AI buttons
      document.querySelectorAll(".ai-button").forEach(btn => {
        btn.style.display = "inline-block";
      });
    } else {
      aiStatusIndicator.innerHTML = `<span class="status-badge warning">⚠️ AI Not Configured</span>`;
      // Hide all AI buttons
      document.querySelectorAll(".ai-button").forEach(btn => {
        btn.style.display = "none";
      });
    }
  } catch (error) {
    aiStatusIndicator.innerHTML = `<span class="status-badge error">❌ AI Check Failed</span>`;
    document.querySelectorAll(".ai-button").forEach(btn => {
      btn.style.display = "none";
    });
  }
}

function showAIModal(title, content, returnFocus = null) {
  if (returnFocus) aiModalReturnFocus = returnFocus;
  aiModalTitle.textContent = title;
  aiModalBody.innerHTML = content;
  currentAIContent = content;
  aiModal.classList.remove("hidden");
  document.body.style.overflow = "hidden";
  window.requestAnimationFrame(() => aiModalClose?.focus());
}

function hideAIModal() {
  aiModal.classList.add("hidden");
  document.body.style.overflow = "";
  currentAIContent = "";
  if (aiModalReturnFocus?.isConnected) aiModalReturnFocus.focus();
  aiModalReturnFocus = null;
}

function copyAIContent() {
  const tempDiv = document.createElement("div");
  tempDiv.innerHTML = currentAIContent;
  const text = tempDiv.textContent || tempDiv.innerText || "";
  
  navigator.clipboard.writeText(text).then(() => {
    aiModalCopy.textContent = "✅ Copied!";
    setTimeout(() => {
      aiModalCopy.textContent = "📋 Copy";
    }, 2000);
  }).catch(err => {
    alert("Failed to copy: " + err.message);
  });
}

async function generateInterviewQuestionsForInterview(interview, returnFocus = null) {
  if (!aiEnabled) {
    alert("AI features are not available. Please configure OPENAI_API_KEY.");
    return;
  }

  try {
    showAIModal(`✨ Questions: ${interview.guest_name}`, `<p class="loading">Creating personalized questions from the linked guest application…</p>`, returnFocus);
    const data = await fetchJSON(`/api/guests/${interview.guest_id}/ai-interview-questions?num=10`, {timeoutMs: 150000});
    const questionsList = (data.questions || [])
      .map((question, index) => `<li><strong>${index + 1}.</strong> ${escapeHtml(question)}</li>`)
      .join("");
    const content = `
      <div class="ai-questions">
        <p class="ai-note">${data.cached ? "Loaded from saved AI preparation." : "Generated and saved for reuse."} Review each premise before recording.</p>
        <ol class="questions-list">${questionsList}</ol>
      </div>
    `;
    showAIModal(`✨ Questions: ${interview.guest_name}`, content);
  } catch (error) {
    showAIModal("Error", `<p class="error">Failed to generate questions: ${escapeHtml(error.message)}</p>`);
  }
}

async function generateInterviewManuscriptForInterview(interview, returnFocus = null) {
  if (!aiEnabled) {
    alert("AI features are not available. Please configure OPENAI_API_KEY.");
    return;
  }
  try {
    showAIModal(`✨ Manuscript: ${interview.guest_name}`, `<div class="ai-generation-status" role="status"><p class="loading">Drafting and editorially reviewing the interview…</p><p class="ai-note">This can take a few minutes. The request has a time limit and will show a recoverable error instead of loading forever.</p></div>`, returnFocus);
    const data = await fetchJSON(`/api/guests/${interview.guest_id}/ai-interview-manuscript`, {timeoutMs: 270000});
    const manuscript = data.manuscript || {};
    const list = (items, ordered = false) => {
      const tag = ordered ? "ol" : "ul";
      return `<${tag} class="questions-list">${(items || []).map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</${tag}>`;
    };
    showAIModal(`✨ Manuscript: ${interview.guest_name}`, `
      <article class="ai-manuscript">
        <p class="ai-note">${data.cached ? "Loaded from saved AI preparation." : "Generated and saved for reuse."} Review every factual premise before recording.</p>
        <section class="analysis-section"><h3>Core Theme</h3><p>${escapeHtml(manuscript.core_theme || "")}</p></section>
        <section class="analysis-section"><h3>Introduction</h3><p>${escapeHtml(manuscript.introduction || "")}</p></section>
        <section class="analysis-section"><h3>Main Questions</h3>${list(manuscript.main_questions, true)}</section>
        <section class="analysis-section"><h3>Closing Questions</h3>${list(manuscript.closing_questions, true)}</section>
        <section class="analysis-section"><h3>Listener Takeaways</h3>${list(manuscript.listener_takeaways)}</section>
        ${manuscript.producer_note ? `<section class="analysis-section"><h3>Producer Note</h3><p>${escapeHtml(manuscript.producer_note)}</p></section>` : ""}
      </article>`);
  } catch (error) {
    showAIModal("Manuscript unavailable", `<p class="error">${escapeHtml(error.message)}</p><p>Nothing was sent or published. Try again; a completed saved result will be reused.</p>`);
  }
}

// Modal event listeners
if (aiModalClose) {
  aiModalClose.addEventListener("click", hideAIModal);
}

if (aiModalDone) {
  aiModalDone.addEventListener("click", hideAIModal);
}

if (aiModalCopy) {
  aiModalCopy.addEventListener("click", copyAIContent);
}

if (aiModal) {
  aiModal.querySelector(".modal-backdrop")?.addEventListener("click", hideAIModal);
  aiModal.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      hideAIModal();
    }
  });
}

// Check AI status on load
if (!IS_FILE_PROTOCOL) {
  checkAIStatus();
}
