/**
 * Performance and UX Utilities for Mirror Talk Dashboard
 * Provides debouncing, caching, loading states, and request deduplication
 */

// ==================== Debouncing ====================

/**
 * Creates a debounced function that delays execution until after delay ms have elapsed
 * since the last time it was invoked.
 */
function debounce(func, delay = 300) {
  let timeoutId = null;
  let lastArgs = null;
  
  const debounced = function(...args) {
    lastArgs = args;
    clearTimeout(timeoutId);
    timeoutId = setTimeout(() => {
      func.apply(this, lastArgs);
      timeoutId = null;
      lastArgs = null;
    }, delay);
  };
  
  debounced.cancel = function() {
    clearTimeout(timeoutId);
    timeoutId = null;
    lastArgs = null;
  };
  
  debounced.flush = function() {
    if (timeoutId !== null && lastArgs !== null) {
      clearTimeout(timeoutId);
      func.apply(this, lastArgs);
      timeoutId = null;
      lastArgs = null;
    }
  };
  
  return debounced;
}

/**
 * Creates a throttled function that only executes at most once per interval.
 */
function throttle(func, interval = 300) {
  let lastCallTime = 0;
  let timeoutId = null;
  
  return function(...args) {
    const now = Date.now();
    const timeSinceLastCall = now - lastCallTime;
    
    if (timeSinceLastCall >= interval) {
      lastCallTime = now;
      func.apply(this, args);
    } else {
      clearTimeout(timeoutId);
      timeoutId = setTimeout(() => {
        lastCallTime = Date.now();
        func.apply(this, args);
      }, interval - timeSinceLastCall);
    }
  };
}

// ==================== Request Deduplication ====================

/**
 * Prevents duplicate in-flight requests for the same resource.
 * If a request is already in progress, returns the existing promise.
 */
class RequestDeduplicator {
  constructor() {
    this.inFlightRequests = new Map();
  }
  
  async dedupe(key, requestFn) {
    // If request already in flight, return existing promise
    if (this.inFlightRequests.has(key)) {
      return this.inFlightRequests.get(key);
    }
    
    // Start new request
    const promise = requestFn()
      .finally(() => {
        // Clean up when request completes
        this.inFlightRequests.delete(key);
      });
    
    this.inFlightRequests.set(key, promise);
    return promise;
  }
  
  clear(key) {
    if (key) {
      this.inFlightRequests.delete(key);
    } else {
      this.inFlightRequests.clear();
    }
  }
  
  isInFlight(key) {
    return this.inFlightRequests.has(key);
  }
}

// ==================== Loading State Management ====================

/**
 * Manages loading states for UI elements with automatic cleanup.
 */
class LoadingStateManager {
  constructor() {
    this.activeStates = new Map();
  }
  
  /**
   * Start loading state for a button or element
   */
  start(element, options = {}) {
    if (!element) return;
    
    const id = options.id || this._generateId(element);
    const originalText = element.textContent || element.innerText;
    const originalDisabled = element.disabled;
    const loadingText = options.loadingText || "Loading...";
    
    this.activeStates.set(id, {
      element,
      originalText,
      originalDisabled,
      startTime: Date.now()
    });
    
    element.disabled = true;
    element.classList.add('loading');
    if (element.tagName === 'BUTTON' || element.tagName === 'INPUT') {
      element.textContent = loadingText;
    }
    
    return id;
  }
  
  /**
   * End loading state for an element
   */
  end(idOrElement, options = {}) {
    const id = typeof idOrElement === 'string' ? idOrElement : this._generateId(idOrElement);
    const state = this.activeStates.get(id);
    
    if (!state) return;
    
    const { element, originalText, originalDisabled } = state;
    
    element.disabled = options.keepDisabled ? true : originalDisabled;
    element.classList.remove('loading');
    
    if (options.successText) {
      element.textContent = options.successText;
      setTimeout(() => {
        if (this.activeStates.has(id)) {
          element.textContent = originalText;
        }
      }, 2000);
    } else if (options.errorText) {
      element.textContent = options.errorText;
      setTimeout(() => {
        if (this.activeStates.has(id)) {
          element.textContent = originalText;
        }
      }, 3000);
    } else {
      element.textContent = originalText;
    }
    
    this.activeStates.delete(id);
  }
  
  /**
   * Execute an async function with automatic loading state management
   */
  async wrap(element, asyncFn, options = {}) {
    const id = this.start(element, options);
    try {
      const result = await asyncFn();
      this.end(id, { successText: options.successText });
      return result;
    } catch (error) {
      this.end(id, { errorText: options.errorText || 'Error' });
      throw error;
    }
  }
  
  _generateId(element) {
    if (!element._loadingId) {
      element._loadingId = `loading_${Math.random().toString(36).substr(2, 9)}`;
    }
    return element._loadingId;
  }
}

// ==================== Smart Cache ====================

/**
 * Smart caching with TTL and size limits
 */
class SmartCache {
  constructor(options = {}) {
    this.cache = new Map();
    this.maxSize = options.maxSize || 50;
    this.defaultTTL = options.defaultTTL || 5 * 60 * 1000; // 5 minutes
  }
  
  set(key, value, ttl = this.defaultTTL) {
    // Evict oldest if at capacity
    if (this.cache.size >= this.maxSize) {
      const firstKey = this.cache.keys().next().value;
      this.cache.delete(firstKey);
    }
    
    this.cache.set(key, {
      value,
      expires: ttl ? Date.now() + ttl : null
    });
  }
  
  get(key) {
    const entry = this.cache.get(key);
    if (!entry) return null;
    
    // Check expiration
    if (entry.expires && Date.now() > entry.expires) {
      this.cache.delete(key);
      return null;
    }
    
    return entry.value;
  }
  
  has(key) {
    return this.get(key) !== null;
  }
  
  delete(key) {
    this.cache.delete(key);
  }
  
  clear() {
    this.cache.clear();
  }
  
  prune() {
    const now = Date.now();
    for (const [key, entry] of this.cache.entries()) {
      if (entry.expires && now > entry.expires) {
        this.cache.delete(key);
      }
    }
  }
}

// ==================== Keyboard Shortcuts ====================

/**
 * Keyboard shortcut manager with command palette support
 */
class KeyboardShortcutManager {
  constructor() {
    this.shortcuts = new Map();
    this.enabled = true;
    this._boundHandler = this._handleKeyDown.bind(this);
  }
  
  register(shortcut, handler, description = '') {
    const normalizedShortcut = this._normalizeShortcut(shortcut);
    this.shortcuts.set(normalizedShortcut, { handler, description });
  }
  
  unregister(shortcut) {
    const normalizedShortcut = this._normalizeShortcut(shortcut);
    this.shortcuts.delete(normalizedShortcut);
  }
  
  enable() {
    if (!this.enabled) {
      this.enabled = true;
      document.addEventListener('keydown', this._boundHandler);
    }
  }
  
  disable() {
    if (this.enabled) {
      this.enabled = false;
      document.removeEventListener('keydown', this._boundHandler);
    }
  }
  
  _normalizeShortcut(shortcut) {
    return shortcut.toLowerCase()
      .replace(/\s+/g, '')
      .replace('cmd', 'meta')
      .split('+')
      .sort()
      .join('+');
  }
  
  _handleKeyDown(event) {
    // Don't trigger shortcuts when user is typing in inputs
    const target = event.target;
    if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) {
      // Allow Escape to work even in inputs
      if (event.key !== 'Escape') {
        return;
      }
    }
    
    const keys = [];
    if (event.ctrlKey) keys.push('ctrl');
    if (event.altKey) keys.push('alt');
    if (event.shiftKey) keys.push('shift');
    if (event.metaKey) keys.push('meta');
    
    const key = event.key.toLowerCase();
    if (!['control', 'alt', 'shift', 'meta'].includes(key)) {
      keys.push(key);
    }
    
    const shortcut = keys.sort().join('+');
    const handler = this.shortcuts.get(shortcut);
    
    if (handler) {
      event.preventDefault();
      handler.handler(event);
    }
  }
  
  getShortcuts() {
    return Array.from(this.shortcuts.entries()).map(([shortcut, { description }]) => ({
      shortcut: shortcut.replace('meta', navigator.platform.includes('Mac') ? '⌘' : 'Ctrl'),
      description
    }));
  }
}

// ==================== Optimistic UI Updates ====================

/**
 * Manages optimistic UI updates with rollback on error
 */
class OptimisticUpdateManager {
  constructor() {
    this.pendingUpdates = new Map();
  }
  
  async apply(id, optimisticFn, actualFn, rollbackFn) {
    // Apply optimistic update immediately
    const rollbackState = optimisticFn();
    
    this.pendingUpdates.set(id, { rollbackState, rollbackFn });
    
    try {
      // Perform actual operation
      const result = await actualFn();
      this.pendingUpdates.delete(id);
      return result;
    } catch (error) {
      // Rollback on error
      if (this.pendingUpdates.has(id)) {
        const { rollbackState, rollbackFn } = this.pendingUpdates.get(id);
        rollbackFn(rollbackState);
        this.pendingUpdates.delete(id);
      }
      throw error;
    }
  }
  
  rollback(id) {
    if (this.pendingUpdates.has(id)) {
      const { rollbackState, rollbackFn } = this.pendingUpdates.get(id);
      rollbackFn(rollbackState);
      this.pendingUpdates.delete(id);
    }
  }
  
  clear() {
    this.pendingUpdates.clear();
  }
}

// ==================== Error Recovery ====================

/**
 * Retry failed requests with exponential backoff
 */
async function retryWithBackoff(fn, options = {}) {
  const maxRetries = options.maxRetries || 3;
  const baseDelay = options.baseDelay || 1000;
  const maxDelay = options.maxDelay || 10000;
  const shouldRetry = options.shouldRetry || (() => true);
  
  let lastError;
  
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    try {
      return await fn();
    } catch (error) {
      lastError = error;
      
      if (attempt === maxRetries || !shouldRetry(error, attempt)) {
        throw error;
      }
      
      // Calculate delay with exponential backoff and jitter
      const delay = Math.min(
        baseDelay * Math.pow(2, attempt) + Math.random() * 1000,
        maxDelay
      );
      
      await new Promise(resolve => setTimeout(resolve, delay));
    }
  }
  
  throw lastError;
}

/**
 * Show user-friendly error messages
 */
function getUserFriendlyError(error) {
  if (!error) return 'An unknown error occurred';
  
  const message = error.message || String(error);
  
  // Network errors
  if (message.includes('fetch') || message.includes('network') || message.includes('NetworkError')) {
    return 'Connection issue. Please check your internet and try again.';
  }
  
  // Server errors
  if (message.includes('500') || message.includes('Internal Server Error')) {
    return 'Server error. Please try again in a moment.';
  }
  
  // Timeout errors
  if (message.includes('timeout') || message.includes('timed out')) {
    return 'Request timed out. Please try again.';
  }
  
  // Permission errors
  if (message.includes('403') || message.includes('Forbidden') || message.includes('unauthorized')) {
    return 'Permission denied. Please log in again.';
  }
  
  // Not found errors
  if (message.includes('404') || message.includes('Not Found')) {
    return 'Resource not found. It may have been deleted.';
  }
  
  return message;
}

function updateWorkspaceUrlState(changes) {
  const url = new URL(window.location.href);
  Object.entries(changes || {}).forEach(([key, value]) => {
    const normalized = String(value || "").trim();
    if (normalized) url.searchParams.set(key, normalized);
    else url.searchParams.delete(key);
  });
  window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
}

function installKeyboardTabs(buttons, activate) {
  const items = Array.from(buttons || []);
  items.forEach((button, index) => {
    button.setAttribute("tabindex", button.getAttribute("aria-selected") === "true" ? "0" : "-1");
    button.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      let target = index;
      if (event.key === "ArrowRight") target = (index + 1) % items.length;
      if (event.key === "ArrowLeft") target = (index - 1 + items.length) % items.length;
      if (event.key === "Home") target = 0;
      if (event.key === "End") target = items.length - 1;
      items[target].focus();
      items[target].click();
    });
  });
}

function installSavedViews(container, scope) {
  if (!container || !scope) return;
  const storageKey = `mirror-talk-saved-views:${scope}`;
  const readViews = () => {
    try { return JSON.parse(window.localStorage.getItem(storageKey) || "{}"); }
    catch (_error) { return {}; }
  };
  const writeViews = (views) => window.localStorage.setItem(storageKey, JSON.stringify(views));
  container.innerHTML = `
    <label class="toolbar-field"><span>Saved Views</span><select data-saved-view-select><option value="">Choose view</option></select></label>
    <button type="button" class="ghost-button" data-saved-view-save>Save Current View</button>
    <button type="button" class="ghost-button" data-saved-view-delete disabled>Delete View</button>`;
  const select = container.querySelector("[data-saved-view-select]");
  const deleteButton = container.querySelector("[data-saved-view-delete]");
  const render = () => {
    const views = readViews();
    select.innerHTML = `<option value="">Choose view</option>${Object.keys(views).sort().map((name) => `<option value="${name.replaceAll("&", "&amp;").replaceAll('"', "&quot;").replaceAll("<", "&lt;")}">${name.replaceAll("&", "&amp;").replaceAll("<", "&lt;")}</option>`).join("")}`;
    deleteButton.disabled = true;
  };
  container.querySelector("[data-saved-view-save]").addEventListener("click", async () => {
    const name = await window.WorkspaceShell?.requestDecision({title: "Save current view", description: "Saved views are stored in this browser and do not follow you to another device.", label: "View name", confirmLabel: "Save view"});
    if (!name) return;
    const views = readViews();
    views[name] = window.location.search;
    writeViews(views);
    render();
    select.value = name;
    deleteButton.disabled = false;
  });
  select.addEventListener("change", () => {
    deleteButton.disabled = !select.value;
    const query = readViews()[select.value];
    if (select.value && typeof query === "string") window.location.search = query;
  });
  deleteButton.addEventListener("click", () => {
    const views = readViews();
    delete views[select.value];
    writeViews(views);
    render();
  });
  render();
}

function escapeUtilityHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function renderActionQueue(container, queuePayload, options = {}) {
  if (!container) return;
  container.actionQueuePayload = queuePayload;
  container.actionQueueOptions = options;
  if (!container.actionQueueResponsiveBound) {
    const responsiveQuery = window.matchMedia("(max-width: 700px)");
    responsiveQuery.addEventListener("change", () => {
      container.dataset.expanded = "false";
      renderActionQueue(container, container.actionQueuePayload, container.actionQueueOptions);
    });
    container.actionQueueResponsiveBound = true;
  }
  const payload = queuePayload || {};
  const allItems = Array.isArray(payload.items) ? payload.items : [];
  const ownerFilter = container.dataset.ownerFilter || "";
  const focusFilter = container.dataset.focusFilter || "all";
  const workspaceDomain = ["guest", "interview", "episode"].includes(options.activeDomain) ? options.activeDomain : "all";
  const categoryFilter = container.dataset.categoryFilter || workspaceDomain;
  const bucketFilter = container.dataset.bucketFilter || "active";
  const sortMode = container.dataset.sortMode || "priority";
  const counts = payload.counts || {};
  const bucketItems = allItems.filter((item) => (
    bucketFilter === "all" || (item.bucket || "active") === bucketFilter
  ));
  const activeItems = allItems.filter((item) => (item.bucket || "active") === "active");
  const bucketCounts = {
    active: Number(counts.active ?? activeItems.length),
    backlog: Number(counts.backlog ?? allItems.filter((item) => item.bucket === "backlog").length),
    duplicate: Number(counts.duplicate ?? allItems.filter((item) => item.bucket === "duplicate").length),
    data_quality: Number(counts.data_quality ?? allItems.filter((item) => item.bucket === "data_quality").length),
    all: allItems.length,
  };
  const categoryCounts = {
    all: bucketItems.length,
    guest: bucketItems.filter((item) => item.domain === "guest").length,
    interview: bucketItems.filter((item) => item.domain === "interview").length,
    episode: bucketItems.filter((item) => item.domain === "episode").length,
  };
  const availableOwners = [...new Set(allItems.map((item) => String(item.owner || "").trim()).filter(Boolean))]
    .sort((left, right) => left.localeCompare(right));
  const matchesQueueFilters = (item) => {
    if (ownerFilter === "unassigned" && item.assignment_state !== "unassigned") return false;
    if (ownerFilter && ownerFilter !== "unassigned" && item.owner !== ownerFilter) return false;
    if (focusFilter === "urgent" && item.priority !== "urgent") return false;
    return true;
  };
  const filtered = bucketItems.filter((item) => (
    matchesQueueFilters(item) && (categoryFilter === "all" || item.domain === categoryFilter)
  ));
  const otherDomainCount = categoryFilter === "all"
    ? 0
    : bucketItems.filter((item) => matchesQueueFilters(item) && item.domain !== categoryFilter).length;
  const categoryLabels = { all: "all workspaces", guest: "guest", interview: "interview", episode: "release" };
  const domainOrder = { guest: 0, interview: 1, episode: 2 };
  const sorted = filtered.map((item, index) => ({ item, index })).sort((left, right) => {
    if (sortMode === "category") {
      const domainDifference = (domainOrder[left.item.domain] ?? 99) - (domainOrder[right.item.domain] ?? 99);
      if (domainDifference) return domainDifference;
    }
    if (sortMode === "due") {
      const leftDue = Date.parse(left.item.due_at || "") || Number.MAX_SAFE_INTEGER;
      const rightDue = Date.parse(right.item.due_at || "") || Number.MAX_SAFE_INTEGER;
      if (leftDue !== rightDue) return leftDue - rightDue;
    }
    const priorityDifference = Number(right.item.priority_score || 0) - Number(left.item.priority_score || 0);
    return priorityDifference || left.index - right.index;
  }).map(({ item }) => item);
  const expanded = container.dataset.expanded === "true";
  const collapsedLimit = window.matchMedia("(max-width: 700px)").matches ? 3 : 6;
  const visible = expanded ? sorted : sorted.slice(0, collapsedLimit);
  const generatedAt = payload.generated_at
    ? new Date(payload.generated_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
    : "Not available";
  const safeHref = (value) => {
    const candidate = String(value || "");
    return candidate.startsWith("/") && !candidate.startsWith("//") ? candidate : "#";
  };
  const activeUrgent = activeItems.filter((item) => item.priority === "urgent").length;
  const activeUnassigned = activeItems.filter((item) => item.assignment_state === "unassigned").length;
  const hiddenFromView = allItems.length - bucketItems.length;
  const bucketLabels = {
    active: "active",
    backlog: "backlog",
    duplicate: "duplicate",
    data_quality: "data quality",
    all: "all",
  };
  const bucketOptions = [
    ["active", "Active"],
    ["backlog", "Backlog"],
    ["duplicate", "Duplicates"],
    ["data_quality", "Data quality"],
    ["all", "All"],
  ].filter(([key]) => key === "active" || key === "all" || bucketCounts[key] > 0);

  container.innerHTML = `
    <div class="action-queue-heading">
      <div>
        <p class="eyebrow">Today</p>
        <h2>Action Queue</h2>
        <p>One prioritized view of guest decisions, interview risks, and release work.</p>
      </div>
      <div class="action-queue-counts" aria-label="Action queue summary">
        <span><strong>${escapeUtilityHtml(bucketCounts.active)}</strong> active</span>
        <span class="urgent"><strong>${escapeUtilityHtml(activeUrgent)}</strong> urgent</span>
        <span><strong>${escapeUtilityHtml(activeUnassigned)}</strong> unassigned</span>
      </div>
    </div>
    <div class="action-queue-controls">
      <div class="action-bucket-filters" aria-label="Filter action queue by work state">
        ${bucketOptions.map(([key, label]) => `<button type="button" class="preset-chip ${bucketFilter === key ? "active" : ""}" aria-pressed="${bucketFilter === key}" data-action-bucket="${key}">${escapeUtilityHtml(label)} <span>${escapeUtilityHtml(bucketCounts[key])}</span></button>`).join("")}
      </div>
      <div class="action-category-filters" aria-label="Filter action queue by work type">
        <button type="button" class="preset-chip ${categoryFilter === "all" ? "active" : ""}" aria-pressed="${categoryFilter === "all"}" data-action-category="all">All <span>${escapeUtilityHtml(categoryCounts.all)}</span></button>
        <button type="button" class="preset-chip ${categoryFilter === "guest" ? "active" : ""}" aria-pressed="${categoryFilter === "guest"}" data-action-category="guest">Guests <span>${escapeUtilityHtml(categoryCounts.guest)}</span></button>
        <button type="button" class="preset-chip ${categoryFilter === "interview" ? "active" : ""}" aria-pressed="${categoryFilter === "interview"}" data-action-category="interview">Interviews <span>${escapeUtilityHtml(categoryCounts.interview)}</span></button>
        <button type="button" class="preset-chip ${categoryFilter === "episode" ? "active" : ""}" aria-pressed="${categoryFilter === "episode"}" data-action-category="episode">Episodes <span>${escapeUtilityHtml(categoryCounts.episode)}</span></button>
      </div>
      <div class="action-queue-secondary-controls">
        <div class="view-presets" aria-label="Action queue urgency">
          <button type="button" class="preset-chip ${focusFilter === "all" ? "active" : ""}" aria-pressed="${focusFilter === "all"}" data-action-focus="all">All priorities</button>
          <button type="button" class="preset-chip ${focusFilter === "urgent" ? "active" : ""}" aria-pressed="${focusFilter === "urgent"}" data-action-focus="urgent">Urgent only</button>
        </div>
        <label class="toolbar-field action-sort-filter">
          <span>Sort</span>
          <select data-action-sort>
            <option value="priority" ${sortMode === "priority" ? "selected" : ""}>Priority</option>
            <option value="due" ${sortMode === "due" ? "selected" : ""}>Due soon</option>
            <option value="category" ${sortMode === "category" ? "selected" : ""}>Category</option>
          </select>
        </label>
        <label class="toolbar-field action-owner-filter">
          <span>Owner</span>
          <select data-action-owner>
            <option value="">All owners</option>
            <option value="unassigned" ${ownerFilter === "unassigned" ? "selected" : ""}>Unassigned</option>
            ${availableOwners.map((owner) => `<option value="${escapeUtilityHtml(owner)}" ${ownerFilter === owner ? "selected" : ""}>${escapeUtilityHtml(owner)}</option>`).join("")}
          </select>
        </label>
      </div>
    </div>
    <div class="action-queue-list">
      ${visible.length ? visible.map((item) => `
        <article class="action-queue-item ${escapeUtilityHtml(item.priority || "normal")}">
          <div class="action-queue-item-copy">
            <div class="action-queue-item-heading">
              <span class="action-domain ${escapeUtilityHtml(item.domain)}">${escapeUtilityHtml(item.domain)}</span>
              <span class="action-priority">${escapeUtilityHtml(item.priority || "normal")}</span>
              <span class="action-owner">${escapeUtilityHtml(item.owner || "Unassigned")}</span>
            </div>
            <h3>${escapeUtilityHtml(item.title || "Work item")}</h3>
            <p><strong>${escapeUtilityHtml(item.next_action || "Review")}</strong> · ${escapeUtilityHtml(item.reason || "Needs attention")}</p>
          </div>
          <a class="secondary-button action-queue-link" href="${escapeUtilityHtml(safeHref(item.href))}">${escapeUtilityHtml(item.action_label || "Open")}</a>
        </article>
      `).join("") : `<p class="action-queue-empty"><span>${otherDomainCount
        ? `No ${escapeUtilityHtml(categoryLabels[categoryFilter] || categoryFilter)} actions right now. ${escapeUtilityHtml(otherDomainCount)} action${otherDomainCount === 1 ? "" : "s"} from other workspaces ${otherDomainCount === 1 ? "is" : "are"} waiting.`
        : "No actions match this view. The current queue is clear."}</span>${otherDomainCount ? `<button type="button" class="ghost-button small-button" data-action-show-all>Show all actions</button>` : ""}</p>`}
    </div>
    <p class="action-queue-meta">Showing ${escapeUtilityHtml(visible.length)} of ${escapeUtilityHtml(sorted.length)} ${escapeUtilityHtml(bucketLabels[bucketFilter] || "matching")} actions${categoryFilter !== "all" ? ` · ${escapeUtilityHtml(categoryLabels[categoryFilter] || categoryFilter)} view` : ""}${hiddenFromView && bucketFilter !== "all" ? ` · ${escapeUtilityHtml(hiddenFromView)} more in other queue views` : ""}${payload.remaining ? ` · ${escapeUtilityHtml(payload.remaining)} lower-priority actions remain outside this focused payload` : ""}. Updated ${escapeUtilityHtml(generatedAt)}.</p>
    ${sorted.length > collapsedLimit ? `<button type="button" class="ghost-button action-queue-expand" data-action-expand>${expanded ? "Show priority actions only" : `Show all ${escapeUtilityHtml(sorted.length)} actions`}</button>` : ""}
  `;

  container.querySelectorAll("[data-action-bucket]").forEach((button) => {
    button.addEventListener("click", () => {
      container.dataset.bucketFilter = button.dataset.actionBucket || "active";
      container.dataset.expanded = "false";
      renderActionQueue(container, payload, options);
    });
  });
  container.querySelectorAll("[data-action-focus]").forEach((button) => {
    button.addEventListener("click", () => {
      container.dataset.focusFilter = button.dataset.actionFocus || "all";
      renderActionQueue(container, payload, options);
    });
  });
  container.querySelectorAll("[data-action-category]").forEach((button) => {
    button.addEventListener("click", () => {
      container.dataset.categoryFilter = button.dataset.actionCategory || "all";
      container.dataset.expanded = "false";
      renderActionQueue(container, payload, options);
    });
  });
  container.querySelector("[data-action-sort]")?.addEventListener("change", (event) => {
    container.dataset.sortMode = event.currentTarget.value || "priority";
    container.dataset.expanded = "false";
    renderActionQueue(container, payload, options);
  });
  container.querySelector("[data-action-owner]")?.addEventListener("change", (event) => {
    container.dataset.ownerFilter = event.currentTarget.value;
    container.dataset.expanded = "false";
    renderActionQueue(container, payload, options);
  });
  container.querySelector("[data-action-expand]")?.addEventListener("click", () => {
    container.dataset.expanded = expanded ? "false" : "true";
    renderActionQueue(container, payload, options);
  });
  container.querySelector("[data-action-show-all]")?.addEventListener("click", () => {
    container.dataset.categoryFilter = "all";
    container.dataset.expanded = "false";
    renderActionQueue(container, payload, options);
  });
}

// ==================== Export ====================

window.PerformanceUtils = {
  debounce,
  throttle,
  RequestDeduplicator,
  LoadingStateManager,
  SmartCache,
  KeyboardShortcutManager,
  OptimisticUpdateManager,
  retryWithBackoff,
  getUserFriendlyError,
  updateWorkspaceUrlState,
  installKeyboardTabs,
  installSavedViews,
  renderActionQueue
};
