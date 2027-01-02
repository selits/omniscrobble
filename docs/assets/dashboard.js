(() => {
    'use strict';
    const __omniFactories = Object.create(null);
    const __omniExports = Object.create(null);
    const __omniLoaded = Object.create(null);

    function __export(target, bindings) {
        for (const [name, getter] of Object.entries(bindings)) {
            Object.defineProperty(target, name, {
                enumerable: true,
                configurable: true,
                get: getter,
            });
        }
    }

    function __registerModule(id, factory) {
        __omniFactories[id] = factory;
        if (!__omniExports[id]) {
            __omniExports[id] = Object.create(null);
        }
    }

    function __require(id) {
        if (!__omniLoaded[id]) {
            const factory = __omniFactories[id];
            if (!factory) {
                throw new Error(`Unknown dashboard module: ${id}`);
            }
            __omniLoaded[id] = true;
            factory(__omniExports[id], __require, __export);
        }
        return __omniExports[id];
    }

    function __exposeModuleFunctions(exportsObj) {
        for (const key of Object.keys(exportsObj)) {
            const value = exportsObj[key];
            if (typeof value === 'function') {
                window[key] = value;
            }
        }
    }

// ---- api.js ----
__registerModule('./api.js', (__exports, __require, __export) => {
    __export(__exports, { isAdmin: () => isAdmin, isDemo: () => isDemo, isMember: () => isMember, ROOT_PATH: () => ROOT_PATH, appUrl: () => appUrl, escapeHtml: () => escapeHtml, encodeURIComponentForInlineJs: () => encodeURIComponentForInlineJs, ApiError: () => ApiError, isAbortError: () => isAbortError, getCsrfToken: () => getCsrfToken, extractApiErrorMessage: () => extractApiErrorMessage, cancelApiRequest: () => cancelApiRequest, apiFetch: () => apiFetch, apiJson: () => apiJson, apiGet: () => apiGet, apiPost: () => apiPost, apiPut: () => apiPut, apiPatch: () => apiPatch, apiDelete: () => apiDelete });
        const isAdmin = Boolean(window.dashboardConfig?.isAdmin);
        const isDemo = Boolean(window.dashboardConfig?.isDemo);
        const isMember = window.dashboardConfig?.isMember === true;
        const rawRootPath = (document.querySelector('meta[name="root-path"]')?.getAttribute('content') || '').trim();
        const ROOT_PATH = rawRootPath === '/' ? '' : rawRootPath.replace(/\/+$/, '');

        function appUrl(path) {
            const value = String(path ?? '');
            if (!ROOT_PATH || !value.startsWith('/') || value.startsWith('//')) {
                return value;
            }
            if (value === ROOT_PATH || value.startsWith(`${ROOT_PATH}/`) || value.startsWith(`${ROOT_PATH}?`)) {
                return value;
            }
            return `${ROOT_PATH}${value}`;
        }

        function escapeHtml(str) {
            return String(str || '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#039;');
        }

        function encodeURIComponentForInlineJs(value) {
            // encodeURIComponent leaves apostrophes unescaped, which can break out of
            // single-quoted inline handlers after HTML parsing.
            return encodeURIComponent(String(value ?? '')).replace(/'/g, '%27');
        }

        const API_MUTATING_METHODS = new Set(['POST', 'PUT', 'DELETE', 'PATCH']);
        const activeApiControllers = new Map();

        class ApiError extends Error {
            constructor(message, { status = 0, data = null, code = null, response = null, isAborted = false } = {}) {
                super(message);
                this.name = isAborted ? 'AbortError' : 'ApiError';
                this.status = status;
                this.data = data;
                this.code = code;
                this.response = response;
                this.isAuthError = status === 401 || status === 403;
                this.isAborted = Boolean(isAborted);
            }
        }

        function isAbortError(error) {
            return Boolean(error && (error.isAborted || error.name === 'AbortError'));
        }

        function getCsrfToken() {
            const match = document.cookie.match(/(^|;\s*)csrf_token=([^;]+)/);
            return match ? decodeURIComponent(match[2]) : '';
        }

        function extractApiErrorMessage(data, status, fallback = '') {
            if (data && typeof data === 'object') {
                if (typeof data.detail === 'string' && data.detail.trim()) return data.detail;
                if (Array.isArray(data.detail) && data.detail.length > 0) {
                    const formatted = data.detail
                        .map((item) => (item && typeof item.msg === 'string' ? item.msg : String(item)))
                        .filter(Boolean)
                        .join('; ');
                    if (formatted) return formatted;
                }
                if (typeof data.message === 'string' && data.message.trim()) return data.message;
                if (typeof data.error === 'string' && data.error.trim()) return data.error;
            }
            if (fallback) return fallback;
            return status ? `Request failed (HTTP ${status}).` : 'Network request failed.';
        }

        function hasHeaderCaseInsensitive(headers, targetName) {
            const lower = targetName.toLowerCase();
            if (headers instanceof Headers) return headers.has(lower);
            if (Array.isArray(headers)) {
                return headers.some((pair) => Array.isArray(pair) && String(pair[0] || '').toLowerCase() === lower);
            }
            if (headers && typeof headers === 'object') {
                return Object.keys(headers).some((key) => key.toLowerCase() === lower);
            }
            return false;
        }

        function buildApiHeaders(method, rawHeaders, hasJsonBody) {
            const normalizedMethod = String(method || 'GET').toUpperCase();
            const needsCsrf = API_MUTATING_METHODS.has(normalizedMethod);
            const csrfToken = needsCsrf ? getCsrfToken() : '';

            if (rawHeaders instanceof Headers) {
                const cloned = new Headers(rawHeaders);
                if (hasJsonBody && !cloned.has('content-type')) cloned.set('Content-Type', 'application/json');
                if (csrfToken && !cloned.has('x-csrf-token')) cloned.set('x-csrf-token', csrfToken);
                return cloned;
            }

            if (Array.isArray(rawHeaders)) {
                const pairs = rawHeaders.map((pair) => (Array.isArray(pair) ? [...pair] : pair));
                if (hasJsonBody && !hasHeaderCaseInsensitive(pairs, 'content-type')) {
                    pairs.push(['Content-Type', 'application/json']);
                }
                if (csrfToken && !hasHeaderCaseInsensitive(pairs, 'x-csrf-token')) {
                    pairs.push(['x-csrf-token', csrfToken]);
                }
                return pairs;
            }

            const headers = rawHeaders && typeof rawHeaders === 'object' ? { ...rawHeaders } : {};
            if (hasJsonBody && !hasHeaderCaseInsensitive(headers, 'content-type')) {
                headers['Content-Type'] = 'application/json';
            }
            if (csrfToken && !hasHeaderCaseInsensitive(headers, 'x-csrf-token')) {
                headers['x-csrf-token'] = csrfToken;
            }
            return Object.keys(headers).length > 0 ? headers : undefined;
        }

        function cancelApiRequest(cancelKey) {
            if (!cancelKey) return;
            const existing = activeApiControllers.get(cancelKey);
            if (existing) {
                activeApiControllers.delete(cancelKey);
                existing.abort();
            }
        }

        function applyApiLoadingState(loading, isLoading) {
            if (!loading) return null;
            if (typeof loading === 'function') {
                loading(isLoading);
                return null;
            }
            const target = loading instanceof Element ? loading : loading.element;
            if (!(target instanceof Element)) return null;
            const disableable = 'disabled' in target;
            if (isLoading) {
                const snapshot = {
                    wasDisabled: disableable ? Boolean(target.disabled) : false,
                    prevText: loading.busyText !== undefined ? target.textContent : null,
                };
                target.setAttribute('aria-busy', 'true');
                if (disableable) target.disabled = true;
                if (loading.busyText !== undefined) target.textContent = loading.busyText;
                return snapshot;
            }
            target.removeAttribute('aria-busy');
            if (disableable) target.disabled = Boolean(loading.snapshot?.wasDisabled);
            if (loading.idleText !== undefined) {
                target.textContent = loading.idleText;
            } else if (loading.snapshot && loading.snapshot.prevText !== null) {
                target.textContent = loading.snapshot.prevText;
            }
            return null;
        }

        async function apiFetch(url, options = {}) {
            const {
                json,
                cancelKey,
                loading,
                signal: externalSignal,
                errorMessage: _errorMessage,
                expectJson: _expectJson,
                onAuthError: _onAuthError,
                ...rest
            } = options || {};

            const method = (rest.method || 'GET').toUpperCase();
            const hasJsonBody = json !== undefined;
            const headers = buildApiHeaders(method, rest.headers, hasJsonBody);
            const fetchOptions = { ...rest, method };
            if (headers !== undefined) {
                fetchOptions.headers = headers;
            } else {
                delete fetchOptions.headers;
            }
            if (hasJsonBody) {
                fetchOptions.body = JSON.stringify(json);
            }

            let controller = null;
            let onExternalAbort = null;
            if (cancelKey && typeof AbortController === 'function') {
                cancelApiRequest(cancelKey);
                controller = new AbortController();
                activeApiControllers.set(cancelKey, controller);
                if (externalSignal) {
                    if (externalSignal.aborted) {
                        controller.abort(externalSignal.reason);
                    } else {
                        onExternalAbort = () => controller.abort(externalSignal.reason);
                        externalSignal.addEventListener('abort', onExternalAbort, { once: true });
                    }
                }
                fetchOptions.signal = controller.signal;
            } else if (externalSignal) {
                fetchOptions.signal = externalSignal;
            }

            const loadingSnapshot = applyApiLoadingState(loading, true);
            try {
                const resolvedUrl = typeof url === 'string' ? appUrl(url) : url;
                return await window.fetch(resolvedUrl, fetchOptions);
            } catch (error) {
                if (isAbortError(error)) {
                    throw new ApiError('Request cancelled.', { status: 0, isAborted: true });
                }
                throw error;
            } finally {
                if (externalSignal && onExternalAbort) {
                    externalSignal.removeEventListener('abort', onExternalAbort);
                }
                if (cancelKey && controller && activeApiControllers.get(cancelKey) === controller) {
                    activeApiControllers.delete(cancelKey);
                }
                if (loading) {
                    if (typeof loading === 'function') {
                        loading(false);
                    } else {
                        applyApiLoadingState(
                            loading instanceof Element ? { element: loading, snapshot: loadingSnapshot } : { ...loading, snapshot: loadingSnapshot },
                            false
                        );
                    }
                }
            }
        }

        async function apiJson(url, options = {}) {
            const { errorMessage = '', expectJson = true, onAuthError = null } = options || {};
            const response = await apiFetch(url, options);
            const rawText = await response.text();
            let data;
            if (rawText) {
                try {
                    data = JSON.parse(rawText);
                } catch (_) {
                    if (response.ok && expectJson) {
                        throw new ApiError(`The server returned an unreadable response (${response.status}).`, {
                            status: response.status,
                            response,
                        });
                    }
                    data = null;
                }
            } else {
                data = {};
            }
            if (!response.ok) {
                const message = extractApiErrorMessage(data, response.status, errorMessage);
                const error = new ApiError(message, {
                    status: response.status,
                    data,
                    code: data && typeof data.code === 'string' ? data.code : null,
                    response,
                });
                if (error.isAuthError && typeof onAuthError === 'function') {
                    onAuthError(error);
                }
                throw error;
            }
            return data;
        }

        function apiGet(url, options = {}) {
            return apiJson(url, { ...options, method: 'GET' });
        }

        function apiPost(url, json, options = {}) {
            return apiJson(url, { ...options, method: 'POST', json });
        }

        function apiPut(url, json, options = {}) {
            return apiJson(url, { ...options, method: 'PUT', json });
        }

        function apiPatch(url, json, options = {}) {
            return apiJson(url, { ...options, method: 'PATCH', json });
        }

        function apiDelete(url, options = {}) {
            return apiJson(url, { ...options, method: 'DELETE' });
        }

        window.OmniscrobbleApi = Object.freeze({
            ApiError,
            ROOT_PATH,
            appUrl,
            apiFetch,
            apiJson,
            apiGet,
            apiPost,
            apiPut,
            apiPatch,
            apiDelete,
            cancelRequest: cancelApiRequest,
            extractErrorMessage: extractApiErrorMessage,
            getCsrfToken,
            isAbortError,
        });
});

// ---- ui.js ----
__registerModule('./ui.js', (__exports, __require, __export) => {
    __export(__exports, { registerModal: () => registerModal, openModal: () => openModal, closeModal: () => closeModal, isModalOpen: () => isModalOpen, closeAllModals: () => closeAllModals, setStatusBanner: () => setStatusBanner, hideStatusBanner: () => hideStatusBanner, setStatusText: () => setStatusText, confirmAction: () => confirmAction, syncSelectionState: () => syncSelectionState, toggleAllSelection: () => toggleAllSelection, filterElementsByQuery: () => filterElementsByQuery, paginateList: () => paginateList, summarizeDecisionTrace: () => summarizeDecisionTrace, renderDecisionTrace: () => renderDecisionTrace });
    const { escapeHtml } = __require('./api.js');

        const modalRegistry = new Map();
        const closingModals = new Set();

        function resolveElement(target) {
            if (!target) return null;
            return typeof target === 'string' ? document.getElementById(target) : target;
        }

        function registerModal(modalId, options = {}) {
            if (!modalId) return;
            modalRegistry.set(modalId, {
                onClose: typeof options.onClose === 'function' ? options.onClose : null,
            });
        }

        function openModal(modalId, options = {}) {
            const modal = resolveElement(modalId);
            if (!modal) return null;
            modal.style.display = options.display || 'flex';
            return modal;
        }

        function closeModal(modalId) {
            const modal = resolveElement(modalId);
            const id = typeof modalId === 'string' ? modalId : modal?.id || '';
            if (modal) modal.style.display = 'none';
            if (!id || closingModals.has(id)) return;
            const entry = modalRegistry.get(id);
            if (entry?.onClose) {
                closingModals.add(id);
                try {
                    entry.onClose();
                } finally {
                    closingModals.delete(id);
                }
            }
        }

        function isModalOpen(modalId) {
            const modal = resolveElement(modalId);
            if (!modal) return false;
            return modal.style.display !== '' && modal.style.display !== 'none';
        }

        function closeAllModals() {
            for (const modalId of modalRegistry.keys()) {
                if (isModalOpen(modalId)) {
                    closeModal(modalId);
                }
            }
            document.querySelectorAll('.modal, #command-palette-modal').forEach((overlay) => {
                if (overlay.id && modalRegistry.has(overlay.id)) return;
                if (overlay.style.display && overlay.style.display !== 'none') {
                    overlay.style.display = 'none';
                }
            });
        }

        const STATUS_BANNER_STYLES = {
            success: { bg: 'var(--status-success-bg)', color: 'var(--status-success-text)' },
            warning: { bg: '#78350f', color: '#fef3c7' },
            error: { bg: 'var(--status-error-bg)', color: 'var(--status-error-text)' },
            info: { bg: 'var(--bg-surface)', color: 'var(--text-muted)' },
        };

        function setStatusBanner(target, message, options = {}) {
            const el = resolveElement(target);
            if (!el) return;
            const tone = options.tone || 'info';
            const palette = STATUS_BANNER_STYLES[tone] || STATUS_BANNER_STYLES.info;
            el.style.display = options.display || 'block';
            el.style.background = palette.bg;
            el.style.color = palette.color;
            el.textContent = String(message ?? '');
        }

        function hideStatusBanner(target) {
            const el = resolveElement(target);
            if (el) el.style.display = 'none';
        }

        function setStatusText(target, message) {
            const el = resolveElement(target);
            if (el) el.textContent = String(message ?? '');
        }

        function confirmAction(message) {
            return window.confirm(String(message ?? ''));
        }

        function syncSelectionState({
            totalCount = 0,
            selectedIds,
            masterCheckboxId = null,
            countElementId = null,
            actionButtonId = null,
            actionButtonLabel = null,
        }) {
            const count = selectedIds ? selectedIds.size : 0;
            const countEl = resolveElement(countElementId);
            if (countEl) countEl.textContent = String(count);

            const actionBtn = resolveElement(actionButtonId);
            if (actionBtn) {
                actionBtn.disabled = count === 0;
                if (typeof actionButtonLabel === 'function') {
                    actionBtn.textContent = actionButtonLabel(count);
                }
            }

            const masterCb = resolveElement(masterCheckboxId);
            if (masterCb) {
                masterCb.checked = totalCount > 0 && count === totalCount;
                masterCb.indeterminate = count > 0 && count < totalCount;
            }
            return count;
        }

        function toggleAllSelection({ checkboxSelector, checked, selectedIds, getId }) {
            document.querySelectorAll(checkboxSelector).forEach((cb) => {
                cb.checked = Boolean(checked);
                const id = typeof getId === 'function' ? getId(cb) : cb.dataset.id;
                if (id === undefined || id === null || id === '') return;
                if (checked) {
                    selectedIds.add(id);
                } else {
                    selectedIds.delete(id);
                }
            });
        }

        function filterElementsByQuery(selector, query, options = {}) {
            const normalized = String(query || '').toLowerCase().trim();
            const showDisplay = options.showDisplay ?? 'inline-flex';
            const getText = typeof options.getText === 'function'
                ? options.getText
                : (el) => (el.getAttribute('data-title') || el.textContent || '').toLowerCase();
            let visibleCount = 0;
            document.querySelectorAll(selector).forEach((el) => {
                const matches = !normalized || getText(el).includes(normalized);
                el.style.display = matches ? showDisplay : 'none';
                if (matches) visibleCount += 1;
            });
            return visibleCount;
        }

        function paginateList(items, currentPage, pageSize) {
            const list = Array.isArray(items) ? items : [];
            const totalItems = list.length;
            const effectiveSize = pageSize === 'all'
                ? Math.max(1, totalItems)
                : Math.max(1, Number.parseInt(pageSize, 10) || 10);
            const totalPages = Math.max(1, Math.ceil(totalItems / effectiveSize));
            const page = Math.min(Math.max(1, Number.parseInt(currentPage, 10) || 1), totalPages);
            const start = (page - 1) * effectiveSize;
            const end = Math.min(start + effectiveSize, totalItems);
            return {
                items: list.slice(start, end),
                page,
                totalPages,
                totalItems,
                start,
                end,
                effectiveSize,
            };
        }

        const DECISION_GATE_LABELS = Object.assign(Object.create(null), {
            auth: 'Auth',
            server_enabled: 'Server',
            loop_prevention: 'Loop Guard',
            user_allowed: 'User',
            media_filter: 'Filter',
            incognito: 'Incognito',
            automation_rule: 'Rule',
            progress: 'Progress',
            threshold: 'Threshold',
            delivery: 'Delivery',
        });

        const DECISION_STATUS_META = Object.assign(Object.create(null), {
            pass: { icon: '✓', label: 'Passed' },
            skip: { icon: '⊘', label: 'Skipped' },
            hold: { icon: '⧗', label: 'Held / Queued' },
            fail: { icon: '✕', label: 'Failed' },
        });

        function validTraceSteps(trace) {
            if (!Array.isArray(trace)) return [];
            return trace.filter((step) => step && typeof step === 'object' && typeof step.gate === 'string' && step.gate.trim());
        }

        function formatGateLabel(gateKey) {
            return Object.hasOwn(DECISION_GATE_LABELS, gateKey)
                ? DECISION_GATE_LABELS[gateKey]
                : gateKey.replaceAll('_', ' ');
        }

        function summarizeDecisionTrace(trace) {
            const steps = validTraceSteps(trace);
            if (!steps.length) return '';
            const stopper = steps.find(
                (step) => step.gate !== 'progress' && ['fail', 'hold', 'skip'].includes(String(step.status || '').toLowerCase()),
            );
            if (!stopper) return 'All gates passed';
            const gateKey = String(stopper.gate).trim();
            const gateName = formatGateLabel(gateKey);
            const rawStatus = String(stopper.status || '').toLowerCase();
            const statusKey = Object.hasOwn(DECISION_STATUS_META, rawStatus) ? rawStatus : 'pass';
            const detail = String(stopper.detail ?? '').trim();
            return detail ? `${gateName}: ${detail}` : `${gateName}: ${DECISION_STATUS_META[statusKey].label}`;
        }

        function renderDecisionTrace(trace, { showLabel = true } = {}) {
            const steps = validTraceSteps(trace);
            if (!steps.length) return '';
            const items = steps
                .map((step) => {
                    const rawStatus = String(step.status || '').toLowerCase();
                    const statusKey = Object.hasOwn(DECISION_STATUS_META, rawStatus) ? rawStatus : 'pass';
                    const meta = DECISION_STATUS_META[statusKey];
                    const gateKey = String(step.gate).trim();
                    const gateLabel = formatGateLabel(gateKey);
                    const viewing = gateKey === 'progress' && typeof step.viewing_ref === 'string'
                        ? ` · Viewing ${step.viewing_ref}`
                        : '';
                    const detail = `${String(step.detail ?? '').trim()}${viewing}`;
                    const titleText = detail ? `${gateLabel} (${meta.label}): ${detail}` : `${gateLabel}: ${meta.label}`;
                    const detailHtml = detail
                        ? `<span class="decision-gate-sep" aria-hidden="true">·</span><span class="decision-gate-detail">${escapeHtml(detail)}</span>`
                        : '';
                    return `<li class="decision-gate decision-gate-${statusKey}" title="${escapeHtml(titleText)}"><span class="decision-gate-icon" aria-hidden="true">${meta.icon}</span><span class="sr-only">${escapeHtml(meta.label)}: </span><span class="decision-gate-name">${escapeHtml(gateLabel)}</span>${detailHtml}</li>`;
                })
                .join('');
            const labelHtml = showLabel ? '<span class="decision-trace-label">Pipeline trace</span>' : '';
            return `<div class="decision-trace-strip">${labelHtml}<ol class="decision-trace-steps" role="list" aria-label="Decision pipeline trace">${items}</ol></div>`;
        }

        window.OmniscrobbleUi = Object.freeze({
            registerModal,
            openModal,
            closeModal,
            isModalOpen,
            closeAllModals,
            setStatusBanner,
            hideStatusBanner,
            setStatusText,
            confirmAction,
            syncSelectionState,
            toggleAllSelection,
            filterElementsByQuery,
            paginateList,
            renderDecisionTrace,
            summarizeDecisionTrace,
        });
});

// ---- up_next.js ----
__registerModule('./up_next.js', (__exports, __require, __export) => {
    __export(__exports, { switchUpNextTab: () => switchUpNextTab, setUpNextFilter: () => setUpNextFilter, toggleUpNextHiddenList: () => toggleUpNextHiddenList, markUpNextWatched: () => markUpNextWatched, hideUpNextShow: () => hideUpNextShow, unhideUpNextShow: () => unhideUpNextShow, fetchUpNext: () => fetchUpNext });
    const { apiFetch, encodeURIComponentForInlineJs, escapeHtml, isAdmin, isDemo } = __require('./api.js');
    const openUnlockModal = (...__args) => __omniExports['./core.js'].openUnlockModal(...__args);

let upNextData = { up_next: [], upcoming: [], up_next_count: 0, upcoming_count: 0, hidden_shows: [], hidden_count: 0, masked: false, sources: {} };
let activeUpNextTab = 'up_next';
let activeUpNextFilter = 'all';
let showHiddenList = false;
const demoHiddenItems = new Map();

function formatShortDate(raw) {
    if (!raw) return 'TBA';
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return String(raw).slice(0, 10);
    return d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
}

function renderCowatchBadge(isCowatch) {
    if (!isCowatch) return '';
    return '<span class="u-background-bg-surface u-color-text-heading u-padding-1px-6px u-border-radius-4px u-font-size-10px u-font-weight-600" style="border: 1px solid var(--accent-color);">Co-Watch</span>';
}

function renderWatchListBadges(lists) {
    if (!Array.isArray(lists) || lists.length === 0) return '';
    return lists
        .map(name => `<span class="u-background-bg-surface u-border-1px-solid-334155 u-color-text-muted u-padding-1px-6px u-border-radius-4px u-font-size-10px">${escapeHtml(name)}</span>`)
        .join(' ');
}

function matchesUpNextFilter(item) {
    if (activeUpNextFilter === 'cowatch') return Boolean(item && item.cowatch);
    if (activeUpNextFilter === 'solo') return !(item && item.cowatch);
    return true;
}

function renderHiddenShowsBar() {
    const toggleBtn = document.getElementById('up-next-hidden-toggle');
    const countEl = document.getElementById('up-next-hidden-count');
    const listEl = document.getElementById('up-next-hidden-list');
    const hidden = Array.isArray(upNextData.hidden_shows) ? upNextData.hidden_shows : [];
    const count = hidden.length;
    const canShowToggle = (isAdmin || isDemo) && count > 0;
    const showList = canShowToggle && showHiddenList;
    if (countEl) countEl.textContent = String(count);
    if (toggleBtn) {
        toggleBtn.classList.toggle('u-display-none', !canShowToggle);
        toggleBtn.setAttribute('aria-expanded', showList ? 'true' : 'false');
    }
    if (listEl) {
        listEl.classList.toggle('u-display-none', !showList);
        if (showList) {
            listEl.style.display = 'flex';
            listEl.innerHTML = hidden.map(title => {
                const encoded = encodeURIComponentForInlineJs(title);
                return `<span class="u-background-bg-surface u-border-1px-solid-334155 u-border-radius-4px u-padding-2px-8px u-font-size-11px u-color-text-heading" style="display: inline-flex; align-items: center; gap: 6px;">${escapeHtml(title)} <button type="button" class="btn-sm u-padding-1px-6px u-font-size-10px u-background-bg-page u-border-1px-solid-334155 u-color-accent-color u-cursor-pointer" onclick="unhideUpNextShow(decodeURIComponent('${encoded}'))">Restore</button></span>`;
            }).join('');
        } else {
            listEl.style.display = 'none';
            listEl.innerHTML = '';
        }
    }
}

function renderUpNextCard() {
    const container = document.getElementById('up-next-content');
    const nextCount = document.getElementById('up-next-count');
    const upcomingCount = document.getElementById('upcoming-count');
    const allUpNext = Array.isArray(upNextData.up_next) ? upNextData.up_next : [];
    const allUpcoming = Array.isArray(upNextData.upcoming) ? upNextData.upcoming : [];
    const filteredUpNext = allUpNext.filter(matchesUpNextFilter);
    const filteredUpcoming = allUpcoming.filter(matchesUpNextFilter);

    if (nextCount) nextCount.textContent = String(activeUpNextFilter === 'all' ? (upNextData.up_next_count ?? allUpNext.length) : filteredUpNext.length);
    if (upcomingCount) upcomingCount.textContent = String(activeUpNextFilter === 'all' ? (upNextData.upcoming_count ?? allUpcoming.length) : filteredUpcoming.length);
    renderHiddenShowsBar();
    if (!container) return;

    if (upNextData.masked) {
        container.innerHTML = '<div class="u-color-text-muted u-font-size-12px">Sign in to view Up Next episodes and upcoming releases.</div>';
        return;
    }

    if (activeUpNextTab === 'upcoming') {
        if (filteredUpcoming.length === 0) {
            const hasArr = Boolean(upNextData.sources && (upNextData.sources.sonarr || upNextData.sources.radarr));
            container.innerHTML = allUpcoming.length > 0
                ? '<div class="u-color-text-muted u-font-size-12px">No upcoming releases match this filter.</div>'
                : (hasArr
                    ? '<div class="u-color-text-muted u-font-size-12px">No upcoming Sonarr or Radarr releases in the next 7 days.</div>'
                    : '<div class="u-color-text-muted u-font-size-12px">Connect Sonarr or Radarr to display upcoming 7-day releases here.</div>');
            return;
        }
        container.innerHTML = filteredUpcoming.map(item => {
            const sourceBadge = item.source === 'sonarr' ? 'Sonarr' : 'Radarr';
            const statusText = item.has_file ? 'Downloaded' : 'Scheduled';
            return `
                <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
                    <div>
                        <div class="u-font-size-13px u-font-weight-600 u-color-text-heading">${escapeHtml(item.title || '')}</div>
                        <div class="u-font-size-11px u-color-text-muted" style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 2px;"><span>${escapeHtml(item.subtitle || '')} &bull; ${escapeHtml(sourceBadge)} &bull; ${escapeHtml(statusText)}</span>${renderCowatchBadge(item.cowatch)}${renderWatchListBadges(item.watch_lists)}</div>
                    </div>
                    <div class="u-font-size-11px u-color-text-heading u-font-weight-600">${escapeHtml(formatShortDate(item.date))}</div>
                </div>
            `;
        }).join('');
        return;
    }

    if (filteredUpNext.length === 0) {
        container.innerHTML = allUpNext.length > 0
            ? '<div class="u-color-text-muted u-font-size-12px">No Up Next episodes match this filter.</div>'
            : '<div class="u-color-text-muted u-font-size-12px">No recent episode history yet. Watch an episode to see what is up next.</div>';
        return;
    }
    container.innerHTML = filteredUpNext.map(item => {
        const origIndex = allUpNext.indexOf(item);
        const sourceLabels = { plex: 'Plex', jellyfin: 'Jellyfin', emby: 'Emby', sonarr: 'Sonarr' };
        const srcLabel = sourceLabels[item.source] || '';
        const metaParts = [];
        if (item.episode_title) metaParts.push(escapeHtml(item.episode_title));
        if (item.available && srcLabel) {
            metaParts.push(`Available on ${escapeHtml(srcLabel)}`);
        } else if (item.last_watched_code) {
            metaParts.push(`Last watched ${escapeHtml(item.last_watched_code)}`);
        }
        const metaHtml = metaParts.join(' &bull; ');
        const encodedShow = encodeURIComponentForInlineJs(item.show_title || '');
        const actionsHtml = (isAdmin || isDemo)
            ? `<button type="button" class="btn-sm u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading u-padding-2px-8px u-font-size-11px u-cursor-pointer" onclick="markUpNextWatched(${origIndex}, this)" title="Mark ${escapeHtml(item.next_code || '')} watched">&#x2713; Watched</button><button type="button" class="btn-sm u-background-bg-surface u-border-1px-solid-334155 u-color-text-muted u-padding-2px-8px u-font-size-11px u-cursor-pointer" onclick="hideUpNextShow(decodeURIComponent('${encodedShow}'))" title="Hide show from Up Next">Hide</button>`
            : '';
        return `
        <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
            <div>
                <div class="u-font-size-13px u-font-weight-600 u-color-text-heading">${escapeHtml(item.show_title || '')}</div>
                <div class="u-font-size-11px u-color-text-muted" style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 2px;"><span>${metaHtml}</span>${renderCowatchBadge(item.cowatch)}${renderWatchListBadges(item.watch_lists)}</div>
            </div>
            <div style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center;">
                <div class="u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Next: ${escapeHtml(item.next_code || '')}</div>
                ${actionsHtml}
            </div>
        </div>
    `;
    }).join('');
}

function switchUpNextTab(tab, btn) {
    activeUpNextTab = tab === 'upcoming' ? 'upcoming' : 'up_next';
    document.querySelectorAll('.up-next-tab').forEach(el => {
        el.style.background = 'var(--bg-surface)';
        el.style.color = 'var(--text-heading)';
        el.style.border = '1px solid var(--border-color)';
        el.style.fontWeight = '400';
        el.setAttribute('aria-pressed', 'false');
    });
    if (btn) {
        btn.style.border = '1px solid var(--accent-color)';
        btn.style.fontWeight = '600';
        btn.setAttribute('aria-pressed', 'true');
    }
    renderUpNextCard();
}

function setUpNextFilter(filter, btn) {
    activeUpNextFilter = ['cowatch', 'solo'].includes(filter) ? filter : 'all';
    document.querySelectorAll('.up-next-filter').forEach(el => {
        el.style.border = '1px solid var(--border-color)';
        el.style.fontWeight = '400';
        el.setAttribute('aria-pressed', 'false');
    });
    if (btn) {
        btn.style.border = '1px solid var(--accent-color)';
        btn.style.fontWeight = '600';
        btn.setAttribute('aria-pressed', 'true');
    }
    renderUpNextCard();
}

function toggleUpNextHiddenList() {
    showHiddenList = !showHiddenList;
    renderHiddenShowsBar();
}

async function handleUpNextError(res, fallbackMessage) {
    if (res.status === 401) {
        openUnlockModal();
        return;
    }
    const err = await res.json().catch(() => ({}));
    alert(err.detail || fallbackMessage);
}

async function markUpNextWatched(index, btn) {
    const item = (upNextData.up_next || [])[index];
    if (!item) return;
    const origText = btn ? btn.textContent : '';
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Saving...';
    }
    try {
        const url = isDemo ? '/api/scrobble/manual?demo=true' : '/api/scrobble/manual';
        const showIds = item.show_ids && typeof item.show_ids === 'object'
            ? item.show_ids
            : (item.series_ids && typeof item.series_ids === 'object' ? item.series_ids : {});
        const res = await apiFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                action: 'watched',
                media_type: 'episode',
                show_title: item.show_title || '',
                title: item.episode_title || item.show_title || '',
                season: Number(item.next_season || 1),
                episode: Number(item.next_episode || 1),
                // Episode metadata scoping: pass show-level IDs under show_ids, never ids
                ids: {},
                show_ids: showIds,
            }),
        });
        if (!res.ok) {
            if (res.status === 401) {
                openUnlockModal();
                return;
            }
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || 'Could not mark episode watched.');
        }
        const data = await res.json().catch(() => ({}));
        const outcome = String(data.status || '').toLowerCase();
        if (['skipped', 'failed', 'partial'].includes(outcome)) {
            alert(data.reason || data.message || `Episode watch outcome: ${outcome}.`);
            if (outcome !== 'partial' && btn) {
                btn.disabled = false;
                btn.textContent = origText;
            }
            if (outcome === 'skipped') return;
        }
        if (isDemo) {
            upNextData.up_next = (upNextData.up_next || []).filter((_, idx) => idx !== index);
            upNextData.up_next_count = upNextData.up_next.length;
            renderUpNextCard();
        } else {
            await fetchUpNext(true);
            if (typeof window.fetchEvents === 'function') window.fetchEvents();
        }
    } catch (err) {
        alert(err.message || 'Could not mark episode watched.');
        if (btn) {
            btn.disabled = false;
            btn.textContent = origText;
        }
    }
}

async function hideUpNextShow(showTitle) {
    const title = String(showTitle || '').trim();
    if (!title) return;
    try {
        const url = isDemo ? '/api/up-next/hide?demo=true' : '/api/up-next/hide';
        const res = await apiFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ show_title: title }),
        });
        if (!res.ok) {
            await handleUpNextError(res, 'Could not hide show right now.');
            return;
        }
        const lower = title.toLowerCase();
        if (isDemo) {
            const removed = (upNextData.up_next || []).find(row => String(row.show_title || '').trim().toLowerCase() === lower);
            if (removed) demoHiddenItems.set(lower, removed);
        }
        upNextData.up_next = (upNextData.up_next || []).filter(row => String(row.show_title || '').trim().toLowerCase() !== lower);
        upNextData.up_next_count = upNextData.up_next.length;
        const hidden = Array.isArray(upNextData.hidden_shows) ? [...upNextData.hidden_shows] : [];
        if (!hidden.some(item => String(item).trim().toLowerCase() === lower)) hidden.push(title);
        upNextData.hidden_shows = hidden;
        upNextData.hidden_count = hidden.length;
        renderUpNextCard();
    } catch (_err) {
        alert('Could not hide show right now.');
    }
}

async function unhideUpNextShow(showTitle) {
    const title = String(showTitle || '').trim();
    if (!title) return;
    try {
        const url = isDemo ? '/api/up-next/unhide?demo=true' : '/api/up-next/unhide';
        const res = await apiFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ show_title: title }),
        });
        if (!res.ok) {
            await handleUpNextError(res, 'Could not restore show right now.');
            return;
        }
        const lower = title.toLowerCase();
        const hidden = (Array.isArray(upNextData.hidden_shows) ? upNextData.hidden_shows : [])
            .filter(item => String(item).trim().toLowerCase() !== lower);
        upNextData.hidden_shows = hidden;
        upNextData.hidden_count = hidden.length;
        if (hidden.length === 0) showHiddenList = false;
        if (isDemo) {
            const restored = demoHiddenItems.get(lower);
            if (restored) {
                demoHiddenItems.delete(lower);
                const existing = Array.isArray(upNextData.up_next) ? [...upNextData.up_next] : [];
                if (!existing.some(row => String(row.show_title || '').trim().toLowerCase() === lower)) {
                    existing.push(restored);
                    upNextData.up_next = existing;
                    upNextData.up_next_count = existing.length;
                }
            }
            renderUpNextCard();
        } else {
            await fetchUpNext(true);
        }
    } catch (_err) {
        alert('Could not restore show right now.');
    }
}

async function fetchUpNext(force = false) {
    try {
        const params = new URLSearchParams();
        if (isDemo) params.set('demo', 'true');
        if (force) params.set('force', 'true');
        const query = params.toString();
        const url = query ? `/api/up-next?${query}` : '/api/up-next';
        const res = await apiFetch(url);
        if (!res.ok) return;
        upNextData = await res.json();
        renderUpNextCard();
    } catch (_err) {
        const container = document.getElementById('up-next-content');
        if (container) container.innerHTML = '<div class="u-color-text-muted u-font-size-12px">Could not load Up Next data right now.</div>';
    }
}
});

// ---- incognito.js ----
__registerModule('./incognito.js', (__exports, __require, __export) => {
    __export(__exports, { closeIncognitoControls: () => closeIncognitoControls, createIncognitoRule: () => createIncognitoRule, createIncognitoSchedule: () => createIncognitoSchedule, deleteIncognitoRule: () => deleteIncognitoRule, deleteIncognitoSchedule: () => deleteIncognitoSchedule, enableIncognitoPause: () => enableIncognitoPause, onIncognitoDurationChange: () => onIncognitoDurationChange, openIncognitoControls: () => openIncognitoControls, refreshIncognitoModalData: () => refreshIncognitoModalData, refreshIncognitoRules: () => refreshIncognitoRules, refreshIncognitoSchedules: () => refreshIncognitoSchedules, refreshIncognitoSessions: () => refreshIncognitoSessions, refreshIncognitoStatus: () => refreshIncognitoStatus, resumeIncognitoTracking: () => resumeIncognitoTracking, searchIncognitoMedia: () => searchIncognitoMedia, skipIncognitoSession: () => skipIncognitoSession, switchIncognitoTab: () => switchIncognitoTab, toggleIncognitoRule: () => toggleIncognitoRule, toggleIncognitoSchedule: () => toggleIncognitoSchedule, toggleIncognitoScheduleDay: () => toggleIncognitoScheduleDay, updateIncognitoSchedulePreview: () => updateIncognitoSchedulePreview, updateIncognitoSkipButton: () => updateIncognitoSkipButton });
    const { apiFetch, apiJson, cancelApiRequest, isAbortError } = __require('./api.js');
    const fetchPlayback = (...__args) => __omniExports['./playback.js'].fetchPlayback(...__args);
    const renderPlayback = (...__args) => __omniExports['./playback.js'].renderPlayback(...__args);
    const isLiveStreamConnected = (...__args) => __omniExports['./stream.js'].isLiveStreamConnected(...__args);
    const { closeModal, isModalOpen, openModal, registerModal, setStatusText } = __require('./ui.js');

        let incognitoPauseState = null;
        let incognitoSubmitting = false;
        let incognitoSessionsRequest = 0;
        let incognitoActiveTab = 'pause';
        const personalIncognito = Boolean(window.dashboardConfig?.isMember) && !window.dashboardConfig?.isAdmin;
        const isDemoIncognito = Boolean(window.dashboardConfig?.isDemo);
        const incognitoPath = path => personalIncognito ? `/api/incognito/personal/${path}` : `/api/incognito/${path}`;

        const DEMO_SEARCH_CATALOG = [
            { media_kind: 'movie', title: 'Inception', year: 2010, canonical_ids: { imdb: 'tt1375666', tmdb: '27205' }, source: 'trakt' },
            { media_kind: 'series', title: 'Breaking Bad', year: 2008, canonical_ids: { imdb: 'tt0903747', tmdb: '1396' }, source: 'trakt' },
            { media_kind: 'series', title: 'Death Note', year: 2006, canonical_ids: { anilist: '1535', mal: '1535' }, source: 'anilist' },
        ];
        let demoRules = [
            {
                rule_id: 'inc_rule_demo0001',
                scope: 'global',
                media_kind: 'movie',
                canonical_ids: { tmdb: '27205' },
                season: null,
                episode: null,
                label: 'Inception (2010)',
                active: true,
            },
            {
                rule_id: 'inc_rule_demo0002',
                scope: 'global',
                media_kind: 'series',
                canonical_ids: { anilist: '1535' },
                season: null,
                episode: null,
                label: 'Death Note (2006)',
                active: true,
            },
        ];
        let demoSchedules = [
            {
                schedule_id: 'inc_sched_demo001',
                scope: 'global',
                name: 'Late Night Quiet Window',
                days_mask: 127,
                start_minute: 22 * 60,
                end_minute: 2 * 60,
                timezone: 'UTC',
                active: true,
            },
        ];

        const DAY_LABELS = [
            { bit: 1, label: 'Mon' },
            { bit: 2, label: 'Tue' },
            { bit: 4, label: 'Wed' },
            { bit: 8, label: 'Thu' },
            { bit: 16, label: 'Fri' },
            { bit: 32, label: 'Sat' },
            { bit: 64, label: 'Sun' },
        ];

        function canListIncognitoSessions() {
            return incognitoPauseState?.protection_coverage === 'complete'
                && !incognitoPauseState.binding_required
                && !incognitoPauseState.active
                && !(personalIncognito && incognitoPauseState.viewing_held);
        }

        function incognitoCountdown(expiresAt) {
            if (expiresAt === null || expiresAt === undefined) return 'Until resumed';
            const expirySeconds = typeof expiresAt === 'number' ? expiresAt : Date.parse(expiresAt) / 1000;
            if (!Number.isFinite(expirySeconds)) return 'Until resumed';
            const remaining = Math.max(0, Math.ceil(expirySeconds - Date.now() / 1000));
            const hours = Math.floor(remaining / 3600);
            const minutes = Math.floor((remaining % 3600) / 60);
            const seconds = remaining % 60;
            return [hours, minutes, seconds].map(value => String(value).padStart(2, '0')).join(':');
        }

        function formatMinutesToTime(totalMinutes) {
            const safe = Number.isFinite(totalMinutes) ? Math.max(0, Math.min(1439, totalMinutes)) : 0;
            const hh = String(Math.floor(safe / 60)).padStart(2, '0');
            const mm = String(safe % 60).padStart(2, '0');
            return `${hh}:${mm}`;
        }

        function parseTimeToMinutes(value) {
            if (typeof value !== 'string' || !/^\d{2}:\d{2}$/.test(value)) return null;
            const [hh, mm] = value.split(':').map(Number);
            if (!Number.isInteger(hh) || !Number.isInteger(mm) || hh < 0 || hh > 23 || mm < 0 || mm > 59) return null;
            return hh * 60 + mm;
        }

        function formatDaysMask(mask) {
            if (mask === 127) return 'Daily';
            if (mask === 31) return 'Weekdays';
            if (mask === 96) return 'Weekends';
            return DAY_LABELS.filter(day => (mask & day.bit) !== 0).map(day => day.label).join(', ') || 'None';
        }

        function formatCanonicalIds(ids) {
            if (!ids || typeof ids !== 'object') return '';
            return Object.entries(ids).map(([k, v]) => `${k}:${v}`).join(' · ');
        }

        function renderIncognitoStatus() {
            const button = document.getElementById('incognito-status-button');
            const status = document.getElementById('incognito-current-status');
            const exclusionsTab = document.getElementById('incognito-tab-exclusions');
            const coverage = incognitoPauseState?.protection_coverage;
            const active = incognitoPauseState?.active;
            const activeSource = incognitoPauseState?.active_source;
            const scheduleName = incognitoPauseState?.active_schedule_name;
            const activeRuleCount = Number(incognitoPauseState?.active_rule_count || 0);
            const ready = Boolean(incognitoPauseState) && coverage !== 'unavailable';
            const bindingRequired = Boolean(incognitoPauseState?.binding_required);
            let label = 'Incognito';
            let detail = 'Incognito status could not be verified.';
            if (coverage === 'unavailable') {
                label = 'Incognito · Viewing held';
                detail = 'Viewing writes are held because the Incognito protection database is unavailable.';
            } else if (coverage === 'incomplete') {
                label = 'Incognito · Viewing held';
                detail = 'Viewing writes are held because restored protection coverage is incomplete.';
                if (personalIncognito ? incognitoPauseState?.global_active : active) detail += ' A global pause is also active.';
                if (personalIncognito && active) detail += ' Your personal pause is also active.';
            } else if (active && activeSource === 'schedule') {
                const countdown = incognitoCountdown(incognitoPauseState.expires_at);
                const namePart = scheduleName ? ` (${scheduleName})` : '';
                label = `Incognito · Schedule ${countdown}`;
                detail = `${personalIncognito ? 'Personal' : 'Global'} schedule${namePart} is active · ${countdown} remaining.`;
            } else if (active) {
                const countdown = incognitoCountdown(incognitoPauseState.expires_at);
                label = `Incognito · ${countdown}`;
                detail = incognitoPauseState.indefinite
                    ? `${personalIncognito ? 'Personal' : 'Global'} Incognito is active until resumed.`
                    : `${personalIncognito ? 'Personal' : 'Global'} Incognito is active · ${countdown} remaining.`;
            } else if (bindingRequired) {
                label = 'Incognito · Link profile';
                detail = 'Link a verified media-server profile in My account before enabling personal Incognito.';
            } else if (!personalIncognito && incognitoPauseState?.viewing_held) {
                label = 'Incognito · Some viewing held';
                detail = 'Some viewing is held while global tracking is active.';
            } else if (ready) {
                detail = incognitoPauseState.global_active
                    ? 'Global Incognito is active; your personal pause is not active.'
                    : `${personalIncognito ? 'Your personal' : 'Global'} tracking is active.`;
            }
            if (button) {
                if (button.textContent !== label) button.textContent = label;
                const ariaLabel = `${detail} Open Incognito controls.`;
                if (button.getAttribute('aria-label') !== ariaLabel) button.setAttribute('aria-label', ariaLabel);
            }
            if (status && status.textContent !== detail) status.textContent = detail;
            if (exclusionsTab) {
                const nextTabText = activeRuleCount > 0 ? `Exclusions (${activeRuleCount})` : 'Exclusions';
                if (exclusionsTab.textContent !== nextTabText) exclusionsTab.textContent = nextTabText;
            }
            const enable = document.getElementById('incognito-enable-button');
            const disable = document.getElementById('incognito-disable-button');
            if (enable) {
                enable.disabled = incognitoSubmitting || !ready || bindingRequired || (active && activeSource !== 'schedule')
                    || (personalIncognito && incognitoPauseState?.global_active);
            }
            if (disable) {
                disable.disabled = incognitoSubmitting || !ready || !active || activeSource === 'schedule';
            }
            updateIncognitoSkipButton();
            if (!canListIncognitoSessions()) {
                const controls = document.getElementById('incognito-session-controls');
                if (controls) controls.hidden = true;
            }
        }

        function switchIncognitoTab(tab) {
            const target = (tab === 'exclusions' || tab === 'schedules') ? tab : 'pause';
            incognitoActiveTab = target;
            for (const name of ['pause', 'exclusions', 'schedules']) {
                const tabBtn = document.getElementById(`incognito-tab-${name}`);
                const pane = document.getElementById(`incognito-pane-${name}`);
                const selected = name === target;
                if (tabBtn) tabBtn.setAttribute('aria-selected', selected ? 'true' : 'false');
                if (pane) pane.hidden = !selected;
            }
            if (target === 'exclusions') void refreshIncognitoRules();
            if (target === 'schedules') void refreshIncognitoSchedules();
        }

        function onIncognitoDurationChange() {
            const select = document.getElementById('incognito-duration');
            const wrap = document.getElementById('incognito-custom-duration-wrap');
            if (wrap && select) wrap.hidden = select.value !== 'custom';
        }

        function refreshIncognitoModalData() {
            if (!isModalOpen('incognito-modal')) return;
            void refreshIncognitoSessions();
            if (incognitoActiveTab === 'exclusions') void refreshIncognitoRules();
            if (incognitoActiveTab === 'schedules') void refreshIncognitoSchedules();
        }

        async function refreshIncognitoStatus() {
            if ((!window.dashboardConfig?.isAdmin && !window.dashboardConfig?.isMember) || isDemoIncognito) return;
            try {
                incognitoPauseState = await apiJson(incognitoPath('status'), {
                    cache: 'no-store',
                    cancelKey: 'incognito:status',
                    errorMessage: 'Incognito status is unavailable.',
                });
                renderIncognitoStatus();
            } catch (error) {
                if (isAbortError(error)) return;
                incognitoPauseState = null;
                renderIncognitoStatus();
                setStatusText('incognito-message', error.message || 'Incognito status is unavailable.');
            }
        }

        async function openIncognitoControls() {
            const modal = openModal('incognito-modal');
            if (!modal) return;
            const title = document.getElementById('incognito-title');
            if (title) title.textContent = personalIncognito ? 'Personal Incognito' : 'Incognito';
            const explanation = modal.querySelector('.incognito-explanation');
            if (explanation) explanation.textContent = personalIncognito
                ? 'Pause tracking for your linked media-server profiles. Activity excluded during a pause stays private after resume.'
                : 'Global pause applies to all viewing accounts. Activity excluded during a pause will stay private after resume. Already delivered tracker history cannot be withdrawn automatically.';
            const tzInput = document.getElementById('incognito-sched-tz');
            if (tzInput && (!tzInput.value || tzInput.value === 'UTC')) {
                try {
                    const detected = Intl.DateTimeFormat().resolvedOptions().timeZone;
                    if (detected) tzInput.value = detected;
                } catch {
                    tzInput.value = 'UTC';
                }
            }
            updateIncognitoSchedulePreview();
            onIncognitoDurationChange();
            switchIncognitoTab('pause');
            setStatusText('incognito-message', '');
            if (isDemoIncognito) {
                incognitoPauseState = {
                    active: false,
                    protection_coverage: 'complete',
                    viewing_held: false,
                    active_source: null,
                    active_schedule_name: null,
                    active_rule_count: demoRules.filter(r => r.active).length,
                };
                renderIncognitoStatus();
                return;
            }
            await refreshIncognitoStatus();
            await refreshIncognitoSessions();
        }

        registerModal('incognito-modal', {
            onClose: () => {
                incognitoSessionsRequest++;
                cancelApiRequest('incognito:sessions');
            },
        });

        function closeIncognitoControls() {
            closeModal('incognito-modal');
        }

        async function submitIncognitoRequest(path, body) {
            if (incognitoSubmitting) return;
            incognitoSubmitting = true;
            renderIncognitoStatus();
            const message = document.getElementById('incognito-message');
            if (message) message.textContent = 'Updating Incognito…';
            try {
                const requestOptions = body === null
                    ? { method: 'POST', headers: { 'Content-Type': 'application/json' } }
                    : { method: 'POST', json: body };
                const response = await apiFetch(path, requestOptions);
                const data = await response.json().catch(() => null);
                if (response.status === 409 && path === incognitoPath('skip-session')) {
                    document.getElementById('incognito-session').value = '';
                    updateIncognitoSkipButton();
                    await refreshIncognitoStatus();
                    await refreshIncognitoSessions();
                    if (message) message.textContent = 'That playback is no longer available to skip. Choose another active session.';
                    return;
                }
                if (!response.ok) {
                    const detail = typeof data?.detail === 'string' && data.detail;
                    if (response.status === 503) {
                        renderPlayback({});
                        void fetchPlayback();
                        await refreshIncognitoStatus();
                        await refreshIncognitoSessions();
                    }
                    throw new Error(detail || `Could not update Incognito status (HTTP ${response.status}).`);
                }
                const feedback = {
                    paused: `${personalIncognito ? 'Personal' : 'Global'} Incognito is active.`,
                    active: `${personalIncognito ? 'Personal' : 'Global'} tracking resumed. Sessions already marked private remain protected.`,
                    held: personalIncognito
                        ? 'Your personal pause ended. Viewing writes are still held.'
                        : 'The global pause ended. Viewing writes are still held.',
                    private: 'This session is private. Tracker writes already sent may still complete.',
                }[data?.status];
                if (!feedback) throw new Error('The server returned an unreadable Incognito response.');
                if (data.status === 'private' || data.status === 'paused') {
                    renderPlayback({});
                    void fetchPlayback();
                }
                if (message) message.textContent = feedback;
                await refreshIncognitoStatus();
                await refreshIncognitoSessions();
            } catch (error) {
                if (message) message.textContent = error.message || 'Could not update Incognito status.';
            } finally {
                incognitoSubmitting = false;
                renderIncognitoStatus();
            }
        }

        function enableIncognitoPause() {
            const select = document.getElementById('incognito-duration');
            if (!select) return;
            let duration = null;
            if (select.value === 'custom') {
                const customInput = document.getElementById('incognito-custom-minutes');
                const parsed = Number(customInput?.value);
                if (!Number.isInteger(parsed) || parsed < 5 || parsed > 1440) {
                    setStatusText('incognito-message', 'Enter a whole number of minutes between 5 and 1440.');
                    return;
                }
                duration = parsed;
            } else if (select.value !== 'indefinite') {
                duration = Number(select.value);
            }
            if (isDemoIncognito) {
                const expiresAt = duration === null ? null : new Date(Date.now() + duration * 60000).toISOString();
                incognitoPauseState = {
                    ...incognitoPauseState,
                    active: true,
                    active_source: 'manual',
                    indefinite: duration === null,
                    expires_at: expiresAt,
                };
                renderIncognitoStatus();
                setStatusText('incognito-message', 'Demo Incognito pause enabled.');
                return;
            }
            submitIncognitoRequest(incognitoPath('enable'), { duration_minutes: duration });
        }

        function resumeIncognitoTracking() {
            if (isDemoIncognito) {
                incognitoPauseState = {
                    ...incognitoPauseState,
                    active: false,
                    active_source: null,
                    indefinite: false,
                    expires_at: null,
                };
                renderIncognitoStatus();
                setStatusText('incognito-message', 'Demo tracking resumed.');
                return;
            }
            submitIncognitoRequest(incognitoPath('disable'), null);
        }

        async function refreshIncognitoSessions() {
            const request = ++incognitoSessionsRequest;
            const controls = document.getElementById('incognito-session-controls');
            const select = document.getElementById('incognito-session');
            const possibleNote = document.getElementById('incognito-possible-match-note');
            if (!controls || !select) return;
            if (isDemoIncognito || !canListIncognitoSessions()) {
                controls.hidden = true;
                select.replaceChildren();
                if (possibleNote) possibleNote.hidden = true;
                return;
            }
            try {
                const { sessions } = await apiJson(incognitoPath('sessions'), {
                    cache: 'no-store',
                    cancelKey: 'incognito:sessions',
                    errorMessage: 'Could not list playback.',
                });
                if (request !== incognitoSessionsRequest || !canListIncognitoSessions()) return;
                const previousSelection = select.value;
                const hadChoices = select.options.length > 0;
                select.replaceChildren();
                if (possibleNote) possibleNote.hidden = !sessions.some(session => session.match_confidence === 'possible');
                for (const session of sessions) {
                    const label = (session.player ? session.title + ' · ' + session.player : session.title)
                        + (session.match_confidence === 'possible' ? ' · possible Plex match' : '');
                    select.add(new Option(label, session.session_id));
                }
                if (hadChoices && !sessions.some(session => session.session_id === previousSelection)) {
                    const placeholder = new Option('Choose active playback', '', true, true);
                    placeholder.disabled = true;
                    select.add(placeholder, 0);
                } else if (hadChoices) {
                    select.value = previousSelection;
                }
                updateIncognitoSkipButton();
                controls.hidden = sessions.length === 0;
            } catch {
                if (request !== incognitoSessionsRequest) return;
                controls.hidden = true;
                select.replaceChildren();
            }
        }

        function updateIncognitoSkipButton() {
            const button = document.getElementById('incognito-skip-button');
            const select = document.getElementById('incognito-session');
            if (button) button.disabled = incognitoSubmitting || !canListIncognitoSessions() || !select?.value;
        }

        function skipIncognitoSession() {
            const sessionId = document.getElementById('incognito-session').value;
            if (sessionId) submitIncognitoRequest(incognitoPath('skip-session'), { session_id: sessionId });
        }

        function appendEmptyListMessage(container, text) {
            const p = document.createElement('p');
            p.className = 'incognito-list-item-meta u-margin-0';
            p.textContent = text;
            container.appendChild(p);
        }

        function renderIncognitoRules(rules) {
            const container = document.getElementById('incognito-rules-list');
            if (!container) return;
            container.replaceChildren();
            if (!rules || rules.length === 0) {
                appendEmptyListMessage(container, 'No saved exclusion rules yet.');
                return;
            }
            for (const rule of rules) {
                const item = document.createElement('div');
                item.className = 'incognito-list-item';

                const header = document.createElement('div');
                header.className = 'incognito-list-item-header';

                const title = document.createElement('span');
                title.className = 'incognito-list-item-title';
                const coord = rule.media_kind === 'episode' && rule.season !== null && rule.episode !== null
                    ? ` · S${String(rule.season).padStart(2, '0')}E${String(rule.episode).padStart(2, '0')}`
                    : '';
                title.textContent = `${rule.label || formatCanonicalIds(rule.canonical_ids) || rule.media_kind}${coord}`;
                header.appendChild(title);

                const badge = document.createElement('span');
                badge.className = 'incognito-list-item-meta';
                badge.textContent = `${rule.media_kind} · ${rule.active ? 'active' : 'paused'}`;
                header.appendChild(badge);
                item.appendChild(header);

                const idsMeta = document.createElement('div');
                idsMeta.className = 'incognito-list-item-meta';
                idsMeta.textContent = formatCanonicalIds(rule.canonical_ids);
                item.appendChild(idsMeta);

                const actions = document.createElement('div');
                actions.className = 'incognito-list-actions';

                const toggleBtn = document.createElement('button');
                toggleBtn.type = 'button';
                toggleBtn.className = 'btn-sm';
                toggleBtn.textContent = rule.active ? 'Pause rule' : 'Resume rule';
                toggleBtn.addEventListener('click', () => {
                    void toggleIncognitoRule(rule.rule_id, !rule.active);
                });
                actions.appendChild(toggleBtn);

                const deleteBtn = document.createElement('button');
                deleteBtn.type = 'button';
                deleteBtn.className = 'btn-sm';
                deleteBtn.textContent = 'Remove';
                deleteBtn.addEventListener('click', () => {
                    void deleteIncognitoRule(rule.rule_id);
                });
                actions.appendChild(deleteBtn);

                item.appendChild(actions);
                container.appendChild(item);
            }
        }

        async function refreshIncognitoRules() {
            const showInactive = Boolean(document.getElementById('incognito-show-inactive')?.checked);
            if (isDemoIncognito) {
                const filtered = showInactive ? demoRules : demoRules.filter(r => r.active);
                renderIncognitoRules(filtered);
                return;
            }
            try {
                const suffix = showInactive ? 'exclusions?include_inactive=true' : 'exclusions';
                const data = await apiJson(incognitoPath(suffix), {
                    cache: 'no-store',
                    cancelKey: 'incognito:rules',
                    errorMessage: 'Could not load exclusion rules.',
                });
                renderIncognitoRules(data?.rules || []);
            } catch (error) {
                if (isAbortError(error)) return;
                setStatusText('incognito-message', error.message || 'Could not load exclusion rules.');
            }
        }

        function renderIncognitoSearchResults(results) {
            const container = document.getElementById('incognito-search-results');
            if (!container) return;
            container.replaceChildren();
            if (!results || results.length === 0) {
                appendEmptyListMessage(container, 'No matching items with canonical IDs found.');
                return;
            }
            for (const entry of results) {
                const item = document.createElement('div');
                item.className = 'incognito-list-item';

                const header = document.createElement('div');
                header.className = 'incognito-list-item-header';

                const title = document.createElement('span');
                title.className = 'incognito-list-item-title';
                const yearText = entry.year ? ` (${entry.year})` : '';
                title.textContent = `${entry.title}${yearText}`;
                header.appendChild(title);

                const meta = document.createElement('span');
                meta.className = 'incognito-list-item-meta';
                meta.textContent = `${entry.media_kind} · ${entry.source}`;
                header.appendChild(meta);
                item.appendChild(header);

                const idsMeta = document.createElement('div');
                idsMeta.className = 'incognito-list-item-meta';
                idsMeta.textContent = formatCanonicalIds(entry.canonical_ids);
                item.appendChild(idsMeta);

                const actions = document.createElement('div');
                actions.className = 'incognito-list-actions';

                const labelText = entry.year ? `${entry.title} (${entry.year})` : entry.title;
                const addBtn = document.createElement('button');
                addBtn.type = 'button';
                addBtn.className = 'btn-sm u-background-accent-color u-color-fff';
                addBtn.textContent = entry.media_kind === 'movie' ? 'Exclude movie' : 'Exclude entire series';
                addBtn.addEventListener('click', () => {
                    void createIncognitoRule({
                        media_kind: entry.media_kind === 'movie' ? 'movie' : 'series',
                        canonical_ids: entry.canonical_ids,
                        label: labelText,
                    });
                });
                actions.appendChild(addBtn);

                if (entry.media_kind === 'series') {
                    const epWrap = document.createElement('div');
                    epWrap.className = 'incognito-episode-form';

                    const seasonInput = document.createElement('input');
                    seasonInput.type = 'number';
                    seasonInput.min = '0';
                    seasonInput.value = '1';
                    seasonInput.className = 'incognito-input';
                    seasonInput.setAttribute('aria-label', `Season for ${entry.title}`);
                    epWrap.appendChild(seasonInput);

                    const epInput = document.createElement('input');
                    epInput.type = 'number';
                    epInput.min = '0';
                    epInput.value = '1';
                    epInput.className = 'incognito-input';
                    epInput.setAttribute('aria-label', `Episode for ${entry.title}`);
                    epWrap.appendChild(epInput);

                    const epBtn = document.createElement('button');
                    epBtn.type = 'button';
                    epBtn.className = 'btn-sm';
                    epBtn.textContent = 'Exclude episode';
                    epBtn.addEventListener('click', () => {
                        const season = Number(seasonInput.value);
                        const episode = Number(epInput.value);
                        if (!Number.isInteger(season) || season < 0 || !Number.isInteger(episode) || episode < 0) {
                            setStatusText('incognito-message', 'Enter non-negative whole numbers for season and episode.');
                            return;
                        }
                        void createIncognitoRule({
                            media_kind: 'episode',
                            canonical_ids: entry.canonical_ids,
                            season,
                            episode,
                            label: labelText,
                        });
                    });
                    epWrap.appendChild(epBtn);
                    actions.appendChild(epWrap);
                }

                item.appendChild(actions);
                container.appendChild(item);
            }
        }

        async function searchIncognitoMedia() {
            const input = document.getElementById('incognito-search-input');
            const typeSelect = document.getElementById('incognito-search-type');
            const query = (input?.value || '').trim();
            const mediaType = typeSelect?.value || 'all';
            if (!query) {
                setStatusText('incognito-message', 'Enter a title to search.');
                return;
            }
            if (isDemoIncognito) {
                const lower = query.toLowerCase();
                const matches = DEMO_SEARCH_CATALOG.filter(entry =>
                    entry.title.toLowerCase().includes(lower)
                    && (mediaType === 'all' || mediaType === 'anime' ? (mediaType !== 'anime' || entry.source === 'anilist') : entry.media_kind === mediaType)
                );
                renderIncognitoSearchResults(matches);
                return;
            }
            try {
                const params = new URLSearchParams({ query, type: mediaType });
                const data = await apiJson(`/api/incognito/media-search?${params.toString()}`, {
                    cache: 'no-store',
                    cancelKey: 'incognito:search',
                    errorMessage: 'Media search failed.',
                });
                renderIncognitoSearchResults(data?.results || []);
            } catch (error) {
                if (isAbortError(error)) return;
                setStatusText('incognito-message', error.message || 'Media search failed.');
            }
        }

        async function createIncognitoRule(payload) {
            if (isDemoIncognito) {
                demoRules.unshift({
                    rule_id: `inc_rule_demo${Date.now()}`,
                    scope: 'global',
                    ...payload,
                    season: payload.season ?? null,
                    episode: payload.episode ?? null,
                    active: true,
                });
                incognitoPauseState.active_rule_count = demoRules.filter(r => r.active).length;
                renderIncognitoStatus();
                await refreshIncognitoRules();
                setStatusText('incognito-message', 'Demo exclusion rule added.');
                return;
            }
            try {
                const response = await apiFetch(incognitoPath('exclusions'), { method: 'POST', json: payload });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not add exclusion rule (HTTP ${response.status}).`);
                setStatusText('incognito-message', 'Exclusion rule saved.');
                await refreshIncognitoStatus();
                await refreshIncognitoRules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not add exclusion rule.');
            }
        }

        async function toggleIncognitoRule(ruleId, active) {
            if (isDemoIncognito) {
                const target = demoRules.find(r => r.rule_id === ruleId);
                if (target) target.active = active;
                incognitoPauseState.active_rule_count = demoRules.filter(r => r.active).length;
                renderIncognitoStatus();
                await refreshIncognitoRules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`exclusions/${encodeURIComponent(ruleId)}`), {
                    method: 'PATCH',
                    json: { active },
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not update rule (HTTP ${response.status}).`);
                setStatusText('incognito-message', active ? 'Rule resumed for future watches.' : 'Rule paused. Past private watches stay protected.');
                await refreshIncognitoStatus();
                await refreshIncognitoRules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not update rule.');
            }
        }

        async function deleteIncognitoRule(ruleId) {
            if (isDemoIncognito) {
                demoRules = demoRules.filter(r => r.rule_id !== ruleId);
                incognitoPauseState.active_rule_count = demoRules.filter(r => r.active).length;
                renderIncognitoStatus();
                await refreshIncognitoRules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`exclusions/${encodeURIComponent(ruleId)}`), {
                    method: 'DELETE',
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not remove rule (HTTP ${response.status}).`);
                setStatusText('incognito-message', 'Rule removed. Past private watches stay protected.');
                await refreshIncognitoStatus();
                await refreshIncognitoRules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not remove rule.');
            }
        }

        function toggleIncognitoScheduleDay(button) {
            if (!button) return;
            const pressed = button.getAttribute('aria-pressed') === 'true';
            button.setAttribute('aria-pressed', pressed ? 'false' : 'true');
        }

        function selectedScheduleDaysMask() {
            const group = document.getElementById('incognito-sched-days');
            if (!group) return 0;
            let mask = 0;
            for (const btn of group.querySelectorAll('.incognito-day-pill')) {
                if (btn.getAttribute('aria-pressed') === 'true') {
                    mask |= Number(btn.getAttribute('data-day-bit') || 0);
                }
            }
            return mask;
        }

        function updateIncognitoSchedulePreview() {
            const preview = document.getElementById('incognito-sched-preview');
            if (!preview) return;
            const startMin = parseTimeToMinutes(document.getElementById('incognito-sched-start')?.value);
            const endMin = parseTimeToMinutes(document.getElementById('incognito-sched-end')?.value);
            if (startMin === null || endMin === null) {
                preview.textContent = '';
                return;
            }
            if (startMin === endMin) {
                preview.textContent = 'Start and end times must differ.';
                return;
            }
            preview.textContent = endMin < startMin
                ? `Overnight window: ${formatMinutesToTime(startMin)} to ${formatMinutesToTime(endMin)} the next day.`
                : `Same-day window: ${formatMinutesToTime(startMin)} to ${formatMinutesToTime(endMin)}.`;
        }

        function renderIncognitoSchedules(schedules) {
            const container = document.getElementById('incognito-schedules-list');
            if (!container) return;
            container.replaceChildren();
            if (!schedules || schedules.length === 0) {
                appendEmptyListMessage(container, 'No recurring schedules configured.');
                return;
            }
            for (const sched of schedules) {
                const item = document.createElement('div');
                item.className = 'incognito-list-item';

                const header = document.createElement('div');
                header.className = 'incognito-list-item-header';

                const title = document.createElement('span');
                title.className = 'incognito-list-item-title';
                title.textContent = sched.name;
                header.appendChild(title);

                const badge = document.createElement('span');
                badge.className = 'incognito-list-item-meta';
                badge.textContent = sched.active ? 'enabled' : 'disabled';
                header.appendChild(badge);
                item.appendChild(header);

                const windowMeta = document.createElement('div');
                windowMeta.className = 'incognito-list-item-meta';
                const overnight = sched.end_minute < sched.start_minute ? ' (+1d)' : '';
                windowMeta.textContent = `${formatDaysMask(sched.days_mask)} · ${formatMinutesToTime(sched.start_minute)}–${formatMinutesToTime(sched.end_minute)}${overnight} · ${sched.timezone}`;
                item.appendChild(windowMeta);

                const actions = document.createElement('div');
                actions.className = 'incognito-list-actions';

                const toggleBtn = document.createElement('button');
                toggleBtn.type = 'button';
                toggleBtn.className = 'btn-sm';
                toggleBtn.textContent = sched.active ? 'Disable' : 'Enable';
                toggleBtn.addEventListener('click', () => {
                    void toggleIncognitoSchedule(sched.schedule_id, !sched.active);
                });
                actions.appendChild(toggleBtn);

                const deleteBtn = document.createElement('button');
                deleteBtn.type = 'button';
                deleteBtn.className = 'btn-sm';
                deleteBtn.textContent = 'Delete';
                deleteBtn.addEventListener('click', () => {
                    void deleteIncognitoSchedule(sched.schedule_id);
                });
                actions.appendChild(deleteBtn);

                item.appendChild(actions);
                container.appendChild(item);
            }
        }

        async function refreshIncognitoSchedules() {
            if (isDemoIncognito) {
                renderIncognitoSchedules(demoSchedules);
                return;
            }
            try {
                const data = await apiJson(incognitoPath('schedules'), {
                    cache: 'no-store',
                    cancelKey: 'incognito:schedules',
                    errorMessage: 'Could not load pause schedules.',
                });
                renderIncognitoSchedules(data?.schedules || []);
            } catch (error) {
                if (isAbortError(error)) return;
                setStatusText('incognito-message', error.message || 'Could not load pause schedules.');
            }
        }

        async function createIncognitoSchedule() {
            const name = (document.getElementById('incognito-sched-name')?.value || '').trim();
            const daysMask = selectedScheduleDaysMask();
            const startMinute = parseTimeToMinutes(document.getElementById('incognito-sched-start')?.value);
            const endMinute = parseTimeToMinutes(document.getElementById('incognito-sched-end')?.value);
            const timezone = (document.getElementById('incognito-sched-tz')?.value || '').trim();
            if (!name) {
                setStatusText('incognito-message', 'Enter a schedule name.');
                return;
            }
            if (daysMask < 1) {
                setStatusText('incognito-message', 'Select at least one day of the week.');
                return;
            }
            if (startMinute === null || endMinute === null || startMinute === endMinute) {
                setStatusText('incognito-message', 'Choose valid start and end times that differ.');
                return;
            }
            if (!timezone) {
                setStatusText('incognito-message', 'Enter a valid IANA timezone (e.g., UTC or America/New_York).');
                return;
            }
            const payload = {
                name,
                days_mask: daysMask,
                start_minute: startMinute,
                end_minute: endMinute,
                timezone,
                active: true,
            };
            if (isDemoIncognito) {
                demoSchedules.unshift({ schedule_id: `inc_sched_demo${Date.now()}`, scope: 'global', ...payload });
                const nameInput = document.getElementById('incognito-sched-name');
                if (nameInput) nameInput.value = '';
                await refreshIncognitoSchedules();
                setStatusText('incognito-message', 'Demo schedule added.');
                return;
            }
            try {
                const response = await apiFetch(incognitoPath('schedules'), { method: 'POST', json: payload });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not save schedule (HTTP ${response.status}).`);
                const nameInput = document.getElementById('incognito-sched-name');
                if (nameInput) nameInput.value = '';
                setStatusText('incognito-message', 'Schedule saved.');
                await refreshIncognitoStatus();
                await refreshIncognitoSchedules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not save schedule.');
            }
        }

        async function toggleIncognitoSchedule(scheduleId, active) {
            if (isDemoIncognito) {
                const target = demoSchedules.find(s => s.schedule_id === scheduleId);
                if (target) target.active = active;
                await refreshIncognitoSchedules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`schedules/${encodeURIComponent(scheduleId)}`), {
                    method: 'PATCH',
                    json: { active },
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not update schedule (HTTP ${response.status}).`);
                setStatusText('incognito-message', active ? 'Schedule enabled.' : 'Schedule disabled.');
                await refreshIncognitoStatus();
                await refreshIncognitoSchedules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not update schedule.');
            }
        }

        async function deleteIncognitoSchedule(scheduleId) {
            if (isDemoIncognito) {
                demoSchedules = demoSchedules.filter(s => s.schedule_id !== scheduleId);
                await refreshIncognitoSchedules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`schedules/${encodeURIComponent(scheduleId)}`), {
                    method: 'DELETE',
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not delete schedule (HTTP ${response.status}).`);
                setStatusText('incognito-message', 'Schedule deleted.');
                await refreshIncognitoStatus();
                await refreshIncognitoSchedules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not delete schedule.');
            }
        }

        if ((window.dashboardConfig?.isAdmin || window.dashboardConfig?.isMember) && !isDemoIncognito) {
            refreshIncognitoStatus();
            setInterval(async () => {
                if (isLiveStreamConnected()) return;
                await refreshIncognitoStatus();
                refreshIncognitoModalData();
            }, 30000);
            setInterval(renderIncognitoStatus, 1000);
        }
});

// ---- core.js ----
__registerModule('./core.js', (__exports, __require, __export) => {
    __export(__exports, { cancelDisambiguation: () => cancelDisambiguation, closeScrobbleModal: () => closeScrobbleModal, closeUnlockModal: () => closeUnlockModal, copyWebhookUrl: () => copyWebhookUrl, dismissRuntimeFallback: () => dismissRuntimeFallback, executeTraktSearch: () => executeTraktSearch, getSelectedTrackers: () => getSelectedTrackers, isCowatchChecked: () => isCowatchChecked, lockAdmin: () => lockAdmin, openManualScrobbleModal: () => openManualScrobbleModal, openUnlockModal: () => openUnlockModal, setSearchTypeFilter: () => setSearchTypeFilter, submitAddToWatchlist: () => submitAddToWatchlist, submitDirectScrobble: () => submitDirectScrobble, submitManualRuntimeFallback: () => submitManualRuntimeFallback, submitManualScrobble: () => submitManualScrobble, submitSearchUnscrobble: () => submitSearchUnscrobble, submitUnlock: () => submitUnlock, switchScrobbleTab: () => switchScrobbleTab, toggleDirectMediaFields: () => toggleDirectMediaFields });
    const fetchEvents = (...__args) => __omniExports['./activity.js'].fetchEvents(...__args);
    const { apiFetch, encodeURIComponentForInlineJs, escapeHtml, isAdmin, isDemo } = __require('./api.js');
    const toggleCommandPalette = (...__args) => __omniExports['./command_palette.js'].toggleCommandPalette(...__args);
    const fetchPlayback = (...__args) => __omniExports['./playback.js'].fetchPlayback(...__args);
    const { fetchUpNext } = __require('./up_next.js');
    const { closeAllModals, closeModal, confirmAction, hideStatusBanner, openModal, registerModal, setStatusBanner } = __require('./ui.js');

        function copyWebhookUrl() {
            const input = document.getElementById('webhook-url-input');
            if (!input) return;
            const btn = document.getElementById('copy-btn');
            const showSuccess = () => {
                if (!btn) return;
                const orig = btn.innerHTML;
                btn.innerHTML = '✓ Copied!';
                btn.style.background = 'var(--status-playing)';
                setTimeout(() => {
                    btn.innerHTML = orig;
                    btn.style.background = 'var(--accent-color)';
                }, 2000);
            };

            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(input.value).then(showSuccess).catch(() => {
                    input.select();
                    document.execCommand('copy');
                    showSuccess();
                });
            } else {
                input.select();
                document.execCommand('copy');
                showSuccess();
            }
        }

        // Clean query token from browser address bar once cookie is saved
        if (window.location.search && window.location.search.includes('token=')) {
            try {
                window.history.replaceState({}, document.title, window.location.pathname);
            } catch (_e) {}
        }

        registerModal('unlock-modal');

        function openUnlockModal() {
            openModal('unlock-modal');
            const input = document.getElementById('admin-secret-input');
            input.value = '';
            hideStatusBanner('unlock-error');
            setTimeout(() => input.focus(), 50);
        }

        function closeUnlockModal() {
            closeModal('unlock-modal');
        }

        async function submitUnlock() {
            const secret = document.getElementById('admin-secret-input').value.trim();
            const errDiv = document.getElementById('unlock-error');
            const btn = document.getElementById('unlock-submit-btn');
            if (!secret) return;
            errDiv.style.display = 'none';
            if (btn) {
                btn.disabled = true;
                btn.textContent = 'Unlocking...';
            }
            try {
                const res = await apiFetch('/api/admin/unlock', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ token: secret })
                });
                if (res.ok) {
                    window.location.href = window.location.pathname;
                } else {
                    if (btn) {
                        btn.disabled = false;
                        btn.textContent = 'Unlock';
                    }
                    const data = await res.json();
                    errDiv.textContent = data.detail || 'Invalid secret token';
                    errDiv.style.display = 'block';
                }
            } catch (e) {
                if (btn) {
                    btn.disabled = false;
                    btn.textContent = 'Unlock';
                }
                errDiv.textContent = 'Connection error: ' + e.message;
                errDiv.style.display = 'block';
            }
        }

        window.addEventListener('keydown', (e) => {
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
                e.preventDefault();
                toggleCommandPalette();
                return;
            }
            if (e.key === 'Escape') {
                closeAllModals();
                const box = document.getElementById('sonarr-suggestions');
                if (box) box.style.display = 'none';
            }
        });

        async function lockAdmin() {
            await apiFetch('/api/admin/lock', { method: 'POST' });
            window.location.href = window.location.pathname;
        }

        function switchScrobbleTab(tab) {
            const btnSearch = document.getElementById('tab-btn-search');
            const btnDirect = document.getElementById('tab-btn-direct');
            const viewSearch = document.getElementById('scrobble-view-search');
            const viewDirect = document.getElementById('scrobble-view-direct');
            if (tab === 'search') {
                if (btnSearch) {
                    btnSearch.style.background = 'var(--accent-color)';
                    btnSearch.style.color = 'var(--accent-text)';
                    btnSearch.style.fontWeight = '600';
                    btnSearch.style.border = 'none';
                }
                if (btnDirect) {
                    btnDirect.style.background = 'var(--bg-surface)';
                    btnDirect.style.color = 'var(--text-muted)';
                    btnDirect.style.fontWeight = 'normal';
                    btnDirect.style.border = '1px solid var(--border-color)';
                }
                if (viewSearch) viewSearch.style.display = 'block';
                if (viewDirect) viewDirect.style.display = 'none';
                setTimeout(() => document.getElementById('scrobble-search-input')?.focus(), 50);
            } else {
                if (btnDirect) {
                    btnDirect.style.background = 'var(--accent-color)';
                    btnDirect.style.color = 'var(--accent-text)';
                    btnDirect.style.fontWeight = '600';
                    btnDirect.style.border = 'none';
                }
                if (btnSearch) {
                    btnSearch.style.background = 'var(--bg-surface)';
                    btnSearch.style.color = 'var(--text-muted)';
                    btnSearch.style.fontWeight = 'normal';
                    btnSearch.style.border = '1px solid var(--border-color)';
                }
                if (viewSearch) viewSearch.style.display = 'none';
                if (viewDirect) viewDirect.style.display = 'block';
                setTimeout(() => document.getElementById('direct-show-input')?.focus(), 50);
            }
        }

        function getSelectedTrackers() {
            const trks = [];
            if (document.getElementById('scrobble-trk-trakt')?.checked) trks.push('trakt');
            if (document.getElementById('scrobble-trk-simkl')?.checked) trks.push('simkl');
            if (document.getElementById('scrobble-trk-tmdb')?.checked) trks.push('tmdb');
            if (document.getElementById('scrobble-trk-anilist')?.checked) trks.push('anilist');
            if (document.getElementById('scrobble-trk-mal')?.checked) trks.push('mal');
            if (document.getElementById('scrobble-trk-letterboxd')?.checked) trks.push('letterboxd');
            return trks.length > 0 ? trks : ['trakt'];
        }

        function isCowatchChecked() {
            return document.getElementById('scrobble-cowatch-check')?.checked || false;
        }

        let pendingRuntimeFallback = null;

        function getSelectedStartMode() {
            const checked = document.querySelector('input[name="scrobble-start-mode"]:checked');
            return checked && checked.value === 'start_only' ? 'start_only' : 'timed';
        }

        function dismissRuntimeFallback() {
            pendingRuntimeFallback = null;
            const panel = document.getElementById('scrobble-runtime-fallback');
            if (panel) panel.style.display = 'none';
            const input = document.getElementById('scrobble-fallback-minutes');
            if (input) input.value = '';
        }

        function showRuntimeFallback(requestBody, message) {
            pendingRuntimeFallback = { ...requestBody };
            const panel = document.getElementById('scrobble-runtime-fallback');
            const msgEl = document.getElementById('scrobble-runtime-fallback-msg');
            if (msgEl && message) msgEl.textContent = message;
            if (panel) panel.style.display = 'block';
        }

        function toggleDirectMediaFields(type) {
            const isEp = type === 'episode';
            const showRow = document.getElementById('direct-show-row');
            const seasonCol = document.getElementById('direct-season-col');
            const episodeCol = document.getElementById('direct-episode-col');
            const idRow = document.getElementById('direct-id-row');
            const titleLabel = document.getElementById('direct-title-label');
            const titleInput = document.getElementById('direct-title-input');
            const startBtn = document.getElementById('direct-start-btn');

            if (showRow) showRow.style.display = isEp ? 'block' : 'none';
            if (seasonCol) seasonCol.style.display = isEp ? 'block' : 'none';
            if (episodeCol) episodeCol.style.display = isEp ? 'block' : 'none';
            if (idRow) idRow.style.display = isEp ? 'none' : 'block';
            if (titleLabel) titleLabel.textContent = isEp ? 'Episode Title (Optional)' : 'Movie Title';
            if (titleInput) titleInput.placeholder = isEp ? 'e.g. Good News About Hell' : 'e.g. Dune: Part Two';
            if (startBtn) startBtn.style.display = 'inline-flex';
        }

        registerModal('scrobble-modal', {
            onClose: () => {
                hideStatusBanner('direct-status-msg');
                cancelDisambiguation();
                dismissRuntimeFallback();
            },
        });

        function openManualScrobbleModal() {
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            openModal('scrobble-modal');
            const input = document.getElementById('scrobble-search-input');
            if (input) input.value = '';
            const directDuration = document.getElementById('direct-duration-input');
            if (directDuration) directDuration.value = '';
            const timedRadio = document.getElementById('scrobble-mode-timed');
            if (timedRadio) timedRadio.checked = true;
            const resBox = document.getElementById('scrobble-search-results');
            if (resBox) resBox.innerHTML = '<div class="u-color-text-muted u-text-align-center u-padding-24px u-font-size-13px">Type a title above and press Search</div>';
            cancelDisambiguation();
            dismissRuntimeFallback();
            switchScrobbleTab('search');

            // Reset defaults: only configured trackers checked, co-watch partner unchecked
            const cowatchChk = document.getElementById('scrobble-cowatch-check');
            if (cowatchChk) cowatchChk.checked = false;

            const defaultTrackers = {
                'scrobble-trk-trakt': window.dashboardConfig.trackerDefaults.trakt,
                'scrobble-trk-simkl': window.dashboardConfig.trackerDefaults.simkl,
                'scrobble-trk-tmdb': window.dashboardConfig.trackerDefaults.tmdb,
                'scrobble-trk-anilist': window.dashboardConfig.trackerDefaults.anilist,
                'scrobble-trk-mal': window.dashboardConfig.trackerDefaults.mal,
                'scrobble-trk-letterboxd': window.dashboardConfig.trackerDefaults.letterboxd,
            };
            for (const [id, isChecked] of Object.entries(defaultTrackers)) {
                const el = document.getElementById(id);
                if (el) el.checked = isChecked;
            }
        }

        function closeScrobbleModal() {
            closeModal('scrobble-modal');
        }

        let searchTypeFilter = '';

        function setSearchTypeFilter(type, btn) {
            searchTypeFilter = type;
            document.querySelectorAll('.search-type-pill').forEach(b => {
                b.style.background = 'var(--bg-surface)';
                b.style.border = '1px solid var(--border-color)';
                b.style.color = 'var(--text-muted)';
            });
            btn.style.background = 'var(--accent-color)';
            btn.style.border = 'none';
            btn.style.color = 'var(--accent-text)';

            const query = document.getElementById('scrobble-search-input')?.value.trim();
            if (query) {
                executeTraktSearch();
            }
        }

        async function executeTraktSearch() {
            const query = document.getElementById('scrobble-search-input').value.trim();
            if (!query) return;
            const loading = document.getElementById('scrobble-search-loading');
            const resultsContainer = document.getElementById('scrobble-search-results');
            loading.style.display = 'block';
            resultsContainer.innerHTML = '';

            try {
                let url = isDemo ? '/api/search?demo=true&query=' + encodeURIComponent(query) : '/api/search?query=' + encodeURIComponent(query);
                if (searchTypeFilter) {
                    url += '&type=' + encodeURIComponent(searchTypeFilter);
                }
                const res = await apiFetch(url);
                loading.style.display = 'none';
                if (!res.ok) throw new Error('Search failed');
                const data = await res.json();
                renderSearchResults(data.results);
            } catch (err) {
                loading.style.display = 'none';
                resultsContainer.innerHTML = '<div class="u-color-ef4444 u-text-align-center u-padding-12px">' + escapeHtml(err.message) + '</div>';
            }
        }

        function renderSearchResults(results) {
            const container = document.getElementById('scrobble-search-results');
            if (!results || results.length === 0) {
                container.innerHTML = '<div class="u-color-text-muted u-text-align-center u-padding-24px u-font-size-13px">No results found on Trakt.</div>';
                return;
            }
            let html = '';
            for (const item of results) {
                const type = item.type || (item.movie ? 'movie' : 'show');
                if (searchTypeFilter && type !== searchTypeFilter) continue;
                const media = item.movie || item.show || item;
                const title = escapeHtml(media.title || '');
                const year = media.year ? `(${escapeHtml(media.year)})` : '';
                const runtimeMin = Number(media.runtime) > 0 ? Math.round(Number(media.runtime)) : 0;
                const payloadData = {
                    media_type: type,
                    title: media.title,
                    year: media.year,
                    ids: media.ids || {}
                };
                if (runtimeMin > 0) {
                    payloadData.duration_ms = runtimeMin * 60000;
                    payloadData.runtime_source = 'catalog_search';
                }
                const mediaJson = encodeURIComponentForInlineJs(JSON.stringify(payloadData));
                const runtimeBadge = runtimeMin > 0
                    ? `<span class="u-background-border-color u-color-text-muted u-font-size-10px u-padding-1px-5px u-border-radius-3px">${escapeHtml(runtimeMin)}m</span>`
                    : '';

                const startBtn = type === 'movie' ? `
                    <button onclick="submitManualScrobble('${mediaJson}', this, 'start')" class="btn-sm u-background-accent-color u-color-accent-text u-font-weight-600 u-white-space-nowrap u-padding-7px-11px" title="Start playback (watching now)">
                        ▶️ Started
                    </button>
                ` : '';

                html += `
                <div class="scrobble-item">
                    <div>
                        <div class="u-display-flex u-align-items-center u-gap-8px u-flex-wrap-wrap">
                            <span class="u-background-border-color u-color-93c5fd u-font-size-11px u-font-weight-600 u-padding-2px-6px u-border-radius-4px u-text-transform-uppercase">${escapeHtml(type)}</span>
                            <span class="u-font-weight-600 u-color-text-main u-font-size-14px">${title} ${year}</span>
                            ${runtimeBadge}
                        </div>
                        ${media.overview ? `<p class="u-color-text-muted u-font-size-12px u-margin-4px-0-0 u-line-height-1-3 u-display-webkit-box u-webkit-line-clamp-2 u-webkit-box-orient-vertical u-overflow-hidden">${escapeHtml(media.overview)}</p>` : ''}
                    </div>
                    <div class="u-display-flex u-gap-6px u-flex-wrap-wrap u-align-items-center">
                        <button onclick="submitAddToWatchlist('${mediaJson}', this)" class="btn-sm u-background-accent-color u-color-accent-text u-font-weight-600 u-white-space-nowrap u-padding-7px-11px" title="Add to Trakt Watchlist">
                            🔖 Watchlist
                        </button>
                        ${startBtn}
                        <button onclick="submitManualScrobble('${mediaJson}', this, 'watched')" class="btn-sm u-background-10b981 u-color-accent-text u-font-weight-600 u-white-space-nowrap u-padding-7px-11px">
                            ✓ Watched
                        </button>
                        <button onclick="submitSearchUnscrobble('${mediaJson}', this)" class="btn-sm u-background-7f1d1d u-border-1px-solid-ef4444 u-color-fee2e2 u-font-weight-600 u-white-space-nowrap u-padding-7px-11px" title="Remove / Unscrobble from trackers">
                            🗑️ Remove
                        </button>
                    </div>
                </div>`;
            }
            container.innerHTML = html || '<div class="u-color-text-muted u-text-align-center u-padding-24px u-font-size-13px">No results found matching filter.</div>';
        }

        async function submitAddToWatchlist(mediaJsonEncoded, btn) {
            try {
                const payload = JSON.parse(decodeURIComponent(mediaJsonEncoded));
                btn.disabled = true;
                btn.innerHTML = 'Adding...';
                const url = isDemo ? '/api/watchlist?demo=true' : '/api/watchlist';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                if (res.ok) {
                    btn.innerHTML = '✓ Watchlisted!';
                    btn.style.background = 'var(--status-playing)';
                } else {
                    const err = await res.json();
                    btn.innerHTML = 'Error';
                    btn.style.background = 'var(--status-error)';
                    btn.disabled = false;
                    alert('Failed to add to watchlist: ' + (err.detail || 'Unknown error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
                btn.disabled = false;
            }
        }

        async function submitManualRuntimeFallback(choice) {
            if (!pendingRuntimeFallback) return;
            const body = { ...pendingRuntimeFallback };
            if (choice === 'watched') {
                body.action = 'watched';
                delete body.manual_mode;
            } else if (choice === 'start_only') {
                body.action = 'start';
                body.manual_mode = 'start_only';
                delete body.duration_ms;
                delete body.duration_minutes;
                delete body.runtime_source;
            } else {
                const minsRaw = document.getElementById('scrobble-fallback-minutes')?.value.trim() || '';
                const mins = Number(minsRaw);
                if (!Number.isFinite(mins) || mins < 1 || mins > 1440) {
                    alert('Please enter a valid runtime between 1 and 1440 minutes.');
                    return;
                }
                body.action = 'start';
                body.manual_mode = 'timed';
                body.duration_minutes = mins;
                body.runtime_source = 'user_input';
                delete body.duration_ms;
            }
            try {
                const url = isDemo ? '/api/scrobble/manual?demo=true' : '/api/scrobble/manual';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                const data = await res.json();
                if (!res.ok) {
                    alert('Failed to scrobble: ' + (data.detail || 'Unknown error'));
                    return;
                }
                if (data.status === 'runtime_required') {
                    showRuntimeFallback(body, data.reason || 'Verified runtime is required for timed auto-completion.');
                    return;
                }
                dismissRuntimeFallback();
                fetchEvents();
                fetchPlayback();
                fetchUpNext();
                if (data.status === 'success' || data.status === 'queued') {
                    setTimeout(() => closeScrobbleModal(), 1200);
                } else {
                    alert(data.reason || 'Check Activity for details.');
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function submitManualScrobble(mediaJsonEncoded, btn, action = 'watched') {
            const isStart = action === 'start';
            const originalHtml = btn ? btn.innerHTML : '';
            try {
                const payload = JSON.parse(decodeURIComponent(mediaJsonEncoded));
                btn.disabled = true;
                btn.innerHTML = isStart ? 'Starting...' : 'Syncing...';
                const url = isDemo ? '/api/scrobble/manual?demo=true' : '/api/scrobble/manual';
                const trackers = getSelectedTrackers();
                const cowatch = isCowatchChecked();
                const body = {
                    action: action,
                    media: payload,
                    trackers: trackers,
                    cowatch: cowatch
                };
                if (isStart) {
                    body.manual_mode = getSelectedStartMode();
                    if (payload.duration_ms > 0) {
                        body.duration_ms = payload.duration_ms;
                        body.runtime_source = payload.runtime_source || 'catalog_search';
                    }
                }
                let res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                let data = res.ok ? await res.json() : null;
                if (res.ok && data.status === 'runtime_required') {
                    btn.innerHTML = originalHtml;
                    btn.disabled = false;
                    showRuntimeFallback(body, data.reason || 'Verified runtime is unavailable. Enter minutes, choose Start-Only, or Mark Watched.');
                    return;
                }
                if (res.ok && data.override_available && !isStart && !cowatch && trackers.length === 1 && !isDemo
                    && confirmAction(`Incognito is holding this saved viewing. Send a one-time manual history write for "${payload.title || payload.show_title || 'this item'}" to ${trackers[0]} anyway? This admin action will be audited.`)) {
                    body.incognito_override_confirmed = true;
                    res = await apiFetch(url, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(body)
                    });
                    data = res.ok ? await res.json() : null;
                }
                if (res.ok) {
                    const state = data.status || 'success';
                    const successful = state === 'success';
                    const queued = state === 'queued';
                    const skipped = state === 'skipped';
                    btn.innerHTML = (isStart && successful) ? '▶️ Started!' : (successful ? '✓ Watched!' : (queued ? '↻ Queued' : (skipped ? 'Skipped' : 'See Activity')));
                    btn.style.background = successful ? 'var(--status-playing)' : (queued ? '#d97706' : 'var(--status-error)');
                    btn.disabled = !skipped;
                    fetchEvents();
                    fetchPlayback();
                    fetchUpNext();
                    if (successful || queued) setTimeout(() => closeScrobbleModal(), 1800);
                    else alert(skipped
                        ? (data.reason || Object.values(data.result?.skipped || {})[0]?.reason || 'Viewing progress was skipped.')
                        : state === 'partial'
                        ? 'Some trackers did not confirm delivery. Check Activity for destination details before retrying.'
                        : 'The tracker did not confirm this watch. Check Activity for the error and safe retry options.');
                } else {
                    const err = await res.json();
                    btn.innerHTML = 'Error';
                    btn.style.background = 'var(--status-error)';
                    alert('Failed to scrobble: ' + (err.detail || 'Unknown error'));
                    btn.disabled = false;
                }
            } catch (e) {
                alert('Error: ' + e.message);
                btn.disabled = false;
            }
        }

        async function submitSearchUnscrobble(mediaJsonEncoded, btn) {
            try {
                if (!confirmAction('Remove / Unscrobble this item across selected trackers?')) return;
                const payload = JSON.parse(decodeURIComponent(mediaJsonEncoded));
                btn.disabled = true;
                btn.innerHTML = 'Removing...';
                const url = isDemo ? '/api/history/remove?demo=true' : '/api/history/remove';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        media: payload,
                        trackers: getSelectedTrackers(),
                        cowatch: isCowatchChecked()
                    })
                });
                if (res.ok) {
                    btn.innerHTML = '✓ Removed!';
                    btn.style.background = 'var(--border-color)';
                    fetchEvents();
                    setTimeout(() => closeScrobbleModal(), 1200);
                } else {
                    const err = await res.json();
                    btn.innerHTML = 'Error';
                    btn.style.background = 'var(--status-error)';
                    alert('Failed to unscrobble: ' + (err.detail || 'Unknown error'));
                    btn.disabled = false;
                }
            } catch (e) {
                alert('Error: ' + e.message);
                btn.disabled = false;
            }
        }

        function cancelDisambiguation() {
            const container = document.getElementById('scrobble-disambig-container');
            if (container) container.style.display = 'none';
            const form = document.getElementById('direct-scrobble-form');
            if (form) form.style.display = 'flex';
        }

        async function submitDirectScrobble(action = 'watched', selectedCandidate = null) {
            const isStart = action === 'start';
            const btn = isStart ? document.getElementById('direct-start-btn') : document.getElementById('direct-submit-btn');
            const msgBox = document.getElementById('direct-status-msg');
            const mediaType = document.getElementById('direct-type-select').value;
            const yearVal = document.getElementById('direct-year-input').value.trim();
            const year = yearVal ? parseInt(yearVal, 10) : undefined;
            const idVal = document.getElementById('direct-id-input')?.value.trim() || '';
            const directDurRaw = document.getElementById('direct-duration-input')?.value.trim() || '';
            let directDurationMinutes = undefined;
            if (isStart && directDurRaw) {
                const parsedDur = Number(directDurRaw);
                if (!Number.isFinite(parsedDur) || parsedDur < 1 || parsedDur > 1440) {
                    alert('Runtime must be between 1 and 1440 minutes.');
                    return;
                }
                directDurationMinutes = parsedDur;
            }

            let media;
            if (selectedCandidate) {
                // User picked a movie from Option A Disambiguation
                media = {
                    media_type: 'movie',
                    title: selectedCandidate.title,
                    year: selectedCandidate.year,
                    ids: selectedCandidate.ids || {}
                };
                if (selectedCandidate.duration_ms > 0) {
                    media.duration_ms = selectedCandidate.duration_ms;
                    media.runtime_source = selectedCandidate.runtime_source || 'catalog_search';
                }
                cancelDisambiguation();
            } else if (mediaType === 'episode') {
                const showTitle = document.getElementById('direct-show-input').value.trim();
                const epTitle = document.getElementById('direct-title-input').value.trim();
                const seasonNum = parseInt(document.getElementById('direct-season-input').value, 10) || 1;
                const epNum = parseInt(document.getElementById('direct-episode-input').value, 10) || 1;
                if (!showTitle) {
                    alert('Please enter a Series / Show Title');
                    return;
                }
                media = {
                    media_type: 'episode',
                    show_title: showTitle,
                    title: epTitle || `Episode ${epNum}`,
                    season: seasonNum,
                    episode: epNum,
                    year: year
                };
            } else {
                const movieTitle = document.getElementById('direct-title-input').value.trim();
                if (!movieTitle) {
                    alert('Please enter a Movie Title');
                    return;
                }

                // Parse direct ID if entered
                const ids = {};
                if (idVal) {
                    if (idVal.startsWith('tt')) {
                        ids.imdb = idVal;
                    } else if (!isNaN(parseInt(idVal, 10))) {
                        ids.tmdb = parseInt(idVal, 10);
                    }
                }

                // Option A Disambiguation:
                // If user didn't specify a year or ID, check if multiple matches exist on Trakt
                let matchedDurationMs = undefined;
                if (!year && Object.keys(ids).length === 0) {
                    try {
                        const searchUrl = isDemo ? `/api/search?demo=true&query=${encodeURIComponent(movieTitle)}&type=movie` : `/api/search?query=${encodeURIComponent(movieTitle)}&type=movie`;
                        const checkRes = await apiFetch(searchUrl);
                        if (checkRes.ok) {
                            const checkData = await checkRes.json();
                            const results = (checkData.results || []).filter(r => (r.type === 'movie' || r.movie));
                            if (results.length > 1) {
                                // Show Option A Disambiguation Selector
                                renderDisambiguationList(results, action, movieTitle);
                                return;
                            } else if (results.length === 1) {
                                const cand = results[0].movie || results[0];
                                ids.trakt = cand.ids?.trakt;
                                if (cand.ids?.imdb) ids.imdb = cand.ids.imdb;
                                if (cand.ids?.tmdb) ids.tmdb = cand.ids.tmdb;
                                if (Number(cand.runtime) > 0) {
                                    matchedDurationMs = Math.round(Number(cand.runtime)) * 60000;
                                }
                            }
                        }
                    } catch (_e) {
                        // Offline or network error: proceed with title
                    }
                }

                media = {
                    media_type: 'movie',
                    title: movieTitle,
                    year: year,
                    ids: ids
                };
                if (matchedDurationMs > 0) {
                    media.duration_ms = matchedDurationMs;
                    media.runtime_source = 'catalog_search';
                }
            }

            if (btn) {
                btn.disabled = true;
                btn.textContent = isStart ? 'Starting...' : 'Syncing...';
            }
            if (msgBox) msgBox.style.display = 'none';

            try {
                const url = isDemo ? '/api/scrobble/manual?demo=true' : '/api/scrobble/manual';
                const trackers = getSelectedTrackers();
                const cowatch = isCowatchChecked();
                const body = {
                    action: action,
                    media: media,
                    trackers: trackers,
                    cowatch: cowatch
                };
                if (isStart) {
                    body.manual_mode = getSelectedStartMode();
                    if (directDurationMinutes !== undefined) {
                        body.duration_minutes = directDurationMinutes;
                        body.runtime_source = 'user_input';
                    } else if (media.duration_ms > 0) {
                        body.duration_ms = media.duration_ms;
                        body.runtime_source = media.runtime_source || 'catalog_search';
                    }
                }
                let res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                let data = res.ok ? await res.json() : null;
                if (res.ok && data.status === 'runtime_required') {
                    if (btn) {
                        btn.disabled = false;
                        btn.textContent = '▶️ Just Started Watching';
                    }
                    showRuntimeFallback(body, data.reason || 'Verified runtime is unavailable. Enter minutes, choose Start-Only, or Mark Watched.');
                    setStatusBanner(msgBox, data.reason || 'Verified runtime is required for timed auto-completion.', { tone: 'warning' });
                    return;
                }
                if (res.ok && data.override_available && !isStart && !cowatch && trackers.length === 1 && !isDemo
                    && confirmAction(`Incognito is holding this saved viewing. Send a one-time manual history write for "${media.title || media.show_title || 'this item'}" to ${trackers[0]} anyway? This admin action will be audited.`)) {
                    body.incognito_override_confirmed = true;
                    res = await apiFetch(url, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(body)
                    });
                    data = res.ok ? await res.json() : null;
                }
                if (res.ok) {
                    const state = data.status || 'success';
                    const successful = state === 'success';
                    const queued = state === 'queued';
                    const skipped = state === 'skipped';
                    if (btn) {
                        btn.textContent = (isStart && successful) ? '▶️ Started!' : (successful ? '✓ Watched!' : (queued ? '↻ Queued' : (skipped ? (isStart ? '▶️ Just Started Watching' : '✓ Mark Watched') : 'See Activity')));
                        btn.style.background = successful ? 'var(--status-playing)' : (queued ? 'var(--status-warning)' : 'var(--status-error)');
                        btn.disabled = !skipped;
                    }
                    if (msgBox) {
                        const startCopy = data.manual_mode === 'timed'
                            ? `▶️ Timed playback started for "${media.title}". Progress is estimated and will complete at threshold.`
                            : `▶️ Start-only playback started for "${media.title}". Use Finish Now or Mark Watched when done.`;
                        const statusText = (isStart && successful)
                            ? startCopy
                            : (successful
                                ? `✓ Successfully marked "${media.title}" as watched across selected trackers!`
                                : (queued
                                    ? `↻ Tracker rate limited this watch. It was saved for automatic retry.`
                                    : (skipped
                                        ? (data.reason || Object.values(data.result?.skipped || {})[0]?.reason || 'Viewing progress was skipped.')
                                        : state === 'partial'
                                        ? `Some trackers did not confirm "${media.title}". Check Activity for destination details before retrying.`
                                        : `The tracker did not confirm "${media.title}". Check Activity for the error and safe retry options.`)));
                        setStatusBanner(msgBox, statusText, { tone: successful ? 'success' : (queued ? 'warning' : 'error') });
                    }
                    fetchEvents();
                    fetchPlayback();
                    fetchUpNext();
                    if (successful || queued) setTimeout(() => closeScrobbleModal(), 1800);
                } else {
                    const err = await res.json();
                    if (btn) {
                        btn.disabled = false;
                        btn.textContent = isStart ? '▶️ Just Started Watching' : '✓ Mark Watched';
                    }
                    setStatusBanner(msgBox, 'Error: ' + (err.detail || 'Failed to scrobble'), { tone: 'error' });
                }
            } catch (e) {
                if (btn) {
                    btn.disabled = false;
                    btn.textContent = isStart ? '▶️ Just Started Watching' : '✓ Mark Watched';
                }
                setStatusBanner(msgBox, 'Error: ' + e.message, { tone: 'error' });
            }
        }

        function renderDisambiguationList(results, action, _queryTitle) {
            const container = document.getElementById('scrobble-disambig-container');
            const list = document.getElementById('scrobble-disambig-list');
            const form = document.getElementById('direct-scrobble-form');
            if (!container || !list) return;

            let html = '';
            for (const item of results) {
                const media = item.movie || item;
                const title = escapeHtml(media.title || '');
                const year = media.year ? `(${escapeHtml(media.year)})` : '';
                const runtimeMin = Number(media.runtime) > 0 ? Math.round(Number(media.runtime)) : 0;
                const imdb = media.ids?.imdb ? `[IMDb: ${escapeHtml(media.ids.imdb)}]` : '';
                const overview = media.overview ? escapeHtml(media.overview) : '';
                const actionEncoded = encodeURIComponentForInlineJs(action);
                const candidatePayload = {
                    title: media.title,
                    year: media.year,
                    ids: media.ids || {}
                };
                if (runtimeMin > 0) {
                    candidatePayload.duration_ms = runtimeMin * 60000;
                    candidatePayload.runtime_source = 'catalog_search';
                }
                const candidateJson = encodeURIComponentForInlineJs(JSON.stringify(candidatePayload));

                html += `
                <div class="disambig-card u-background-bg-surface u-border-1px-solid-var-border-color u-border-radius-6px u-padding-8px-12px u-cursor-pointer u-transition-all-0-15s-ease u-display-flex u-justify-content-space-between u-align-items-center" onclick="submitDirectScrobble(decodeURIComponent('${actionEncoded}'), JSON.parse(decodeURIComponent('${candidateJson}')))" >
                    <div class="u-flex-1 u-min-width-0 u-padding-right-10px">
                        <div class="u-font-weight-600 u-color-text-main u-font-size-13px u-display-flex u-align-items-center u-gap-6px u-flex-wrap-wrap">
                            <span>🎬</span> <span>${title} ${year}</span>
                            ${runtimeMin > 0 ? `<span class="u-font-size-10px u-background-border-color u-color-text-muted u-padding-1px-5px u-border-radius-3px">${escapeHtml(runtimeMin)}m</span>` : ''}
                            ${imdb ? `<span class="u-font-size-10px u-background-border-color u-color-text-muted u-padding-1px-5px u-border-radius-3px">${imdb}</span>` : ''}
                        </div>
                        ${overview ? `<p class="u-color-text-muted u-font-size-11px u-margin-3px-0-0 u-line-height-1-3 u-display-webkit-box u-webkit-line-clamp-2 u-webkit-box-orient-vertical u-overflow-hidden">${overview}</p>` : ''}
                    </div>
                    <button type="button" class="btn-sm u-background-accent-color u-color-accent-text u-font-weight-600 u-font-size-11px u-padding-5px-10px u-white-space-nowrap">
                        Choose &rarr;
                    </button>
                </div>`;
            }
            list.innerHTML = html;
            container.style.display = 'block';
            if (form) form.style.display = 'none';
        }
});

// ---- accounts.js ----
__registerModule('./accounts.js', (__exports, __require, __export) => {
    __export(__exports, { closeAccountModal: () => closeAccountModal, logoutDashboardAccount: () => logoutDashboardAccount, openAccountModal: () => openAccountModal });
    const { apiJson, appUrl } = __require('./api.js');
    const openPartnerTrackerAuth = (...__args) => __omniExports['./tracker_auth.js'].openPartnerTrackerAuth(...__args);
    const { closeModal, confirmAction, openModal, registerModal } = __require('./ui.js');

        registerModal('account-modal');

        function closeAccountModal() {
            closeModal('account-modal');
        }

        async function accountRequest(url, method = 'GET', payload) {
            return apiJson(url, {
                method,
                json: payload,
                errorMessage: 'Account operation failed.',
            });
        }

        async function logoutDashboardAccount() {
            try {
                await accountRequest('/api/account/logout', 'POST');
                window.location.href = appUrl('/login');
            } catch (error) { alert(error.message); }
        }

        function accountInput(type, labelText, value = '') {
            const label = document.createElement('label');
            label.textContent = labelText;
            const input = document.createElement('input');
            input.type = type; input.value = value;
            input.style.cssText = 'display:block;max-width:100%;box-sizing:border-box;';
            if (type === 'password') { input.minLength = 8; input.autocomplete = 'new-password'; }
            label.appendChild(input);
            return {label, input};
        }

        function accountRole(value) {
            const label = document.createElement('label'); label.textContent = 'Role';
            label.className = 'account-field account-role-field';
            const select = document.createElement('select');
            ['member', 'admin'].forEach(role => {
                const option = document.createElement('option'); option.value = role; option.textContent = role;
                select.appendChild(option);
            });
            select.value = value; label.appendChild(select);
            select.className = 'account-role-select';
            return {label, input: select};
        }

        function accountButton(text, action, className = '') {
            const button = document.createElement('button');
            button.type = 'button'; button.className = `btn-sm ${className}`.trim(); button.textContent = text;
            button.addEventListener('click', async () => {
                if (button.disabled) return;
                button.disabled = true;
                const status = document.getElementById('account-modal-status');
                try { status.textContent = `${button.textContent}…`; await action(); }
                catch (error) { status.textContent = error.message; }
                finally { button.disabled = false; }
            });
            return button;
        }

        async function openAccountModal() {
            const modal = openModal('account-modal');
            const content = document.getElementById('account-modal-content');
            const status = document.getElementById('account-modal-status');
            if (!modal) return;
            content.replaceChildren(); status.textContent = 'Loading account settings…';
            try {
                const me = await accountRequest('/api/account/me');
                document.getElementById('account-modal-title').textContent = me.role === 'admin' ? 'Household accounts' : 'My account';
                status.textContent = `Signed in as ${me.username} (${me.role}).`;
                if (me.source === 'local_account') {
                    const media = document.createElement('section');
                    const mediaHeading = document.createElement('h3'); mediaHeading.textContent = 'Media-server identity'; media.appendChild(mediaHeading);
                    const mediaHint = document.createElement('p'); mediaHint.textContent = 'Link your Jellyfin or Emby profile by signing in to the server configured by your administrator. Your password is used only to verify the link and is not saved.'; media.appendChild(mediaHint);
                    const bindings = await accountRequest('/api/account/media-bindings');
                    const boundServers = new Set(bindings.bindings.map(binding => binding.server));
                    for (const server of ['jellyfin', 'emby', 'plex']) {
                        const row = document.createElement('div'); row.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:10px 0;';
                        const serverName = server === 'jellyfin' ? 'Jellyfin' : server === 'emby' ? 'Emby' : 'Plex';
                        const label = document.createElement('strong'); label.textContent = `${serverName}: ${boundServers.has(server) ? 'Linked' : 'Not linked'}`; row.appendChild(label);
                        if (boundServers.has(server)) {
                            row.appendChild(accountButton('Unlink', async () => {
                                await accountRequest(`/api/account/media-bindings/${server}`, 'DELETE');
                                await openAccountModal();
                            }));
                        } else if (server === 'plex') {
                            const link = document.createElement('a');
                            link.target = '_blank';
                            link.rel = 'noopener noreferrer';
                            link.textContent = 'Authorize with Plex';
                            const finish = accountButton('I authorized Plex', async () => {
                                start.disabled = true;
                                try {
                                    const completed = await accountRequest('/api/account/media-bindings/plex/complete', 'POST', {});
                                    if (completed.status === 'pending') { status.textContent = 'Plex has not finished authorization yet. Try again in a moment.'; return; }
                                    await openAccountModal();
                                } finally { start.disabled = false; }
                            });
                            const start = accountButton('Start Plex authorization', async () => {
                                finish.disabled = true;
                                try {
                                    const result = await accountRequest('/api/account/media-bindings/plex/pin', 'POST', {});
                                    link.href = result.authorization_url;
                                    row.append(link, finish);
                                } finally { finish.disabled = false; }
                            });
                            row.appendChild(start);
                        } else {
                            const user = accountInput('text', 'Server username'); user.input.autocomplete = 'username'; user.input.required = true; user.input.minLength = 1;
                            const pass = accountInput('password', 'Server password'); pass.input.autocomplete = 'current-password'; pass.input.required = true; pass.input.minLength = 1;
                            const link = accountButton('Verify and link', async () => {
                                if (!user.input.value || !pass.input.value) { status.textContent = 'Enter your media-server username and password.'; return; }
                                await accountRequest('/api/account/media-bindings', 'POST', {server, username: user.input.value, password: pass.input.value});
                                pass.input.value = '';
                                await openAccountModal();
                            });
                            row.append(user.label, pass.label, link);
                        }
                        media.appendChild(row);
                    }
                    const plexHint = document.createElement('p'); plexHint.textContent = 'Plex opens its own authorization page. Linking succeeds only if that Plex account can access the server configured by your administrator.'; media.appendChild(plexHint);
                    content.appendChild(media);
                    const trackers = document.createElement('section');
                    const heading = document.createElement('h3'); heading.textContent = 'My tracker connections'; trackers.appendChild(heading);
                    for (const tracker of ['trakt', 'simkl', 'anilist', 'mal']) {
                        const row = document.createElement('div'); row.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:10px 0;';
                        const name = document.createElement('span'); name.textContent = `${tracker.toUpperCase()}: loading…`;
                        row.append(name,
                            accountButton('Connect / reconnect', () => openPartnerTrackerAuth(tracker, me.username)),
                            accountButton('Disconnect', async () => {
                                if (!confirmAction(`Disconnect ${tracker.toUpperCase()} for your profile?`)) return;
                                await accountRequest(`/api/${tracker}/disconnect?user=${encodeURIComponent(me.username)}`, 'POST');
                                await openAccountModal();
                            }));
                        trackers.appendChild(row);
                        accountRequest(`/api/${tracker}/status?user=${encodeURIComponent(me.username)}`)
                            .then(data => { name.textContent = `${tracker.toUpperCase()}: ${data.authenticated ? 'Connected' : 'Not connected'}`; })
                            .catch(error => { name.textContent = `${tracker.toUpperCase()}: ${error.message}`; });
                    }
                    content.appendChild(trackers);
                }
                if (me.role !== 'admin') return;
                const accounts = await accountRequest('/api/admin/accounts');
                const hint = document.createElement('p');
                hint.textContent = 'Use the media-server profile username for each member. Passwords must contain at least 8 characters. Changing a password, role, or account access revokes that account’s sessions.';
                content.appendChild(hint);
                for (const account of accounts.accounts) {
                    const form = document.createElement('form');
                    form.className = 'account-form account-edit-form';
                    const title = document.createElement('strong'); title.textContent = account.username;
                    const role = accountRole(account.role);
                    const password = accountInput('password', 'New password (optional)');
                    const enabledLabel = document.createElement('label'); enabledLabel.textContent = 'Enabled'; enabledLabel.className = 'account-field account-enabled-field';
                    const enabled = document.createElement('input'); enabled.type = 'checkbox'; enabled.checked = account.enabled; enabledLabel.appendChild(enabled);
                    form.append(title, role.label, password.label, enabledLabel);
                    let renameField = null;
                    if (account.requires_rename) {
                        const warn = document.createElement('small');
                        warn.style.cssText = 'display:block;color:#fbbf24;margin:4px 0;';
                        warn.textContent = 'Reserved username — rename this account so it can use personal trackers.';
                        renameField = accountInput('text', 'New username');
                        renameField.input.pattern = '[A-Za-z0-9][A-Za-z0-9._-]{2,31}';
                        renameField.input.placeholder = 'e.g. alex';
                        form.append(warn, renameField.label);
                    }
                    const save = accountButton('Save', async () => {
                        if (!form.reportValidity()) return;
                        const payload = {role: role.input.value, enabled: enabled.checked};
                        if (password.input.value) payload.password = password.input.value;
                        if (renameField && renameField.input.value.trim()) payload.new_username = renameField.input.value.trim();
                        await accountRequest(`/api/admin/accounts/${encodeURIComponent(account.username)}`, 'PATCH', payload);
                        password.input.value = '';
                        if (me.source === 'local_account' && me.username === account.username) { window.location.href = appUrl('/login'); return; }
                        await openAccountModal();
                    });
                    const actions = document.createElement('div');
                    actions.className = 'account-form-actions';
                    save.classList.add('account-save-button');
                    actions.append(save, accountButton('Delete', async () => {
                        if (!confirmAction(`Delete household account ${account.username}?`)) return;
                        await accountRequest(`/api/admin/accounts/${encodeURIComponent(account.username)}`, 'DELETE');
                        if (me.source === 'local_account' && me.username === account.username) { window.location.href = appUrl('/login'); return; }
                        await openAccountModal();
                    }, 'account-delete-button'));
                    form.append(actions);
                    form.addEventListener('submit', event => { event.preventDefault(); save.click(); });
                    content.appendChild(form);
                }
                const create = document.createElement('form');
                create.className = 'account-form account-create-form';
                const username = accountInput('text', 'New username'); username.input.required = true; username.input.pattern = '[A-Za-z0-9][A-Za-z0-9._-]{2,31}';
                const password = accountInput('password', 'Password'); password.input.required = true;
                const role = accountRole('member');
                const add = accountButton('Create account', async () => {
                    if (!username.input.checkValidity()) {
                        status.textContent = 'Enter a username of 3–32 characters, starting with a letter or number. Use only letters, numbers, dots, underscores, or hyphens.';
                        username.input.reportValidity();
                        username.input.focus();
                        return;
                    }
                    if (!password.input.value || password.input.value.length < 8) {
                        status.textContent = 'Password must contain at least 8 characters.';
                        password.input.reportValidity();
                        password.input.focus();
                        return;
                    }
                    await accountRequest('/api/admin/accounts', 'POST', {username: username.input.value, password: password.input.value, role: role.input.value});
                    password.input.value = '';
                    await openAccountModal();
                });
                create.append(username.label, password.label, role.label, add);
                create.addEventListener('submit', event => { event.preventDefault(); add.click(); });
                content.appendChild(create);
            } catch (error) { status.textContent = error.message; }
        }
});

// ---- settings_notifications.js ----
__registerModule('./settings_notifications.js', (__exports, __require, __export) => {
    __export(__exports, { FAILURE_ALERT_CATEGORIES: () => FAILURE_ALERT_CATEGORIES, FAILURE_ALERT_DEFAULTS: () => FAILURE_ALERT_DEFAULTS, FAILURE_TRACKERS: () => FAILURE_TRACKERS, previewFailureAlertPolicy: () => previewFailureAlertPolicy, previewNotificationRoute: () => previewNotificationRoute, refreshNotificationIncidents: () => refreshNotificationIncidents, resetFailureTrackerOverrides: () => resetFailureTrackerOverrides, resetNotificationIncident: () => resetNotificationIncident, sendNotificationRoutePreview: () => sendNotificationRoutePreview, testNotificationChannel: () => testNotificationChannel, triggerUpcomingDropCheck: () => triggerUpcomingDropCheck, triggerWeeklyDigestNow: () => triggerWeeklyDigestNow, updateFailureTrackerEffectiveLabels: () => updateFailureTrackerEffectiveLabels });
    const { apiFetch, isDemo } = __require('./api.js');

        const FAILURE_ALERT_CATEGORIES = [
            'watch_history',
            'collection_quota',
            'collection_failure',
            'realtime_playback',
            'reconciliation',
            'cowatch',
        ];
        const FAILURE_ALERT_DEFAULTS = {
            watch_history: 'terminal_only',
            collection_quota: 'first_incident',
            collection_failure: 'terminal_only',
            realtime_playback: 'off',
            reconciliation: 'terminal_only',
            cowatch: 'terminal_only',
        };
        const FAILURE_TRACKERS = ['trakt', 'simkl', 'anilist', 'mal', 'tmdb', 'letterboxd'];

        function updateFailureTrackerEffectiveLabels() {
            const masterEnabled = Boolean(document.getElementById('settings-notif-failure-check')?.checked ?? true);
            const watchMode = document.getElementById('settings-fa-cat-watch_history')?.value || 'terminal_only';
            for (const tracker of FAILURE_TRACKERS) {
                const select = document.getElementById(`settings-fa-trk-${tracker}`);
                const label = document.getElementById(`settings-fa-trk-${tracker}-effective`);
                if (!select || !label) continue;
                const val = select.value || 'inherit';
                if (!masterEnabled) {
                    label.textContent = '(effective: off — master disabled)';
                } else if (val === 'inherit') {
                    label.textContent = `(inherits category, e.g. ${watchMode.replaceAll('_', ' ')})`;
                } else {
                    label.textContent = `(narrowed to ${val.replaceAll('_', ' ')})`;
                }
            }
        }

        function resetFailureTrackerOverrides() {
            for (const tracker of FAILURE_TRACKERS) {
                const select = document.getElementById(`settings-fa-trk-${tracker}`);
                if (select) select.value = 'inherit';
            }
            updateFailureTrackerEffectiveLabels();
        }

        async function previewFailureAlertPolicy(dryRun = true) {
            const category = document.getElementById('settings-fa-preview-category')?.value || 'watch_history';
            const tracker = document.getElementById('settings-fa-preview-tracker')?.value || 'trakt';
            const output = document.getElementById('settings-fa-preview-output');
            const demo = isDemo ? '?demo=true' : '';
            if (output) output.textContent = dryRun ? 'Evaluating saved failure policy...' : 'Sending sample failure alert...';
            try {
                const response = await apiFetch(`/api/notifications/preview-route${demo}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ event: 'failure', category, tracker, dry_run: dryRun })
                });
                const result = await response.json();
                if (!response.ok) throw new Error(result.detail || result.message || 'Preview failed');
                const preview = result.preview || {};
                const channels = Array.isArray(preview.destinations) && preview.destinations.length
                    ? preview.destinations.join(', ')
                    : 'none configured';
                if (output) {
                    const verb = preview.would_send ? 'Would send' : 'Suppressed';
                    output.textContent = `${verb} (${preview.effective_mode || 'unknown'}) · channels: ${channels} · ${preview.reason || result.message || ''} ${preview.cooldown_summary || ''}`.trim();
                }
            } catch (error) {
                if (output) output.textContent = `Preview failed: ${error.message}`;
            }
        }

        async function refreshNotificationIncidents() {
            const summaryEl = document.getElementById('notification-incidents-summary');
            const listEl = document.getElementById('notification-incidents-list');
            if (!summaryEl || !listEl) return;
            const demo = isDemo ? '?demo=true' : '';
            try {
                const response = await apiFetch(`/api/notifications/incidents${demo}`);
                if (!response.ok) {
                    summaryEl.textContent = response.status === 401
                        ? 'Admin access is required to view alert incidents.'
                        : 'Could not load alert incidents.';
                    listEl.replaceChildren();
                    return;
                }
                const data = await response.json();
                const lastAlert = data.last_notified_at ? new Date(data.last_notified_at).toLocaleString() : 'None yet';
                summaryEl.textContent = `Open incidents: ${data.open_count ?? 0} · Suppressed notifications: ${data.total_suppressed ?? 0} · Last alert: ${lastAlert}`;
                listEl.replaceChildren();
                const incidents = Array.isArray(data.incidents) ? data.incidents : [];
                if (!incidents.length) {
                    const empty = document.createElement('p');
                    empty.className = 'u-font-size-12px u-color-text-muted';
                    empty.textContent = 'No active or recent deduplicated failure incidents.';
                    listEl.append(empty);
                    return;
                }
                for (const inc of incidents) {
                    const card = document.createElement('article');
                    card.className = `recovery-check recovery-check-${inc.status === 'open' ? 'warn' : 'pass'}`;
                    const heading = document.createElement('div');
                    heading.className = 'recovery-check-heading';
                    const title = document.createElement('strong');
                    title.textContent = `${inc.tracker} · ${String(inc.category || '').replaceAll('_', ' ')} (${inc.reason_code})`;
                    const badge = document.createElement('span');
                    badge.className = 'recovery-check-status';
                    badge.textContent = inc.status;
                    heading.append(title, badge);
                    const meta = document.createElement('p');
                    meta.textContent = `Scope: ${inc.account_scope} · Operation: ${inc.operation_kind} · Suppressed: ${inc.suppressed_count ?? 0} · Sent: ${inc.delivery_count ?? 0}`;
                    card.append(heading, meta);
                    if (inc.status === 'open') {
                        const actions = document.createElement('div');
                        actions.style.display = 'flex';
                        actions.style.flexWrap = 'wrap';
                        actions.style.gap = '6px';
                        const resetBtn = document.createElement('button');
                        resetBtn.type = 'button';
                        resetBtn.className = 'btn-sm';
                        resetBtn.textContent = 'Reset incident';
                        resetBtn.addEventListener('click', () => resetNotificationIncident(inc.incident_key));
                        actions.append(resetBtn);
                        card.append(actions);
                    }
                    listEl.append(card);
                }
            } catch (_error) {
                summaryEl.textContent = 'Could not load alert incidents.';
            }
        }

        async function resetNotificationIncident(incidentKey) {
            const summaryEl = document.getElementById('notification-incidents-summary');
            const demo = isDemo ? '?demo=true' : '';
            try {
                const response = await apiFetch(`/api/notifications/incidents/${encodeURIComponent(incidentKey)}/reset${demo}`, {
                    method: 'POST',
                });
                if (!response.ok) {
                    if (summaryEl) {
                        summaryEl.textContent = response.status === 401
                            ? 'Admin access is required to reset alert incidents.'
                            : 'Could not reset alert incident.';
                    }
                    return;
                }
                await refreshNotificationIncidents();
            } catch (_error) {
                if (summaryEl) {
                    summaryEl.textContent = 'Could not reset alert incident.';
                }
            }
        }

        function previewNotificationRoute(event) {
            const destinations = Array.from(document.getElementById(`settings-notif-route-${event}-destinations`)?.selectedOptions || []).map(option => option.textContent.trim());
            const severity = document.getElementById(`settings-notif-route-${event}-severity`)?.value || 'normal';
            const profiles = Array.from(document.getElementById(`settings-notif-route-${event}-profiles`)?.selectedOptions || []).map(option => option.textContent.trim());
            const output = document.getElementById(`settings-notif-route-${event}-preview`);
            if (!output) return;
            const destinationText = destinations.length ? destinations.join(', ') : 'No channels selected';
            const profileText = profiles.length ? ` · profiles: ${profiles.join(', ')}` : ' · all profiles';
            const throttleText = event === 'failure'
                ? ' Failure alerts follow category/tracker policies and incident-aware deduplication.'
                : event === 'token_expiry'
                    ? ' Token expiry alerts are limited to once per service per 24 hours.'
                    : '';
            output.textContent = `${destinationText}${profileText} · ${severity} severity.${throttleText}`;
        }

        async function sendNotificationRoutePreview(event) {
            const status = document.getElementById(`settings-notif-route-${event}-delivery`);
            const demo = isDemo ? '?demo=true' : '';
            if (status) status.textContent = 'Sending sample...';
            try {
                const response = await apiFetch(`/api/notifications/preview-route${demo}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ event })
                });
                const result = await response.json();
                if (!response.ok || !result.success) throw new Error(result.message || 'No selected configured channel delivered the sample.');
                if (status) status.textContent = result.message || 'Sample delivered.';
            } catch (error) {
                if (status) status.textContent = `Preview failed: ${error.message}`;
            }
        }

        async function testNotificationChannel(channel) {
            const ch = (channel || 'discord').toLowerCase();
            const btn = document.getElementById(`settings-notif-${ch}-test-btn`);
            const statusEl = document.getElementById(`settings-notif-${ch}-status`);

            if (btn) {
                btn.disabled = true;
                btn.innerText = 'Testing...';
            }
            if (statusEl) {
                statusEl.innerText = 'Dispatching test alert...';
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const body = { channel: ch };
                if (ch === 'discord') {
                    body.discord_webhook_url = document.getElementById('settings-notif-discord-url')?.value.trim() || '';
                } else if (ch === 'telegram') {
                    body.telegram_bot_token = document.getElementById('settings-notif-telegram-token')?.value.trim() || '';
                    body.telegram_chat_id = document.getElementById('settings-notif-telegram-chat')?.value.trim() || '';
                } else if (ch === 'ntfy') {
                    body.ntfy_url = document.getElementById('settings-notif-ntfy-url')?.value.trim() || '';
                    body.ntfy_auth_token = document.getElementById('settings-notif-ntfy-auth')?.value.trim() || '';
                } else if (ch === 'pushover') {
                    body.pushover_user_key = document.getElementById('settings-notif-pushover-user')?.value.trim() || '';
                    body.pushover_api_token = document.getElementById('settings-notif-pushover-token')?.value.trim() || '';
                } else if (ch === 'gotify') {
                    body.gotify_url = document.getElementById('settings-notif-gotify-url')?.value.trim() || '';
                    body.gotify_token = document.getElementById('settings-notif-gotify-token')?.value.trim() || '';
                } else if (ch === 'matrix') {
                    body.matrix_homeserver_url = document.getElementById('settings-notif-matrix-url')?.value.trim() || '';
                    body.matrix_room_id = document.getElementById('settings-notif-matrix-room')?.value.trim() || '';
                    body.matrix_access_token = document.getElementById('settings-notif-matrix-token')?.value.trim() || '';
                }

                const url = isDemo ? '/api/notifications/test?demo=true' : '/api/notifications/test';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    if (statusEl) {
                        statusEl.innerText = '✓ Alert delivered!';
                        statusEl.style.color = 'var(--status-playing)';
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = '✗ ' + (data.message || 'Delivery failed');
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = '✗ ' + err.message;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = `🔔 Test ${ch.charAt(0).toUpperCase() + ch.slice(1)}`;
                }
            }
        }

        async function triggerWeeklyDigestNow() {
            const btn = document.getElementById('settings-digest-now-btn');
            const statusEl = document.getElementById('settings-digest-status');

            if (btn) {
                btn.disabled = true;
                btn.innerText = 'Dispatching...';
            }
            if (statusEl) {
                statusEl.innerText = 'Compiling 7-day watch telemetry...';
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const url = isDemo ? '/api/notifications/digest?demo=true' : '/api/notifications/digest';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' }
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    if (statusEl) {
                        statusEl.innerText = `✓ ${data.message || 'Weekly digest dispatched successfully!'}`;
                        statusEl.style.color = 'var(--status-playing)';
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = `✗ ${data.message || 'Failed to send weekly digest'}`;
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = `✗ Error: ${err.message}`;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = '⚡ Send Digest Now';
                }
            }
        }

        async function triggerUpcomingDropCheck(btn) {
            const statusEl = document.getElementById('settings-notif-check-drops-status');
            if (btn) btn.disabled = true;
            if (statusEl) statusEl.textContent = 'Checking upcoming drops...';
            try {
                const url = isDemo ? '/api/up-next/check-alerts?demo=true' : '/api/up-next/check-alerts';
                const res = await apiFetch(url, { method: 'POST' });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (statusEl) statusEl.textContent = data.detail || 'Drop check failed.';
                    return;
                }
                if (data.status === 'disabled') {
                    if (statusEl) statusEl.textContent = 'Disabled — enable and save first.';
                } else {
                    const checked = Number(data.checked || 0);
                    const sent = Number(data.sent || 0);
                    const skipped = Number(data.skipped_duplicate || 0);
                    if (statusEl) statusEl.textContent = `Checked ${checked}, sent ${sent}, skipped ${skipped} duplicate(s).`;
                }
            } catch (_err) {
                if (statusEl) statusEl.textContent = 'Could not run drop check right now.';
            } finally {
                if (btn) btn.disabled = false;
            }
        }
});

// ---- settings_reconcile.js ----
__registerModule('./settings_reconcile.js', (__exports, __require, __export) => {
    __export(__exports, { closeReconcileSettingsModal: () => closeReconcileSettingsModal, fetchReconcileSettings: () => fetchReconcileSettings, openReconcileSettingsModal: () => openReconcileSettingsModal, saveReconcileSettings: () => saveReconcileSettings, switchReconSettingsTab: () => switchReconSettingsTab, testReconcileConnection: () => testReconcileConnection, toggleReconTokenVisibility: () => toggleReconTokenVisibility });
    const { apiFetch, isAdmin, isDemo } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeModal, openModal, setStatusBanner } = __require('./ui.js');

        let activeReconSettingsTab = 'plex';

        function switchReconSettingsTab(srv) {
            activeReconSettingsTab = srv;
            ['plex', 'jellyfin', 'emby'].forEach(s => {
                const btn = document.getElementById(`recon-tab-btn-${s}`);
                const panel = document.getElementById(`recon-panel-${s}`);
                if (btn) {
                    if (s === srv) {
                        btn.style.background = s === 'plex' ? 'var(--accent-color)' : s === 'jellyfin' ? '#7c3aed' : 'var(--status-playing)';
                        btn.style.color = 'var(--accent-text)';
                    } else {
                        btn.style.background = 'var(--bg-surface)';
                        btn.style.color = 'var(--text-heading)';
                    }
                }
                if (panel) {
                    panel.style.display = (s === srv) ? 'block' : 'none';
                }
            });
        }

        // -------------------------------------------------------------

        function openReconcileSettingsModal(server = 'plex') {
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            openModal('reconcile-settings-modal');
            const srv = (server && ['plex', 'jellyfin', 'emby'].includes(String(server).toLowerCase())) ? String(server).toLowerCase() : 'plex';
            switchReconSettingsTab(srv);
            fetchReconcileSettings();
        }

        function closeReconcileSettingsModal() {
            closeModal('reconcile-settings-modal');
        }

        async function fetchReconcileSettings() {
            const url = isDemo ? '/api/sync/settings?demo=true' : '/api/sync/settings';
            try {
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to load settings');
                const data = await res.json();

                // Plex
                const plexUrlInput = document.getElementById('recon-plex-url');
                if (plexUrlInput) plexUrlInput.value = data.plex_url || '';
                const plexTokenInput = document.getElementById('recon-plex-token');
                const plexBadge = document.getElementById('recon-token-badge-plex');
                if (plexTokenInput) plexTokenInput.value = data.masked_plex_token || '';
                if (plexBadge) {
                    if (data.is_plex_token_set || data.has_plex_token) {
                        plexBadge.innerText = '✓ Configured';
                        plexBadge.style.color = 'var(--status-playing)';
                    } else {
                        plexBadge.innerText = 'Not Configured';
                        plexBadge.style.color = 'var(--text-muted)';
                    }
                }

                // Jellyfin
                const jfUrlInput = document.getElementById('recon-jellyfin-url');
                if (jfUrlInput) jfUrlInput.value = data.jellyfin_url || '';
                const jfTokenInput = document.getElementById('recon-jellyfin-token');
                const jfUserInput = document.getElementById('recon-jellyfin-user-id');
                const jfBadge = document.getElementById('recon-token-badge-jellyfin');
                if (jfTokenInput) jfTokenInput.value = data.masked_jellyfin_token || '';
                if (jfUserInput) jfUserInput.value = data.jellyfin_user_id || '';
                if (jfBadge) {
                    if (data.is_jellyfin_token_set || data.has_jellyfin_token) {
                        jfBadge.innerText = '✓ Configured';
                        jfBadge.style.color = 'var(--status-playing)';
                    } else {
                        jfBadge.innerText = 'Not Configured';
                        jfBadge.style.color = 'var(--text-muted)';
                    }
                }

                // Emby
                const embyUrlInput = document.getElementById('recon-emby-url');
                if (embyUrlInput) embyUrlInput.value = data.emby_url || '';
                const embyTokenInput = document.getElementById('recon-emby-token');
                const embyUserInput = document.getElementById('recon-emby-user-id');
                const embyBadge = document.getElementById('recon-token-badge-emby');
                if (embyTokenInput) embyTokenInput.value = data.masked_emby_token || '';
                if (embyUserInput) embyUserInput.value = data.emby_user_id || '';
                if (embyBadge) {
                    if (data.is_emby_token_set || data.has_emby_token) {
                        embyBadge.innerText = '✓ Configured';
                        embyBadge.style.color = 'var(--status-playing)';
                    } else {
                        embyBadge.innerText = 'Not Configured';
                        embyBadge.style.color = 'var(--text-muted)';
                    }
                }

                // Primary server selection
                const srvTypeSelect = document.getElementById('recon-server-type-select');
                if (srvTypeSelect && data.server_type) srvTypeSelect.value = data.server_type;

                const intSelect = document.getElementById('recon-interval-select');
                if (intSelect) intSelect.value = String(data.interval_minutes !== undefined ? data.interval_minutes : 60);

                const dirSelect = document.getElementById('recon-direction-select');
                if (dirSelect) dirSelect.value = data.direction_default || 'all';

                const ratingsCheck = document.getElementById('recon-ratings-check');
                if (ratingsCheck) ratingsCheck.checked = Boolean(data.sync_ratings);

                const startupCheck = document.getElementById('recon-startup-check');
                if (startupCheck) startupCheck.checked = Boolean(data.sync_on_startup);
            } catch (err) {
                console.error('Error fetching reconcile settings:', err);
            }
        }

        function toggleReconTokenVisibility(inputId, btnId) {
            const tokenInput = document.getElementById(inputId);
            const btn = document.getElementById(btnId);
            if (!tokenInput) return;
            if (tokenInput.type === 'password') {
                tokenInput.type = 'text';
                if (btn) btn.innerText = '🙈';
            } else {
                tokenInput.type = 'password';
                if (btn) btn.innerText = '👁️';
            }
        }

        async function testReconcileConnection(server = 'plex') {
            const srv = (server || activeReconSettingsTab || 'plex').toLowerCase();
            const testBtn = document.getElementById(`recon-test-btn-${srv}`);
            const statusEl = document.getElementById(`recon-test-status-${srv}`);
            const urlVal = document.getElementById(`recon-${srv}-url`)?.value.trim() || '';
            const tokenVal = document.getElementById(`recon-${srv}-token`)?.value.trim() || '';
            const userIdVal = document.getElementById(`recon-${srv}-user-id`)?.value.trim() || '';

            if (testBtn) {
                testBtn.disabled = true;
                testBtn.innerText = 'Testing...';
            }
            if (statusEl) {
                statusEl.innerText = `Connecting to ${srv.charAt(0).toUpperCase() + srv.slice(1)}...`;
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const url = isDemo ? '/api/sync/test-connection?demo=true' : '/api/sync/test-connection';
                const body = { server: srv, url: urlVal, token: tokenVal };
                if (userIdVal) body.user_id = userIdVal;

                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                const data = await res.json();
                if (res.ok && data.status === 'connected') {
                    if (statusEl) {
                        const ver = data.version ? ` (v${data.version})` : '';
                        statusEl.innerText = `● Connected${ver}`;
                        statusEl.style.color = 'var(--status-playing)';
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = `● ${data.message || (typeof data.detail === 'string' ? data.detail : 'Connection failed')}`;
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = `● Error: ${err.message}`;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (testBtn) {
                    testBtn.disabled = false;
                    testBtn.innerText = '🔌 Test Connection';
                }
            }
        }

        async function saveReconcileSettings() {
            const saveBtn = document.getElementById('recon-save-btn');
            const msgBox = document.getElementById('recon-settings-msg');

            const srvType = document.getElementById('recon-server-type-select')?.value || 'plex';
            const plexUrlVal = document.getElementById('recon-plex-url')?.value.trim() || '';
            const plexTokenVal = document.getElementById('recon-plex-token')?.value.trim() || '';
            const jfUrlVal = document.getElementById('recon-jellyfin-url')?.value.trim() || '';
            const jfTokenVal = document.getElementById('recon-jellyfin-token')?.value.trim() || '';
            const jfUserIdVal = document.getElementById('recon-jellyfin-user-id')?.value.trim() || '';
            const embyUrlVal = document.getElementById('recon-emby-url')?.value.trim() || '';
            const embyTokenVal = document.getElementById('recon-emby-token')?.value.trim() || '';
            const embyUserIdVal = document.getElementById('recon-emby-user-id')?.value.trim() || '';

            const intVal = parseInt(document.getElementById('recon-interval-select')?.value, 10) || 0;
            const dirVal = document.getElementById('recon-direction-select')?.value || 'all';
            const ratingsVal = document.getElementById('recon-ratings-check')?.checked || false;
            const startupVal = document.getElementById('recon-startup-check')?.checked || false;

            if (saveBtn) {
                saveBtn.disabled = true;
                saveBtn.innerText = 'Saving...';
            }
            if (msgBox) msgBox.style.display = 'none';

            try {
                const url = isDemo ? '/api/sync/settings?demo=true' : '/api/sync/settings';
                const payload = {
                    server_type: srvType,
                    plex_url: plexUrlVal,
                    jellyfin_url: jfUrlVal,
                    jellyfin_user_id: jfUserIdVal,
                    emby_url: embyUrlVal,
                    emby_user_id: embyUserIdVal,
                    interval_minutes: intVal,
                    direction_default: dirVal,
                    sync_ratings: ratingsVal,
                    sync_on_startup: startupVal
                };
                if (plexTokenVal && !plexTokenVal.startsWith('••••') && !plexTokenVal.startsWith('●●●●')) {
                    payload.plex_token = plexTokenVal;
                }
                if (jfTokenVal && !jfTokenVal.startsWith('••••') && !jfTokenVal.startsWith('●●●●')) {
                    payload.jellyfin_token = jfTokenVal;
                }
                if (embyTokenVal && !embyTokenVal.startsWith('••••') && !embyTokenVal.startsWith('●●●●')) {
                    payload.emby_token = embyTokenVal;
                }

                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                if (res.ok) {
                    if (saveBtn) {
                        saveBtn.innerText = '✓ Saved!';
                        saveBtn.style.background = 'var(--status-playing)';
                    }
                    setStatusBanner(msgBox, '✓ Reconciliation settings saved successfully!', { tone: 'success' });
                    setTimeout(() => {
                        closeReconcileSettingsModal();
                        window.location.reload();
                    }, 900);
                } else {
                    const err = await res.json();
                    if (saveBtn) {
                        saveBtn.disabled = false;
                        saveBtn.innerText = '💾 Save Settings';
                    }
                    setStatusBanner(msgBox, 'Error: ' + (err.detail || 'Failed to save settings'), { tone: 'error' });
                }
            } catch (err) {
                if (saveBtn) {
                    saveBtn.disabled = false;
                    saveBtn.innerText = '💾 Save Settings';
                }
                setStatusBanner(msgBox, 'Error: ' + err.message, { tone: 'error' });
            }
        }
});

// ---- settings_rules.js ----
__registerModule('./settings_rules.js', (__exports, __require, __export) => {
    __export(__exports, { addArrListSource: () => addArrListSource, copyTautulliTemplate: () => copyTautulliTemplate, deleteArrListSource: () => deleteArrListSource, deleteMatchOverride: () => deleteMatchOverride, loadArrListSources: () => loadArrListSources, loadMatchOverrides: () => loadMatchOverrides, triggerKeepSafeSyncNow: () => triggerKeepSafeSyncNow });
    const { apiFetch, apiJson, escapeHtml, isAdmin, isDemo } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { setStatusBanner } = __require('./ui.js');

        async function loadMatchOverrides() {
            const listEl = document.getElementById('settings-match-overrides-list');
            const statusEl = document.getElementById('settings-match-overrides-status');
            if (!listEl) return;
            if (!isAdmin && !isDemo) {
                listEl.innerHTML = '<div class="u-font-size-12px u-color-text-muted">Admin access required to manage catalog match overrides.</div>';
                return;
            }
            try {
                const url = isDemo ? '/api/match-overrides?demo=true' : '/api/match-overrides';
                const data = await apiJson(url);
                const overrides = Array.isArray(data?.overrides) ? data.overrides : [];
                if (statusEl) statusEl.style.display = 'none';
                if (!overrides.length) {
                    listEl.innerHTML = '<div class="u-font-size-12px u-color-text-muted">No saved catalog match overrides yet. Check "Remember this mapping" in Fix Match to save one.</div>';
                    return;
                }
                listEl.innerHTML = overrides.map((ov) => {
                    const idBadges = Object.entries(ov.ids || {})
                        .map(([k, v]) => `${k.toUpperCase()}: ${v}`)
                        .join(' · ');
                    const yearText = ov.match_year ? ` (${ov.match_year})` : '';
                    const hitCount = Number(ov.hit_count || 0);
                    const idSafe = escapeHtml(String(ov.id || ''));
                    const meta = [
                        String(ov.media_type || 'episode'),
                        String(ov.server_type || 'any'),
                        `${hitCount} hit${hitCount === 1 ? '' : 's'}`,
                    ].join(' · ');
                    return `<div style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;" class="u-background-bg-subtle u-border-1px-solid-334155 u-border-radius-6px u-padding-8px-10px">
                        <div class="u-font-size-12px">
                            <strong>${escapeHtml(ov.match_title || '')}</strong>${escapeHtml(yearText)}
                            <span class="u-color-text-muted u-font-size-11px"> — ${escapeHtml(meta)}</span>
                            ${idBadges ? `<div class="u-color-text-muted u-font-size-11px">${escapeHtml(idBadges)}</div>` : ''}
                        </div>
                        <button type="button" class="btn-sm u-background-bg-surface u-border-1px-solid-334155 u-color-ef4444 u-padding-4px-10px u-font-size-11px" onclick="deleteMatchOverride('${idSafe}', this)">Delete</button>
                    </div>`;
                }).join('');
            } catch (err) {
                if (statusEl) setStatusBanner(statusEl, err.message || 'Could not load match overrides.', { tone: 'error' });
            }
        }

        async function deleteMatchOverride(overrideId, button) {
            if (!overrideId) return;
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const statusEl = document.getElementById('settings-match-overrides-status');
            if (button) button.disabled = true;
            try {
                const url = isDemo
                    ? `/api/match-overrides/${encodeURIComponent(overrideId)}?demo=true`
                    : `/api/match-overrides/${encodeURIComponent(overrideId)}`;
                const res = await apiFetch(url, { method: 'DELETE' });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    throw new Error(err.detail || 'Could not delete match override.');
                }
                if (statusEl) setStatusBanner(statusEl, 'Deleted catalog match override.', { tone: 'success' });
                await loadMatchOverrides();
            } catch (err) {
                if (button) button.disabled = false;
                if (statusEl) setStatusBanner(statusEl, err.message || 'Could not delete match override.', { tone: 'error' });
            }
        }

        async function copyTautulliTemplate(button) {
            const pre = document.getElementById('tautulli-json-template');
            if (!pre?.textContent) return;
            try {
                await navigator.clipboard.writeText(pre.textContent.trim());
                const original = button.textContent;
                button.textContent = 'Copied';
                window.setTimeout(() => { button.textContent = original; }, 1400);
            } catch (_error) {
                const status = document.getElementById('settings-modal-status-msg');
                if (status) status.textContent = 'Clipboard access was unavailable. Select and copy the JSON template manually.';
            }
        }

        async function loadArrListSources() {
            const listEl = document.getElementById('settings-arr-sources-list');
            if (!listEl) return;
            try {
                const res = await apiFetch(isDemo ? '/api/arr/sources?demo=true' : '/api/arr/sources');
                if (!res.ok) return;
                const data = await res.json();
                const sources = Array.isArray(data.sources) ? data.sources : [];
                if (sources.length === 0) {
                    listEl.innerHTML = '<div class="u-font-size-11px u-color-text-muted">Using default Trakt Watchlist. Add custom Trakt lists, Simkl Plan-to-Watch, or MDBList URLs below.</div>';
                    return;
                }
                listEl.innerHTML = sources.map(src => {
                    const meta = src.source_type === 'mdblist_url'
                        ? (src.url || '')
                        : (src.list_slug ? `slug: ${src.list_slug}` : src.source_type);
                    const tagsLabel = Array.isArray(src.tags) && src.tags.length ? ` • tags: ${src.tags.join(',')}` : '';
                    const folderLabel = src.root_folder ? ` • folder: ${src.root_folder}` : '';
                    const profileLabel = src.quality_profile_id ? ` • profile: #${src.quality_profile_id}` : '';
                    return `
                        <div class="u-background-bg-subtle u-border-1px-solid-1e293b u-border-radius-6px u-padding-6px-8px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
                            <div class="u-font-size-11px u-color-text-main"><strong>${escapeHtml(src.name || '')}</strong> <span class="u-color-text-muted">(${escapeHtml(meta)}${escapeHtml(folderLabel)}${escapeHtml(profileLabel)}${escapeHtml(tagsLabel)})</span></div>
                            <button type="button" class="btn-sm u-background-bg-surface u-border-1px-solid-334155 u-color-text-muted u-font-size-11px" onclick="deleteArrListSource('${escapeHtml(src.id || '')}')">Remove</button>
                        </div>
                    `;
                }).join('');
            } catch (_err) {
                listEl.innerHTML = '<div class="u-font-size-11px u-color-text-muted">Could not load list sources.</div>';
            }
        }

        async function addArrListSource() {
            const typeEl = document.getElementById('arr-source-type');
            const nameEl = document.getElementById('arr-source-name');
            const targetEl = document.getElementById('arr-source-target');
            const tagsEl = document.getElementById('arr-source-tags');
            const rootEl = document.getElementById('arr-source-root');
            const profileEl = document.getElementById('arr-source-profile');
            const statusEl = document.getElementById('settings-modal-status-msg');
            const sourceType = typeEl ? typeEl.value : 'trakt_watchlist';
            const name = nameEl ? nameEl.value.trim() : '';
            const target = targetEl ? targetEl.value.trim() : '';
            const tags = (tagsEl && tagsEl.value.trim())
                ? tagsEl.value.split(',').map(v => parseInt(v.trim(), 10)).filter(n => Number.isFinite(n) && n > 0)
                : [];
            const payload = { source_type: sourceType, name: name || sourceType, enabled: true, tags };
            if (rootEl && rootEl.value.trim()) payload.root_folder = rootEl.value.trim();
            if (profileEl && profileEl.value.trim()) {
                const qp = parseInt(profileEl.value.trim(), 10);
                if (Number.isFinite(qp) && qp > 0) payload.quality_profile_id = qp;
            }
            if (sourceType === 'trakt_list') payload.list_slug = target;
            if (sourceType === 'mdblist_url') payload.url = target;
            try {
                const res = await apiFetch(isDemo ? '/api/arr/sources?demo=true' : '/api/arr/sources', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                const body = await res.json();
                if (!res.ok) throw new Error(body.detail || 'Could not add list source.');
                if (nameEl) nameEl.value = '';
                if (targetEl) targetEl.value = '';
                if (tagsEl) tagsEl.value = '';
                if (rootEl) rootEl.value = '';
                if (profileEl) profileEl.value = '';
                if (statusEl) setStatusBanner(statusEl, 'Content Bridge list source saved.', { tone: 'success' });
                await loadArrListSources();
            } catch (err) {
                if (statusEl) setStatusBanner(statusEl, err.message || 'Could not add list source.', { tone: 'error' });
            }
        }

        async function deleteArrListSource(sourceId) {
            if (!sourceId) return;
            const statusEl = document.getElementById('settings-modal-status-msg');
            try {
                const res = await apiFetch(
                    (isDemo ? `/api/arr/sources/${encodeURIComponent(sourceId)}?demo=true` : `/api/arr/sources/${encodeURIComponent(sourceId)}`),
                    { method: 'DELETE' }
                );
                if (!res.ok) throw new Error('Could not remove list source.');
                if (statusEl) setStatusBanner(statusEl, 'Content Bridge list source removed.', { tone: 'success' });
                await loadArrListSources();
            } catch (err) {
                if (statusEl) setStatusBanner(statusEl, err.message || 'Could not remove list source.', { tone: 'error' });
            }
        }

        async function triggerKeepSafeSyncNow(btn) {
            const statusEl = document.getElementById('settings-keep-safe-status');
            if (btn) btn.disabled = true;
            if (statusEl) statusEl.textContent = 'Running Keep-Safe Plex label sync…';
            try {
                const res = await apiJson('/api/keep-safe/sync', { method: 'POST' });
                if (!statusEl) return;
                if (res.status === 'ok' || res.status === 'partial') {
                    statusEl.textContent = `Synced (${res.status}): ${res.matched ?? 0} matched, ${res.added ?? 0} labeled, ${res.removed ?? 0} removed${res.errors ? `, ${res.errors} error(s)` : ''}.`;
                } else {
                    statusEl.textContent = `${res.status || 'skipped'}: ${res.reason || 'No changes made.'}`;
                }
            } catch (err) {
                if (statusEl) statusEl.textContent = `Error: ${err.message || 'Keep-Safe sync failed.'}`;
            } finally {
                if (btn) btn.disabled = false;
            }
        }
});

// ---- settings_trackers.js ----
__registerModule('./settings_trackers.js', (__exports, __require, __export) => {
    __export(__exports, { confirmLetterboxdCsvImport: () => confirmLetterboxdCsvImport, filterHubTrackers: () => filterHubTrackers, filterSettingsTrackers: () => filterSettingsTrackers, getSyncCollectionRequestSeq: () => getSyncCollectionRequestSeq, previewLetterboxdImportFile: () => previewLetterboxdImportFile, renderSyncCollectionControl: () => renderSyncCollectionControl, resetSyncCollectionOverride: () => resetSyncCollectionOverride, saveAniListFromSettings: () => saveAniListFromSettings, saveMalFromSettings: () => saveMalFromSettings, saveSimklCredsAndStartPin: () => saveSimklCredsAndStartPin, saveSyncCollectionSetting: () => saveSyncCollectionSetting, toggleSyncCollectionFromSettings: () => toggleSyncCollectionFromSettings, toggleTrackerFromSettings: () => toggleTrackerFromSettings });
    const { apiFetch, isAdmin, isDemo } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const closeSettingsModal = (...__args) => __omniExports['./settings.js'].closeSettingsModal(...__args);
    const fetchSettingsModalData = (...__args) => __omniExports['./settings.js'].fetchSettingsModalData(...__args);
    const getCurrentSettingsData = (...__args) => __omniExports['./settings.js'].getCurrentSettingsData(...__args);
    const setCurrentSettingsData = (...__args) => __omniExports['./settings.js'].setCurrentSettingsData(...__args);
    const openSimklModal = (...__args) => __omniExports['./tracker_auth.js'].openSimklModal(...__args);
    const startSimklPinFlow = (...__args) => __omniExports['./tracker_auth.js'].startSimklPinFlow(...__args);

        let syncCollectionInfo = { override: null, environment: true, effective: true, source: 'environment' };
        let syncCollectionRequestSeq = 0;
        let pendingLetterboxdCsv = '';

        function getSyncCollectionRequestSeq() {
            return syncCollectionRequestSeq;
        }

        function filterSettingsTrackers(category, btn) {
            const btns = document.querySelectorAll('.settings-trk-cat-btn');
            btns.forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
            const cards = document.querySelectorAll('#settings-panel-trackers div[data-tracker-cat]');
            cards.forEach(card => {
                if (category === 'all' || card.getAttribute('data-tracker-cat') === category) {
                    card.style.display = 'block';
                } else {
                    card.style.display = 'none';
                }
            });
        }

        function filterHubTrackers(category, btn) {
            const btns = document.querySelectorAll('.hub-cat-tab');
            btns.forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
            const items = document.querySelectorAll('#hub-trackers-grid .hub-tracker-item');
            items.forEach(item => {
                if (category === 'all' || item.getAttribute('data-cat') === category) {
                    item.style.display = 'flex';
                } else {
                    item.style.display = 'none';
                }
            });
        }

        function renderSyncCollectionControl(info) {
            const normalized = {
                override: info && typeof info.override === 'boolean' ? info.override : null,
                environment: info && typeof info.environment === 'boolean' ? info.environment : true,
                effective: info && typeof info.effective === 'boolean' ? info.effective : true,
                source: info && info.source === 'dashboard' ? 'dashboard' : 'environment',
            };
            syncCollectionInfo = normalized;
            const check = document.getElementById('settings-sync-collection-check');
            const sourceEl = document.getElementById('settings-sync-collection-source');
            const resetBtn = document.getElementById('settings-sync-collection-reset-btn');
            const cardDisplay = document.getElementById('dashboard-sync-collection-display');
            if (check) check.checked = normalized.effective;
            if (sourceEl) {
                const stateLabel = normalized.effective ? 'Enabled' : 'Disabled';
                const sourceLabel = normalized.source === 'dashboard' ? 'dashboard override' : '.env SYNC_COLLECTION';
                sourceEl.textContent = `Effective: ${stateLabel} (${sourceLabel}).`;
            }
            if (resetBtn) {
                resetBtn.disabled = normalized.override === null;
                resetBtn.hidden = normalized.override === null;
            }
            if (cardDisplay) cardDisplay.textContent = normalized.effective ? 'On' : 'Off';
        }

        async function saveSyncCollectionSetting(value) {
            const check = document.getElementById('settings-sync-collection-check');
            const resetBtn = document.getElementById('settings-sync-collection-reset-btn');
            const statusEl = document.getElementById('settings-sync-collection-status');
            if (!isAdmin && !isDemo) {
                renderSyncCollectionControl(syncCollectionInfo);
                openUnlockModal();
                return;
            }
            if (isDemo) {
                const nextEffective = value === null ? syncCollectionInfo.environment : Boolean(value);
                renderSyncCollectionControl({
                    override: value,
                    environment: syncCollectionInfo.environment,
                    effective: nextEffective,
                    source: value === null ? 'environment' : 'dashboard',
                });
                if (statusEl) {
                    statusEl.style.color = 'var(--text-muted)';
                    statusEl.textContent = 'Demo Mode: Preview updated locally without saving.';
                }
                return;
            }
            const requestSeq = ++syncCollectionRequestSeq;
            const previousInfo = { ...syncCollectionInfo };
            if (check) check.disabled = true;
            if (resetBtn) resetBtn.disabled = true;
            if (statusEl) {
                statusEl.style.color = 'var(--text-muted)';
                statusEl.textContent = 'Saving collection sync setting...';
            }
            try {
                const res = await apiFetch('/api/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ sync_collection: value }),
                });
                if (requestSeq !== syncCollectionRequestSeq) return;
                if (res.ok) {
                    const body = await res.json();
                    const settings = body.settings || body;
                    setCurrentSettingsData(settings);
                    const fallback = settings.sync_collection !== undefined ? Boolean(settings.sync_collection) : true;
                    const nextInfo = settings.sync_collection_info || {
                        override: value,
                        environment: previousInfo.environment,
                        effective: fallback,
                        source: value === null ? 'environment' : 'dashboard',
                    };
                    renderSyncCollectionControl(nextInfo);
                    if (statusEl) {
                        statusEl.style.color = 'var(--status-playing)';
                        statusEl.textContent = nextInfo.effective
                            ? '✓ Saved — automatic collection adds enabled.'
                            : '✓ Saved — automatic collection adds disabled; queued collection items are held pending.';
                    }
                } else {
                    const err = await res.json().catch(() => ({}));
                    renderSyncCollectionControl(previousInfo);
                    if (statusEl) {
                        statusEl.style.color = 'var(--status-error)';
                        const detail = typeof err.detail === 'string' ? err.detail : 'Failed to update collection sync';
                        statusEl.textContent = `Error: ${detail}`;
                    }
                }
            } catch (err) {
                if (requestSeq !== syncCollectionRequestSeq) return;
                renderSyncCollectionControl(previousInfo);
                if (statusEl) {
                    statusEl.style.color = 'var(--status-error)';
                    statusEl.textContent = 'Error: ' + err.message;
                }
            } finally {
                if (requestSeq === syncCollectionRequestSeq) {
                    if (check) check.disabled = false;
                    if (resetBtn) resetBtn.disabled = syncCollectionInfo.override === null;
                }
            }
        }

        function toggleSyncCollectionFromSettings() {
            const check = document.getElementById('settings-sync-collection-check');
            saveSyncCollectionSetting(Boolean(check?.checked));
        }

        function resetSyncCollectionOverride() {
            saveSyncCollectionSetting(null);
        }

        async function saveSimklCredsAndStartPin() {
            const clientId = document.getElementById('settings-simkl-client-id')?.value.trim() || '';
            const clientSecret = document.getElementById('settings-simkl-client-secret')?.value.trim() || '';
            if (!clientId) {
                alert('Please enter a Simkl Client ID first.');
                return;
            }
            const statusMsg = document.getElementById('settings-modal-status-msg');
            if (statusMsg) {
                statusMsg.style.color = 'var(--status-finished)';
                statusMsg.innerText = 'Saving Simkl credentials...';
            }
            try {
                const url = isDemo ? '/api/settings?demo=true' : '/api/settings';
                await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        credentials: {
                            simkl: { client_id: clientId, client_secret: clientSecret }
                        }
                    })
                });
                closeSettingsModal();
                openSimklModal();
                startSimklPinFlow();
            } catch (err) {
                if (statusMsg) {
                    statusMsg.style.color = 'var(--status-error)';
                    statusMsg.innerText = 'Error saving Simkl credentials: ' + err.message;
                }
            }
        }

        async function saveAniListFromSettings() {
            const tokenVal = document.getElementById('settings-anilist-token')?.value.trim() || '';
            if (!tokenVal) {
                alert('Please enter an AniList Personal Access Token.');
                return;
            }
            if (tokenVal.startsWith('••••') || tokenVal.startsWith('●●●●')) {
                alert('AniList token is already configured. To update, enter a new Bearer token.');
                return;
            }
            const statusMsg = document.getElementById('settings-modal-status-msg');
            if (statusMsg) {
                statusMsg.style.color = 'var(--status-finished)';
                statusMsg.innerText = 'Verifying AniList token with GraphQL...';
            }
            try {
                const url = isDemo ? '/api/anilist/token?demo=true' : '/api/anilist/token';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ token: tokenVal })
                });
                const data = await res.json();
                if (res.ok && data.status === 'success') {
                    if (statusMsg) {
                        statusMsg.style.color = 'var(--status-playing)';
                        statusMsg.innerText = `✓ Connected to AniList as @${data.user || 'user'}!`;
                    }
                    setTimeout(() => {
                        closeSettingsModal();
                        window.location.reload();
                    }, 1200);
                } else {
                    if (statusMsg) {
                        statusMsg.style.color = 'var(--status-error)';
                        statusMsg.innerText = 'AniList verification failed: ' + (data.error || data.detail || 'Invalid token');
                    }
                }
            } catch (err) {
                if (statusMsg) {
                    statusMsg.style.color = 'var(--status-error)';
                    statusMsg.innerText = 'Network error: ' + err.message;
                }
            }
        }

        async function saveMalFromSettings() {
            const clientId = document.getElementById('settings-mal-client-id')?.value.trim() || '';
            const clientSecret = document.getElementById('settings-mal-client-secret')?.value.trim() || '';
            const tokenVal = document.getElementById('settings-mal-token')?.value.trim() || '';
            const statusMsg = document.getElementById('settings-modal-status-msg');

            if (!clientId && !tokenVal) {
                alert('Please enter a MAL Client ID and/or Access Token.');
                return;
            }

            if (statusMsg) {
                statusMsg.style.color = 'var(--status-finished)';
                statusMsg.innerText = 'Saving MAL credentials...';
            }

            try {
                const url = isDemo ? '/api/settings?demo=true' : '/api/settings';
                await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        credentials: {
                            mal: { client_id: clientId, client_secret: clientSecret }
                        }
                    })
                });

                if (tokenVal && !tokenVal.startsWith('••••') && !tokenVal.startsWith('●●●●')) {
                    const tokUrl = isDemo ? '/api/mal/token?demo=true' : '/api/mal/token';
                    const res = await apiFetch(tokUrl, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ token: tokenVal })
                    });
                    const data = await res.json();
                    if (!res.ok || data.status !== 'success') {
                        if (statusMsg) {
                            statusMsg.style.color = 'var(--status-error)';
                            statusMsg.innerText = 'MAL token verification failed: ' + (data.error || data.detail || 'Invalid token');
                        }
                        return;
                    }
                }

                if (statusMsg) {
                    statusMsg.style.color = 'var(--status-playing)';
                    statusMsg.innerText = '✓ MAL credentials saved successfully!';
                }
                setTimeout(() => {
                    closeSettingsModal();
                    window.location.reload();
                }, 1200);
            } catch (err) {
                if (statusMsg) {
                    statusMsg.style.color = 'var(--status-error)';
                    statusMsg.innerText = 'Error: ' + err.message;
                }
            }
        }

        async function toggleTrackerFromSettings(trk) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            if (getCurrentSettingsData()?.tracker_states?.[trk] === 'unconfigured') {
                const suffix = { anilist: 'token', tmdb: 'api-key', letterboxd: 'username' }[trk] || 'client-id';
                document.getElementById(`settings-${trk}-${suffix}`)?.focus();
                return;
            }
            const currentStatus = getCurrentSettingsData()?.trackers?.[trk] ?? true;
            const newStatus = !currentStatus;
            try {
                const url = isDemo ? '/api/settings/toggle?demo=true' : '/api/settings/toggle';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ category: 'tracker', key: trk, enabled: newStatus })
                });
                if (res.ok) {
                    fetchSettingsModalData();
                } else {
                    const err = await res.json();
                    alert('Failed to toggle tracker: ' + (err.detail || 'Unknown error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function previewLetterboxdImportFile(inputEl) {
            const box = document.getElementById('letterboxd-import-preview');
            const statusEl = document.getElementById('letterboxd-import-status');
            const confirmBtn = document.getElementById('letterboxd-import-confirm-btn');
            const file = inputEl?.files?.[0];
            if (!file) return;
            if (!isAdmin && !isDemo) {
                inputEl.value = '';
                openUnlockModal();
                return;
            }
            if (file.size > 5 * 1024 * 1024) {
                if (box) {
                    box.classList.remove('u-display-none');
                    box.style.display = 'flex';
                }
                if (statusEl) statusEl.textContent = 'CSV file exceeds the 5 MiB maximum size.';
                if (confirmBtn) confirmBtn.disabled = true;
                pendingLetterboxdCsv = '';
                inputEl.value = '';
                return;
            }
            pendingLetterboxdCsv = await file.text();
            if (box) {
                box.classList.remove('u-display-none');
                box.style.display = 'flex';
            }
            if (statusEl) statusEl.textContent = 'Analyzing CSV...';
            if (confirmBtn) confirmBtn.disabled = true;
            try {
                const url = isDemo ? '/api/letterboxd/import-preview?demo=true' : '/api/letterboxd/import-preview';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ csv_content: pendingLetterboxdCsv }),
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (statusEl) statusEl.textContent = data.detail || 'Could not parse CSV.';
                    pendingLetterboxdCsv = '';
                    return;
                }
                const toImport = Number(data.to_import || 0);
                const dupes = Number(data.duplicates || 0);
                const excluded = Number(data.excluded_privacy || 0);
                if (statusEl) {
                    statusEl.textContent = `Parsed ${data.parsed || 0} row(s): ${toImport} new, ${dupes} duplicate(s), ${excluded} skipped (privacy).`;
                }
                if (confirmBtn) confirmBtn.disabled = toImport <= 0;
            } catch (_err) {
                if (statusEl) statusEl.textContent = 'Preview failed.';
                pendingLetterboxdCsv = '';
            }
        }

        async function confirmLetterboxdCsvImport(btn) {
            const statusEl = document.getElementById('letterboxd-import-status');
            if (!pendingLetterboxdCsv) return;
            if (btn) btn.disabled = true;
            if (statusEl) statusEl.textContent = 'Importing entries...';
            try {
                const url = isDemo ? '/api/letterboxd/import?demo=true' : '/api/letterboxd/import';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ csv_content: pendingLetterboxdCsv }),
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (statusEl) statusEl.textContent = data.detail || 'Import failed.';
                    if (btn) btn.disabled = false;
                    return;
                }
                pendingLetterboxdCsv = '';
                const fileInput = document.getElementById('letterboxd-import-file');
                if (fileInput) fileInput.value = '';
                if (statusEl) {
                    statusEl.textContent = `Imported ${data.imported || 0} entry/entries (${data.duplicates || 0} duplicate(s) skipped). Diary total: ${data.diary_count || 0}.`;
                }
            } catch (_err) {
                if (statusEl) statusEl.textContent = 'Import failed.';
                if (btn) btn.disabled = false;
            }
        }
});

// ---- settings.js ----
__registerModule('./settings.js', (__exports, __require, __export) => {
    __export(__exports, { startWebhookListen: () => startWebhookListen, dismissFirstRunWizard: () => dismissFirstRunWizard, enableWizardServer: () => enableWizardServer, getCurrentSettingsData: () => getCurrentSettingsData, setCurrentSettingsData: () => setCurrentSettingsData, addArrListSource: () => addArrListSource, closeReconcileSettingsModal: () => closeReconcileSettingsModal, closeSettingsModal: () => closeSettingsModal, confirmLetterboxdCsvImport: () => confirmLetterboxdCsvImport, copySettingsField: () => copySettingsField, copyTautulliTemplate: () => copyTautulliTemplate, deleteArrListSource: () => deleteArrListSource, deleteMatchOverride: () => deleteMatchOverride, fetchSettingsModalData: () => fetchSettingsModalData, filterHubTrackers: () => filterHubTrackers, filterSettingsTrackers: () => filterSettingsTrackers, loadArrListSources: () => loadArrListSources, loadMatchOverrides: () => loadMatchOverrides, openReconcileSettingsModal: () => openReconcileSettingsModal, openSettingsModal: () => openSettingsModal, previewFailureAlertPolicy: () => previewFailureAlertPolicy, previewLetterboxdImportFile: () => previewLetterboxdImportFile, previewNotificationRoute: () => previewNotificationRoute, refreshNotificationIncidents: () => refreshNotificationIncidents, registerServerWebhook: () => registerServerWebhook, resetExternalUrlOverride: () => resetExternalUrlOverride, resetFailureTrackerOverrides: () => resetFailureTrackerOverrides, resetNotificationIncident: () => resetNotificationIncident, resetSyncCollectionOverride: () => resetSyncCollectionOverride, updateFailureTrackerEffectiveLabels: () => updateFailureTrackerEffectiveLabels, saveAllSettingsFromModal: () => saveAllSettingsFromModal, saveAniListFromSettings: () => saveAniListFromSettings, saveMalFromSettings: () => saveMalFromSettings, saveReconcileSettings: () => saveReconcileSettings, saveSimklCredsAndStartPin: () => saveSimklCredsAndStartPin, sendNotificationRoutePreview: () => sendNotificationRoutePreview, switchReconSettingsTab: () => switchReconSettingsTab, switchSettingsServerSubTab: () => switchSettingsServerSubTab, switchSettingsTab: () => switchSettingsTab, testNotificationChannel: () => testNotificationChannel, testReconcileConnection: () => testReconcileConnection, testSettingsArrConnection: () => testSettingsArrConnection, testSettingsServerConnection: () => testSettingsServerConnection, toggleReconTokenVisibility: () => toggleReconTokenVisibility, toggleServerFromSettings: () => toggleServerFromSettings, toggleSyncCollectionFromSettings: () => toggleSyncCollectionFromSettings, toggleTrackerFromSettings: () => toggleTrackerFromSettings, triggerKeepSafeSyncNow: () => triggerKeepSafeSyncNow, triggerUpcomingDropCheck: () => triggerUpcomingDropCheck, triggerWeeklyDigestNow: () => triggerWeeklyDigestNow });
    const { openAccountModal } = __require('./accounts.js');
    const { apiFetch, apiJson, escapeHtml, isAdmin, isDemo, isMember } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeModal, hideStatusBanner, openModal, registerModal } = __require('./ui.js');
    const renderCardVisibilityPickers = (...__args) => __omniExports['./webhook_tests.js'].renderCardVisibilityPickers(...__args);
    const renderThemePickers = (...__args) => __omniExports['./webhook_tests.js'].renderThemePickers(...__args);
    const updateAppearanceControls = (...__args) => __omniExports['./webhook_tests.js'].updateAppearanceControls(...__args);
    const updateDensityUI = (...__args) => __omniExports['./webhook_tests.js'].updateDensityUI(...__args);
    const { FAILURE_ALERT_CATEGORIES, FAILURE_ALERT_DEFAULTS, FAILURE_TRACKERS, previewFailureAlertPolicy, previewNotificationRoute, refreshNotificationIncidents, resetFailureTrackerOverrides, resetNotificationIncident, sendNotificationRoutePreview, testNotificationChannel, triggerUpcomingDropCheck, triggerWeeklyDigestNow, updateFailureTrackerEffectiveLabels } = __require('./settings_notifications.js');
    const { closeReconcileSettingsModal, openReconcileSettingsModal, saveReconcileSettings, switchReconSettingsTab, testReconcileConnection, toggleReconTokenVisibility } = __require('./settings_reconcile.js');
    const { addArrListSource, copyTautulliTemplate, deleteArrListSource, deleteMatchOverride, loadArrListSources, loadMatchOverrides, triggerKeepSafeSyncNow } = __require('./settings_rules.js');
    const { confirmLetterboxdCsvImport, filterHubTrackers, filterSettingsTrackers, getSyncCollectionRequestSeq, previewLetterboxdImportFile, renderSyncCollectionControl, resetSyncCollectionOverride, saveAniListFromSettings, saveMalFromSettings, saveSimklCredsAndStartPin, toggleSyncCollectionFromSettings, toggleTrackerFromSettings } = __require('./settings_trackers.js');


        let listenController;

        function formatWebhookListenAttempt(attempt) {
            const name = { plex: 'Plex', jellyfin: 'Jellyfin', emby: 'Emby', tautulli: 'Tautulli' }[attempt.source];
            const received = `${name} webhook at ${attempt.endpoint} (HTTP ${attempt.http_status})`;
            const outcome = {
                received: 'received',
                auth_rejected: 'rejected. Check the webhook secret.',
                disabled: 'ignored. The listener is disabled.',
                payload_too_large: 'rejected. The payload exceeds the 1 MiB limit.',
                error: 'could not be processed.',
            }[attempt.outcome] || 'could not be processed.';
            return `${received} ${outcome}`;
        }

        async function startWebhookListen() {
            const button = document.getElementById('webhook-listen-button');
            const result = document.getElementById('webhook-listen-result');
            if (isDemo) {
                result.textContent = 'Listen Mode is available on a configured instance.';
                return;
            }
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            const controller = new AbortController();
            listenController = controller;
            const options = { signal: controller.signal, cache: 'no-store' };
            button.disabled = true;
            result.textContent = 'Waiting for an incoming webhook (60 seconds)…';
            const timer = setTimeout(() => controller.abort('timeout'), 60000);
            let baselineCursor = null;
            const onStreamAttempt = (event) => {
                const detail = event?.detail;
                if (!detail || !detail.attempt || baselineCursor === null) return;
                if (typeof detail.cursor === 'number' && detail.cursor <= baselineCursor) return;
                result.textContent = formatWebhookListenAttempt(detail.attempt);
                controller.abort('stream_hit');
            };
            window.addEventListener('omniscrobble:webhook-listen', onStreamAttempt);
            try {
                const { cursor } = await apiJson('/api/debug/listen-status', options);
                baselineCursor = cursor;
                while (!controller.signal.aborted) {
                    const { attempt } = await apiJson(`/api/debug/listen-status?after=${cursor}`, options);
                    if (attempt) {
                        result.textContent = formatWebhookListenAttempt(attempt);
                        return;
                    }
                    await new Promise((resolve) => {
                        const waitTimer = setTimeout(resolve, 1000);
                        controller.signal.addEventListener('abort', () => {
                            clearTimeout(waitTimer);
                            resolve();
                        }, { once: true });
                    });
                }
            } catch (error) {
                if (!controller.signal.aborted) result.textContent = error.message;
            } finally {
                window.removeEventListener('omniscrobble:webhook-listen', onStreamAttempt);
                clearTimeout(timer);
                if (listenController === controller) {
                    if (controller.signal.reason === 'timeout') result.textContent = 'No webhook arrived in 60 seconds.';
                    button.disabled = false;
                    listenController = null;
                }
            }
        }

        registerModal('settings-modal', {
            onClose: () => {
                listenController?.abort();
                document.getElementById('webhook-listen-result').textContent = '';
                const statusMsg = document.getElementById('settings-modal-status-msg');
                if (statusMsg) statusMsg.textContent = '';
                const syncColStatus = document.getElementById('settings-sync-collection-status');
                if (syncColStatus) syncColStatus.textContent = '';
            },
        });
        registerModal('reconcile-settings-modal', {
            onClose: () => {
                hideStatusBanner('recon-settings-msg');
                ['plex', 'jellyfin', 'emby'].forEach(s => {
                    const testStatus = document.getElementById(`recon-test-status-${s}`);
                    if (testStatus) testStatus.innerText = '';
                });
            },
        });

        async function copySettingsField(fieldId, button) {
            const field = document.getElementById(fieldId);
            if (!field?.value) return;
            try {
                await navigator.clipboard.writeText(field.value);
                const original = button.textContent;
                button.textContent = 'Copied';
                window.setTimeout(() => { button.textContent = original; }, 1400);
            } catch (_error) {
                const status = document.getElementById('settings-modal-status-msg');
                if (status) status.textContent = 'Clipboard access was unavailable. Select and copy the client ID manually.';
            }
        }
        // -------------------------------------------------------------
        let currentSettingsData = null;
        let externalUrlEnvironmentValue = '';
        let activeSettingsServerSubTab = 'plex';
        function openSettingsModal(tab = 'servers', section = null) {
            if (isMember) { openAccountModal(); return; }
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            openModal('settings-modal');
            switchSettingsTab(tab || 'servers');
            if (section) {
                setTimeout(() => {
                    const el = document.getElementById(`settings-section-${section}`);
                    if (el) {
                        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
                        const origBorder = el.style.borderColor;
                        el.style.borderColor = 'var(--accent-color)';
                        setTimeout(() => { el.style.borderColor = origBorder || 'var(--border-color)'; }, 2000);
                    }
                }, 100);
            }
            fetchSettingsModalData();
        }

        function closeSettingsModal() {
            closeModal('settings-modal');
        }

        function switchSettingsTab(tabName) {
            const tabs = ['general', 'servers', 'trackers', 'automation', 'notifications', 'rules', 'appearance'];
            if (tabName === 'appearance') {
                renderThemePickers();
                if (typeof updateDensityUI === 'function') updateDensityUI();
                if (typeof renderCardVisibilityPickers === 'function') renderCardVisibilityPickers();
                if (typeof updateAppearanceControls === 'function') updateAppearanceControls();
            }
            if (tabName === 'rules' && (isAdmin || isDemo)) {
                loadMatchOverrides();
            }
            tabs.forEach(t => {
                const btn = document.getElementById(`settings-tab-btn-${t}`);
                const panel = document.getElementById(`settings-panel-${t}`);
                if (btn) {
                    btn.setAttribute('aria-selected', String(t === tabName));
                }
                if (panel) {
                    panel.style.display = (t === tabName) ? 'flex' : 'none';
                }
            });
        }

        function switchSettingsServerSubTab(srv) {
            activeSettingsServerSubTab = srv;
            const servers = ['plex', 'jellyfin', 'emby'];
            servers.forEach(s => {
                const btn = document.getElementById(`settings-srv-tab-${s}`);
                const form = document.getElementById(`settings-srv-form-${s}`);
                if (btn) {
                    if (s === srv) {
                        btn.style.background = 'var(--accent-color)';
                        btn.style.color = 'var(--accent-text)';
                        btn.style.fontWeight = '600';
                        btn.style.border = 'none';
                    } else {
                        btn.style.background = 'var(--bg-surface)';
                        btn.style.color = 'var(--text-heading)';
                        btn.style.fontWeight = 'normal';
                        btn.style.border = '1px solid var(--border-color)';
                    }
                }
                if (form) {
                    form.style.display = (s === srv) ? 'flex' : 'none';
                }
            });
        }

        function getCurrentSettingsData() {
            return currentSettingsData;
        }

        function setCurrentSettingsData(value) {
            currentSettingsData = value;
        }

        async function fetchSettingsModalData() {
            const url = isDemo ? '/api/settings?demo=true' : '/api/settings';
            const loadSeq = getSyncCollectionRequestSeq();
            try {
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to load settings');
                const raw = await res.json();
                const data = raw.settings || raw;
                currentSettingsData = data;

                if (loadSeq === getSyncCollectionRequestSeq()) {
                    const fallbackSync = data.sync_collection !== undefined ? Boolean(data.sync_collection) : true;
                    renderSyncCollectionControl(
                        data.sync_collection_info || {
                            override: null,
                            environment: fallbackSync,
                            effective: fallbackSync,
                            source: 'environment',
                        }
                    );
                    const syncCollectionStatus = document.getElementById('settings-sync-collection-status');
                    if (syncCollectionStatus) syncCollectionStatus.textContent = '';
                }

                const external = data.external_url_info || {};
                externalUrlEnvironmentValue = external.environment || '';
                const externalInput = document.getElementById('settings-external-url');
                if (externalInput) externalInput.value = external.override || '';
                updateExternalUrlPreview();

                const backupSchedule = data.backup_schedule || {};
                const backupSchedEnabled = document.getElementById('settings-backup-schedule-enabled');
                const backupSchedInterval = document.getElementById('settings-backup-schedule-interval');
                const backupRetentionInput = document.getElementById('settings-backup-retention-count');
                const backupSchedStatus = document.getElementById('settings-backup-schedule-status');
                const intervalHours = backupSchedule.interval_hours || 24;
                if (backupSchedEnabled) backupSchedEnabled.checked = Boolean(backupSchedule.enabled);
                if (backupRetentionInput) backupRetentionInput.value = String(data.backup_retention_count || 5);
                const maxHistoryInput = document.getElementById('settings-max-event-history');
                if (maxHistoryInput) maxHistoryInput.value = String(data.max_event_history || 100);
                const animeAutoCheck = document.getElementById('settings-anime-auto-detect');
                if (animeAutoCheck) animeAutoCheck.checked = data.anime_auto_detect !== false;
                const bgCloudIntervalInput = document.getElementById('settings-bg-cloud-sync-interval');
                if (bgCloudIntervalInput) {
                    bgCloudIntervalInput.value = String(
                        data.background_cloud_sync_interval_hours !== undefined ? data.background_cloud_sync_interval_hours : 24
                    );
                }
                if (backupSchedInterval) {
                    Array.from(backupSchedInterval.querySelectorAll('option[data-custom="true"]')).forEach(opt => opt.remove());
                    const targetVal = String(intervalHours);
                    if (!Array.from(backupSchedInterval.options).some(opt => opt.value === targetVal)) {
                        const customOption = document.createElement('option');
                        customOption.value = targetVal;
                        customOption.textContent = `Every ${targetVal}h (custom)`;
                        customOption.dataset.custom = 'true';
                        backupSchedInterval.appendChild(customOption);
                    }
                    backupSchedInterval.value = targetVal;
                }
                if (backupSchedStatus) {
                    backupSchedStatus.textContent = backupSchedule.enabled
                        ? `Enabled (every ${intervalHours}h).`
                        : 'Disabled (opt-in).';
                }
                if (typeof window.loadBackupSnapshotStatus === 'function') {
                    window.loadBackupSnapshotStatus();
                }

                const sessionPolling = data.session_polling || {};
                const pollingEnabled = document.getElementById('settings-session-polling-enabled');
                const pollingInterval = document.getElementById('settings-session-polling-interval');
                const pollingServers = sessionPolling.servers || {};
                const pollingStatus = document.getElementById('settings-session-polling-status');
                const intervalSeconds = sessionPolling.interval_seconds || 20;
                if (pollingEnabled) pollingEnabled.checked = Boolean(sessionPolling.enabled);
                if (pollingInterval) pollingInterval.value = String(intervalSeconds);
                ['plex', 'jellyfin', 'emby'].forEach(srv => {
                    const cb = document.getElementById(`settings-session-polling-${srv}`);
                    if (cb) cb.checked = pollingServers[srv] !== undefined ? Boolean(pollingServers[srv]) : true;
                });
                if (pollingStatus) {
                    pollingStatus.textContent = sessionPolling.enabled
                        ? `Enabled (every ${intervalSeconds}s).`
                        : 'Disabled (opt-in).';
                }

                // 1. Server Ingestion Listeners
                const servers = data.servers || {};
                ['plex', 'jellyfin', 'emby', 'tautulli'].forEach(srv => {
                    const isEnabled = Boolean(servers[srv]);
                    const statusEl = document.getElementById(`settings-listener-status-${srv}`);
                    const btnEl = document.getElementById(`settings-toggle-btn-${srv}`);
                    if (statusEl) {
                        statusEl.textContent = isEnabled ? '● Active' : '● Inactive';
                        statusEl.style.color = isEnabled ? 'var(--status-playing)' : 'var(--text-muted)';
                    }
                    if (btnEl) {
                        btnEl.textContent = isEnabled ? 'Pause' : 'Resume';
                        btnEl.style.background = isEnabled ? 'var(--bg-surface)' : 'var(--status-success-bg)';
                        btnEl.style.color = isEnabled ? 'var(--text-heading)' : 'var(--status-success-text)';
                        btnEl.style.borderColor = isEnabled ? 'var(--border-color)' : 'var(--status-playing)';
                    }
                });

                // 2. Server Direct Connection Profiles (Reconciliation)
                const recon = data.reconciliation || {};
                const plexUrlInput = document.getElementById('settings-plex-url');
                const plexTokenInput = document.getElementById('settings-plex-token');
                const plexBadge = document.getElementById('settings-plex-token-badge');
                if (plexUrlInput) plexUrlInput.value = recon.plex_url || '';
                if (plexTokenInput) plexTokenInput.value = recon.masked_plex_token || '';
                if (plexBadge) {
                    const isSet = Boolean(recon.has_plex_token || recon.is_plex_token_set);
                    plexBadge.textContent = isSet ? '✓ Configured' : 'Not Configured';
                    plexBadge.style.color = isSet ? 'var(--status-playing)' : 'var(--text-muted)';
                }

                const jfUrlInput = document.getElementById('settings-jellyfin-url');
                const jfTokenInput = document.getElementById('settings-jellyfin-token');
                const jfUserInput = document.getElementById('settings-jellyfin-user-id');
                if (jfUrlInput) jfUrlInput.value = recon.jellyfin_url || '';
                if (jfTokenInput) jfTokenInput.value = recon.masked_jellyfin_token || '';
                if (jfUserInput) jfUserInput.value = recon.jellyfin_user_id || '';

                const embyUrlInput = document.getElementById('settings-emby-url');
                const embyTokenInput = document.getElementById('settings-emby-token');
                const embyUserInput = document.getElementById('settings-emby-user-id');
                if (embyUrlInput) embyUrlInput.value = recon.emby_url || '';
                if (embyTokenInput) embyTokenInput.value = recon.masked_emby_token || '';
                if (embyUserInput) embyUserInput.value = recon.emby_user_id || '';

                // 3. Trackers & Scrobblers
                const credentials = data.credentials || {};
                const trackerInputs = {
                    trakt: { 'client-id': 'client_id', 'client-secret': 'masked_client_secret' },
                    simkl: { 'client-id': 'client_id', 'client-secret': 'masked_client_secret' },
                    tmdb: { 'api-key': 'masked_api_key', 'session-id': 'masked_session_id', 'access-token': 'masked_access_token' },
                    anilist: { token: 'masked_access_token' },
                    mal: { 'client-id': 'client_id', 'client-secret': 'masked_client_secret', token: 'masked_access_token' },
                    letterboxd: { username: 'username' },
                };
                const trackerLabels = { active: 'Active', paused: 'Paused', unconfigured: 'Unconfigured' };
                const trackerColors = { active: 'var(--status-playing)', paused: 'var(--status-paused)', unconfigured: 'var(--text-muted)' };
                Object.entries(trackerInputs).forEach(([tracker, fields]) => {
                    const trackerCredentials = credentials[tracker] || {};
                    Object.entries(fields).forEach(([suffix, field]) => {
                        const input = document.getElementById(`settings-${tracker}-${suffix}`);
                        if (input) input.value = trackerCredentials[field] || '';
                    });
                    const state = data.tracker_states?.[tracker] || 'unconfigured';
                    const status = document.getElementById(`settings-trk-status-${tracker}`);
                    if (status) {
                        status.textContent = `● ${trackerLabels[state]}`;
                        status.style.color = trackerColors[state];
                    }
                    const button = document.getElementById(`settings-trk-toggle-btn-${tracker}`);
                    if (button) {
                        button.textContent = state === 'active' ? 'Pause' : state === 'paused' ? 'Resume' : 'Configure';
                        button.style.color = state === 'paused' ? 'var(--status-success-text)' : 'var(--text-heading)';
                    }
                });
                const localDiary = document.getElementById('settings-letterboxd-local-diary');
                if (localDiary) localDiary.checked = Boolean(data.letterboxd_local_diary);

                // 4. Automation & Arrs
                const reconTypeSelect = document.getElementById('settings-recon-server-type');
                const reconIntSelect = document.getElementById('settings-recon-interval');
                const reconRatingsCheck = document.getElementById('settings-recon-ratings-check');
                const reconStartupCheck = document.getElementById('settings-recon-startup-check');
                if (reconTypeSelect && recon.server_type) reconTypeSelect.value = recon.server_type;
                if (reconIntSelect && recon.interval_minutes !== undefined) reconIntSelect.value = String(recon.interval_minutes);
                if (reconRatingsCheck) reconRatingsCheck.checked = Boolean(recon.sync_ratings);
                if (reconStartupCheck) reconStartupCheck.checked = Boolean(recon.sync_on_startup);
                const mirrorCheck = document.getElementById('settings-multi-server-mirroring-check');
                if (mirrorCheck) mirrorCheck.checked = Boolean(data.multi_server_mirroring);

                const arr = data.arr || {};
                const sonarrUrlInput = document.getElementById('settings-arr-sonarr-url');
                const sonarrKeyInput = document.getElementById('settings-arr-sonarr-key');
                const radarrUrlInput = document.getElementById('settings-arr-radarr-url');
                const radarrKeyInput = document.getElementById('settings-arr-radarr-key');
                const overseerrUrlInput = document.getElementById('settings-arr-overseerr-url');
                const overseerrKeyInput = document.getElementById('settings-arr-overseerr-key');
                const overseerrEnabledCheck = document.getElementById('settings-arr-overseerr-enabled');
                const arrAutoAddCheck = document.getElementById('settings-arr-auto-add');
                const arrSearchAddCheck = document.getElementById('settings-arr-search-add');
                const arrWlRemoveFinishCheck = document.getElementById('settings-arr-wl-auto-remove-finish');
                const arrWlRemoveDeleteCheck = document.getElementById('settings-arr-wl-auto-remove-arr-delete');
                if (sonarrUrlInput) sonarrUrlInput.value = arr.sonarr_url || '';
                if (sonarrKeyInput) sonarrKeyInput.value = arr.masked_sonarr_key || '';
                if (radarrUrlInput) radarrUrlInput.value = arr.radarr_url || '';
                if (radarrKeyInput) radarrKeyInput.value = arr.masked_radarr_key || '';
                if (overseerrUrlInput) overseerrUrlInput.value = arr.overseerr_url || '';
                if (overseerrKeyInput) overseerrKeyInput.value = arr.masked_overseerr_key || '';
                if (overseerrEnabledCheck) overseerrEnabledCheck.checked = Boolean(arr.overseerr_enabled);
                if (arrAutoAddCheck) arrAutoAddCheck.checked = Boolean(arr.auto_add_watchlist || arr.auto_add_from_watchlist);
                if (arrSearchAddCheck) arrSearchAddCheck.checked = Boolean(arr.search_on_add);
                if (arrWlRemoveFinishCheck) arrWlRemoveFinishCheck.checked = Boolean(arr.watch_lists_auto_remove_on_finish);
                if (arrWlRemoveDeleteCheck) arrWlRemoveDeleteCheck.checked = Boolean(arr.watch_lists_auto_remove_on_arr_delete);
                const arrWlIntervalInput = document.getElementById('settings-arr-watchlist-interval');
                if (arrWlIntervalInput) arrWlIntervalInput.value = String(arr.watchlist_interval_seconds !== undefined ? arr.watchlist_interval_seconds : 0);
                loadSettingsArrOptions(arr);
                loadArrListSources();

                // 5. Notifications
                const notifs = data.notifications || {};
                const expiryWindow = document.getElementById('settings-token-expiry-warning-hours');
                if (expiryWindow) expiryWindow.value = String(notifs.token_expiry_warning_hours || 24);
                const scrobbleCheck = document.getElementById('settings-notif-scrobble-check');
                const rateCheck = document.getElementById('settings-notif-rate-check');
                const colCheck = document.getElementById('settings-notif-collection-check');
                const failCheck = document.getElementById('settings-notif-failure-check');
                const queueStalledCheck = document.getElementById('settings-notif-queue-stalled-check');
                const tokenExpiryCheck = document.getElementById('settings-notif-token-expiry-check');
                const upcomingDropsCheck = document.getElementById('settings-notif-upcoming-drops-check');
                if (scrobbleCheck && notifs.notify_on_scrobble !== undefined) scrobbleCheck.checked = Boolean(notifs.notify_on_scrobble);
                if (rateCheck && notifs.notify_on_rate !== undefined) rateCheck.checked = Boolean(notifs.notify_on_rate);
                if (colCheck && notifs.notify_on_collection !== undefined) colCheck.checked = Boolean(notifs.notify_on_collection);
                if (failCheck && notifs.notify_on_failure !== undefined) failCheck.checked = Boolean(notifs.notify_on_failure);
                if (queueStalledCheck) {
                    queueStalledCheck.checked = notifs.notify_on_queue_stalled !== undefined
                        ? Boolean(notifs.notify_on_queue_stalled)
                        : true;
                }
                if (tokenExpiryCheck) {
                    tokenExpiryCheck.checked = notifs.notify_on_token_expiry !== undefined
                        ? Boolean(notifs.notify_on_token_expiry)
                        : true;
                }
                if (upcomingDropsCheck) {
                    upcomingDropsCheck.checked = notifs.notify_on_upcoming_drops !== undefined
                        ? Boolean(notifs.notify_on_upcoming_drops)
                        : false;
                }
                const queueStalledMin = document.getElementById('settings-queue-stalled-minutes');
                const queueSafetyTime = document.getElementById('settings-queue-safety-time');
                const queueSafetyTz = document.getElementById('settings-queue-safety-timezone');
                if (queueStalledMin) queueStalledMin.value = String(notifs.queue_stalled_pending_minutes || 120);
                if (queueSafetyTime) queueSafetyTime.value = String(notifs.queue_safety_check_time || '');
                if (queueSafetyTz) queueSafetyTz.value = String(notifs.queue_safety_check_timezone || 'UTC');
                const keepSafe = data.keep_safe || {};
                const primaryTrackerEl = document.getElementById('settings-primary-tracker');
                if (primaryTrackerEl) primaryTrackerEl.value = String(data.primary_tracker || 'auto');
                const hygiene = data.post_watch_hygiene || {};
                const hRadarrUnmon = document.getElementById('settings-hygiene-unmonitor-radarr');
                const hSonarrUnmon = document.getElementById('settings-hygiene-unmonitor-sonarr-ended');
                const hRadarrTag = document.getElementById('settings-hygiene-radarr-tag');
                const hSonarrTag = document.getElementById('settings-hygiene-sonarr-tag');
                if (hRadarrUnmon) hRadarrUnmon.checked = Boolean(hygiene.unmonitor_radarr_on_watch);
                if (hSonarrUnmon) hSonarrUnmon.checked = Boolean(hygiene.unmonitor_sonarr_ended_on_watch);
                if (hRadarrTag) hRadarrTag.value = String(hygiene.radarr_watched_tag || '');
                if (hSonarrTag) hSonarrTag.value = String(hygiene.sonarr_watched_tag || '');
                const ksEnabled = document.getElementById('settings-keep-safe-enabled');
                const ksLabel = document.getElementById('settings-keep-safe-label');
                const ksSource = document.getElementById('settings-keep-safe-source-type');
                const ksSlug = document.getElementById('settings-keep-safe-list-slug');
                const ksOwner = document.getElementById('settings-keep-safe-list-username');
                const ksMdb = document.getElementById('settings-keep-safe-mdblist-url');
                const ksTime = document.getElementById('settings-keep-safe-sync-time');
                const ksTz = document.getElementById('settings-keep-safe-sync-timezone');
                if (ksEnabled) ksEnabled.checked = Boolean(keepSafe.enabled);
                if (ksLabel) ksLabel.value = String(keepSafe.label || 'keep');
                if (ksSource) ksSource.value = String(keepSafe.source_type || '');
                if (ksSlug) ksSlug.value = String(keepSafe.list_slug || '');
                if (ksOwner) ksOwner.value = String(keepSafe.list_username || '');
                if (ksMdb) ksMdb.value = String(keepSafe.mdblist_url || '');
                if (ksTime) ksTime.value = String(keepSafe.sync_time || '02:45');
                if (ksTz) ksTz.value = String(keepSafe.sync_timezone || 'UTC');
                const failureAlerts = notifs.failure_alerts || {};
                const faCategories = failureAlerts.categories || {};
                for (const cat of FAILURE_ALERT_CATEGORIES) {
                    const el = document.getElementById(`settings-fa-cat-${cat}`);
                    if (el) el.value = faCategories[cat] || FAILURE_ALERT_DEFAULTS[cat];
                }
                const faTransient = document.getElementById('settings-fa-transient-retry');
                const faReminder = document.getElementById('settings-fa-incident-reminder');
                const faRecovery = document.getElementById('settings-fa-incident-recovery');
                if (faTransient) faTransient.checked = Boolean(failureAlerts.transient_retry_alerts);
                if (faReminder) faReminder.checked = Boolean(failureAlerts.incident_reminder_24h);
                if (faRecovery) faRecovery.checked = Boolean(failureAlerts.incident_recovery_alerts);
                const faOverrides = failureAlerts.tracker_overrides || {};
                for (const tracker of FAILURE_TRACKERS) {
                    const el = document.getElementById(`settings-fa-trk-${tracker}`);
                    if (el) el.value = faOverrides[tracker] || 'inherit';
                }
                if (failCheck && !failCheck.dataset.faListenerBound) {
                    failCheck.addEventListener('change', updateFailureTrackerEffectiveLabels);
                    failCheck.dataset.faListenerBound = 'true';
                }
                updateFailureTrackerEffectiveLabels();
                const notificationRoutes = notifs.notification_routes || {};
                const notificationProfiles = data.notification_profiles || [];
                const routeContainer = document.getElementById('settings-notification-routes');
                if (routeContainer && !routeContainer.dataset.rendered) {
                    const routeEvents = [
                        ['scrobble', 'Scrobbles', true], ['rate', 'Ratings', true], ['collection', 'Collection', true],
                        ['arr_add', 'Acquisitions', true], ['playback_start', 'Playback started', true],
                        ['queue_recovery', 'Queue recovery', true], ['token_expiry', 'Token expiry', false],
                        ['digest', 'Weekly digest', false], ['failure', 'Sync failures', true]
                    ];
                    const channels = ['discord', 'telegram', 'ntfy', 'pushover', 'gotify', 'matrix'];
                    const channelOptions = channels.map(channel => `<option value="${channel}">${channel[0].toUpperCase()}${channel.slice(1)}</option>`).join('');
                    routeContainer.innerHTML = routeEvents.map(([event, label, hasProfiles]) => `
                        <section class="notification-route-card" aria-label="${label} notification route">
                            <h4>${label}</h4>
                            <label for="settings-notif-route-${event}-destinations">Channels</label>
                            <select id="settings-notif-route-${event}-destinations" class="notification-route-destinations" multiple size="3" aria-label="${label} notification channels">${channelOptions}</select>
                            <label for="settings-notif-route-${event}-severity">Severity</label>
                            <select id="settings-notif-route-${event}-severity" aria-label="${label} notification severity"><option value="low">Low</option><option value="normal">Normal</option><option value="high">High</option><option value="critical">Critical</option></select>
                            ${hasProfiles ? `<label for="settings-notif-route-${event}-profiles">Profiles <span>(empty means all)</span></label><select id="settings-notif-route-${event}-profiles" class="notification-route-profiles" multiple size="2" aria-label="${label} profile subscriptions"></select>` : ''}
                            <div class="notification-route-actions"><button type="button" class="btn-sm" onclick="previewNotificationRoute('${event}')">Preview route</button><button type="button" class="btn-sm" onclick="sendNotificationRoutePreview('${event}')">Send sample</button></div>
                            <span id="settings-notif-route-${event}-preview" class="notification-route-feedback" aria-live="polite"></span><span id="settings-notif-route-${event}-delivery" class="notification-route-feedback" aria-live="polite"></span>
                        </section>`).join('');
                    routeContainer.dataset.rendered = 'true';
                }
                for (const event of ['scrobble', 'rate', 'collection', 'arr_add', 'playback_start', 'queue_recovery', 'token_expiry', 'digest', 'failure']) {
                    const destinations = document.getElementById(`settings-notif-route-${event}-destinations`);
                    const severity = document.getElementById(`settings-notif-route-${event}-severity`);
                    const profiles = document.getElementById(`settings-notif-route-${event}-profiles`);
                    const route = notificationRoutes[event] || {};
                    if (destinations) Array.from(destinations.options).forEach(option => { option.selected = (route.destinations || ['discord', 'telegram', 'ntfy', 'pushover', 'gotify', 'matrix']).includes(option.value); });
                    if (severity) severity.value = route.severity || 'normal';
                    if (profiles) {
                        profiles.replaceChildren(...notificationProfiles.map(name => {
                            const option = document.createElement('option');
                            option.value = name;
                            option.textContent = name;
                            option.selected = (route.profiles || []).includes(name);
                            return option;
                        }));
                    }
                }

                const dcUrl = document.getElementById('settings-notif-discord-url');
                const dcBadge = document.getElementById('settings-notif-discord-badge');
                if (dcUrl) dcUrl.value = notifs.discord_webhook_url || '';
                if (dcBadge) {
                    const hasDc = Boolean(notifs.discord_webhook_url);
                    dcBadge.textContent = hasDc ? '✓ Configured' : 'Not Configured';
                    dcBadge.style.color = hasDc ? 'var(--status-playing)' : 'var(--text-muted)';
                }

                const teleToken = document.getElementById('settings-notif-telegram-token');
                const teleChat = document.getElementById('settings-notif-telegram-chat');
                const teleBadge = document.getElementById('settings-notif-telegram-badge');
                if (teleToken) teleToken.value = notifs.telegram_bot_token || '';
                if (teleChat) teleChat.value = notifs.telegram_chat_id || '';
                if (teleBadge) {
                    const hasTele = Boolean(notifs.telegram_bot_token && notifs.telegram_chat_id);
                    teleBadge.textContent = hasTele ? '✓ Configured' : 'Not Configured';
                    teleBadge.style.color = hasTele ? 'var(--status-playing)' : 'var(--text-muted)';
                }

                const ntfyUrl = document.getElementById('settings-notif-ntfy-url');
                const ntfyAuth = document.getElementById('settings-notif-ntfy-auth');
                const ntfyBadge = document.getElementById('settings-notif-ntfy-badge');
                if (ntfyUrl) ntfyUrl.value = notifs.ntfy_url || '';
                if (ntfyAuth) ntfyAuth.value = notifs.ntfy_auth_token || '';
                if (ntfyBadge) {
                    const hasNtfy = Boolean(notifs.ntfy_url);
                    ntfyBadge.textContent = hasNtfy ? '✓ Configured' : 'Not Configured';
                    ntfyBadge.style.color = hasNtfy ? 'var(--status-playing)' : 'var(--text-muted)';
                }

                const pushUser = document.getElementById('settings-notif-pushover-user');
                const pushToken = document.getElementById('settings-notif-pushover-token');
                const pushBadge = document.getElementById('settings-notif-pushover-badge');
                if (pushUser) pushUser.value = notifs.pushover_user_key || '';
                if (pushToken) pushToken.value = notifs.pushover_api_token || '';
                if (pushBadge) {
                    const hasPush = Boolean(notifs.pushover_user_key && notifs.pushover_api_token);
                    pushBadge.textContent = hasPush ? '✓ Configured' : 'Not Configured';
                    pushBadge.style.color = hasPush ? 'var(--status-playing)' : 'var(--text-muted)';
                }

                const gotifyUrl = document.getElementById('settings-notif-gotify-url');
                const gotifyToken = document.getElementById('settings-notif-gotify-token');
                const gotifyBadge = document.getElementById('settings-notif-gotify-badge');
                if (gotifyUrl) gotifyUrl.value = notifs.gotify_url || '';
                if (gotifyToken) gotifyToken.value = notifs.masked_gotify_token || notifs.gotify_token || '';
                if (gotifyBadge) {
                    const hasGotify = Boolean(notifs.gotify_url && (notifs.gotify_token || notifs.masked_gotify_token));
                    gotifyBadge.textContent = hasGotify ? '✓ Configured' : 'Not Configured';
                    gotifyBadge.style.color = hasGotify ? 'var(--status-playing)' : 'var(--text-muted)';
                }

                const matrixUrl = document.getElementById('settings-notif-matrix-url');
                const matrixRoom = document.getElementById('settings-notif-matrix-room');
                const matrixToken = document.getElementById('settings-notif-matrix-token');
                const matrixBadge = document.getElementById('settings-notif-matrix-badge');
                if (matrixUrl) matrixUrl.value = notifs.matrix_homeserver_url || '';
                if (matrixRoom) matrixRoom.value = notifs.matrix_room_id || '';
                if (matrixToken) matrixToken.value = notifs.masked_matrix_token || notifs.matrix_access_token || '';
                if (matrixBadge) {
                    const hasMatrix = Boolean(notifs.matrix_homeserver_url && notifs.matrix_room_id);
                    matrixBadge.textContent = hasMatrix ? '✓ Configured' : 'Not Configured';
                    matrixBadge.style.color = hasMatrix ? 'var(--status-playing)' : 'var(--text-muted)';
                }

                const digestEnabledCheck = document.getElementById('settings-digest-enabled');
                const digestDaySelect = document.getElementById('settings-digest-day');
                const digestHourInput = document.getElementById('settings-digest-hour');
                if (digestEnabledCheck) digestEnabledCheck.checked = Boolean(notifs.weekly_digest_enabled);
                if (digestDaySelect && notifs.weekly_digest_day) digestDaySelect.value = String(notifs.weekly_digest_day).toLowerCase();
                if (digestHourInput && notifs.weekly_digest_hour !== undefined) digestHourInput.value = notifs.weekly_digest_hour;

                // 5. Rules & Filters
                const rules = data.rules || {};
                const epThresh = document.getElementById('settings-rules-threshold');
                const epThreshVal = document.getElementById('settings-rules-threshold-val');
                if (epThresh) {
                    epThresh.value = rules.scrobble_threshold !== undefined ? rules.scrobble_threshold : 80;
                    if (epThreshVal) epThreshVal.textContent = epThresh.value + '%';
                }
                const movThresh = document.getElementById('settings-rules-movie-threshold');
                const movThreshVal = document.getElementById('settings-rules-movie-threshold-val');
                if (movThresh) {
                    movThresh.value = rules.movie_scrobble_threshold !== undefined ? rules.movie_scrobble_threshold : 90;
                    if (movThreshVal) movThreshVal.textContent = movThresh.value + '%';
                }
                const minDurInput = document.getElementById('settings-rules-min-duration');
                if (minDurInput) minDurInput.value = rules.min_duration_seconds !== undefined ? rules.min_duration_seconds : 300;
                const applyEpsCheck = document.getElementById('settings-rules-apply-episodes');
                if (applyEpsCheck) applyEpsCheck.checked = Boolean(rules.apply_min_duration_to_episodes);
                const scrobbleModeSelect = document.getElementById('settings-rules-scrobble-mode');
                if (scrobbleModeSelect) scrobbleModeSelect.value = rules.scrobble_mode === 'watched_only' ? 'watched_only' : 'scrobble';
                const allowedUsersInput = document.getElementById('settings-rules-allowed-users');
                if (allowedUsersInput) allowedUsersInput.value = (rules.allowed_users || []).join(', ');
                const allowedLibsInput = document.getElementById('settings-rules-allowed-libraries');
                if (allowedLibsInput) allowedLibsInput.value = (rules.allowed_libraries || []).join(', ');
                const ignoreLibsInput = document.getElementById('settings-rules-ignore-libraries');
                if (ignoreLibsInput) ignoreLibsInput.value = (rules.ignore_libraries || []).join(', ');
                const ignorePathsInput = document.getElementById('settings-rules-ignore-paths');
                if (ignorePathsInput) ignorePathsInput.value = (rules.ignore_path_patterns || []).join('\n');

            } catch (err) {
                console.error('Error fetching settings modal data:', err);
            }
        }

        async function saveAllSettingsFromModal() {
            const saveBtn = document.getElementById('settings-save-all-btn');
            const statusMsg = document.getElementById('settings-modal-status-msg');

            if (saveBtn) {
                saveBtn.disabled = true;
                saveBtn.innerText = 'Saving...';
            }
            if (statusMsg) {
                statusMsg.style.color = 'var(--status-finished)';
                statusMsg.innerText = 'Persisting settings...';
            }

            try {
                const payload = {
                    external_url: document.getElementById('settings-external-url')?.value.trim() || '',
                    backup_schedule: {
                        enabled: Boolean(document.getElementById('settings-backup-schedule-enabled')?.checked),
                        interval_hours: parseInt(document.getElementById('settings-backup-schedule-interval')?.value, 10) || 24,
                    },
                    keep_safe: {
                        enabled: Boolean(document.getElementById('settings-keep-safe-enabled')?.checked),
                        label: document.getElementById('settings-keep-safe-label')?.value.trim() || 'keep',
                        source_type: document.getElementById('settings-keep-safe-source-type')?.value || '',
                        list_slug: document.getElementById('settings-keep-safe-list-slug')?.value.trim() || '',
                        list_username: document.getElementById('settings-keep-safe-list-username')?.value.trim() || '',
                        mdblist_url: document.getElementById('settings-keep-safe-mdblist-url')?.value.trim() || '',
                        sync_time: document.getElementById('settings-keep-safe-sync-time')?.value.trim() || '02:45',
                        sync_timezone: document.getElementById('settings-keep-safe-sync-timezone')?.value.trim() || 'UTC',
                    },
                    primary_tracker: document.getElementById('settings-primary-tracker')?.value || 'auto',
                    post_watch_hygiene: {
                        unmonitor_radarr_on_watch: Boolean(document.getElementById('settings-hygiene-unmonitor-radarr')?.checked),
                        unmonitor_sonarr_ended_on_watch: Boolean(document.getElementById('settings-hygiene-unmonitor-sonarr-ended')?.checked),
                        radarr_watched_tag: document.getElementById('settings-hygiene-radarr-tag')?.value.trim() || '',
                        sonarr_watched_tag: document.getElementById('settings-hygiene-sonarr-tag')?.value.trim() || '',
                    },
                    backup_retention_count: Math.max(1, Math.min(50, parseInt(document.getElementById('settings-backup-retention-count')?.value, 10) || 5)),
                    anime_auto_detect: Boolean(document.getElementById('settings-anime-auto-detect')?.checked),
                    background_cloud_sync_interval_hours: Math.max(
                        0,
                        Math.min(168, parseInt(document.getElementById('settings-bg-cloud-sync-interval')?.value, 10) || 0)
                    ),
                    max_event_history: Math.max(
                        10,
                        Math.min(5000, parseInt(document.getElementById('settings-max-event-history')?.value, 10) || 100)
                    ),
                    session_polling: (() => {
                        const parsedPollInterval = parseInt(document.getElementById('settings-session-polling-interval')?.value, 10);
                        return {
                            enabled: Boolean(document.getElementById('settings-session-polling-enabled')?.checked),
                            interval_seconds: Math.max(5, Math.min(300, Number.isNaN(parsedPollInterval) ? 20 : parsedPollInterval)),
                            servers: {
                                plex: Boolean(document.getElementById('settings-session-polling-plex')?.checked),
                                jellyfin: Boolean(document.getElementById('settings-session-polling-jellyfin')?.checked),
                                emby: Boolean(document.getElementById('settings-session-polling-emby')?.checked),
                            },
                        };
                    })(),
                    letterboxd_local_diary: Boolean(document.getElementById('settings-letterboxd-local-diary')?.checked),
                    credentials: {
                        trakt: {
                            client_id: document.getElementById('settings-trakt-client-id')?.value.trim() || '',
                            client_secret: document.getElementById('settings-trakt-client-secret')?.value.trim() || ''
                        },
                        simkl: {
                            client_id: document.getElementById('settings-simkl-client-id')?.value.trim() || '',
                            client_secret: document.getElementById('settings-simkl-client-secret')?.value.trim() || ''
                        },
                        anilist: {
                            access_token: document.getElementById('settings-anilist-token')?.value.trim() || ''
                        },
                        mal: {
                            client_id: document.getElementById('settings-mal-client-id')?.value.trim() || '',
                            client_secret: document.getElementById('settings-mal-client-secret')?.value.trim() || '',
                            access_token: document.getElementById('settings-mal-token')?.value.trim() || ''
                        },
                        tmdb: {
                            api_key: document.getElementById('settings-tmdb-api-key')?.value.trim() || '',
                            session_id: document.getElementById('settings-tmdb-session-id')?.value.trim() || '',
                            access_token: document.getElementById('settings-tmdb-access-token')?.value.trim() || ''
                        },
                        letterboxd: {
                            username: document.getElementById('settings-letterboxd-username')?.value.trim() || ''
                        }
                    },
                    reconciliation: {
                        server_type: document.getElementById('settings-recon-server-type')?.value || 'plex',
                        plex_url: document.getElementById('settings-plex-url')?.value.trim() || '',
                        plex_token: document.getElementById('settings-plex-token')?.value.trim() || '',
                        jellyfin_url: document.getElementById('settings-jellyfin-url')?.value.trim() || '',
                        jellyfin_token: document.getElementById('settings-jellyfin-token')?.value.trim() || '',
                        jellyfin_user_id: document.getElementById('settings-jellyfin-user-id')?.value.trim() || '',
                        emby_url: document.getElementById('settings-emby-url')?.value.trim() || '',
                        emby_token: document.getElementById('settings-emby-token')?.value.trim() || '',
                        emby_user_id: document.getElementById('settings-emby-user-id')?.value.trim() || '',
                        interval_minutes: parseInt(document.getElementById('settings-recon-interval')?.value, 10) || 0,
                        sync_ratings: Boolean(document.getElementById('settings-recon-ratings-check')?.checked),
                        sync_on_startup: Boolean(document.getElementById('settings-recon-startup-check')?.checked)
                    },
                    multi_server_mirroring: Boolean(document.getElementById('settings-multi-server-mirroring-check')?.checked),
                    arr: {
                        sonarr_url: document.getElementById('settings-arr-sonarr-url')?.value.trim() || '',
                        sonarr_api_key: document.getElementById('settings-arr-sonarr-key')?.value.trim() || '',
                        radarr_url: document.getElementById('settings-arr-radarr-url')?.value.trim() || '',
                        radarr_api_key: document.getElementById('settings-arr-radarr-key')?.value.trim() || '',
                        overseerr_url: document.getElementById('settings-arr-overseerr-url')?.value.trim() || '',
                        overseerr_api_key: document.getElementById('settings-arr-overseerr-key')?.value.trim() || '',
                        overseerr_enabled: Boolean(document.getElementById('settings-arr-overseerr-enabled')?.checked),
                        auto_add_watchlist: Boolean(document.getElementById('settings-arr-auto-add')?.checked),
                        watch_lists_auto_remove_on_finish: Boolean(document.getElementById('settings-arr-wl-auto-remove-finish')?.checked),
                        watch_lists_auto_remove_on_arr_delete: Boolean(document.getElementById('settings-arr-wl-auto-remove-arr-delete')?.checked),
                        search_on_add: Boolean(document.getElementById('settings-arr-search-add')?.checked),
                        sonarr_root_folder: document.getElementById('settings-arr-sonarr-root')?.value || '',
                        sonarr_quality_profile_id: (() => {
                            const v = document.getElementById('settings-arr-sonarr-profile')?.value || '';
                            const n = parseInt(v, 10);
                            return Number.isFinite(n) && n > 0 ? n : '';
                        })(),
                        radarr_root_folder: document.getElementById('settings-arr-radarr-root')?.value || '',
                        radarr_quality_profile_id: (() => {
                            const v = document.getElementById('settings-arr-radarr-profile')?.value || '';
                            const n = parseInt(v, 10);
                            return Number.isFinite(n) && n > 0 ? n : '';
                        })(),
                        watchlist_interval_seconds: Math.max(
                            0,
                            Math.min(86400, parseInt(document.getElementById('settings-arr-watchlist-interval')?.value, 10) || 0)
                        )
                    },
                    notifications: {
                        discord_webhook_url: document.getElementById('settings-notif-discord-url')?.value.trim() || '',
                        telegram_bot_token: document.getElementById('settings-notif-telegram-token')?.value.trim() || '',
                        telegram_chat_id: document.getElementById('settings-notif-telegram-chat')?.value.trim() || '',
                        ntfy_url: document.getElementById('settings-notif-ntfy-url')?.value.trim() || '',
                        ntfy_auth_token: document.getElementById('settings-notif-ntfy-auth')?.value.trim() || '',
                        pushover_user_key: document.getElementById('settings-notif-pushover-user')?.value.trim() || '',
                        pushover_api_token: document.getElementById('settings-notif-pushover-token')?.value.trim() || '',
                        gotify_url: document.getElementById('settings-notif-gotify-url')?.value.trim() || '',
                        gotify_token: document.getElementById('settings-notif-gotify-token')?.value.trim() || '',
                        matrix_homeserver_url: document.getElementById('settings-notif-matrix-url')?.value.trim() || '',
                        matrix_room_id: document.getElementById('settings-notif-matrix-room')?.value.trim() || '',
                        matrix_access_token: document.getElementById('settings-notif-matrix-token')?.value.trim() || '',
                        weekly_digest_enabled: Boolean(document.getElementById('settings-digest-enabled')?.checked),
                        weekly_digest_day: document.getElementById('settings-digest-day')?.value || 'sunday',
                        weekly_digest_hour: parseInt(document.getElementById('settings-digest-hour')?.value, 10) || 20,
                        token_expiry_warning_hours: parseInt(document.getElementById('settings-token-expiry-warning-hours')?.value, 10) || 24,
                        notify_on_scrobble: Boolean(document.getElementById('settings-notif-scrobble-check')?.checked),
                        notify_on_rate: Boolean(document.getElementById('settings-notif-rate-check')?.checked),
                        notify_on_collection: Boolean(document.getElementById('settings-notif-collection-check')?.checked),
                        notify_on_failure: Boolean(document.getElementById('settings-notif-failure-check')?.checked),
                        notify_on_queue_stalled: Boolean(document.getElementById('settings-notif-queue-stalled-check')?.checked),
                        notify_on_token_expiry: Boolean(document.getElementById('settings-notif-token-expiry-check')?.checked),
                        notify_on_upcoming_drops: Boolean(document.getElementById('settings-notif-upcoming-drops-check')?.checked),
                        queue_stalled_pending_minutes: Math.max(
                            1,
                            parseInt(document.getElementById('settings-queue-stalled-minutes')?.value, 10) || 120
                        ),
                        queue_safety_check_time: document.getElementById('settings-queue-safety-time')?.value.trim() || '',
                        queue_safety_check_timezone: document.getElementById('settings-queue-safety-timezone')?.value.trim() || 'UTC',
                        notification_routes: Object.fromEntries(['scrobble', 'rate', 'collection', 'arr_add', 'playback_start', 'queue_recovery', 'token_expiry', 'digest', 'failure'].map(event => [event, {
                            destinations: Array.from(document.getElementById(`settings-notif-route-${event}-destinations`)?.selectedOptions || []).map(option => option.value),
                            severity: document.getElementById(`settings-notif-route-${event}-severity`)?.value || 'normal',
                            profiles: Array.from(document.getElementById(`settings-notif-route-${event}-profiles`)?.selectedOptions || []).map(option => option.value)
                        }])),
                        failure_alerts: {
                            categories: Object.fromEntries(FAILURE_ALERT_CATEGORIES.map(cat => [
                                cat,
                                document.getElementById(`settings-fa-cat-${cat}`)?.value || FAILURE_ALERT_DEFAULTS[cat]
                            ])),
                            transient_retry_alerts: Boolean(document.getElementById('settings-fa-transient-retry')?.checked),
                            incident_reminder_24h: Boolean(document.getElementById('settings-fa-incident-reminder')?.checked),
                            incident_recovery_alerts: Boolean(document.getElementById('settings-fa-incident-recovery')?.checked),
                            tracker_overrides: Object.fromEntries(FAILURE_TRACKERS.map(tracker => [
                                tracker,
                                document.getElementById(`settings-fa-trk-${tracker}`)?.value || 'inherit'
                            ])),
                        }
                    },
                    rules: {
                        scrobble_threshold: parseInt(document.getElementById('settings-rules-threshold')?.value, 10) || 80,
                        movie_scrobble_threshold: parseInt(document.getElementById('settings-rules-movie-threshold')?.value, 10) || 90,
                        min_duration_seconds: parseInt(document.getElementById('settings-rules-min-duration')?.value, 10) || 0,
                        apply_min_duration_to_episodes: Boolean(document.getElementById('settings-rules-apply-episodes')?.checked),
                        scrobble_mode: document.getElementById('settings-rules-scrobble-mode')?.value === 'watched_only' ? 'watched_only' : 'scrobble',
                        allowed_users: (document.getElementById('settings-rules-allowed-users')?.value || '')
                            .split(',')
                            .map(s => s.trim())
                            .filter(Boolean),
                        allowed_libraries: (document.getElementById('settings-rules-allowed-libraries')?.value || '')
                            .split(',')
                            .map(s => s.trim())
                            .filter(Boolean),
                        ignore_libraries: (document.getElementById('settings-rules-ignore-libraries')?.value || '')
                            .split(',')
                            .map(s => s.trim())
                            .filter(Boolean),
                        ignore_path_patterns: (document.getElementById('settings-rules-ignore-paths')?.value || '')
                            .split('\n')
                            .map(s => s.trim())
                            .filter(Boolean)
                    }
                };

                const url = isDemo ? '/api/settings?demo=true' : '/api/settings';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });

                if (res.ok) {
                    if (typeof window.loadArrAddConfig === 'function') {
                        window.loadArrAddConfig(true).catch(() => {});
                    }
                    if (saveBtn) {
                        saveBtn.innerText = '✓ Saved!';
                        saveBtn.style.background = 'var(--status-playing)';
                    }
                    if (statusMsg) {
                        statusMsg.style.color = 'var(--status-playing)';
                        statusMsg.innerText = '✓ Settings persisted successfully! Refreshing...';
                    }
                    setTimeout(() => {
                        closeSettingsModal();
                        window.location.reload();
                    }, 800);
                } else {
                    const err = await res.json();
                    if (saveBtn) {
                        saveBtn.disabled = false;
                        saveBtn.innerText = '💾 Save Settings';
                    }
                    if (statusMsg) {
                        statusMsg.style.color = 'var(--status-error)';
                        statusMsg.innerText = 'Error: ' + (err.detail || 'Failed to save settings');
                    }
                }
            } catch (err) {
                if (saveBtn) {
                    saveBtn.disabled = false;
                    saveBtn.innerText = '💾 Save Settings';
                }
                if (statusMsg) {
                    statusMsg.style.color = 'var(--status-error)';
                    statusMsg.innerText = 'Error: ' + err.message;
                }
            }
        }

        function resetExternalUrlOverride() {
            const input = document.getElementById('settings-external-url');
            if (input) input.value = '';
            updateExternalUrlPreview();
        }

        function updateExternalUrlPreview() {
            const input = document.getElementById('settings-external-url');
            const source = document.getElementById('settings-external-url-source');
            const warning = document.getElementById('settings-external-url-warning');
            const list = document.getElementById('settings-external-url-preview');
            const openLink = document.getElementById('settings-external-url-open');
            if (!input || !list) return;
            const override = input.value.trim();
            const effective = override || externalUrlEnvironmentValue;
            if (source) source.textContent = override ? 'Effective value: dashboard setting.' : (effective ? 'Effective value: .env EXTERNAL_URL.' : 'No external URL is configured.');
            list.replaceChildren();
            if (warning) warning.textContent = '';
            if (!effective) {
                if (warning) warning.textContent = 'Without an external URL, notifications will include manual re-authorization instructions and no action link.';
                if (openLink) openLink.hidden = true;
                return;
            }
            let parsed;
            try {
                parsed = new URL(effective);
                if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password || parsed.search || parsed.hash) throw new Error('Use an absolute HTTP(S) URL without credentials, query, or fragment.');
            } catch (error) {
                if (warning) warning.textContent = `Invalid external URL: ${error.message}`;
                if (openLink) openLink.hidden = true;
                return;
            }
            const base = effective.replace(/\/+$/, '');
            if (openLink) {
                openLink.href = `${base}/`;
                openLink.hidden = false;
            }
            if (['localhost', '127.0.0.1', '::1', '0.0.0.0'].includes(parsed.hostname.toLowerCase()) && warning) {
                warning.textContent = 'This address is local to the server and may not open from another device.';
            }
            ['/','/auth','/auth/simkl','/auth/anilist','/auth/mal'].forEach(path => {
                const item = document.createElement('li');
                item.textContent = `${path === '/' ? 'Dashboard' : path}: ${base}${path === '/' ? '/' : path}`;
                list.appendChild(item);
            });
        }

        async function testSettingsServerConnection(server = 'plex') {
            const srv = (server || activeSettingsServerSubTab || 'plex').toLowerCase();
            const testBtn = document.getElementById(`settings-${srv}-test-btn`);
            const statusEl = document.getElementById(`settings-${srv}-test-status`);
            const urlVal = document.getElementById(`settings-${srv}-url`)?.value.trim() || '';
            const tokenVal = document.getElementById(`settings-${srv}-token`)?.value.trim() || '';
            const userIdVal = document.getElementById(`settings-${srv}-user-id`)?.value.trim() || '';

            if (testBtn) {
                testBtn.disabled = true;
                testBtn.innerText = 'Testing...';
            }
            if (statusEl) {
                statusEl.innerText = `Connecting to ${srv.charAt(0).toUpperCase() + srv.slice(1)}...`;
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const url = isDemo ? '/api/sync/test-connection?demo=true' : '/api/sync/test-connection';
                const body = { server: srv, url: urlVal, token: tokenVal };
                if (userIdVal) body.user_id = userIdVal;

                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                const data = await res.json();
                if (res.ok && data.status === 'connected') {
                    if (statusEl) {
                        const ver = data.version ? ` (v${data.version})` : '';
                        statusEl.innerText = `● Connected${ver}`;
                        statusEl.style.color = 'var(--status-playing)';
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = `● ${data.message || (typeof data.detail === 'string' ? data.detail : 'Connection failed')}`;
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = `● Error: ${err.message}`;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (testBtn) {
                    testBtn.disabled = false;
                    testBtn.innerText = srv === 'plex' ? '🔌 Test Connection' : (srv === 'jellyfin' ? '🔌 Test Jellyfin' : '🔌 Test Emby');
                }
            }
        }

        async function registerServerWebhook(server = 'plex') {
            const srv = (server || activeSettingsServerSubTab || 'plex').toLowerCase();
            const btn = document.getElementById(`settings-${srv}-webhook-btn`);
            const statusEl = document.getElementById(`settings-${srv}-test-status`);

            if (btn) {
                btn.disabled = true;
                btn.innerText = '⚡ Registering...';
            }
            if (statusEl) {
                statusEl.innerText = `Connecting to ${srv.charAt(0).toUpperCase() + srv.slice(1)} API...`;
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const url = isDemo ? '/api/sync/register-webhook?demo=true' : '/api/sync/register-webhook';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ server: srv })
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    if (statusEl) {
                        statusEl.innerText = `✓ ${data.message || 'Webhook auto-registered!'}`;
                        statusEl.style.color = 'var(--status-playing)';
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = `✗ ${data.message || 'Auto-registration failed'}`;
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = `✗ Error: ${err.message}`;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = '⚡ Auto-Register Webhook';
                }
            }
        }

        function _populateSelectOptions(el, rows, valueKey, labelKey, selectedValue, placeholderLabel) {
            if (!el) return;
            const current = selectedValue !== null && selectedValue !== undefined ? String(selectedValue) : '';
            const opts = [`<option value="">${escapeHtml(placeholderLabel)}</option>`];
            const seen = new Set(['']);
            for (const row of (rows || [])) {
                const rawVal = row && row[valueKey] !== undefined && row[valueKey] !== null ? String(row[valueKey]) : '';
                if (!rawVal || seen.has(rawVal)) continue;
                seen.add(rawVal);
                const label = row[labelKey] || rawVal;
                opts.push(`<option value="${escapeHtml(rawVal)}">${escapeHtml(String(label))}</option>`);
            }
            if (current && !seen.has(current)) {
                opts.push(`<option value="${escapeHtml(current)}">${escapeHtml(current)} (saved)</option>`);
            }
            el.innerHTML = opts.join('');
            el.value = current;
        }

        async function loadSettingsArrOptions(arrSettings = null) {
            const sRootEl = document.getElementById('settings-arr-sonarr-root');
            const sProfEl = document.getElementById('settings-arr-sonarr-profile');
            const rRootEl = document.getElementById('settings-arr-radarr-root');
            const rProfEl = document.getElementById('settings-arr-radarr-profile');
            const srcRootEl = document.getElementById('arr-source-root');
            const srcProfEl = document.getElementById('arr-source-profile');
            const saved = arrSettings || (currentSettingsData && currentSettingsData.arr) || {};

            // Synchronously preserve saved defaults before awaiting /api/arr/config so saving
            // another Settings tab while live *Arr options are still loading cannot wipe them.
            _populateSelectOptions(sRootEl, [], 'path', 'path', saved.sonarr_root_folder, 'Auto (first available)');
            _populateSelectOptions(sProfEl, [], 'id', 'name', saved.sonarr_quality_profile_id, 'Auto (first available)');
            _populateSelectOptions(rRootEl, [], 'path', 'path', saved.radarr_root_folder, 'Auto (first available)');
            _populateSelectOptions(rProfEl, [], 'id', 'name', saved.radarr_quality_profile_id, 'Auto (first available)');

            try {
                const res = await apiFetch('/api/arr/config' + (isDemo ? '?demo=true' : ''));
                if (!res.ok) throw new Error('Could not load Arr options');
                const cfg = await res.json();
                const sCfg = cfg.sonarr || {};
                const rCfg = cfg.radarr || {};
                _populateSelectOptions(sRootEl, sCfg.root_folders, 'path', 'path', saved.sonarr_root_folder ?? sCfg.default_root, 'Auto (first available)');
                _populateSelectOptions(sProfEl, sCfg.quality_profiles, 'id', 'name', saved.sonarr_quality_profile_id ?? sCfg.default_profile, 'Auto (first available)');
                _populateSelectOptions(rRootEl, rCfg.root_folders, 'path', 'path', saved.radarr_root_folder ?? rCfg.default_root, 'Auto (first available)');
                _populateSelectOptions(rProfEl, rCfg.quality_profiles, 'id', 'name', saved.radarr_quality_profile_id ?? rCfg.default_profile, 'Auto (first available)');

                const combinedFolders = [
                    ...(rCfg.root_folders || []),
                    ...(sCfg.root_folders || []),
                ];
                // Merge Radarr/Sonarr profile labels when both services share the same numeric ID.
                const profileMap = new Map();
                for (const p of (rCfg.quality_profiles || [])) {
                    const pid = String(p.id ?? '');
                    if (!pid) continue;
                    const entry = profileMap.get(pid) || [];
                    entry.push(`${p.name} (Radarr)`);
                    profileMap.set(pid, entry);
                }
                for (const p of (sCfg.quality_profiles || [])) {
                    const pid = String(p.id ?? '');
                    if (!pid) continue;
                    const entry = profileMap.get(pid) || [];
                    entry.push(`${p.name} (Sonarr)`);
                    profileMap.set(pid, entry);
                }
                const combinedProfiles = Array.from(profileMap.entries()).map(([id, labels]) => ({
                    id,
                    name: `#${id} — ${labels.join(' / ')}`,
                }));
                _populateSelectOptions(srcRootEl, combinedFolders, 'path', 'path', srcRootEl ? srcRootEl.value : '', 'Default folder');
                _populateSelectOptions(srcProfEl, combinedProfiles, 'id', 'name', srcProfEl ? srcProfEl.value : '', 'Default profile');
            } catch (_err) {
                // Keep the synchronously pre-populated saved options intact.
            }
        }

        async function testSettingsArrConnection(appType = 'sonarr') {
            const app = appType.toLowerCase();
            const testBtn = document.getElementById(`settings-${app}-test-btn`);
            const statusEl = document.getElementById(`settings-${app}-test-status`);
            const urlVal = document.getElementById(`settings-arr-${app}-url`)?.value.trim() || '';
            const keyVal = document.getElementById(`settings-arr-${app}-key`)?.value.trim() || '';

            if (testBtn) {
                testBtn.disabled = true;
                testBtn.innerText = 'Testing...';
            }
            if (statusEl) {
                statusEl.innerText = 'Connecting...';
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const url = isDemo ? '/api/arr/test-connection?demo=true' : '/api/arr/test-connection';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ app: app, url: urlVal, api_key: keyVal })
                });
                const data = await res.json();
                if (res.ok && data.status === 'connected') {
                    if (statusEl) {
                        const ver = data.version ? ` (v${data.version})` : '';
                        statusEl.innerText = `● Connected${ver}`;
                        statusEl.style.color = 'var(--status-playing)';
                    }
                    if (app === 'sonarr' || app === 'radarr') {
                        loadSettingsArrOptions();
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = `● ${data.message || (typeof data.detail === 'string' ? data.detail : 'Connection failed')}`;
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = `● Error: ${err.message}`;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (testBtn) {
                    testBtn.disabled = false;
                    testBtn.innerText = `🔌 Test ${app.charAt(0).toUpperCase() + app.slice(1)}`;
                }
            }
        }

        async function toggleServerFromSettings(srv) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const currentStatus = currentSettingsData?.servers?.[srv] ?? true;
            const newStatus = !currentStatus;
            try {
                const url = isDemo ? '/api/settings/toggle?demo=true' : '/api/settings/toggle';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ category: 'server', key: srv, enabled: newStatus })
                });
                if (res.ok) {
                    fetchSettingsModalData();
                } else {
                    const err = await res.json();
                    alert('Failed to toggle server: ' + (err.detail || 'Unknown error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }


        async function enableWizardServer(server) {
            if (!isAdmin && !isDemo) { openUnlockModal(); return; }
            const status = document.getElementById('first-run-wizard-status');
            if (status) status.textContent = `Enabling ${server}…`;
            try {
                const url = isDemo ? '/api/settings/toggle?demo=true' : '/api/settings/toggle';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ category: 'server', key: server, enabled: true }),
                });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    if (status) status.textContent = err.detail || `Could not enable ${server}.`;
                    return;
                }
                const onboardingRes = await apiFetch(isDemo ? '/api/onboarding/status?demo=true' : '/api/onboarding/status');
                const onboarding = await onboardingRes.json().catch(() => ({}));
                if (status) {
                    status.textContent = onboarding.needs_setup
                        ? `${server} enabled. Next: connect a primary tracker.`
                        : 'Setup complete! Refresh to hide the wizard.';
                }
            } catch (_error) {
                if (status) status.textContent = `Failed to enable ${server}.`;
            }
        }

        function dismissFirstRunWizard() {
            const card = document.getElementById('card-first-run-wizard');
            if (card) card.style.display = 'none';
            try { window.localStorage.setItem('omniscrobble_wizard_dismissed', '1'); } catch (_error) {}
        }

        try {
            if (window.localStorage.getItem('omniscrobble_wizard_dismissed') === '1') {
                const wizardCard = document.getElementById('card-first-run-wizard');
                if (wizardCard) wizardCard.style.display = 'none';
            }
        } catch (_error) {}
});

// ---- reconciliation.js ----
__registerModule('./reconciliation.js', (__exports, __require, __export) => {
    __export(__exports, { quickUnscrobble: () => quickUnscrobble, submitDirectUnscrobble: () => submitDirectUnscrobble, toggleSetting: () => toggleSetting, updateDemoSettingUI: () => updateDemoSettingUI });
    const fetchEvents = (...__args) => __omniExports['./activity.js'].fetchEvents(...__args);
    const { apiFetch, isAdmin, isDemo } = __require('./api.js');
    const { closeScrobbleModal, getSelectedTrackers, isCowatchChecked, openUnlockModal } = __require('./core.js');
    const { confirmAction, setStatusBanner } = __require('./ui.js');

        async function submitDirectUnscrobble(btn) {
            const msgBox = document.getElementById('direct-status-msg');
            const mediaType = document.getElementById('direct-type-select').value;
            const yearVal = document.getElementById('direct-year-input').value.trim();
            const year = yearVal ? parseInt(yearVal, 10) : undefined;

            let media;
            if (mediaType === 'episode') {
                const showTitle = document.getElementById('direct-show-input').value.trim();
                const epTitle = document.getElementById('direct-title-input').value.trim();
                const seasonNum = parseInt(document.getElementById('direct-season-input').value, 10) || 1;
                const epNum = parseInt(document.getElementById('direct-episode-input').value, 10) || 1;
                if (!showTitle) {
                    alert('Please enter a Series / Show Title');
                    return;
                }
                media = {
                    media_type: 'episode',
                    show_title: showTitle,
                    title: epTitle || `Episode ${epNum}`,
                    season: seasonNum,
                    episode: epNum,
                    year: year
                };
            } else {
                const movieTitle = document.getElementById('direct-title-input').value.trim();
                if (!movieTitle) {
                    alert('Please enter a Movie Title');
                    return;
                }
                media = {
                    media_type: 'movie',
                    title: movieTitle,
                    year: year
                };
            }

            if (!confirmAction('Remove / Unscrobble this item across selected trackers?')) return;
            btn.disabled = true;
            btn.textContent = 'Removing...';
            msgBox.style.display = 'none';

            try {
                const url = isDemo ? '/api/history/remove?demo=true' : '/api/history/remove';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        media: media,
                        trackers: getSelectedTrackers(),
                        cowatch: isCowatchChecked()
                    })
                });
                if (res.ok) {
                    btn.textContent = '✓ Removed!';
                    setStatusBanner(msgBox, '✓ Successfully removed from history across selected trackers!', { tone: 'success' });
                    fetchEvents();
                    setTimeout(() => closeScrobbleModal(), 1400);
                } else {
                    const err = await res.json();
                    btn.disabled = false;
                    btn.textContent = '🗑️ Unscrobble';
                    setStatusBanner(msgBox, 'Error: ' + (err.detail || 'Failed to remove'), { tone: 'error' });
                }
            } catch (e) {
                btn.disabled = false;
                btn.textContent = '🗑️ Unscrobble';
                setStatusBanner(msgBox, 'Error: ' + e.message, { tone: 'error' });
            }
        }

        async function quickUnscrobble(mediaJsonEncoded, btn) {
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            if (!confirmAction('Unscrobble / Remove this item from connected trackers (Trakt, Simkl, AniList, MAL)?')) return;
            try {
                const payload = JSON.parse(decodeURIComponent(mediaJsonEncoded));
                btn.disabled = true;
                btn.innerHTML = 'Removing...';
                const url = isDemo ? '/api/history/remove?demo=true' : '/api/history/remove';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        media: payload,
                        trackers: ['trakt', 'simkl', 'anilist', 'mal'],
                        cowatch: true
                    })
                });
                if (res.ok) {
                    btn.innerHTML = '✓ Removed';
                    btn.style.background = 'var(--border-color)';
                    btn.style.borderColor = 'var(--border-color)';
                    fetchEvents();
                } else {
                    const err = await res.json();
                    alert('Failed to unscrobble: ' + (err.detail || 'Unknown error'));
                    btn.disabled = false;
                    btn.innerHTML = '🗑️ Unscrobble';
                }
            } catch (e) {
                alert('Error: ' + e.message);
                btn.disabled = false;
                btn.innerHTML = '🗑️ Unscrobble';
            }
        }

        async function toggleSetting(category, key, enabled, btn) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            if (btn) btn.disabled = true;
            try {
                const url = isDemo ? '/api/settings/toggle?demo=true' : '/api/settings/toggle';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ category, key, enabled })
                });
                if (res.ok) {
                    if (isDemo) {
                        updateDemoSettingUI(category, key, enabled, btn);
                    } else {
                        window.location.reload();
                    }
                } else {
                    const err = await res.json();
                    alert('Failed to update setting: ' + (err.detail || 'Unknown error'));
                    if (btn) btn.disabled = false;
                }
            } catch (e) {
                alert('Error: ' + e.message);
                if (btn) btn.disabled = false;
            }
        }

        function updateDemoSettingUI(category, key, enabled, triggeringBtn) {
            const isServer = category === 'server';
            const nameMap = {
                plex: 'Plex',
                jellyfin: 'Jellyfin',
                emby: 'Emby',
                trakt: 'Trakt',
                simkl: 'Simkl',
                anilist: 'AniList',
                mal: 'MAL'
            };
            const name = nameMap[key] || (key.charAt(0).toUpperCase() + key.slice(1));

            // Find all buttons that control this setting
            const allBtns = document.querySelectorAll(`button[onclick*="'${category}', '${key}'"]`);
            const targetBtns = allBtns.length > 0 ? Array.from(allBtns) : (triggeringBtn ? [triggeringBtn] : []);

            targetBtns.forEach(btn => {
                btn.disabled = false;
                const card = btn.closest('.eco-card');
                if (card) {
                    if (!enabled) {
                        card.classList.add('eco-card-disabled');
                        const badge = card.querySelector('.eco-status-badge');
                        if (badge) {
                            badge.textContent = isServer ? 'Disabled' : 'Paused';
                            badge.className = 'eco-status-badge is-disabled';
                        }
                        btn.innerHTML = `<span>▶</span><span>${isServer ? 'Enable' : 'Resume'}</span>`;
                        btn.title = `${isServer ? 'Enable' : 'Resume'} ${name}`;
                        btn.classList.add('eco-control-enable');
                        btn.setAttribute('onclick', `toggleSetting('${category}', '${key}', true, this)`);
                    } else {
                        card.classList.remove('eco-card-disabled');
                        const badge = card.querySelector('.eco-status-badge');
                        if (badge) {
                            if (key === 'plex') {
                                badge.textContent = 'Online';
                                badge.className = 'eco-status-badge is-connected';
                            } else if (key === 'jellyfin' || key === 'emby') {
                                badge.textContent = 'Ready';
                                badge.className = 'eco-status-badge is-available';
                            } else {
                                badge.textContent = 'Active';
                                badge.className = 'eco-status-badge is-connected';
                            }
                        }
                        btn.innerHTML = `<span>⏸</span><span>${isServer ? 'Disable' : 'Pause'}</span>`;
                        btn.title = `${isServer ? 'Disable' : 'Pause'} ${name}`;
                        btn.classList.remove('eco-control-enable');
                        btn.setAttribute('onclick', `toggleSetting('${category}', '${key}', false, this)`);
                    }
                } else {
                    // Standalone tracker buttons (e.g. Simkl, AniList, MAL sections)
                    if (!enabled) {
                        btn.innerHTML = `▶ Resume ${name}`;
                        btn.style.color = 'var(--status-success-text)';
                        btn.setAttribute('onclick', `toggleSetting('${category}', '${key}', true, this)`);
                    } else {
                        btn.innerHTML = `⏸ Pause ${name}`;
                        btn.style.color = 'var(--text-heading)';
                        btn.setAttribute('onclick', `toggleSetting('${category}', '${key}', false, this)`);
                    }
                }
            });
        }
});

// ---- playback.js ----
__registerModule('./playback.js', (__exports, __require, __export) => {
    __export(__exports, { cancelManualPlayback: () => cancelManualPlayback, fetchPlayback: () => fetchPlayback, finishManualPlayback: () => finishManualPlayback, pauseManualPlayback: () => pauseManualPlayback, renderExtraSessions: () => renderExtraSessions, renderPlayback: () => renderPlayback, resumeManualPlayback: () => resumeManualPlayback, toggleMovieSessionCowatch: () => toggleMovieSessionCowatch });
    const { apiJson, isAbortError, isAdmin, isDemo } = __require('./api.js');

        let playbackRequest = 0;
        let currentMovieSession = null;
        let currentManualSession = null;
        const playbackStateLabels = new Map([
            ['playing', 'Currently Streaming'],
            ['buffering', 'Buffering'],
            ['ending', 'Waiting for Plex']
        ]);
        const manualActiveLabels = new Map([
            ['paused', 'Manual Playback — Paused'],
            ['completion_due', 'Manual Playback — Completion Due'],
            ['confirmation_required', 'Manual Playback — Confirmation Required'],
            ['legacy_stuck', 'Manual Playback — Legacy Session'],
            ['superseded_by_native', 'Manual Playback — Superseded by Player'],
            ['completing', 'Manual Playback — Completing'],
            ['uncertain', 'Manual Playback — Completion Interrupted']
        ]);
        const manualFinishedLabels = new Map([
            ['delivered', 'Manual Playback — Delivered'],
            ['partial', 'Manual Playback — Partial Delivery'],
            ['completed_pending_delivery', 'Manual Playback — Delivery Queued'],
            ['uncertain', 'Manual Playback — Uncertain Delivery'],
            ['failed', 'Manual Playback — Delivery Failed'],
            ['skipped', 'Manual Playback — Skipped'],
            ['cancelled', 'Manual Playback — Cancelled'],
            ['superseded_by_native', 'Manual Playback — Superseded by Player']
        ]);

        function formatMinutes(ms) {
            return `${Math.max(0, Math.round((Number(ms) || 0) / 60000))}m`;
        }

        function safeTraktHref(url) {
            if (typeof url === 'string' && /^https?:\/\//i.test(url)) return url;
            return 'https://trakt.tv';
        }

        async function runManualControl(endpoint, body, btn) {
            if (btn) btn.disabled = true;
            try {
                const url = isDemo ? `${endpoint}?demo=true` : endpoint;
                const data = await apiJson(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body),
                });
                if (data && data.message && (data.status === 'completion_in_flight' || data.status === 'confirmation_required')) {
                    window.alert(data.message);
                }
                await fetchPlayback();
                if (typeof window.fetchEvents === 'function') {
                    window.fetchEvents();
                }
                return data;
            } catch (e) {
                console.error(`Manual playback control failed (${endpoint}):`, e);
                window.alert('Manual playback action failed: ' + (e.message || 'Unknown error'));
                void fetchPlayback();
                return null;
            } finally {
                if (btn) btn.disabled = false;
            }
        }

        async function pauseManualSession(session, btn) {
            if (!session || !session.key) return null;
            return runManualControl(
                '/api/scrobble/manual/pause',
                { session_key: session.key, generation: session.generation || null },
                btn
            );
        }

        async function resumeManualSession(session, btn) {
            if (!session || !session.key) return null;
            return runManualControl(
                '/api/scrobble/manual/resume',
                { session_key: session.key, generation: session.generation || null },
                btn
            );
        }

        async function finishManualSession(session, btn) {
            if (!session || !session.key) return null;
            const mStatus = session.manual_status || '';
            const needsConfirm = mStatus === 'confirmation_required'
                || mStatus === 'legacy_stuck'
                || mStatus === 'uncertain';
            const promptMsg = mStatus === 'uncertain'
                ? 'Previous completion was interrupted by a restart. Check tracker history first — confirming Finish Now may create a duplicate watch entry. Continue?'
                : 'Confirm finishing this stale or legacy manual session and sending watched history to its targets?';
            if (needsConfirm && !window.confirm(promptMsg)) {
                return null;
            }
            return runManualControl(
                '/api/scrobble/manual/finish',
                {
                    session_key: session.key,
                    generation: session.generation || null,
                    confirm_stale: needsConfirm,
                },
                btn
            );
        }

        async function cancelManualSession(session, btn) {
            if (!session || !session.key) return null;
            const isUncertain = session.manual_status === 'uncertain';
            const promptMsg = isUncertain
                ? 'Dismiss this interrupted manual session without sending another history write?'
                : 'Cancel this manual playback session without recording watched history?';
            if (!window.confirm(promptMsg)) {
                return null;
            }
            return runManualControl(
                '/api/scrobble/manual/cancel',
                { session_key: session.key, generation: session.generation || null },
                btn
            );
        }

        async function pauseManualPlayback() {
            return pauseManualSession(currentManualSession, document.getElementById('stream-manual-pause-btn'));
        }

        async function resumeManualPlayback() {
            return resumeManualSession(currentManualSession, document.getElementById('stream-manual-resume-btn'));
        }

        async function finishManualPlayback() {
            return finishManualSession(currentManualSession, document.getElementById('stream-manual-finish-btn'));
        }

        async function cancelManualPlayback() {
            return cancelManualSession(currentManualSession, document.getElementById('stream-manual-cancel-btn'));
        }

        function updateManualControlButtons(session) {
            const pauseBtn = document.getElementById('stream-manual-pause-btn');
            const resumeBtn = document.getElementById('stream-manual-resume-btn');
            const finishBtn = document.getElementById('stream-manual-finish-btn');
            const cancelBtn = document.getElementById('stream-manual-cancel-btn');
            if (pauseBtn && !pauseBtn.dataset.boundManual) {
                pauseBtn.dataset.boundManual = '1';
                pauseBtn.addEventListener('click', pauseManualPlayback);
            }
            if (resumeBtn && !resumeBtn.dataset.boundManual) {
                resumeBtn.dataset.boundManual = '1';
                resumeBtn.addEventListener('click', resumeManualPlayback);
            }
            if (finishBtn && !finishBtn.dataset.boundManual) {
                finishBtn.dataset.boundManual = '1';
                finishBtn.addEventListener('click', finishManualPlayback);
            }
            if (cancelBtn && !cancelBtn.dataset.boundManual) {
                cancelBtn.dataset.boundManual = '1';
                cancelBtn.addEventListener('click', cancelManualPlayback);
            }
            const show = Boolean(session && session.is_manual && (isAdmin || isDemo) && session.key);
            if (!show) {
                currentManualSession = null;
                if (pauseBtn) pauseBtn.hidden = true;
                if (resumeBtn) resumeBtn.hidden = true;
                if (finishBtn) finishBtn.hidden = true;
                if (cancelBtn) cancelBtn.hidden = true;
                return;
            }
            currentManualSession = session;
            const isTimed = session.manual_mode === 'timed';
            const mStatus = session.manual_status || '';
            const completing = mStatus === 'completing';
            const uncertain = mStatus === 'uncertain';
            if (pauseBtn) pauseBtn.hidden = !(isTimed && !completing && !uncertain && session.state === 'playing' && mStatus !== 'superseded_by_native');
            if (resumeBtn) resumeBtn.hidden = !(isTimed && !completing && !uncertain && (mStatus === 'paused' || mStatus === 'confirmation_required'));
            if (finishBtn) finishBtn.hidden = completing;
            if (cancelBtn) {
                cancelBtn.hidden = completing;
                cancelBtn.textContent = uncertain ? 'Dismiss' : 'Cancel';
            }
        }

        async function toggleMovieSessionCowatchFor(session, btn) {
            if (!session || !session.key || !btn) return;
            const sessionKey = session.key;
            const nextMode = session.cowatch_effective ? 'exclude' : 'include';
            btn.disabled = true;
            try {
                const url = isDemo ? '/api/cowatch/session-override?demo=true' : '/api/cowatch/session-override';
                const data = await apiJson(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ session_key: sessionKey, mode: nextMode }),
                });
                if (data && data.status === 'ok') {
                    session.cowatch_override = data.cowatch_override;
                    session.cowatch_effective = Boolean(data.cowatch_effective);
                    session.cowatch_reason = data.cowatch_reason || '';
                    if (currentMovieSession && currentMovieSession.key === sessionKey) {
                        updateMovieCowatchButton(currentMovieSession);
                    } else {
                        const active = Boolean(session.cowatch_effective);
                        btn.classList.toggle('is-active', active);
                        btn.textContent = active ? '👥 Co-Watching Movie' : '👤 Solo • Co-Watch Movie';
                    }
                }
            } catch (e) {
                console.error('Error updating movie Co-Watch override:', e);
                void fetchPlayback();
            } finally {
                btn.disabled = false;
            }
        }

        async function toggleMovieSessionCowatch() {
            return toggleMovieSessionCowatchFor(currentMovieSession, document.getElementById('stream-cowatch-btn'));
        }

        function updateMovieCowatchButton(session) {
            const btn = document.getElementById('stream-cowatch-btn');
            if (!btn) return;
            if (!btn.dataset.boundCowatch) {
                btn.dataset.boundCowatch = '1';
                btn.addEventListener('click', toggleMovieSessionCowatch);
            }
            if (!session || session.is_manual || !(isAdmin || isDemo) || session.media_type !== 'movie' || !session.cowatch_available || !session.key) {
                currentMovieSession = null;
                btn.hidden = true;
                btn.classList.remove('is-active');
                return;
            }
            currentMovieSession = session;
            const active = Boolean(session.cowatch_effective);
            btn.hidden = false;
            btn.classList.toggle('is-active', active);
            btn.textContent = active ? '👥 Co-Watching Movie' : '👤 Solo • Co-Watch Movie';
            btn.title = active
                ? 'Active movie will Co-Watch on completion. Click to switch this session to Solo Only.'
                : 'Active movie is Solo Only. Click to enable Watch Together for this session.';
        }

        function handleDelegatedExtraAction(event) {
            const target = event.target && event.target.closest ? event.target.closest('[data-manual-action]') : null;
            if (!target || target.dataset.boundDirect === '1') return;
            const action = target.dataset.manualAction;
            const session = {
                key: target.dataset.sessionKey || '',
                generation: target.dataset.generation || null,
                manual_status: target.dataset.manualStatus || '',
            };
            if (action === 'pause') void pauseManualSession(session, target);
            else if (action === 'resume') void resumeManualSession(session, target);
            else if (action === 'finish') void finishManualSession(session, target);
            else if (action === 'cancel') void cancelManualSession(session, target);
        }

        function renderExtraSessions(extraSessions) {
            const container = document.getElementById('stream-extra-sessions');
            if (!container) return;
            if (!container.dataset.boundDelegated) {
                container.dataset.boundDelegated = '1';
                container.addEventListener('click', handleDelegatedExtraAction);
            }
            container.textContent = '';
            if (!Array.isArray(extraSessions) || extraSessions.length === 0) {
                container.hidden = true;
                return;
            }
            container.hidden = false;
            for (const s of extraSessions) {
                const row = document.createElement('div');
                row.className = 'playback-extra-session';
                row.setAttribute('role', 'listitem');

                const info = document.createElement('div');
                info.className = 'playback-extra-session-info';

                const meta = document.createElement('div');
                meta.className = 'playback-extra-session-meta';

                const badge = document.createElement('span');
                badge.className = 'playback-extra-session-badge';
                if (s.is_manual) {
                    badge.textContent = manualActiveLabels.get(s.manual_status)
                        ?? (s.manual_mode === 'start_only' ? 'Manual Playback — Start-Only' : 'Manual Playback — Timed');
                } else {
                    badge.textContent = playbackStateLabels.get(s.state) ?? 'Paused';
                }
                meta.appendChild(badge);

                const userDev = document.createElement('span');
                userDev.className = 'playback-user-device';
                const devStr = (isAdmin && s.player) ? (` on ${s.player}${s.device ? ' (' + s.device + ')' : ''}`) : '';
                userDev.textContent = `• ${s.username || ''}${devStr}`;
                meta.appendChild(userDev);
                info.appendChild(meta);

                const titleEl = document.createElement('div');
                titleEl.className = 'playback-extra-session-title';
                titleEl.textContent = s.title || '';
                info.appendChild(titleEl);

                const progEl = document.createElement('div');
                progEl.className = 'playback-extra-session-progress';
                const progAvailable = s.progress_available !== false && Number.isFinite(s.progress);
                if (s.is_manual) {
                    if (s.manual_mode === 'timed' && s.runtime_ms > 0) {
                        const rem = s.remaining_str ? ` • ${s.remaining_str}` : '';
                        progEl.textContent = `Estimated ${s.progress.toFixed(1)}%${rem}`;
                    } else {
                        progEl.textContent = s.remaining_str || 'Progress unavailable';
                    }
                } else if (progAvailable) {
                    const rem = s.remaining_str ? ` • ${s.remaining_str}` : '';
                    progEl.textContent = `${s.progress.toFixed(1)}%${rem}`;
                } else {
                    progEl.textContent = 'Progress unavailable';
                }
                info.appendChild(progEl);
                row.appendChild(info);

                const actions = document.createElement('div');
                actions.className = 'playback-actions';
                const sessionTitle = s.title || 'session';
                if (s.is_manual && (isAdmin || isDemo) && s.key) {
                    const isTimed = s.manual_mode === 'timed';
                    const mStatus = s.manual_status || '';
                    const completing = mStatus === 'completing';
                    const uncertain = mStatus === 'uncertain';
                    const makeBtn = (label, cls, actionName, handler) => {
                        const btn = document.createElement('button');
                        btn.type = 'button';
                        btn.className = cls;
                        btn.textContent = label;
                        btn.dataset.manualAction = actionName;
                        btn.dataset.sessionKey = s.key;
                        btn.dataset.generation = s.generation || '';
                        btn.dataset.manualStatus = mStatus;
                        btn.dataset.boundDirect = '1';
                        btn.setAttribute('aria-label', `${label} ${sessionTitle}`);
                        btn.addEventListener('click', () => handler(s, btn));
                        return btn;
                    };
                    if (!completing && !uncertain) {
                        if (isTimed && s.state === 'playing' && mStatus !== 'superseded_by_native') {
                            actions.appendChild(makeBtn('Pause', 'btn-sm playback-manual-btn', 'pause', pauseManualSession));
                        }
                        if (isTimed && (mStatus === 'paused' || mStatus === 'confirmation_required')) {
                            actions.appendChild(makeBtn('Resume', 'btn-sm playback-manual-btn', 'resume', resumeManualSession));
                        }
                    }
                    if (!completing) {
                        actions.appendChild(makeBtn('Finish Now', 'btn-sm playback-manual-btn playback-manual-btn-primary', 'finish', finishManualSession));
                        const cancelLabel = uncertain ? 'Dismiss' : 'Cancel';
                        actions.appendChild(makeBtn(cancelLabel, 'btn-sm playback-manual-btn playback-manual-btn-danger', 'cancel', cancelManualSession));
                    }
                } else if (!s.is_manual && (isAdmin || isDemo) && s.media_type === 'movie' && s.cowatch_available && s.key) {
                    const cwBtn = document.createElement('button');
                    cwBtn.type = 'button';
                    const active = Boolean(s.cowatch_effective);
                    cwBtn.className = active ? 'btn-sm playback-cowatch-btn is-active' : 'btn-sm playback-cowatch-btn';
                    cwBtn.textContent = active ? '👥 Co-Watching Movie' : '👤 Solo • Co-Watch Movie';
                    cwBtn.addEventListener('click', () => toggleMovieSessionCowatchFor(s, cwBtn));
                    actions.appendChild(cwBtn);
                }

                const link = document.createElement('a');
                link.href = safeTraktHref(s.trakt_url);
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.className = 'btn-sm playback-link';
                link.textContent = 'View on Trakt ↗';
                actions.appendChild(link);
                row.appendChild(actions);

                container.appendChild(row);
            }
        }

        async function fetchPlayback() {
            const request = ++playbackRequest;
            try {
                const url = isDemo ? '/api/playback?demo=true' : '/api/playback';
                const data = await apiJson(url, { cancelKey: 'playback:poll' });
                if (request === playbackRequest && data && ('active_sessions' in data || 'recently_finished' in data)) {
                    renderPlayback(data);
                }
            } catch (e) {
                if (isAbortError(e)) return;
                console.error('Error fetching playback:', e);
            }
        }

        function renderPlayback(data) {
            const card = document.getElementById('active-playback-card');
            if (!card) return;
            const sessions = data.active_sessions || [];
            const posterImg = document.getElementById('stream-poster-img');
            const posterFallback = document.getElementById('stream-poster-fallback');
            const backdropEl = document.getElementById('stream-ambient-backdrop');
            const progressLabel = document.getElementById('stream-progress-label');
            const progressText = document.getElementById('stream-progress-text');
            const progressTrack = document.getElementById('stream-progress-track');
            const progressBar = document.getElementById('stream-progress-bar');
            const thresholdStatus = document.getElementById('stream-threshold-status');
            const deliveryStatus = document.getElementById('stream-delivery-status');
            if (progressLabel) progressLabel.textContent = 'Playback Progress';
            if (thresholdStatus) thresholdStatus.textContent = '';
            if (deliveryStatus) {
                deliveryStatus.textContent = '';
                deliveryStatus.hidden = true;
            }
            const session = sessions[0] || data.recently_finished;
            const progressAvailable = session && session.progress_available !== false && Number.isFinite(session.progress);
            if (session && session.is_manual) {
                const isTimed = session.manual_mode === 'timed' && session.runtime_ms > 0;
                if (progressLabel) {
                    progressLabel.textContent = isTimed ? 'Manual playback — estimated progress' : 'Manual playback — no timer';
                }
                if (progressTrack) progressTrack.hidden = !isTimed;
                if (isTimed) {
                    const rem = sessions.length && session.remaining_str ? ` • ${session.remaining_str}` : '';
                    if (progressText) progressText.textContent = `Estimated ${session.progress.toFixed(1)}%${rem}`;
                    if (progressBar) progressBar.style.width = `${session.progress}%`;
                } else {
                    if (progressText) progressText.textContent = session.remaining_str || 'Progress unavailable';
                    if (progressBar) progressBar.style.width = '0%';
                }
            } else if (session) {
                if (progressTrack) progressTrack.hidden = !progressAvailable;
                const remainingTime = sessions.length && session.remaining_str ? ` • ${session.remaining_str}` : '';
                let label = '';
                if (session.progress_estimated) {
                    label = session.progress_stale ? 'Stale estimate ' : 'Estimated ';
                } else if (session.progress_stale) {
                    label = 'Last measured ';
                }
                if (progressText) {
                    progressText.textContent = progressAvailable
                        ? `${label}${session.progress.toFixed(1)}%${remainingTime}`
                        : 'Progress unavailable';
                }
                if (progressBar) progressBar.style.width = progressAvailable ? `${session.progress}%` : '0%';
            }

            if (sessions.length > 0) {
                const s = sessions[0];
                card.hidden = false;
                card.classList.remove('playback-state-playing', 'playback-state-paused', 'playback-state-finished');
                card.classList.add(s.state === 'playing' ? 'playback-state-playing' : 'playback-state-paused');
                let badgeLabel;
                if (s.is_manual) {
                    badgeLabel = manualActiveLabels.get(s.manual_status)
                        ?? (s.manual_mode === 'start_only' ? 'Manual Playback — Start-Only' : 'Manual Playback — Timed');
                } else {
                    badgeLabel = playbackStateLabels.get(s.state) ?? 'Paused';
                }
                document.getElementById('stream-state-badge').textContent = badgeLabel;
                const devStr = (isAdmin && s.player) ? (` on ${s.player}${s.device ? ' (' + s.device + ')' : ''}`) : '';
                document.getElementById('stream-user-device').textContent = `• ${s.username}${devStr}`;
                document.getElementById('stream-title').textContent = s.title;
                document.getElementById('stream-trakt-link').href = safeTraktHref(s.trakt_url);
                updateMovieCowatchButton(s);
                updateManualControlButtons(s);
                const threshold = Number(s.media_type === 'movie' ? card.dataset.movieThreshold : card.dataset.episodeThreshold);
                if (s.is_manual && thresholdStatus) {
                    const parts = [];
                    if (s.manual_mode === 'timed' && s.runtime_ms > 0) {
                        const effThresh = Number(s.threshold_percent) || threshold;
                        parts.push(`Runtime: ${formatMinutes(s.runtime_ms)}`);
                        parts.push(`Elapsed: ${formatMinutes(s.elapsed_ms)}`);
                        parts.push(`Threshold: ${effThresh}%`);
                    } else if (s.manual_status === 'legacy_stuck') {
                        parts.push('Legacy manual session — no auto-completion scheduled');
                    } else {
                        parts.push('Start-only mode — use Finish Now or Mark Watched to record history');
                    }
                    if (isAdmin || isDemo) {
                        if (Array.isArray(s.selected_trackers)) {
                            parts.push(`Targets: ${s.selected_trackers.length ? s.selected_trackers.join(', ') : 'none'}`);
                        } else {
                            parts.push('Targets: all enabled');
                        }
                        parts.push(s.cowatch_intended ? 'Co-Watch' : 'Solo');
                    }
                    thresholdStatus.textContent = parts.join(' · ');
                } else if (progressAvailable && thresholdStatus && Number.isFinite(threshold)) {
                    const remaining = Math.round(Math.max(0, threshold - s.progress) * 10) / 10;
                    const measurementBelowThreshold = s.observed_offset_ms * 100 < threshold * s.duration_ms;
                    let detail;
                    if (s.progress_stale) {
                        detail = 'awaiting a fresh measurement';
                    } else if (s.progress_estimated && remaining === 0 && measurementBelowThreshold) {
                        detail = 'reached by estimate';
                    } else {
                        detail = `${remaining} percentage points remaining`;
                        if (s.state === 'playing' && s.duration_ms > 0 && remaining > 0) {
                            const minutes = Math.floor(Math.round(s.duration_ms / 1000 * remaining / 100) / 60);
                            detail += ` · about ${minutes}m to threshold`;
                        }
                    }
                    thresholdStatus.textContent = `Threshold: ${threshold}% · ${detail}`;
                }
                if (deliveryStatus) {
                    let deliveryNote = '';
                    if (s.is_manual) {
                        if (s.manual_status === 'confirmation_required') {
                            deliveryNote = 'Confirmation required before finishing or resuming';
                        } else if (s.manual_status === 'legacy_stuck') {
                            deliveryNote = 'Legacy session detected · confirm Finish Now or Cancel';
                        } else if (s.manual_status === 'uncertain') {
                            deliveryNote = 'Previous completion was interrupted · check history before Finish Now or Dismiss';
                        } else if (s.manual_status === 'superseded_by_native') {
                            deliveryNote = 'Held because native playback started for this item';
                        } else if (s.manual_status === 'completion_due') {
                            deliveryNote = 'Completion threshold reached · awaiting worker delivery';
                        }
                    } else if (s.state === 'ending') {
                        deliveryNote = 'Completion deferred · waiting for Plex verification';
                    } else if (!progressAvailable && s.progress_state === 'unknown') {
                        deliveryNote = 'Playback detected · awaiting Plex progress measurement';
                    }
                    deliveryStatus.textContent = deliveryNote;
                    deliveryStatus.hidden = !deliveryNote;
                }

                // Poster & Ambient Backdrop Update
                const pUrl = s.poster_url || (s.ids && s.ids.imdb ? `https://images.metahub.space/poster/medium/${s.ids.imdb}/img` : null);
                const bUrl = s.backdrop_url || (s.ids && s.ids.imdb ? `https://images.metahub.space/background/medium/${s.ids.imdb}/img` : pUrl);
                if (posterImg && posterFallback) {
                    if (pUrl) {
                        posterImg.src = pUrl;
                        posterImg.hidden = false;
                        posterFallback.hidden = true;
                    } else {
                        posterImg.hidden = true;
                        posterFallback.hidden = false;
                    }
                }
                if (backdropEl) {
                    if (bUrl) {
                        backdropEl.style.backgroundImage = `url('${bUrl}')`;
                    } else {
                        backdropEl.style.backgroundImage = 'none';
                        backdropEl.style.backgroundImage = 'radial-gradient(circle at top right, var(--accent-glow, rgba(56, 189, 248, 0.3)), transparent 60%)';
                    }
                }
                renderExtraSessions(sessions.slice(1));
            } else if (data.recently_finished) {
                const f = data.recently_finished;
                card.hidden = false;
                card.classList.remove('playback-state-playing', 'playback-state-paused', 'playback-state-finished');
                card.classList.add('playback-state-finished');
                document.getElementById('stream-state-badge').textContent = f.is_manual
                    ? (manualFinishedLabels.get(f.manual_status) ?? 'Manual Playback — Ended')
                    : 'Playback Ended';
                const fDevStr = (isAdmin && f.player) ? (` on ${f.player}`) : '';
                document.getElementById('stream-user-device').textContent = `• ${f.username}${fDevStr}`;
                document.getElementById('stream-title').textContent = f.title;
                document.getElementById('stream-trakt-link').href = safeTraktHref(f.trakt_url);
                if (deliveryStatus && f.is_manual && f.remaining_str) {
                    deliveryStatus.textContent = f.remaining_str;
                    deliveryStatus.hidden = false;
                }
                updateMovieCowatchButton(null);
                updateManualControlButtons(null);
                renderExtraSessions([]);

                // Poster & Ambient Backdrop Update
                const pUrl = f.poster_url;
                const bUrl = f.backdrop_url || pUrl;
                if (posterImg && posterFallback) {
                    if (pUrl) {
                        posterImg.src = pUrl;
                        posterImg.hidden = false;
                        posterFallback.hidden = true;
                    } else {
                        posterImg.hidden = true;
                        posterFallback.hidden = false;
                    }
                }
                if (backdropEl) {
                    if (bUrl) {
                        backdropEl.style.backgroundImage = `url('${bUrl}')`;
                    } else {
                        backdropEl.style.backgroundImage = 'none';
                        backdropEl.style.backgroundImage = 'radial-gradient(circle at top right, var(--accent-glow, rgba(56, 189, 248, 0.3)), transparent 60%)';
                    }
                }
            } else {
                updateMovieCowatchButton(null);
                updateManualControlButtons(null);
                renderExtraSessions([]);
                card.hidden = true;
            }
        }
});

// ---- activity.js ----
__registerModule('./activity.js', (__exports, __require, __export) => {
    __export(__exports, { toggleQueueInspector: () => toggleQueueInspector, loadQueueInspector: () => loadQueueInspector, getAllEvents: () => getAllEvents, toggleAutoRefresh: () => toggleAutoRefresh, applyFixMatchCandidate: () => applyFixMatchCandidate, changeEventsPageSize: () => changeEventsPageSize, clearHistory: () => clearHistory, closeFixMatchModal: () => closeFixMatchModal, fetchEvents: () => fetchEvents, isFailedEvent: () => isFailedEvent, nextEventsPage: () => nextEventsPage, openFixMatchModal: () => openFixMatchModal, openFixMatchWithPrefill: () => openFixMatchWithPrefill, prevEventsPage: () => prevEventsPage, renderRows: () => renderRows, retryEventDelivery: () => retryEventDelivery, retryQueue: () => retryQueue, searchFixMatchCatalog: () => searchFixMatchCatalog, setActivityFilter: () => setActivityFilter, setActivitySearch: () => setActivitySearch, setActivityUser: () => setActivityUser, submitFixMatchResend: () => submitFixMatchResend, toggleActivityGroup: () => toggleActivityGroup, toggleEventDetails: () => toggleEventDetails, toggleFixMatchFields: () => toggleFixMatchFields });
    const { apiFetch, apiJson, encodeURIComponentForInlineJs, escapeHtml, isAbortError, isAdmin, isDemo } = __require('./api.js');
    const updateSetupChecklist = (...__args) => __omniExports['./command_palette.js'].updateSetupChecklist(...__args);
    const { openUnlockModal } = __require('./core.js');
    const { fetchPlayback } = __require('./playback.js');
    const setLiveStreamEnabled = (...__args) => __omniExports['./stream.js'].setLiveStreamEnabled(...__args);
    const { closeModal, confirmAction, openModal, paginateList, renderDecisionTrace, setStatusBanner } = __require('./ui.js');

        let allEvents = null;
        let eventsCurrentPage = 1;
        let eventsPageSize = 10;
        let lastRenderedTotal = null;
        const ACTIVITY_VIEW_KEY = 'omniscrobble_activity_view';
        const activityFilters = { type: 'all', status: 'all', sourceType: 'all', view: 'grouped', search: '', user: '' };
        try {
            const savedView = localStorage.getItem(ACTIVITY_VIEW_KEY);
            if (savedView === 'grouped' || savedView === 'all') {
                activityFilters.view = savedView;
            }
        } catch (_err) {
            // ignore storage errors
        }

        function syncActivityViewChips() {
            const viewGroup = document.querySelector('#card-activity .activity-filter-group[aria-label="Activity view"]');
            viewGroup?.querySelectorAll('.activity-filter-chip').forEach((chip) => {
                const isMatch = chip.getAttribute('onclick')?.includes(`'view', '${activityFilters.view}'`);
                chip.setAttribute('aria-pressed', String(Boolean(isMatch)));
            });
        }
        let activityBaselineReady = false;
        const activityFreshKeys = new Set();
        const queuePageSize = 20;
        let queuePage = 0;
        let queueLoad = 0;
        let queueCountdownTimer;

        function updateQueueCountdowns() {
            for (const cell of document.querySelectorAll('#queue-inspector-rows [data-next-check]')) {
                const nextCheck = Number(cell.dataset.nextCheck);
                const seconds = Math.ceil(nextCheck - Date.now() / 1000);
                cell.textContent = seconds > 0 ? `In ${seconds}s` : 'Due';
            }
        }

        function toggleQueueInspector(open) {
            clearInterval(queueCountdownTimer);
            if (open) {
                loadQueueInspector();
                queueCountdownTimer = setInterval(updateQueueCountdowns, 1000);
            }
        }

        async function loadQueueInspector(pageChange = 0) {
            const notice = document.getElementById('queue-inspector-status');
            const rows = document.getElementById('queue-inspector-rows');
            if (isDemo || !isAdmin) {
                rows.replaceChildren();
                notice.textContent = isDemo ? 'Queue inspection is available on a configured instance.'
                    : 'Unlock admin mode to inspect the offline queue.';
                return;
            }
            const request = ++queueLoad;
            const page = pageChange ? Math.max(0, queuePage + pageChange) : 0;
            const filter = document.getElementById('queue-inspector-filter').value;
            const previous = document.getElementById('queue-inspector-prev');
            const next = document.getElementById('queue-inspector-next');
            previous.disabled = next.disabled = true;
            rows.replaceChildren();
            notice.textContent = 'Loading queue…';
            try {
                const { items, has_more: hasMore } = await apiJson(
                    `/api/queue/items?status=${filter}&limit=${queuePageSize}&offset=${page * queuePageSize}`,
                    { cache: 'no-store' }
                );
                if (request !== queueLoad) return;
                queuePage = page;
                notice.textContent = items.length ? `Queue page ${page + 1}` : 'No matching queue items.';
                for (const item of items) {
                    const row = rows.insertRow();
                    const fields = [
                        item.username ? `#${item.id} ${item.label} · ${item.username}` : item.label,
                        item.status
                            .replace('repair_required', 'identity repair required')
                            .replace('confirm_required', 'confirmation required'),
                        item.retry_count ?? '—',
                        item.created_at ? new Date(item.created_at * 1000).toLocaleString() : '—',
                    ];
                    for (const field of fields) row.insertCell().textContent = field;
                    const nextCheck = row.insertCell();
                    if (item.next_retry_at) nextCheck.dataset.nextCheck = item.next_retry_at;
                    else nextCheck.textContent = '—';
                    if (item.last_error) row.cells[1].title = item.last_error;
                    const actions = document.createElement('div');
                    actions.className = 'queue-inspector-actions';
                    row.insertCell().append(actions);
                    if (item.can_repair) {
                        const repairBtn = document.createElement('button');
                        repairBtn.type = 'button';
                        repairBtn.className = 'btn-sm';
                        repairBtn.textContent = 'Fix Match';
                        repairBtn.setAttribute('aria-label', `Fix match for queue item ${item.id}`);
                        repairBtn.addEventListener('click', () => {
                            if (item.event_id && (allEvents || []).some((ev) => String(ev.event_id || '') === String(item.event_id))) {
                                openFixMatchModal(item.event_id);
                            } else {
                                openFixMatchWithPrefill({
                                    eventId: item.event_id || '',
                                    queueItemId: item.id,
                                    mediaType: 'movie',
                                    title: '',
                                    watchedAt: item.watched_at || '',
                                    subtitle: `Repair queue item #${item.id}. Original watch timestamp is preserved.`,
                                });
                            }
                        });
                        actions.append(repairBtn);
                    }
                    for (const [label, allowed] of [['Retry', item.can_retry], ['Discard', item.can_discard]]) {
                        if (!allowed) continue;
                        const button = document.createElement('button');
                        button.type = 'button';
                        button.className = 'btn-sm';
                        button.textContent = label;
                        button.setAttribute('aria-label', `${label} queue item ${item.id}`);
                        button.addEventListener('click', () => changeQueueItem(item, label, button, notice));
                        actions.append(button);
                    }
                }
                previous.disabled = page === 0;
                next.disabled = !hasMore;
                updateQueueCountdowns();
            } catch (error) {
                if (request === queueLoad) notice.textContent = error.message;
            }
        }

        async function changeQueueItem(item, label, button, notice) {
            const retry = label === 'Retry';
            const confirmDuplicate = item.status === 'confirm_required';
            button.disabled = true;
            try {
                if ((!retry || confirmDuplicate) && !(await confirmAction(retry
                    ? 'This retry may duplicate watched history. Retry anyway?'
                    : 'Discard this item from the offline queue?'))) return;
                const path = `/api/queue/items/${item.id}`;
                await apiJson(retry ? `${path}/retry` : path, retry
                    ? { method: 'POST', json: { confirm_duplicate_history: confirmDuplicate } }
                    : { method: 'DELETE' });
                await loadQueueInspector();
                await fetchEvents();
            } catch (error) {
                notice.textContent = error.message;
            } finally {
                button.disabled = false;
            }
        }

        function getAllEvents() {
            return allEvents;
        }

        Object.defineProperty(window, 'allEvents', {
            configurable: true,
            get: () => allEvents,
            set: (value) => { allEvents = value; },
        });

        function setActivityFilter(group, value, button) {
            activityFilters[group] = value;
            if (group === 'view') {
                try {
                    localStorage.setItem(ACTIVITY_VIEW_KEY, value);
                } catch (_err) {
                    // ignore storage errors
                }
            }
            if (button) {
                const parent = button.closest('.activity-filter-group');
                parent?.querySelectorAll('.activity-filter-chip').forEach((chip) => chip.setAttribute('aria-pressed', String(chip === button)));
            }
            eventsCurrentPage = 1;
            renderRows();
        }

        function setActivitySearch(value) {
            activityFilters.search = String(value || '').trim().toLowerCase();
            eventsCurrentPage = 1;
            renderRows();
        }

        function setActivityUser(value) {
            activityFilters.user = String(value || '');
            eventsCurrentPage = 1;
            renderRows();
        }

        function updateActivityUsers(events) {
            const select = document.getElementById('activity-user-filter');
            if (!select) return;
            const selected = activityFilters.user;
            const users = Array.from(new Set(events.map((ev) => String(ev.user || '')).filter(Boolean))).sort((a, b) => a.localeCompare(b));
            select.replaceChildren(new Option('All users', ''));
            users.forEach((user) => select.add(new Option(user, user)));
            select.value = users.includes(selected) ? selected : '';
            activityFilters.user = select.value;
        }

        function isQueuedEvent(ev) {
            const deliveryStatus = String(ev.delivery_status || '').toLowerCase();
            const status = String(ev.result_status || '').toLowerCase();
            const trackerStates = Object.values(ev.tracker_delivery || {}).map((s) => String(s || '').toLowerCase());
            const cowatchState = String(ev.cowatch_status?.status || '').toLowerCase();
            return (
                deliveryStatus === 'queued'
                || deliveryStatus === 'deferred'
                || status === 'queued'
                || status === 'deferred'
                || trackerStates.includes('queued')
                || trackerStates.includes('deferred')
                || ['queued', 'scheduled'].includes(cowatchState)
            );
        }

        function isFailedEvent(ev) {
            const deliveryStatus = String(ev.delivery_status || '').toLowerCase();
            const status = String(ev.result_status || '').toLowerCase();
            const trackerStates = Object.values(ev.tracker_delivery || {}).map((s) => String(s || '').toLowerCase());
            const cowatchState = String(ev.cowatch_status?.status || '').toLowerCase();
            return (
                deliveryStatus === 'failed'
                || deliveryStatus === 'partial'
                || status === 'error'
                || status === 'failed'
                || status === '429'
                || /^4\d\d$/.test(status)
                || /^5\d\d$/.test(status)
                || trackerStates.includes('failed')
                || ['failed', 'partial'].includes(cowatchState)
            );
        }

        function isSuccessEvent(ev) {
            if (isFailedEvent(ev) || isQueuedEvent(ev)) return false;
            const deliveryStatus = String(ev.delivery_status || '').toLowerCase();
            const status = String(ev.result_status || '').toLowerCase();
            const trackerStates = Object.values(ev.tracker_delivery || {}).map((s) => String(s || '').toLowerCase());
            return (
                deliveryStatus === 'success'
                || status === 'ok'
                || status === 'success'
                || status === '200'
                || status === '201'
                || trackerStates.includes('success')
            );
        }

        function getBaseFilteredActivityEvents(events) {
            return events.filter((ev) => {
                const type = String(ev.type || ev.media_payload?.media_type || '').toLowerCase();
                if (activityFilters.user && String(ev.user || '') !== activityFilters.user) return false;
                if (activityFilters.sourceType !== 'all' && String(ev.source_type || '') !== activityFilters.sourceType) return false;
                if (activityFilters.type === 'movie' && !['movie', 'film'].includes(type)) return false;
                if (activityFilters.type === 'tv' && !['episode', 'show', 'series', 'tv'].includes(type)) return false;
                if (activityFilters.type === 'anime' && !(ev.is_anime || ev.media_payload?.is_anime || type.includes('anime'))) return false;
                if (activityFilters.search) {
                    const haystack = `${ev.title || ''} ${ev.user || ''}`.toLowerCase();
                    if (!haystack.includes(activityFilters.search)) return false;
                }
                return true;
            });
        }

        function filterEventsByStatus(events) {
            return events.filter((ev) => {
                if (activityFilters.status === 'queued' && !isQueuedEvent(ev)) return false;
                if (activityFilters.status === 'failed' && !isFailedEvent(ev)) return false;
                if (activityFilters.status === 'success' && !isSuccessEvent(ev)) return false;
                return true;
            });
        }

        function updateStatusFilterCounts(baseEvents) {
            const counts = {
                all: baseEvents.length,
                success: 0,
                queued: 0,
                failed: 0,
            };
            for (const ev of baseEvents) {
                if (isSuccessEvent(ev)) counts.success++;
                if (isQueuedEvent(ev)) counts.queued++;
                if (isFailedEvent(ev)) counts.failed++;
            }
            for (const [key, count] of Object.entries(counts)) {
                const el = document.querySelector(`[data-status-count="${key}"]`);
                if (el) el.textContent = `(${count})`;
            }
        }

        function groupActivityEvents(events) {
            if (activityFilters.view === 'all') {
                return events.map((ev) => ({ primary: ev, groupEvents: [ev] }));
            }
            const groups = [];
            for (const ev of events) {
                const key = [
                    String(ev.title || '').trim().toLowerCase(),
                    String(ev.user || '').trim().toLowerCase(),
                    String(ev.type || ev.media_payload?.media_type || '').trim().toLowerCase(),
                    String(ev.server || 'plex').trim().toLowerCase(),
                    String(ev.source_type || '').trim().toLowerCase(),
                ].join('\0');
                const last = groups[groups.length - 1];
                if (last && last.key === key) {
                    last.groupEvents.push(ev);
                } else {
                    groups.push({ key, primary: ev, groupEvents: [ev] });
                }
            }
            return groups;
        }

        function formatActivityActionText(ev) {
            const cleanAction = formatActionLabel(ev.action || '');
            const prog = ev.progress ? String(ev.progress).trim() : '';
            if (prog && !cleanAction.includes(prog) && !cleanAction.includes('(') && cleanAction.toLowerCase() !== 'collection' && cleanAction.toLowerCase() !== 'ignored') {
                return `${cleanAction} (${prog})`;
            }
            return cleanAction;
        }

        function toggleActivityGroup(groupId) {
            const row = document.getElementById(groupId);
            const button = document.querySelector(`[data-activity-group-toggle="${groupId}"]`);
            if (!row || !button) return;
            const willOpen = row.hidden;
            row.hidden = !willOpen;
            button.setAttribute('aria-expanded', String(willOpen));
        }

        function activityEventKey(ev) {
            return `${ev.timestamp || ''}|${ev.title || ''}|${ev.action || ''}|${ev.user || ''}`;
        }

        function showActivityToast(ev) {
            const region = document.getElementById('activity-toast-region');
            if (!region) return;
            const toast = document.createElement('div');
            toast.className = 'activity-toast';
            toast.textContent = `New activity: ${ev.title || 'Media event'}`;
            region.appendChild(toast);
            window.setTimeout(() => toast.remove(), 4500);
        }

        function formatActionLabel(rawAction) {
            if (!rawAction) return '';
            const clean = String(rawAction).trim();
            if (clean === 'scrobble_start') return 'play';
            if (clean === 'scrobble_pause') return 'pause';
            if (clean === 'scrobble_resume') return 'resume';
            if (clean === 'scrobble_stop') return 'scrobble';
            if (clean === 'mark_watched') return 'scrobble';
            if (clean === 'manual_scrobble') return 'manual';
            if (clean === 'manual_start') return 'manual play';
            if (clean === 'playback_stopped') return 'stop';
            if (clean === 'test_webhook') return 'test';
            if (clean === 'none') return 'ignored';
            return clean;
        }

        function shouldDisplayCowatchBadge(action, resultStatus, progress) {
            const act = String(action || '').toLowerCase().trim();
            const status = String(resultStatus || '').toLowerCase().trim();
            const prog = String(progress || '').trim();
            if (status === 'ignored' || status === 'error' || prog === '0.0%') {
                return false;
            }
            return act.startsWith('mark_watched') || act.startsWith('scrobble_stop') || act.startsWith('test_webhook') || act === 'scrobble' || act === 'watched';
        }

        function renderStatusBadge(action, resultStatus, progress, cowatchStatus, deliveryStatus) {
            const rawAct = String(action || '').toLowerCase().trim();
            const cleanAct = formatActionLabel(rawAct).toLowerCase();
            const stat = String(resultStatus || '').toLowerCase().trim();
            const cw = cowatchStatus;

            if (deliveryStatus === 'partial') {
                return '<span class="activity-status-badge activity-status-failed" title="Some destinations succeeded while others failed or remain queued">! Partial delivery</span>';
            }

            if (cw && cw.synced && shouldDisplayCowatchBadge(action, resultStatus, progress)) {
                const targetTxt = cw.target ? `@${cw.target}` : 'partner';
                const reasonTxt = escapeHtml(cw.reason || 'Shared show whitelist match');
                return `<span class="activity-status-badge activity-status-cowatch" title="Synced to ${escapeHtml(targetTxt)}: ${reasonTxt}">👥 Co-Watched</span>`;
            }

            if (cw && cw.status === 'scheduled') {
                return '<span class="activity-status-badge activity-status-queued" title="Co-Watch sync is running">⏳ Co-Watch pending</span>';
            }
            if (cw && cw.status === 'queued') {
                return '<span class="activity-status-badge activity-status-queued" title="Co-Watch history is waiting for retry">⏳ Co-Watch queued</span>';
            }
            if (cw && cw.status === 'partial') {
                return '<span class="activity-status-badge activity-status-failed" title="Some Co-Watch destinations did not sync">! Co-Watch partial</span>';
            }
            if (cw && cw.status === 'failed') {
                return '<span class="activity-status-badge activity-status-failed" title="Co-Watch sync failed">✕ Co-Watch failed</span>';
            }

            if (stat === 'ok' || stat === 'success' || stat === '200' || stat === '201') {
                let label = '✓ OK';
                let tooltip = 'Action successful';
                if (cleanAct === 'scrobble' || cleanAct === 'manual' || rawAct.startsWith('mark_watched') || rawAct.startsWith('scrobble_stop') || rawAct.startsWith('manual_scrobble')) {
                    label = '✓ Scrobbled';
                    if (cw && cw.reason) {
                        tooltip = `Scrobbled (Solo: ${escapeHtml(cw.reason)})`;
                    } else {
                        tooltip = 'Scrobbled to connected trackers';
                    }
                } else if (cleanAct === 'collection' || rawAct === 'collection') {
                    label = '✓ Added';
                    tooltip = 'Added to collection';
                } else if (cleanAct === 'rate' || rawAct.startsWith('rate')) {
                    label = '✓ Rated';
                    tooltip = 'Rating synchronized';
                }
                return `<span class="activity-status-badge activity-status-success" title="${tooltip}">${label}</span>`;
            }

            if (stat === 'ignored') {
                return '<span class="activity-status-badge activity-status-ignored" title="Playback or event skipped">Ignored</span>';
            }

            if (stat === 'queued') {
                return '<span class="activity-status-badge activity-status-queued" title="Saved to offline retry queue">⏳ Queued</span>';
            }

            if (stat === 'deferred') {
                return '<span class="activity-status-badge activity-status-queued" title="Completion deferred pending verified progress">⏳ Deferred</span>';
            }

            if (stat === 'error' || stat === 'failed' || stat === '429' || /^4\d\d$/.test(stat) || /^5\d\d$/.test(stat)) {
                return '<span class="activity-status-badge activity-status-failed" title="Action failed">✕ Failed</span>';
            }

            return `<span class="activity-status-badge activity-status-unknown">${escapeHtml(resultStatus)}</span>`;
        }

        function renderTrackerDeliveryBadges(delivery) {
            const labels = { trakt: 'TRK', simkl: 'SKL', anilist: 'ANL', mal: 'MAL', myanimelist: 'MAL', tmdb: 'TMDB', letterboxd: 'LBD' };
            const states = {
                success: ['✓', 'Delivered', 'success'], queued: ['⌛', 'Queued for retry', 'queued'],
                deferred: ['⌛', 'Deferred pending verification', 'queued'],
                failed: ['×', 'Delivery failed', 'failed'], skipped: ['—', 'Not applicable to this event', 'skipped']
            };
            const badges = Object.entries(delivery || {}).map(([tracker, status]) => {
                const label = labels[String(tracker).toLowerCase()];
                const state = states[String(status).toLowerCase()];
                if (!label || !state) return '';
                const description = label === 'LBD' && state[2] === 'success'
                    ? 'Saved to local Letterboxd CSV diary' : state[1];
                const title = `${label}: ${description}`;
                return `<span class="tracker-delivery-badge tracker-delivery-${state[2]}" title="${escapeHtml(title)}" aria-label="${escapeHtml(title)}">${label} ${state[0]}</span>`;
            }).join('');
            return badges ? `<span class="tracker-delivery-badges" aria-label="Tracker delivery">${badges}</span>` : '';
        }

        function toggleEventDetails(eventId) {
            const row = document.getElementById(`event-details-${eventId}`);
            const button = document.querySelector(`[data-event-detail-toggle="${eventId}"]`);
            if (!row || !button) return;
            const willOpen = row.hidden;
            row.hidden = !willOpen;
            button.setAttribute('aria-expanded', String(willOpen));
            button.textContent = willOpen ? 'Hide details' : 'Details';
        }

        async function retryEventDelivery(eventId, queueItemId, eventType, button) {
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            const duplicateRisk = ['sync_history', 'scrobble_stop', 'simkl_sync_history', 'simkl_scrobble_stop'].includes(String(eventType || ''));
            if (duplicateRisk && !confirmAction('This retry could create duplicate watch history if the tracker accepted the original request before the connection failed. Retry anyway?')) return;
            if (button) button.disabled = true;
            try {
                const response = await apiFetch(`/api/events/${encodeURIComponent(eventId)}/retry`, {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({queue_item_id: queueItemId, confirm_duplicate_history: duplicateRisk}),
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Could not retry this destination.');
                await fetchEvents();
            } catch (error) {
                if (button) button.disabled = false;
                alert(error.message || 'Could not retry this destination.');
            }
        }

        function renderRows(events) {
            if (events !== undefined && events !== null) {
                const previous = allEvents || [];
                const previousKeys = new Set(previous.map(activityEventKey));
                const incoming = events;
                const autoRefresh = document.getElementById('auto-refresh-toggle')?.checked;
                if (activityBaselineReady && autoRefresh) {
                    incoming.filter((ev) => !previousKeys.has(activityEventKey(ev))).slice(0, 3).forEach((ev) => {
                        activityFreshKeys.add(activityEventKey(ev));
                        showActivityToast(ev);
                    });
                }
                allEvents = events;
                activityBaselineReady = true;
                updateActivityUsers(allEvents);
            }
            const tbody = document.getElementById('events-tbody');
            syncActivityViewChips();
            const colSpan = isAdmin ? 7 : 6;
            const allItems = allEvents || [];
            const baseFiltered = getBaseFilteredActivityEvents(allItems);
            updateStatusFilterCounts(baseFiltered);
            const items = filterEventsByStatus(baseFiltered);
            const displayItems = groupActivityEvents(items);
            const total = displayItems.length;
            lastRenderedTotal = total;

            const pageInfo = document.getElementById('events-page-info');
            const pageNum = document.getElementById('events-page-num');
            const prevBtn = document.getElementById('events-prev-btn');
            const nextBtn = document.getElementById('events-next-btn');

            if (total === 0) {
                const message = allItems.length ? 'No events match these filters.' : 'No scrobble events received yet. Start playing media on Plex, Jellyfin, or Emby to test!';
                tbody.innerHTML = `<tr><td colspan="${colSpan}" class="activity-empty">${escapeHtml(message)}</td></tr>`;
                if (pageInfo) pageInfo.textContent = allItems.length ? `0 of ${allItems.length} events` : '0 events';
                if (pageNum) pageNum.textContent = 'Page 1 of 1';
                if (prevBtn) prevBtn.disabled = true;
                if (nextBtn) nextBtn.disabled = true;
                if (typeof updateSetupChecklist === 'function') updateSetupChecklist();
                return;
            }

            const paged = paginateList(displayItems, eventsCurrentPage, eventsPageSize);
            eventsCurrentPage = paged.page;
            const { totalPages, start: startIdx, end: endIdx, items: pageGroups } = paged;

            if (pageInfo) {
                pageInfo.textContent = activityFilters.view === 'grouped' && total < items.length
                    ? `Showing ${startIdx + 1}–${endIdx} of ${total} titles (${items.length} events)`
                    : `Showing ${startIdx + 1}–${endIdx} of ${total} events`;
            }
            if (pageNum) pageNum.textContent = `Page ${eventsCurrentPage} of ${totalPages}`;
            if (prevBtn) prevBtn.disabled = eventsCurrentPage <= 1;
            if (nextBtn) nextBtn.disabled = eventsCurrentPage >= totalPages;

            let html = '';
            pageGroups.forEach((group, groupOffset) => {
                const ev = group.primary;
                const groupEvents = group.groupEvents;
                const hasGroup = groupEvents.length > 1;
                const groupId = hasGroup ? `activity-group-${startIdx + groupOffset}` : '';
                let groupToggleHtml = '';
                if (hasGroup) {
                    const collapsed = groupEvents.slice(1);
                    const collapsedFailed = collapsed.filter(isFailedEvent).length;
                    const collapsedQueued = collapsed.filter(isQueuedEvent).length;
                    const alertParts = [];
                    if (collapsedFailed) alertParts.push(`${collapsedFailed} failed`);
                    if (collapsedQueued) alertParts.push(`${collapsedQueued} queued`);
                    const alertSuffix = alertParts.length ? ` · ${alertParts.join(', ')}` : '';
                    const alertClass = collapsedFailed ? ' has-failed' : (collapsedQueued ? ' has-queued' : '');
                    groupToggleHtml = ` <button type="button" class="activity-group-toggle${alertClass}" data-activity-group-toggle="${groupId}" aria-expanded="false" aria-controls="${groupId}" onclick="toggleActivityGroup('${groupId}')" title="Show or hide ${collapsed.length} earlier events for this title">+${collapsed.length} more${escapeHtml(alertSuffix)}</button>`;
                }
                let actionBtns = '';
                if (isAdmin) {
                    const eventId = String(ev.event_id || '');
                    if (eventId) {
                        actionBtns += `<button type="button" data-event-detail-toggle="${escapeHtml(eventId)}" aria-expanded="false" aria-controls="event-details-${escapeHtml(eventId)}" onclick="toggleEventDetails('${escapeHtml(eventId)}')" class="btn-sm activity-row-button" title="View per-destination delivery details">Details</button>`;
                    }
                    if (ev.media_payload) {
                        const rawActForFix = String(ev.action || '').toLowerCase().trim();
                        const resStatForFix = String(ev.result_status || '').toLowerCase().trim();
                        const delivStatForFix = String(ev.delivery_status || '').toLowerCase().trim();
                        const trackerStatesForFix = Object.values(ev.tracker_delivery || {}).map((s) => String(s || '').toLowerCase());
                        const isFixable = rawActForFix !== 'unscrobble' && (
                            ['failed', 'partial', 'skipped'].includes(delivStatForFix)
                            || ['error', 'failed', 'ignored', 'skipped'].includes(resStatForFix)
                            || trackerStatesForFix.includes('failed')
                        );
                        if (eventId && isFixable) {
                            actionBtns += `<button type="button" onclick="openFixMatchModal('${escapeHtml(eventId)}')" class="btn-sm activity-row-button" title="Fix match metadata/IDs and re-send preserving watch date">🔧 Fix Match</button>`;
                        }
                    }
                    const showTitle = ev.show_title || (ev.type === 'show' ? (ev.media_payload?.title || ev.title) : null);
                    if (showTitle && !ev.is_cowatch_show) {
                        const showEnc = encodeURIComponent(showTitle);
                        actionBtns += `<button data-show="${showEnc}" onclick="quickAddShow(decodeURIComponent(this.dataset.show), this)" class="btn-sm activity-row-button activity-row-button-cowatch" title="Add show to co-watch whitelist">+ Co-Watch</button>`;
                    }
                    if (ev.media_payload) {
                        const mediaEnc = encodeURIComponentForInlineJs(JSON.stringify(ev.media_payload));
                        const rawAct = String(ev.action || '').toLowerCase().trim();
                        const resStat = String(ev.result_status || '').toLowerCase().trim();
                        const progVal = String(ev.progress || '').trim();
                        const isCompletion = rawAct.startsWith('mark_watched') || rawAct.startsWith('scrobble_stop') || rawAct.startsWith('collection') || rawAct.startsWith('rate') || rawAct === 'scrobble' || rawAct === 'watched';
                        if (isCompletion && resStat !== 'ignored' && progVal !== '0.0%') {
                            const cw = ev.cowatch_status || {};
                            if (!cw.synced) {
                                actionBtns += `<button onclick="quickSyncPartner('${mediaEnc}', this)" class="btn-sm activity-row-button activity-row-button-partner" title="Sync to partner">+ Sync Partner</button>`;
                            }
                            if (rawAct.startsWith('mark_watched') || rawAct.startsWith('scrobble_stop') || rawAct === 'scrobble' || rawAct === 'watched') {
                                actionBtns += `<button onclick="quickUnscrobble('${mediaEnc}', this)" class="btn-sm activity-row-button activity-row-button-danger" title="Unscrobble / Remove from connected trackers">🗑️ Unscrobble</button>`;
                            }
                        }
                    }
                }
                const actionCol = isAdmin ? `<td class="activity-actions-cell"><div class="activity-row-actions">${actionBtns}</div></td>` : '';

                const statusBadgeHtml = renderStatusBadge(ev.action, ev.result_status, ev.progress, ev.cowatch_status, ev.delivery_status);
                const memberRule = !isAdmin && ev.rule_evaluation
                    ? `<details class="activity-rule-inline"><summary>Rule: ${escapeHtml(ev.rule_evaluation.decision || 'allow')}</summary><span>${escapeHtml(ev.rule_evaluation.reason || 'No explanation recorded.')}</span></details>`
                    : '';
                const memberTraceRendered = !isAdmin ? renderDecisionTrace(ev.decision_trace, { showLabel: false }) : '';
                const memberTrace = memberTraceRendered
                    ? `<details class="activity-trace-inline"><summary>Pipeline trace</summary>${memberTraceRendered}</details>`
                    : '';

                const srv = (ev.server || 'plex').toLowerCase();
                let serverBadge = '<span class="activity-server-badge activity-server-plex">Plex</span>';
                if (srv === 'jellyfin') {
                    serverBadge = '<span class="activity-server-badge activity-server-jellyfin">Jellyfin</span>';
                } else if (srv === 'emby') {
                    serverBadge = '<span class="activity-server-badge activity-server-emby">Emby</span>';
                } else if (srv === 'tautulli') {
                    serverBadge = '<span class="activity-server-badge activity-server-plex">Tautulli</span>';
                }

                const actionText = formatActivityActionText(ev);

                const sourceTypeBadge = ev.source_type === 'stream'
                    ? '<span class="activity-server-badge activity-source-stream" title="Observed playback stream">Stream</span>'
                    : (ev.source_type === 'manual_reconcile'
                        ? '<span class="activity-server-badge activity-source-reconcile" title="Marked watched or reconciled without active stream">Reconciled</span>'
                        : '');
                const rowClass = ['activity-row', activityFreshKeys.has(activityEventKey(ev)) ? 'activity-row-enter' : ''].filter(Boolean).join(' ');
                html += `
                <tr class="${rowClass}">
                    <td class="activity-time" data-label="When">${escapeHtml(ev.timestamp)}</td>
                    <td class="activity-title" data-label="Title">${escapeHtml(ev.title)}${groupToggleHtml}</td>
                    <td data-label="Type"><span class="activity-type">${escapeHtml(ev.type)}</span></td>
                    <td class="activity-user" data-label="User"><div class="activity-user-content">${serverBadge}${sourceTypeBadge}<span>${escapeHtml(ev.user)}</span></div></td>
                    <td data-label="Action"><div class="activity-action-content"><span class="activity-action">${escapeHtml(actionText)}</span>${memberRule}${memberTrace}</div></td>
                    <td data-label="Status"><div class="activity-status-group">${statusBadgeHtml}${renderTrackerDeliveryBadges(ev.tracker_delivery)}</div></td>
                    ${actionCol}
                </tr>`;
                if (hasGroup) {
                    const timelineItems = groupEvents.map((item) => {
                        const itemAction = formatActivityActionText(item);
                        const itemStatus = renderStatusBadge(item.action, item.result_status, item.progress, item.cowatch_status, item.delivery_status);
                        const itemTrackers = renderTrackerDeliveryBadges(item.tracker_delivery);
                        const itemFixBtn = isAdmin
                            && item.event_id
                            && item.media_payload
                            && String(item.action || '').toLowerCase().trim() !== 'unscrobble'
                            && isFailedEvent(item)
                            ? ` <button type="button" onclick="openFixMatchModal('${escapeHtml(String(item.event_id))}')" class="btn-sm activity-row-button" title="Fix match metadata/IDs and re-send preserving watch date">🔧 Fix Match</button>`
                            : '';
                        return `<li class="activity-group-item"><span class="activity-group-time">${escapeHtml(item.timestamp)}</span><span class="activity-group-action">${escapeHtml(itemAction)}</span><span class="activity-status-group">${itemStatus}${itemTrackers}</span>${itemFixBtn}</li>`;
                    }).join('');
                    html += `<tr id="${groupId}" class="activity-group-row" hidden><td colspan="${colSpan}"><div class="activity-group-panel"><strong>${groupEvents.length} events for ${escapeHtml(ev.title)}</strong><ul class="activity-group-list">${timelineItems}</ul></div></td></tr>`;
                }
                if (isAdmin && ev.event_id) {
                    const eventId = escapeHtml(String(ev.event_id));
                    const details = ev.tracker_delivery_details || {};
                    const categoryLabels = {
                        delivered: 'Delivered', queued: 'Waiting for retry', transient: 'Temporary failure',
                        authorization_or_configuration: 'Authorization/configuration', permanent: 'Permanent failure',
                        collection_limit_reached: 'Collection limit reached', deferred: 'Deferred pending verification',
                        unsupported: 'Unsupported or unavailable', intentional_skip: 'Intentionally skipped',
                        partial: 'Partial delivery', unknown_failure: 'Failure',
                    };
                    const detailRows = Object.entries(details).map(([tracker, detail]) => {
                        const history = Array.isArray(detail.history) ? detail.history : [];
                        const attempts = history.map((attempt) => `${escapeHtml(attempt.timestamp || '')}: ${escapeHtml(attempt.state || '')}${attempt.category ? ` (${escapeHtml(categoryLabels[attempt.category] || attempt.category)})` : ''} — ${escapeHtml(attempt.reason || '')}`).join('<br>');
                        const category = categoryLabels[detail.category] || detail.category || 'Outcome recorded';
                        const logsAction = ['failed', 'queued', 'partial'].includes(String(detail.state || '')) ? ' <button type="button" class="btn-sm activity-row-button" onclick="openLogsModal()">View logs</button>' : '';
                        const eventType = String(detail.queue_event_type || '');
                        const retryAction = detail.state === 'failed' && detail.category === 'transient' && Number.isInteger(Number(detail.queue_item_id))
                            ? ` <button type="button" class="btn-sm activity-row-button" onclick="retryEventDelivery('${eventId}', ${Number(detail.queue_item_id)}, '${escapeHtml(eventType)}', this)">Retry</button>`
                            : '';
                        return `<li><strong>${escapeHtml(tracker)}</strong>: ${escapeHtml(detail.state || 'unknown')} <span class="activity-detail-category">${escapeHtml(category)}</span> — ${escapeHtml(detail.reason || 'No explanation recorded.')} <span class="activity-detail-attempts">(${Number(detail.attempts || history.length || 0)} attempt${Number(detail.attempts || history.length || 0) === 1 ? '' : 's'})</span>${logsAction}${retryAction}${attempts ? `<div class="activity-detail-history">${attempts}</div>` : ''}</li>`;
                    }).join('');
                    const deliveryDetails = detailRows || '<li>No per-destination details were recorded for this event.</li>';
                    const source = `${ev.server || 'unknown'} · ${ev.event || 'event'} · operation ${eventId}`;
                    const traceHtml = renderDecisionTrace(ev.decision_trace);
                    const rule = ev.rule_evaluation;
                    const ruleDetails = rule ? `<p><strong>Automation:</strong> ${escapeHtml(rule.decision || 'allow')} — ${escapeHtml(rule.reason || 'No explanation recorded.')}${rule.conflicts?.length ? ` <span class="activity-detail-category">${rule.conflicts.length} conflicting rule(s)</span>` : ''}</p>` : '';
                    html += `<tr id="event-details-${eventId}" class="activity-details-row" hidden><td colspan="${colSpan}"><div class="activity-details-panel"><strong>${escapeHtml(source)}</strong>${traceHtml}${ruleDetails}<ul>${deliveryDetails}</ul></div></td></tr>`;
                }
            });
            tbody.innerHTML = html;
            activityFreshKeys.clear();
            if (typeof updateSetupChecklist === 'function') updateSetupChecklist();
        }

        function changeEventsPageSize(newSize) {
            eventsPageSize = newSize;
            eventsCurrentPage = 1;
            renderRows();
        }

        function prevEventsPage() {
            if (eventsCurrentPage > 1) {
                eventsCurrentPage--;
                renderRows();
            }
        }

        function nextEventsPage() {
            const total = lastRenderedTotal ?? (allEvents ? allEvents.length : 0);
            const effectiveSize = eventsPageSize === 'all' ? Math.max(1, total) : parseInt(eventsPageSize, 10);
            const totalPages = Math.max(1, Math.ceil(total / effectiveSize));
            if (eventsCurrentPage < totalPages) {
                eventsCurrentPage++;
                renderRows();
            }
        }

        async function fetchEvents() {
            try {
                const url = isDemo ? '/api/events?demo=true' : '/api/events';
                const data = await apiJson(url, { cancelKey: 'events:poll' });
                if (Array.isArray(data?.events)) renderRows(data.events);
            } catch (e) {
                if (!isAbortError(e)) {
                    console.error('Error fetching live events:', e);
                }
            }
            fetchPlayback();
        }

        async function retryQueue() {
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            if (isDemo) {
                alert('Demo mode: queue retry simulated (0 pending items).');
                return;
            }
            try {
                const res = await apiFetch('/api/queue/retry', { method: 'POST' });
                if (res.ok) {
                    window.location.reload();
                }
            } catch (e) {
                console.error('Error retrying queue:', e);
            }
        }

        async function clearHistory() {
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            if (confirmAction('Clear all recent activity logs?')) {
                const url = isDemo ? '/api/events/clear?demo=true' : '/api/events/clear';
                await apiFetch(url, { method: 'POST' });
                allEvents = [];
                eventsCurrentPage = 1;
                fetchEvents();
            }
        }

        function toggleAutoRefresh(cb) {
            const val = cb.checked ? 'true' : 'false';
            localStorage.setItem('omniscrobble_auto_refresh', val);
            localStorage.setItem('plex_trakt_auto_refresh', val);
            setLiveStreamEnabled(Boolean(cb.checked));
        }

        const savedAutoRefresh = localStorage.getItem('omniscrobble_auto_refresh') || localStorage.getItem('plex_trakt_auto_refresh');
        if (savedAutoRefresh === 'true') {
            const toggle = document.getElementById('auto-refresh-toggle');
            if (toggle) toggle.checked = true;
            setLiveStreamEnabled(true);
        }

        const FIX_MATCH_TRACKERS = ['trakt', 'simkl', 'tmdb', 'anilist', 'mal', 'letterboxd'];

        function toggleFixMatchFields(mediaType) {
            const isEpisode = String(mediaType || '').toLowerCase() === 'episode';
            const showRow = document.getElementById('fix-match-show-row');
            const epRow = document.getElementById('fix-match-episode-row');
            const yearLabel = document.getElementById('fix-match-year-label');
            const titleLabel = document.getElementById('fix-match-title-label');
            if (showRow) showRow.style.display = isEpisode ? '' : 'none';
            if (epRow) epRow.style.display = isEpisode ? 'flex' : 'none';
            if (yearLabel) yearLabel.textContent = isEpisode ? 'Show Premiere Year' : 'Release Year';
            if (titleLabel) titleLabel.textContent = isEpisode ? 'Episode Title' : 'Movie Title';
            const rememberLabel = document.getElementById('fix-match-remember-label');
            if (rememberLabel) {
                rememberLabel.textContent = isEpisode
                    ? 'Remember this mapping for future episodes'
                    : 'Remember this mapping for future watches';
            }
        }

        function openFixMatchWithPrefill(prefill = {}) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const isEpisode = String(prefill.mediaType || 'movie').toLowerCase() === 'episode';
            const mediaType = isEpisode ? 'episode' : 'movie';
            const idSource = prefill.ids && typeof prefill.ids === 'object' ? prefill.ids : {};
            const showTitle = String(prefill.showTitle || '');
            const title = String(prefill.title || '');
            const yearValue = prefill.year !== null && prefill.year !== undefined ? String(prefill.year) : '';

            document.getElementById('fix-match-event-id').value = String(prefill.eventId || '');
            const queueItemInput = document.getElementById('fix-match-queue-item-id');
            if (queueItemInput) queueItemInput.value = prefill.queueItemId ? String(prefill.queueItemId) : '';
            document.getElementById('fix-match-orig-title').value = title;
            document.getElementById('fix-match-orig-show-title').value = showTitle;
            document.getElementById('fix-match-orig-year').value = yearValue;
            document.getElementById('fix-match-server-type').value = String(prefill.serverType || 'any').toLowerCase();
            document.getElementById('fix-match-show-rating-key').value = prefill.showRatingKey ? String(prefill.showRatingKey) : '';
            document.getElementById('fix-match-type').value = mediaType;
            document.getElementById('fix-match-show-title').value = showTitle;
            document.getElementById('fix-match-title').value = title;
            document.getElementById('fix-match-year').value = yearValue;
            document.getElementById('fix-match-season').value = prefill.season !== null && prefill.season !== undefined ? String(prefill.season) : '1';
            document.getElementById('fix-match-episode').value = prefill.episode !== null && prefill.episode !== undefined ? String(prefill.episode) : '1';
            document.getElementById('fix-match-imdb').value = idSource.imdb ? String(idSource.imdb) : '';
            document.getElementById('fix-match-tmdb').value = idSource.tmdb ? String(idSource.tmdb) : '';
            document.getElementById('fix-match-tvdb').value = idSource.tvdb ? String(idSource.tvdb) : '';
            const anilistInput = document.getElementById('fix-match-anilist');
            if (anilistInput) anilistInput.value = idSource.anilist ? String(idSource.anilist) : '';
            const malInput = document.getElementById('fix-match-mal');
            if (malInput) malInput.value = idSource.mal ? String(idSource.mal) : '';
            const rememberEl = document.getElementById('fix-match-remember');
            if (rememberEl) rememberEl.checked = Boolean(prefill.remember);
            const cowatchEl = document.getElementById('fix-match-cowatch');
            if (cowatchEl) cowatchEl.checked = Boolean(prefill.cowatch);
            document.getElementById('fix-match-watched-at').value = prefill.watchedAt ? String(prefill.watchedAt) : '';
            document.getElementById('fix-match-search-input').value = isEpisode ? (showTitle || title) : title;
            document.getElementById('fix-match-search-results').replaceChildren();

            const subtitle = document.getElementById('fix-match-subtitle');
            if (subtitle) {
                subtitle.textContent = prefill.subtitle || 'Update canonical IDs or release year and re-send to selected trackers while preserving the original watch timestamp.';
            }
            const statusEl = document.getElementById('fix-match-status');
            if (statusEl) statusEl.style.display = 'none';
            const submitBtn = document.getElementById('fix-match-submit-btn');
            if (submitBtn) {
                submitBtn.disabled = false;
                submitBtn.textContent = '✓ Re-send Watched';
                submitBtn.style.background = '';
            }

            const delivery = prefill.delivery && typeof prefill.delivery === 'object' ? prefill.delivery : {};
            const failedOrSkipped = FIX_MATCH_TRACKERS.filter((t) => ['failed', 'skipped'].includes(String(delivery[t] || '').toLowerCase()));
            const defaults = window.dashboardConfig?.trackerDefaults || {};
            for (const tracker of FIX_MATCH_TRACKERS) {
                const checkbox = document.getElementById(`fix-match-trk-${tracker}`);
                if (!checkbox) continue;
                checkbox.checked = failedOrSkipped.length > 0
                    ? failedOrSkipped.includes(tracker)
                    : Boolean(defaults[tracker]);
            }

            toggleFixMatchFields(mediaType);
            openModal('fix-match-modal');
        }

        function openFixMatchModal(eventId) {
            if (!isAdmin) {
                openUnlockModal();
                return;
            }
            const ev = (allEvents || []).find((item) => String(item.event_id || '') === String(eventId));
            if (!ev || !ev.media_payload) return;
            const media = ev.media_payload || {};
            const isEpisode = String(media.media_type || ev.type || 'movie').toLowerCase() === 'episode';
            const idSource = isEpisode
                ? (media.series_ids || media.show_ids || media.ids || {})
                : (media.ids || {});
            const showTitle = media.show_title || ev.show_title || '';
            const title = media.title || '';
            const yearValue = isEpisode ? (media.show_year ?? '') : (media.year ?? '');
            const rawMeta = media.raw_payload && typeof media.raw_payload === 'object' ? media.raw_payload.Metadata : null;
            const rawItem = media.raw_payload && typeof media.raw_payload === 'object' ? media.raw_payload.Item : null;
            const showRk = isEpisode
                ? (rawMeta?.grandparentRatingKey || rawItem?.SeriesId || '')
                : (media.rating_key || '');
            openFixMatchWithPrefill({
                eventId: ev.event_id || '',
                mediaType: isEpisode ? 'episode' : 'movie',
                title,
                showTitle,
                year: yearValue,
                season: media.season,
                episode: media.episode,
                serverType: media.server_type || ev.server || 'any',
                showRatingKey: showRk,
                ids: idSource,
                watchedAt: ev.timestamp || '',
                remember: false,
                cowatch: ['failed', 'partial'].includes(String(ev.cowatch_status?.status || '').toLowerCase()),
                delivery: ev.tracker_delivery || {},
                subtitle: `Originating event: ${ev.title || 'Media event'}${ev.timestamp ? ` (${ev.timestamp})` : ''}. Original watch timestamp is preserved on re-send.`,
            });
        }

        function closeFixMatchModal() {
            closeModal('fix-match-modal');
        }

        async function searchFixMatchCatalog() {
            const query = document.getElementById('fix-match-search-input')?.value.trim() || '';
            if (!query) return;
            const mediaType = document.getElementById('fix-match-type')?.value === 'episode' ? 'show' : 'movie';
            const loading = document.getElementById('fix-match-search-loading');
            const resultsEl = document.getElementById('fix-match-search-results');
            if (loading) loading.style.display = 'block';
            if (resultsEl) resultsEl.replaceChildren();
            try {
                const url = isDemo
                    ? `/api/search?demo=true&query=${encodeURIComponent(query)}&type=${mediaType}`
                    : `/api/search?query=${encodeURIComponent(query)}&type=${mediaType}`;
                const data = await apiJson(url);
                if (loading) loading.style.display = 'none';
                const items = Array.isArray(data?.results) ? data.results : [];
                if (!items.length) {
                    if (resultsEl) resultsEl.innerHTML = '<div class="u-color-text-muted u-font-size-12px">No matching titles found.</div>';
                    return;
                }
                const html = items.slice(0, 8).map((item) => {
                    const kind = item.type || (item.movie ? 'movie' : 'show');
                    const obj = item.movie || item.show || item;
                    const ids = obj.ids || {};
                    const idBadges = [
                        ids.imdb ? `IMDb: ${ids.imdb}` : '',
                        ids.tmdb ? `TMDb: ${ids.tmdb}` : '',
                        ids.tvdb ? `TVDb: ${ids.tvdb}` : '',
                    ].filter(Boolean).join(' · ');
                    const encoded = encodeURIComponentForInlineJs(JSON.stringify({
                        kind,
                        title: obj.title || '',
                        year: obj.year ?? null,
                        ids,
                    }));
                    return `<div class="u-display-flex u-justify-content-space-between u-align-items-center u-gap-8px u-background-bg-surface u-border-1px-solid-334155 u-border-radius-6px u-padding-6px-10px">
                        <div class="u-font-size-12px">
                            <strong>${escapeHtml(obj.title || '')}</strong>${obj.year ? ` (${escapeHtml(obj.year)})` : ''}
                            ${idBadges ? `<div class="u-color-text-muted u-font-size-11px">${escapeHtml(idBadges)}</div>` : ''}
                        </div>
                        <button type="button" class="btn-sm u-background-accent-color u-color-accent-text u-padding-4px-10px u-font-size-11px" onclick="applyFixMatchCandidate('${encoded}')">Use</button>
                    </div>`;
                }).join('');
                if (resultsEl) resultsEl.innerHTML = html;
            } catch (err) {
                if (loading) loading.style.display = 'none';
                if (resultsEl) resultsEl.innerHTML = `<div class="u-color-ef4444 u-font-size-12px">${escapeHtml(err.message || 'Search failed')}</div>`;
            }
        }

        function applyFixMatchCandidate(encodedJson) {
            try {
                const candidate = JSON.parse(decodeURIComponent(encodedJson));
                const isEpisode = document.getElementById('fix-match-type')?.value === 'episode';
                if (isEpisode) {
                    document.getElementById('fix-match-show-title').value = candidate.title || '';
                } else {
                    document.getElementById('fix-match-title').value = candidate.title || '';
                }
                if (candidate.year !== null && candidate.year !== undefined) {
                    document.getElementById('fix-match-year').value = String(candidate.year);
                }
                const ids = candidate.ids || {};
                document.getElementById('fix-match-imdb').value = ids.imdb ? String(ids.imdb) : '';
                document.getElementById('fix-match-tmdb').value = ids.tmdb ? String(ids.tmdb) : '';
                document.getElementById('fix-match-tvdb').value = ids.tvdb ? String(ids.tvdb) : '';
                const statusEl = document.getElementById('fix-match-status');
                if (statusEl) {
                    setStatusBanner(statusEl, `Selected "${candidate.title || ''}"${candidate.year ? ` (${candidate.year})` : ''}. Review fields and click Re-send Watched.`, { tone: 'info' });
                }
            } catch (_err) {
                // ignore malformed candidate
            }
        }

        async function submitFixMatchResend() {
            const eventId = document.getElementById('fix-match-event-id')?.value.trim() || '';
            const queueItemId = document.getElementById('fix-match-queue-item-id')?.value.trim() || '';
            const mediaType = document.getElementById('fix-match-type')?.value || 'episode';
            const isEpisode = mediaType === 'episode';
            const showTitle = document.getElementById('fix-match-show-title')?.value.trim() || '';
            const title = document.getElementById('fix-match-title')?.value.trim() || '';
            const rawYear = document.getElementById('fix-match-year')?.value.trim() || '';
            const parsedYear = rawYear ? parseInt(rawYear, 10) : undefined;
            const season = isEpisode ? parseInt(document.getElementById('fix-match-season')?.value || '1', 10) : undefined;
            const episode = isEpisode ? parseInt(document.getElementById('fix-match-episode')?.value || '1', 10) : undefined;
            const watchedAt = document.getElementById('fix-match-watched-at')?.value.trim() || undefined;
            const statusEl = document.getElementById('fix-match-status');
            const submitBtn = document.getElementById('fix-match-submit-btn');

            const ids = {};
            const imdb = document.getElementById('fix-match-imdb')?.value.trim() || '';
            const tmdb = document.getElementById('fix-match-tmdb')?.value.trim() || '';
            const tvdb = document.getElementById('fix-match-tvdb')?.value.trim() || '';
            const anilist = document.getElementById('fix-match-anilist')?.value.trim() || '';
            const mal = document.getElementById('fix-match-mal')?.value.trim() || '';
            if (imdb) ids.imdb = imdb;
            if (tmdb) ids.tmdb = /^\d+$/.test(tmdb) ? parseInt(tmdb, 10) : tmdb;
            if (tvdb) ids.tvdb = /^\d+$/.test(tvdb) ? parseInt(tvdb, 10) : tvdb;
            if (anilist) ids.anilist = /^\d+$/.test(anilist) ? parseInt(anilist, 10) : anilist;
            if (mal) ids.mal = /^\d+$/.test(mal) ? parseInt(mal, 10) : mal;

            const rememberMapping = Boolean(document.getElementById('fix-match-remember')?.checked);
            const origTitle = document.getElementById('fix-match-orig-title')?.value.trim() || '';
            const origShowTitle = document.getElementById('fix-match-orig-show-title')?.value.trim() || '';
            const origYearRaw = document.getElementById('fix-match-orig-year')?.value.trim() || '';
            const origYear = /^\d{4}$/.test(origYearRaw) ? parseInt(origYearRaw, 10) : undefined;
            const matchServerType = document.getElementById('fix-match-server-type')?.value.trim() || 'any';
            const showRatingKey = document.getElementById('fix-match-show-rating-key')?.value.trim() || undefined;

            const trackers = FIX_MATCH_TRACKERS.filter((t) => document.getElementById(`fix-match-trk-${t}`)?.checked);
            if (!trackers.length) {
                if (statusEl) setStatusBanner(statusEl, 'Select at least one target tracker.', { tone: 'error' });
                return;
            }
            if (isEpisode && !showTitle) {
                if (statusEl) setStatusBanner(statusEl, 'Enter a Series / Show Title.', { tone: 'error' });
                return;
            }
            if (!isEpisode && !title) {
                if (statusEl) setStatusBanner(statusEl, 'Enter a Movie Title.', { tone: 'error' });
                return;
            }

            const body = {
                action: 'watched',
                media_type: mediaType,
                title: isEpisode ? (title || `Episode ${episode}`) : title,
                show_title: isEpisode ? showTitle : undefined,
                year: isEpisode ? undefined : parsedYear,
                show_year: isEpisode ? parsedYear : undefined,
                season: isEpisode ? season : undefined,
                episode: isEpisode ? episode : undefined,
                ids: isEpisode ? {} : ids,
                show_ids: isEpisode ? ids : {},
                watched_at: watchedAt,
                source_event_id: eventId || undefined,
                remember_mapping: rememberMapping,
                cowatch: Boolean(document.getElementById('fix-match-cowatch')?.checked),
                match_server_type: rememberMapping ? matchServerType : undefined,
                original_title: rememberMapping && !isEpisode && origTitle ? origTitle : undefined,
                original_show_title: rememberMapping && isEpisode && origShowTitle ? origShowTitle : undefined,
                original_year: rememberMapping && !isEpisode ? origYear : undefined,
                original_show_year: rememberMapping && isEpisode ? origYear : undefined,
                show_rating_key: rememberMapping ? showRatingKey : undefined,
                trackers,
            };

            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = 'Re-sending...';
            }
            try {
                if (queueItemId && !isDemo) {
                    const repairBody = {
                        media_type: mediaType,
                        title: isEpisode ? (title || `Episode ${episode}`) : title,
                        year: isEpisode ? undefined : parsedYear,
                        show_title: isEpisode ? showTitle : undefined,
                        show_year: isEpisode ? parsedYear : undefined,
                        season: isEpisode ? season : undefined,
                        episode: isEpisode ? episode : undefined,
                        ids: isEpisode ? {} : ids,
                        show_ids: isEpisode ? ids : {},
                    };
                    const repairRes = await apiFetch(`/api/queue/items/${encodeURIComponent(queueItemId)}/repair`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(repairBody),
                    });
                    if (!repairRes.ok) {
                        const err = await repairRes.json().catch(() => ({}));
                        throw new Error(err.detail || 'Could not repair this queue item.');
                    }
                    await loadQueueInspector();
                    await fetchEvents();
                    if (statusEl) {
                        setStatusBanner(statusEl, '↻ Identity repaired and queued for retry.', { tone: 'success' });
                    }
                    window.setTimeout(() => closeFixMatchModal(), 900);
                    return;
                }
                const url = isDemo ? '/api/scrobble/manual?demo=true' : '/api/scrobble/manual';
                let res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body),
                });
                let data = res.ok ? await res.json() : null;
                if (res.ok && data?.override_available && trackers.length === 1 && !isDemo
                    && confirmAction(`Incognito is holding this saved viewing. Send a one-time manual history write to ${trackers[0]} anyway? This admin action will be audited.`)) {
                    body.incognito_override_confirmed = true;
                    res = await apiFetch(url, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(body),
                    });
                    data = res.ok ? await res.json() : null;
                }
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    throw new Error(err.detail || 'Could not re-send this match.');
                }
                const state = data?.status || 'success';
                await fetchEvents();
                if (document.getElementById('queue-inspector')?.open) {
                    await loadQueueInspector();
                }
                if (state === 'success' || state === 'queued') {
                    if (statusEl) {
                        const savedSuffix = data?.match_override_saved ? ' and saved match override.' : '.';
                        setStatusBanner(statusEl, state === 'success' ? `✓ Re-sent and updated originating Activity row${savedSuffix}` : `↻ Saved for automatic retry${savedSuffix}`, { tone: state === 'success' ? 'success' : 'warning' });
                    }
                    window.setTimeout(() => closeFixMatchModal(), 900);
                } else if (state === 'skipped') {
                    if (statusEl) setStatusBanner(statusEl, data?.reason || 'Re-send skipped by policy.', { tone: 'warning' });
                    if (submitBtn) {
                        submitBtn.disabled = false;
                        submitBtn.textContent = '✓ Re-send Watched';
                    }
                } else {
                    if (statusEl) setStatusBanner(statusEl, 'Some trackers did not confirm delivery. Review Activity details.', { tone: 'error' });
                    if (submitBtn) {
                        submitBtn.disabled = false;
                        submitBtn.textContent = '✓ Re-send Watched';
                    }
                }
            } catch (err) {
                if (statusEl) setStatusBanner(statusEl, err.message || 'Re-send failed.', { tone: 'error' });
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.textContent = '✓ Re-send Watched';
                }
            }
        }
});

// ---- cowatch.js ----
__registerModule('./cowatch.js', (__exports, __require, __export) => {
    __export(__exports, { addCowatchDevice: () => addCowatchDevice, addCowatchShow: () => addCowatchShow, closeHouseholdRuleModal: () => closeHouseholdRuleModal, createBackupSnapshot: () => createBackupSnapshot, deleteHouseholdRule: () => deleteHouseholdRule, downloadBackup: () => downloadBackup, filterCowatchChips: () => filterCowatchChips, loadBackupSnapshotStatus: () => loadBackupSnapshotStatus, loadHouseholdRules: () => loadHouseholdRules, onCowatchShowInput: () => onCowatchShowInput, openHouseholdRuleModal: () => openHouseholdRuleModal, promptLinkAccount: () => promptLinkAccount, quickAddShow: () => quickAddShow, quickSyncPartner: () => quickSyncPartner, removeCowatchDevice: () => removeCowatchDevice, removeCowatchShow: () => removeCowatchShow, selectSonarrShow: () => selectSonarrShow, submitHouseholdRule: () => submitHouseholdRule, toggleHouseholdRule: () => toggleHouseholdRule, uploadBackup: () => uploadBackup });
    const { apiFetch, appUrl, encodeURIComponentForInlineJs, escapeHtml, isAdmin, isDemo } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeModal, confirmAction, filterElementsByQuery, openModal, registerModal } = __require('./ui.js');

        registerModal('household-rule-modal');

        let sonarrDebounceTimer = null;
        async function onCowatchShowInput(val) {
            clearTimeout(sonarrDebounceTimer);
            const box = document.getElementById('sonarr-suggestions');
            if (!box) return;
            if (!val || val.trim().length < 1) {
                box.style.display = 'none';
                return;
            }
            sonarrDebounceTimer = setTimeout(async () => {
                try {
                    const url = isDemo ? '/api/sonarr/shows?demo=true&q=' + encodeURIComponent(val.trim()) : '/api/sonarr/shows?q=' + encodeURIComponent(val.trim());
                    const res = await apiFetch(url);
                    if (!res.ok) { box.style.display = 'none'; return; }
                    const data = await res.json();
                    if (!data.configured || !data.shows || data.shows.length === 0) {
                        box.style.display = 'none';
                        return;
                    }
                    box.innerHTML = data.shows.map(s => {
                        const yr = s.year ? ` (${escapeHtml(s.year)})` : '';
                        const st = s.status ? ` • <span class="u-color-text-muted u-font-size-11px">${escapeHtml(s.status)}</span>` : '';
                        const encTitle = encodeURIComponent(s.title);
                        const safeTitle = escapeHtml(s.title);
                        return `<div data-title="${encTitle}" onclick="selectSonarrShow(decodeURIComponent(this.dataset.title))" class="sonarr-suggestion-row u-padding-8px-12px u-cursor-pointer u-font-size-13px u-border-bottom-1px-solid-334155 u-color-text-main u-display-flex u-justify-content-space-between u-align-items-center">
                            <div><strong>${safeTitle}</strong><span class="u-color-text-muted u-font-size-12px">${yr}</span>${st}</div>
                            <span class="u-color-accent-color u-font-size-11px u-font-weight-600">+ Select</span>
                        </div>`;
                    }).join('');
                    box.style.display = 'block';
                } catch (_e) {
                    box.style.display = 'none';
                }
            }, 200);
        }

        function filterCowatchChips(query) {
            filterElementsByQuery('.cowatch-chip', query, {
                showDisplay: 'inline-flex',
                getText: (chip) => (chip.getAttribute('data-title') || '').toLowerCase(),
            });
        }

        function renderCowatchChips(shows) {
            const container = document.getElementById('cowatch-chips-container');
            const countBadge = document.getElementById('cowatch-count-badge');
            if (!container) return;
            if (countBadge) countBadge.textContent = shows ? shows.length : 0;
            if (!shows || shows.length === 0) {
                container.innerHTML = '<span class="cowatch-empty">No shows added yet. Add shows below or directly from recent activity.</span>';
                return;
            }
            const sorted = [...shows].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
            container.innerHTML = sorted.map(s => {
                const enc = encodeURIComponent(s);
                const safeTitle = escapeHtml(s);
                return `<span class="cowatch-chip" data-title="${safeTitle.toLowerCase()}">
                    ${safeTitle}
                    <button data-show="${enc}" onclick="removeCowatchShow(decodeURIComponent(this.dataset.show))" title="Remove ${safeTitle}" class="cowatch-chip-del">&times;</button>
                </span>`;
            }).join('');
            const filterInput = document.getElementById('cowatch-filter-input');
            if (filterInput && filterInput.value) {
                filterCowatchChips(filterInput.value);
            }
        }

        function selectSonarrShow(title) {
            const input = document.getElementById('cowatch-show-input');
            const box = document.getElementById('sonarr-suggestions');
            if (input) input.value = title;
            if (box) box.style.display = 'none';
            addCowatchShow();
        }

        document.addEventListener('click', (e) => {
            const box = document.getElementById('sonarr-suggestions');
            const input = document.getElementById('cowatch-show-input');
            if (box && e.target !== input && !box.contains(e.target)) {
                box.style.display = 'none';
            }
        });

        async function addCowatchShow() {
            if (!isAdmin) { openUnlockModal(); return; }
            const input = document.getElementById('cowatch-show-input');
            const showName = input ? input.value.trim() : '';
            if (!showName) return;
            try {
                const url = isDemo ? '/api/cowatch/shows?demo=true' : '/api/cowatch/shows';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ show: showName })
                });
                if (res.ok) {
                    const data = await res.json();
                    if (input) input.value = '';
                    renderCowatchChips(data.shows);
                    loadHouseholdRules();
                } else {
                    const err = await res.json();
                    alert('Failed to add show: ' + (err.detail || 'Error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function removeCowatchShow(showName) {
            if (!isAdmin) { openUnlockModal(); return; }
            if (!confirmAction(`Remove "${showName}" from shared shows?`)) return;
            try {
                const url = isDemo ? '/api/cowatch/shows?demo=true&show=' + encodeURIComponent(showName) : '/api/cowatch/shows?show=' + encodeURIComponent(showName);
                const res = await apiFetch(url, {
                    method: 'DELETE'
                });
                if (res.ok) {
                    const data = await res.json();
                    renderCowatchChips(data.shows);
                    loadHouseholdRules();
                } else {
                    const err = await res.json();
                    alert('Failed to remove show: ' + (err.detail || 'Error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        function renderCowatchDeviceChips(devices) {
            const container = document.getElementById('cowatch-devices-chips-container');
            const countBadge = document.getElementById('cowatch-devices-count-badge');
            const hasDevs = Array.isArray(devices) && devices.length > 0;

            if (countBadge) countBadge.textContent = hasDevs ? devices.length : 'All';

            if (!container) return;
            if (!hasDevs) {
                container.innerHTML = '<span class="cowatch-empty">All devices allowed (no device filtering). Playback on any player triggers co-watch.</span>';
                return;
            }

            const sorted = [...devices].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
            container.innerHTML = sorted.map(d => {
                const enc = encodeURIComponent(d);
                const safeDev = escapeHtml(d);
                return `<span class="cowatch-device-chip" data-title="${safeDev.toLowerCase()}">
                    📺 ${safeDev}
                    <button data-device="${enc}" onclick="removeCowatchDevice(decodeURIComponent(this.dataset.device))" title="Remove ${safeDev}" class="cowatch-chip-del">&times;</button>
                </span>`;
            }).join('');
        }

        async function addCowatchDevice(devName) {
            if (!isAdmin) { openUnlockModal(); return; }
            const input = document.getElementById('cowatch-device-input');
            const targetDev = (devName !== undefined ? devName : (input ? input.value : '')).trim();
            if (!targetDev) return;
            try {
                const url = isDemo ? '/api/cowatch/devices?demo=true' : '/api/cowatch/devices';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ device: targetDev })
                });
                if (res.ok) {
                    const data = await res.json();
                    if (input && devName === undefined) input.value = '';
                    renderCowatchDeviceChips(data.devices);
                    loadHouseholdRules();
                } else {
                    const err = await res.json();
                    alert('Failed to add device: ' + (err.detail || 'Error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function removeCowatchDevice(devName) {
            if (!isAdmin) { openUnlockModal(); return; }
            if (!confirmAction(`Remove "${devName}" from allowed co-watch devices?`)) return;
            try {
                const url = isDemo ? '/api/cowatch/devices?demo=true&device=' + encodeURIComponent(devName) : '/api/cowatch/devices?device=' + encodeURIComponent(devName);
                const res = await apiFetch(url, {
                    method: 'DELETE'
                });
                if (res.ok) {
                    const data = await res.json();
                    renderCowatchDeviceChips(data.devices);
                    loadHouseholdRules();
                } else {
                    const err = await res.json();
                    alert('Failed to remove device: ' + (err.detail || 'Error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function quickAddShow(showName, btn) {
            if (!isAdmin) { openUnlockModal(); return; }
            btn.disabled = true;
            btn.textContent = 'Adding...';
            try {
                const url = isDemo ? '/api/cowatch/shows?demo=true' : '/api/cowatch/shows';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ show: showName })
                });
                if (res.ok) {
                    const data = await res.json();
                    btn.textContent = '✓ Added';
                    btn.style.background = 'var(--status-playing)';
                    renderCowatchChips(data.shows);
                    loadHouseholdRules();
                } else {
                    btn.textContent = 'Error';
                    btn.disabled = false;
                }
            } catch (_e) {
                btn.textContent = 'Error';
                btn.disabled = false;
            }
        }

        async function quickSyncPartner(payloadEnc, btn) {
            if (!isAdmin) { openUnlockModal(); return; }
            if (isDemo) {
                btn.textContent = '✓ Synced';
                btn.style.background = 'var(--status-playing)';
                btn.disabled = true;
                return;
            }
            btn.disabled = true;
            btn.textContent = 'Syncing...';
            try {
                const payload = JSON.parse(decodeURIComponent(payloadEnc));
                const res = await apiFetch('/api/cowatch/sync', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                if (res.ok) {
                    btn.textContent = '✓ Synced';
                    btn.style.background = 'var(--status-playing)';
                } else {
                    const err = await res.json();
                    alert('Sync failed: ' + (err.detail || 'Error'));
                    btn.textContent = 'Error';
                }
            } catch (e) {
                alert('Error: ' + e.message);
                btn.textContent = 'Error';
            }
        }

        function promptLinkAccount() {
            if (!isAdmin) { openUnlockModal(); return; }
            if (isDemo) {
                alert('Demo mode: linking simulated.');
                return;
            }
            const uname = prompt('Enter media server username:');
            if (uname && uname.trim()) {
                window.location.href = appUrl('/auth?user=' + encodeURIComponent(uname.trim()));
            }
        }

        function openHouseholdRuleModal() {
            if (!isAdmin) { openUnlockModal(); return; }
            openModal('household-rule-modal');
        }

        function closeHouseholdRuleModal() {
            closeModal('household-rule-modal');
        }

        async function submitHouseholdRule() {
            if (!isAdmin) { openUnlockModal(); return; }
            const name = (document.getElementById('hr-rule-name')?.value || '').trim();
            const targetsRaw = (document.getElementById('hr-rule-targets')?.value || '').trim();
            const devicesRaw = (document.getElementById('hr-rule-devices')?.value || '').trim();
            const showsRaw = (document.getElementById('hr-rule-shows')?.value || '').trim();
            const movieChecked = document.getElementById('hr-type-movie')?.checked ?? true;
            const episodeChecked = document.getElementById('hr-type-episode')?.checked ?? true;

            const targets = targetsRaw.split(',').map(s => s.trim().replace(/^@/, '')).filter(Boolean);
            const devices = devicesRaw ? devicesRaw.split(',').map(s => s.trim()).filter(Boolean) : [];
            const shows = showsRaw ? showsRaw.split(',').map(s => s.trim()).filter(Boolean) : [];
            const media_types = [];
            if (movieChecked) media_types.push('movie');
            if (episodeChecked) media_types.push('episode');

            if (!targets.length) {
                alert('Please provide at least one target profile username.');
                return;
            }

            try {
                const url = isDemo ? '/api/household/rules?demo=true' : '/api/household/rules';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name: name,
                        targets: targets,
                        devices: devices,
                        shows: shows,
                        media_types: media_types,
                        enabled: true
                    })
                });
                if (res.ok) {
                    closeHouseholdRuleModal();
                    loadHouseholdRules();
                } else {
                    const err = await res.json();
                    alert('Failed to save rule: ' + (err.detail || 'Error'));
                }
            } catch (e) {
                alert('Error saving household rule: ' + e.message);
            }
        }

        async function deleteHouseholdRule(ruleId) {
            if (!isAdmin) { openUnlockModal(); return; }
            if (!confirmAction('Are you sure you want to delete this household routing rule?')) return;
            try {
                const url = isDemo ? `/api/household/rules/${encodeURIComponent(ruleId)}?demo=true` : `/api/household/rules/${encodeURIComponent(ruleId)}`;
                const res = await apiFetch(url, { method: 'DELETE' });
                if (res.ok) {
                    loadHouseholdRules();
                } else {
                    const err = await res.json();
                    alert('Failed to delete rule: ' + (err.detail || 'Error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function toggleHouseholdRule(ruleId) {
            if (!isAdmin) { openUnlockModal(); return; }
            try {
                const url = isDemo ? `/api/household/rules/${encodeURIComponent(ruleId)}/toggle?demo=true` : `/api/household/rules/${encodeURIComponent(ruleId)}/toggle`;
                const res = await apiFetch(url, { method: 'POST' });
                if (res.ok) {
                    loadHouseholdRules();
                } else {
                    const err = await res.json();
                    alert('Failed to toggle rule: ' + (err.detail || 'Error'));
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function loadHouseholdRules() {
            try {
                const url = isDemo ? '/api/household/rules?demo=true' : '/api/household/rules';
                const res = await apiFetch(url);
                if (res.ok) {
                    const data = await res.json();
                    renderHouseholdRulesList(data.effective_rules || data.rules || []);
                }
            } catch (e) {
                console.error('Failed to load household rules:', e);
            }
        }

        function renderHouseholdRulesList(rules) {
            const container = document.getElementById('household-rules-container');
            const badge = document.getElementById('household-rules-count-badge');
            if (badge) badge.innerText = rules.length;
            if (!container) return;

            if (!rules.length) {
                container.innerHTML = '<div class="household-rules-empty">No household routing rules configured. Configure CO_WATCH_USER or create a custom routing rule below.</div>';
                return;
            }

            container.innerHTML = rules.map(r => {
                const rname = escapeHtml(r.name || 'Rule');
                const renabled = r.enabled !== false;
                const isProjected = Boolean(r.read_only || r.source === 'legacy_cowatch');
                const targetsStr = escapeHtml((r.targets || []).map(t => '@' + t).join(', ') || 'None');
                const devicesStr = escapeHtml((r.devices && r.devices.length) ? r.devices.join(', ') : 'All Devices');
                const showsDefault = isProjected ? 'No shows configured' : 'All Shows';
                const showsStr = escapeHtml((r.shows && r.shows.length) ? r.shows.join(', ') : showsDefault);
                const mediaStr = escapeHtml((r.media_types && r.media_types.length) ? r.media_types.map(m => m.charAt(0).toUpperCase() + m.slice(1)).join(', ') : 'All Media');

                const statusTxt = renabled ? 'Active' : 'Paused';
                const sourceBadge = isProjected ? '<span class="household-rule-source-badge">Default</span>' : '';

                let actions = '';
                if (isAdmin && !isProjected) {
                    const encId = encodeURIComponentForInlineJs(r.id || '');
                    actions = `
                    <div class="household-rule-actions">
                        <button onclick="toggleHouseholdRule(decodeURIComponent('${encId}'))" class="btn-sm household-rule-toggle">
                            ${renabled ? 'Pause' : 'Activate'}
                        </button>
                        <button onclick="deleteHouseholdRule(decodeURIComponent('${encId}'))" class="btn-sm household-rule-delete">
                            &times; Delete
                        </button>
                    </div>`;
                }

                return `
                <div class="household-rule-card${isProjected ? ' is-projected' : ''}">
                    <div class="household-rule-heading">
                        <div class="household-rule-title-group">
                            <strong>${rname}</strong>
                            ${sourceBadge}
                            <span class="household-rule-status is-${renabled ? 'active' : 'paused'}">${statusTxt}</span>
                        </div>
                        ${actions}
                    </div>
                    <div class="household-rule-details">
                        <div><span>Targets:</span> <strong>${targetsStr}</strong></div>
                        <div><span>Players:</span> <strong>📺 ${devicesStr}</strong></div>
                        <div><span>Media:</span> <strong>🎬 ${mediaStr}</strong></div>
                        <div><span>Shows:</span> <strong>📺 ${showsStr}</strong></div>
                    </div>
                </div>`;
            }).join('');
        }

        async function downloadBackup() {
            if (!isAdmin) { openUnlockModal(); return; }
            if (isDemo) { alert('Demo mode: backup download simulated.'); return; }
            const passInput = document.getElementById('backup-passphrase-input');
            const passphrase = passInput?.value?.trim() || '';
            if (!passphrase) {
                window.location.assign(appUrl('/api/backup'));
                return;
            }
            const status = document.getElementById('backup-restore-status');
            if (status) status.textContent = 'Encrypting backup…';
            try {
                const res = await apiFetch('/api/backup', {
                    headers: { 'X-Backup-Passphrase': passphrase },
                });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    throw new Error(err.detail || 'Backup download failed.');
                }
                const disposition = res.headers.get('Content-Disposition') || '';
                const match = disposition.match(/filename="?([^";]+)"?/i);
                const filename = match ? match[1] : 'omniscrobble-backup.enc.json';
                const blob = await res.blob();
                const objectUrl = URL.createObjectURL(blob);
                const link = document.createElement('a');
                link.href = objectUrl;
                link.download = filename;
                document.body.appendChild(link);
                link.click();
                link.remove();
                window.setTimeout(() => URL.revokeObjectURL(objectUrl), 10000);
                if (passInput) passInput.value = '';
                if (status) status.textContent = `Downloaded encrypted backup: ${filename}`;
            } catch (error) {
                if (status) status.textContent = `Backup failed: ${error.message}`;
            }
        }

        function formatBackupScheduleSummary(schedule) {
            if (!schedule || !schedule.enabled) {
                return 'Automated backups: disabled (configure in Settings Hub → General).';
            }
            const interval = schedule.interval_hours || 24;
            if (schedule.last_run_at) {
                const when = new Date(schedule.last_run_at).toLocaleString();
                if (schedule.last_status === 'failed') {
                    return `Automated backups: every ${interval}h. Last run failed at ${when}${schedule.last_error ? ` (${schedule.last_error})` : ''}.`;
                }
                return `Automated backups: every ${interval}h. Last run: ${when} (${schedule.last_created || 'saved'}).`;
            }
            return `Automated backups: enabled (every ${interval}h). No automated run yet.`;
        }

        async function loadBackupSnapshotStatus({ preserveSnapshotStatus = false } = {}) {
            if (!isAdmin) return;
            try {
                const url = isDemo ? '/api/backup/snapshots?demo=true' : '/api/backup/snapshots';
                const response = await apiFetch(url);
                if (!response.ok) return;
                const data = await response.json();
                const snapshots = Array.isArray(data.snapshots) ? data.snapshots : [];
                const retention = data.retention_count || 5;
                const snapStatus = document.getElementById('backup-snapshot-status');
                if (snapStatus && !preserveSnapshotStatus) {
                    snapStatus.textContent = `${snapshots.length} of ${retention} local snapshots stored under data/backups/.`;
                }
                const summary = formatBackupScheduleSummary(data.schedule);
                const cardSummary = document.getElementById('backup-schedule-summary');
                if (cardSummary) cardSummary.textContent = summary;
                const settingsSummary = document.getElementById('settings-backup-schedule-status');
                if (settingsSummary && data.schedule) {
                    settingsSummary.textContent = data.schedule.enabled ? summary : 'Disabled (opt-in).';
                }
            } catch (_e) {
                // Keep existing summary when snapshot listing is temporarily unavailable.
            }
        }

        async function createBackupSnapshot() {
            if (!isAdmin) { openUnlockModal(); return; }
            if (isDemo) { alert('Demo mode: local backup snapshot simulated.'); return; }
            const status = document.getElementById('backup-snapshot-status');
            if (status) status.textContent = 'Creating local snapshot…';
            try {
                const passInput = document.getElementById('backup-passphrase-input');
                const passphrase = passInput?.value?.trim() || '';
                const headers = passphrase ? { 'X-Backup-Passphrase': passphrase } : undefined;
                const response = await apiFetch('/api/backup/snapshots', { method: 'POST', headers });
                const result = await response.json();
                if (!response.ok) throw new Error(result.detail || 'Snapshot creation failed');
                if (passInput && passphrase) passInput.value = '';
                if (status) status.textContent = `Saved ${result.created}. ${result.retained} of ${result.retention_count} snapshots retained.`;
                loadBackupSnapshotStatus({ preserveSnapshotStatus: true });
            } catch (error) {
                if (status) status.textContent = `Snapshot failed: ${error.message}`;
            }
        }

        async function uploadBackup(input) {
            if (!isAdmin) { openUnlockModal(); return; }
            if (isDemo) {
                alert('Demo mode: backup restore simulated successfully.');
                input.value = '';
                return;
            }
            if (!input.files || !input.files[0]) return;
            const file = input.files[0];
            const status = document.getElementById('backup-restore-status');
            let passphrase = document.getElementById('backup-passphrase-input')?.value?.trim() || '';
            try {
                const previewBackup = async () => {
                    const formData = new FormData();
                    formData.append('backup_file', file);
                    if (passphrase) formData.append('passphrase', passphrase);
                    const response = await apiFetch('/api/restore/preview', {
                        method: 'POST',
                        body: formData
                    });
                    const data = await response.json();
                    if (!response.ok) {
                        if (!passphrase && /requires a passphrase/i.test(data.detail || '')) {
                            passphrase = window.prompt('Enter the backup passphrase:') || '';
                            if (!passphrase) throw new Error('Restore preview cancelled.');
                            return previewBackup();
                        }
                        throw new Error(data.detail || 'Could not validate this backup.');
                    }
                    return data;
                };
                if (status) status.textContent = 'Validating archive…';
                const preview = await previewBackup();
                const categorySummary = Object.entries(preview.categories || {}).map(([category, details]) => {
                    if (details.merge?.length) return `${category} will merge ${details.merge.join(', ')} with local data.`;
                    const replace = details.replace.length ? details.replace.join(', ') : 'none';
                    const preserve = details.preserve.length ? details.preserve.join(', ') : 'none';
                    return `${category}: replace ${replace}; preserve ${preserve}`;
                }).join('\n');
                const warningSummary = (preview.warnings || []).join('\n');
                const confirmation = [
                    `Backup preview: ${file.name}`,
                    `Source version: ${preview.source_version || 'legacy / unknown'}`,
                    `Files to restore: ${preview.files.length}`,
                    categorySummary,
                    warningSummary,
                    'Apply this restore now?'
                ].filter(Boolean).join('\n\n');
                if (!confirmAction(confirmation)) {
                    if (status) status.textContent = 'Preview complete. No files were changed.';
                    input.value = '';
                    return;
                }
                if (status) status.textContent = 'Applying validated backup…';
                const formData = new FormData();
                formData.append('backup_file', file);
                if (passphrase) formData.append('passphrase', passphrase);
                const res = await apiFetch('/api/restore', {
                    method: 'POST',
                    body: formData
                });
                if (res.ok) {
                    if (status) status.textContent = 'Backup restored. Reloading dashboard…';
                    window.location.reload();
                } else {
                    const err = await res.json();
                    throw new Error(err.detail || 'Restore failed.');
                }
            } catch (e) {
                if (status) status.textContent = `Restore stopped: ${e.message}`;
                else alert('Restore error: ' + e.message);
            }
            input.value = '';
        }
});

// ---- diagnostics.js ----
__registerModule('./diagnostics.js', (__exports, __require, __export) => {
    __export(__exports, { closeDiagnosticsDrawer: () => closeDiagnosticsDrawer, closeLogsModal: () => closeLogsModal, copyLogsToClipboard: () => copyLogsToClipboard, downloadDiagnosticsBundle: () => downloadDiagnosticsBundle, fetchLogs: () => fetchLogs, filterLogs: () => filterLogs, openDiagnosticsDrawer: () => openDiagnosticsDrawer, openLogsModal: () => openLogsModal, runBetaSelfTest: () => runBetaSelfTest, saveLogArchiveSettings: () => saveLogArchiveSettings, setLogAutoRefresh: () => setLogAutoRefresh, switchDiagnosticsTab: () => switchDiagnosticsTab, updateLogArchiveEstimate: () => updateLogArchiveEstimate });
    const { apiFetch, apiJson, cancelApiRequest, escapeHtml, extractApiErrorMessage, isAbortError, isAdmin, isDemo } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeModal, openModal, registerModal } = __require('./ui.js');
    const loadDebugWebhooks = (...__args) => __omniExports['./webhook_inspector.js'].loadDebugWebhooks(...__args);

        let allRawLogs = [];
        let allLogEntries = [];
        let visibleRawLogs = [];
        let logRefreshTimer = null;

        function parseLogEntry(line) {
            const levelMatch = line.match(/\[([A-Z]+)\]/);
            const timestampMatch = line.match(/\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))/);
            return { line, level: levelMatch ? levelMatch[1] : 'UNKNOWN', timestamp: timestampMatch ? timestampMatch[1] : '' };
        }

        function setLogAutoRefresh() {
            if (logRefreshTimer) clearInterval(logRefreshTimer);
            logRefreshTimer = null;
            const seconds = Number(document.getElementById('logs-refresh-interval')?.value || 0);
            if (!seconds || document.getElementById('diagnostics-pane-logs')?.hidden) return;
            logRefreshTimer = setInterval(fetchLogs, seconds * 1000);
        }

        function updateLogArchiveEstimate() {
            const size = Number(document.getElementById('logs-archive-size')?.value || 10);
            const countInput = document.getElementById('logs-archive-count');
            const maxCount = Math.max(1, Math.min(50, Math.floor(128 / size) - 1));
            if (countInput) {
                countInput.max = String(maxCount);
                if (Number(countInput.value) > maxCount) countInput.value = String(maxCount);
            }
            const count = Number(countInput?.value || 5);
            const estimate = document.getElementById('logs-archive-cap');
            if (estimate) estimate.textContent = `Maximum storage: about ${size * (count + 1)} MiB`;
        }

        async function saveLogArchiveSettings() {
            if (!isAdmin || isDemo) return;
            const sizeInput = document.getElementById('logs-archive-size');
            const countInput = document.getElementById('logs-archive-count');
            const status = document.getElementById('logs-archive-status');
            const maxMiB = Number(sizeInput?.value);
            const backupCount = Number(countInput?.value);
            const maxCount = Number.isFinite(maxMiB) && maxMiB > 0
                ? Math.max(1, Math.min(50, Math.floor(128 / maxMiB) - 1))
                : 1;
            if (!Number.isInteger(maxMiB) || maxMiB < 1 || maxMiB > 64 || !Number.isInteger(backupCount) || backupCount < 1 || backupCount > maxCount) {
                if (status) status.textContent = `Choose a file size from 1–64 MiB and no more than ${maxCount} archives at that size.`;
                return;
            }
            if (status) status.textContent = 'Saving…';
            try {
                const data = await apiJson('/api/settings', {
                    method: 'POST',
                    json: { logs: { max_bytes: maxMiB * 1024 * 1024, backup_count: backupCount } },
                    errorMessage: 'Unable to save log archive settings.',
                });
                const saved = data.settings?.logs || { max_bytes: maxMiB * 1024 * 1024, backup_count: backupCount };
                if (sizeInput) sizeInput.value = String(Math.round(saved.max_bytes / (1024 * 1024)));
                if (countInput) countInput.value = String(saved.backup_count);
                updateLogArchiveEstimate();
                if (status) status.textContent = 'Saved and applied.';
                fetchLogs();
            } catch (error) {
                if (status) status.textContent = `Save failed: ${error.message}`;
            }
        }

        function formatLogTimestamp(line) {
            const match = line.match(/\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))/);
            if (!match) return escapeHtml(line);
            const date = new Date(match[1]);
            if (Number.isNaN(date.getTime())) return escapeHtml(line);
            const local = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' }).format(date);
            return `${escapeHtml(line.slice(0, match.index))}<time datetime="${escapeHtml(match[1])}" title="UTC: ${escapeHtml(date.toISOString())}">${escapeHtml(local)}</time>${escapeHtml(line.slice(match.index + match[1].length))}`;
        }

        function openLogsModal() {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            openDiagnosticsDrawer('logs');
            fetchLogs();
        }

        function closeLogsModal() {
            closeDiagnosticsDrawer();
        }

        registerModal('diagnostics-modal', {
            onClose: () => {
                if (logRefreshTimer) clearInterval(logRefreshTimer);
                logRefreshTimer = null;
                cancelApiRequest('logs:poll');
                cancelApiRequest('webhook_inspector:load');
            },
        });

        function openDiagnosticsDrawer(tab = 'logs') {
            openModal('diagnostics-modal');
            switchDiagnosticsTab(tab);
        }

        function switchDiagnosticsTab(tab) {
            ['logs', 'inspector', 'selftest'].forEach((name) => {
                const pane = document.getElementById(`diagnostics-pane-${name}`);
                const button = document.getElementById(`diagnostics-tab-${name}`);
                if (pane) pane.hidden = name !== tab;
                if (button) button.setAttribute('aria-selected', String(name === tab));
            });
            if (tab === 'inspector') loadDebugWebhooks();
            setLogAutoRefresh();
        }

        function closeDiagnosticsDrawer() {
            closeModal('diagnostics-modal');
        }

        async function fetchLogs() {
            const terminal = document.getElementById('logs-terminal');
            const badge = document.getElementById('logs-source-badge');
            if (!terminal) return;
            try {
                const url = isDemo ? '/api/logs?demo=true' : '/api/logs';
                const res = await apiFetch(url, { cancelKey: 'logs:poll' });
                if (res.ok) {
                    const data = await res.json();
                    if (badge) {
                        badge.textContent = data.source === 'journalctl' ? 'journalctl --user' : (data.source.includes('demo') ? 'simulated journal' : 'app buffer');
                    }
                    allRawLogs = data.lines || [];
                    allLogEntries = data.entries || allRawLogs.map(parseLogEntry);
                    const archivePanel = document.getElementById('logs-archive-settings');
                    if (archivePanel) archivePanel.hidden = !isAdmin || isDemo;
                    if (data.archive_settings) {
                        const sizeInput = document.getElementById('logs-archive-size');
                        const countInput = document.getElementById('logs-archive-count');
                        if (sizeInput) sizeInput.value = String(Math.round(data.archive_settings.max_bytes / (1024 * 1024)));
                        if (countInput) countInput.value = String(data.archive_settings.backup_count);
                        updateLogArchiveEstimate();
                    }
                    filterLogs();
                } else if (res.status === 401) {
                    closeLogsModal();
                    openUnlockModal();
                } else {
                    terminal.innerHTML = '<span class="u-color-ef4444">Failed to load logs from server.</span>';
                }
            } catch (e) {
                if (isAbortError(e)) return;
                terminal.innerHTML = '<span class="u-color-ef4444">Network error fetching logs: ' + escapeHtml(e.message) + '</span>';
            }
        }

        function filterLogs() {
            const searchInput = document.getElementById('logs-search-input');
            const levelSelect = document.getElementById('logs-level-select');
            const terminal = document.getElementById('logs-terminal');
            const countLabel = document.getElementById('logs-count-label');
            const autoScroll = document.getElementById('logs-tail-checkbox');
            if (!terminal) return;

            const query = (searchInput ? searchInput.value : '').toLowerCase().trim();
            const level = levelSelect ? levelSelect.value : 'ALL';

            const filteredEntries = allLogEntries.filter(entry => {
                const line = entry.line || `${entry.timestamp || ''} [${entry.level || 'UNKNOWN'}] ${entry.name || ''}: ${entry.message || ''}`;
                const lower = line.toLowerCase();
                const severity = String(entry.level || 'UNKNOWN').toUpperCase();
                if (query && !lower.includes(query)) return false;
                if (level === 'ERROR') return ['ERROR', 'CRITICAL', 'FATAL'].includes(severity);
                if (level === 'WARNING') return ['WARNING', 'ERROR', 'CRITICAL', 'FATAL'].includes(severity);
                if (level === 'INFO') return ['INFO', 'WARNING', 'ERROR', 'CRITICAL', 'FATAL'].includes(severity);
                return true;
            });
            const filtered = filteredEntries.map(entry => entry.line || `${entry.timestamp || ''} [${entry.level || 'UNKNOWN'}] ${entry.name || ''}: ${entry.message || ''}`);
            visibleRawLogs = filtered;

            if (countLabel) countLabel.textContent = `${filtered.length} lines`;

            if (filtered.length === 0) {
                terminal.innerHTML = '<span class="u-color-text-muted u-font-style-italic">No log lines matched filter criteria.</span>';
                return;
            }

            terminal.innerHTML = filteredEntries.map((entry, index) => {
                const line = filtered[index];
                const safe = formatLogTimestamp(line);
                const severity = String(entry.level || 'UNKNOWN').toUpperCase();
                if (['ERROR', 'CRITICAL', 'FATAL'].includes(severity)) {
                    return `<div class="u-color-f87171">${safe}</div>`;
                }
                if (severity === 'WARNING') {
                    return `<div class="u-color-fbbf24">${safe}</div>`;
                }
                if (severity === 'INFO') {
                    return `<div class="u-color-text-heading"><span class="u-color-accent-color">[INFO]</span>${safe.replace('[INFO]', '')}</div>`;
                }
                return `<div>${safe}</div>`;
            }).join('');

            if (autoScroll && autoScroll.checked) {
                terminal.scrollTop = terminal.scrollHeight;
            }
        }

        function copyLogsToClipboard() {
            const btn = document.getElementById('copy-logs-btn');
            const text = visibleRawLogs.join('\n');
            const legacyCopy = () => {
                const textarea = document.createElement('textarea');
                textarea.value = text;
                textarea.setAttribute('readonly', '');
                textarea.style.position = 'fixed';
                textarea.style.opacity = '0';
                document.body.appendChild(textarea);
                textarea.select();
                const copied = document.execCommand('copy');
                textarea.remove();
                return copied;
            };
            const showCopied = () => {
                if (!btn) return;
                const orig = btn.innerHTML;
                btn.innerHTML = '✓ Copied!';
                btn.style.background = 'var(--status-playing)';
                setTimeout(() => {
                    btn.innerHTML = orig;
                    btn.style.background = 'var(--accent-color)';
                }, 2000);
            };
            const fallbackOrFail = () => {
                if (legacyCopy()) showCopied();
                else alert('Unable to copy logs. Select and copy them manually.');
            };
            if (!navigator.clipboard || !navigator.clipboard.writeText) {
                fallbackOrFail();
                return;
            }
            navigator.clipboard.writeText(text).then(showCopied).catch(fallbackOrFail);
        }

        function parseBundleFilename(disposition) {
            const fallback = 'omniscrobble-diagnostics.json';
            if (!disposition) return fallback;
            let raw;
            const starMatch = disposition.match(/(?:^|;\s*)filename\*\s*=\s*(?:[^']*'(?:[^']*)?')?([^;\r\n]+)/i);
            if (starMatch && starMatch[1]) {
                const candidate = starMatch[1].trim().replace(/^"(.*)"$/, '$1');
                try {
                    raw = decodeURIComponent(candidate);
                } catch (_err) {
                    raw = candidate;
                }
            } else {
                const plainMatch = disposition.match(/(?:^|;\s*)filename\s*=\s*(?:"([^"\r\n]+)"|([^;\r\n]+))/i);
                raw = (plainMatch && (plainMatch[1] || plainMatch[2]) || '').trim();
            }
            const sanitized = raw
                .replace(/[\r\n\t/\\]/g, '')
                .replace(/[^\x20-\x7E]/g, '')
                .trim();
            return sanitized || fallback;
        }

        async function downloadDiagnosticsBundle(button) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const targetBtn = button || document.getElementById('download-diagnostics-bundle-btn');
            const status = document.getElementById('diagnostics-bundle-status');
            if (targetBtn) {
                targetBtn.disabled = true;
                targetBtn.setAttribute('aria-busy', 'true');
            }
            if (status) status.textContent = 'Building redacted support bundle…';
            try {
                const url = isDemo ? '/api/diagnostics/bundle?demo=true' : '/api/diagnostics/bundle';
                const res = await apiFetch(url, { cache: 'no-store' });
                if (res.status === 401) {
                    if (status) status.textContent = 'Admin access is required to download a diagnostic bundle.';
                    openUnlockModal();
                    return;
                }
                if (!res.ok) {
                    const errData = await res.json().catch(() => null);
                    throw new Error(extractApiErrorMessage(errData, res.status, 'Could not generate diagnostic bundle.'));
                }
                const filename = parseBundleFilename(res.headers.get('Content-Disposition') || '');
                const bytes = await res.arrayBuffer();
                const blob = new Blob([bytes], { type: 'application/octet-stream' });
                const objectUrl = URL.createObjectURL(blob);
                try {
                    const link = document.createElement('a');
                    link.href = objectUrl;
                    link.download = filename;
                    document.body.appendChild(link);
                    link.click();
                    link.remove();
                } finally {
                    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
                }
                if (status) status.textContent = `Downloaded ${filename} (redacted, secret-free).`;
            } catch (error) {
                if (status) status.textContent = `Download failed: ${error.message || 'Unknown error'}`;
            } finally {
                if (targetBtn) {
                    targetBtn.disabled = false;
                    targetBtn.removeAttribute('aria-busy');
                }
            }
        }

        async function runBetaSelfTest(integration = 'all') {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const status = document.getElementById('beta-selftest-status');
            const resultsEl = document.getElementById('beta-selftest-results');
            if (status) status.textContent = 'Running non-destructive self-tests…';
            if (resultsEl) resultsEl.textContent = '';
            try {
                const url = isDemo ? '/api/diagnostics/self-test?demo=true' : '/api/diagnostics/self-test';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ integration }),
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (status) status.textContent = data.detail || 'Self-test failed.';
                    return;
                }
                const sum = data.summary || {};
                if (status) {
                    status.textContent = `Verified ready: ${sum.verified_ready || 0} • Partial: ${sum.partial || 0} • Not configured: ${sum.not_configured || 0} • Failed: ${sum.failed || 0}`;
                }
                const rows = Array.isArray(data.results) ? data.results : [];
                if (resultsEl) {
                    resultsEl.innerHTML = rows.map((row) => {
                        const checks = Array.isArray(row.checks)
                            ? row.checks.map((c) => `<li><strong>${escapeHtml(c.name)}</strong> [${escapeHtml(c.status)}]: ${escapeHtml(c.detail || '')}</li>`).join('')
                            : '';
                        return `<div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px u-font-size-12px">
                            <div class="u-display-flex u-justify-content-space-between u-flex-wrap-wrap u-gap-6px">
                                <strong>${escapeHtml(String(row.integration || '').toUpperCase())}</strong>
                                <span>${escapeHtml(String(row.verdict || '').replaceAll('_', ' '))}</span>
                            </div>
                            <ul>${checks}</ul>
                        </div>`;
                    }).join('');
                }
            } catch (_error) {
                if (status) status.textContent = 'Self-test request failed.';
            }
        }
});

// ---- webhook_tests.js ----
__registerModule('./webhook_tests.js', (__exports, __require, __export) => {
    __export(__exports, { workspaceCards: () => workspaceCards, applyCardVisibility: () => applyCardVisibility, applyDashboardCardLayout: () => applyDashboardCardLayout, closeReconcileModal: () => closeReconcileModal, closeShortcutsModal: () => closeShortcutsModal, closeTestWebhookModal: () => closeTestWebhookModal, closeThemeModal: () => closeThemeModal, cycleTheme: () => cycleTheme, executeAllReconcile: () => executeAllReconcile, executeSelectedReconcile: () => executeSelectedReconcile, fetchDiscrepancies: () => fetchDiscrepancies, filterReconcile: () => filterReconcile, getDensity: () => getDensity, getHiddenCards: () => getHiddenCards, initAppearance: () => initAppearance, moveDashboardCard: () => moveDashboardCard, onReconcileItemCheckboxChange: () => onReconcileItemCheckboxChange, onReconcileS2SDirectionChange: () => onReconcileS2SDirectionChange, onReconcileServerPairChange: () => onReconcileServerPairChange, openActiveReconcileSettings: () => openActiveReconcileSettings, openReconcileModal: () => openReconcileModal, openShortcutsModal: () => openShortcutsModal, openTestWebhookModal: () => openTestWebhookModal, openThemeModal: () => openThemeModal, quickReconcileTraktToPlex: () => quickReconcileTraktToPlex, renderCardVisibilityPickers: () => renderCardVisibilityPickers, renderThemePickers: () => renderThemePickers, resetCardVisibility: () => resetCardVisibility, resetDashboardCardLayout: () => resetDashboardCardLayout, setAccent: () => setAccent, setAppearancePreference: () => setAppearancePreference, setCardVisibility: () => setCardVisibility, setDashboardCardPinned: () => setDashboardCardPinned, setDensity: () => setDensity, setTextSize: () => setTextSize, setTheme: () => setTheme, submitTestWebhook: () => submitTestWebhook, swapReconcileServers: () => swapReconcileServers, switchReconcileMode: () => switchReconcileMode, switchReconcileServer: () => switchReconcileServer, switchWebhookTab: () => switchWebhookTab, toggleCowatchMovies: () => toggleCowatchMovies, toggleSelectAllReconcile: () => toggleSelectAllReconcile, toggleTestMediaFields: () => toggleTestMediaFields, toggleTheme: () => toggleTheme, updateAppearanceControls: () => updateAppearanceControls, updateDensityUI: () => updateDensityUI, updateThemeUI: () => updateThemeUI });
    const { fetchEvents } = __require('./activity.js');
    const { apiFetch, escapeHtml, isAdmin, isDemo } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { loadHouseholdRules } = __require('./cowatch.js');
    const { openLogsModal } = __require('./diagnostics.js');
    const { openReconcileSettingsModal, openSettingsModal } = __require('./settings.js');
    const { closeAllModals, closeModal, confirmAction, openModal, registerModal, syncSelectionState } = __require('./ui.js');

        registerModal('test-modal');
        registerModal('theme-modal');
        registerModal('shortcuts-modal');
        registerModal('reconcile-modal');

        function openTestWebhookModal() {
            if (!isAdmin && !isDemo) { openUnlockModal(); return; }
            openModal('test-modal');
        }

        function closeTestWebhookModal() {
            closeModal('test-modal');
        }

        function toggleTestMediaFields(type) {
            const showRow = document.getElementById('test-show-row');
            const sCol = document.getElementById('test-season-col');
            const eCol = document.getElementById('test-episode-col');
            if (type === 'movie') {
                if (showRow) showRow.style.display = 'none';
                if (sCol) sCol.style.display = 'none';
                if (eCol) eCol.style.display = 'none';
            } else {
                if (showRow) showRow.style.display = 'block';
                if (sCol) sCol.style.display = 'block';
                if (eCol) eCol.style.display = 'block';
            }
        }

        async function submitTestWebhook() {
            const btn = document.getElementById('test-submit-btn');
            const resBox = document.getElementById('test-result-box');
            const eventVal = document.getElementById('test-event-select').value;
            const typeVal = document.getElementById('test-type-select').value;
            const showTitle = document.getElementById('test-show-input').value.trim();
            const titleVal = document.getElementById('test-title-input').value.trim();
            const seasonVal = parseInt(document.getElementById('test-season-input').value) || 1;
            const episodeVal = parseInt(document.getElementById('test-episode-input').value) || 1;
            const execTrakt = document.getElementById('test-execute-trakt').checked;

            if (btn) {
                btn.disabled = true;
                btn.textContent = 'Simulating...';
            }
            if (resBox) resBox.style.display = 'none';

            try {
                if (isDemo) {
                    if (resBox) {
                        resBox.style.display = 'block';
                        resBox.innerHTML = '<span class="u-color-10b981">✓ Simulated webhook passed in Demo mode.</span>';
                    }
                    if (btn) { btn.disabled = false; btn.textContent = '▶ Run Simulation'; }
                    return;
                }
                const res = await apiFetch('/api/test/webhook', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        event: eventVal,
                        media_type: typeVal,
                        title: titleVal || (typeVal === 'movie' ? 'Synthetic Movie' : 'Synthetic Episode'),
                        show_title: typeVal === 'episode' ? showTitle : null,
                        season: seasonVal,
                        episode: episodeVal,
                        execute_trakt: execTrakt
                    })
                });
                const data = await res.json();
                if (btn) { btn.disabled = false; btn.textContent = '▶ Run Simulation'; }
                if (resBox) {
                    resBox.style.display = 'block';
                    const cw = data.cowatch || {};
                        resBox.innerHTML = `<div>Status: <strong class="u-color-10b981">${escapeHtml(data.status)}</strong></div>` +
                        `<div>Parsed: ${escapeHtml(data.parsed.title)} (${escapeHtml(data.parsed.media_type)})</div>` +
                        `<div>Co-Watch: <span class="webhook-test-eligibility ${cw.eligible ? 'is-eligible' : 'is-ineligible'}">${cw.eligible ? 'Eligible' : 'Not Eligible'}</span> &bull; ${escapeHtml(cw.reason || '')}</div>`;
                }
                fetchEvents();
            } catch (e) {
                if (btn) { btn.disabled = false; btn.textContent = '▶ Run Simulation'; }
                if (resBox) {
                    resBox.style.display = 'block';
                    resBox.innerHTML = `<span class="u-color-ef4444">Error: ${escapeHtml(e.message)}</span>`;
                }
            }
        }

        async function toggleCowatchMovies() {
            if (!isAdmin) { openUnlockModal(); return; }
            const statusEl = document.getElementById('cowatch-movies-status');
            const btn = document.getElementById('cowatch-movies-btn');
            const currentEnabled = statusEl ? statusEl.textContent.trim().toLowerCase() === 'enabled' : false;
            const newTarget = !currentEnabled;
            if (btn) {
                btn.disabled = true;
                btn.textContent = 'Updating...';
            }
            try {
                const url = isDemo ? '/api/cowatch/settings?demo=true' : '/api/cowatch/settings';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ co_watch_movies: newTarget })
                });
                if (res.ok) {
                    const data = await res.json();
                    const isNowEnabled = data.co_watch_movies;
                    if (statusEl) statusEl.textContent = isNowEnabled ? 'Enabled' : 'Disabled';
                    if (btn) {
                        btn.textContent = `Toggle Movies (${isNowEnabled ? 'Disable' : 'Enable'})`;
                        btn.disabled = false;
                    }
                    loadHouseholdRules();
                } else {
                    alert('Failed to update co-watch movie settings');
                    if (btn) btn.disabled = false;
                }
            } catch (e) {
                alert('Error: ' + e.message);
                if (btn) btn.disabled = false;
            }
        }

        // -------------------------------------------------------------
        // Multi-Theme Palette Engine & Accents (Phase 1)
        // -------------------------------------------------------------
        const THEMES = [
            { id: 'system', name: 'System', desc: 'Match your browser appearance', icon: '🌓', bg: 'linear-gradient(135deg, #ffffff 50%, #0f172a 50%)', card: 'var(--bg-surface)', border: 'var(--border-color)' },
            { id: 'light', name: 'Light', desc: 'Bright neutral palette', icon: '☀️', bg: '#f8fafc', card: '#ffffff', border: '#cbd5e1', text: '#0f172a', muted: '#475569' },
            { id: 'slate', name: 'Slate', desc: 'Oceanic Slate (Default)', icon: '🌊', bg: '#0f172a', card: 'var(--bg-surface)', border: 'var(--border-color)' },
            { id: 'oled', name: 'OLED', desc: 'True Black (#000000)', icon: '⬛', bg: '#000000', card: '#09090b', border: '#27272a', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'nord', name: 'Nord', desc: 'Arctic Frost & Polar Night', icon: '❄️', bg: '#242933', card: '#2e3440', border: '#4c566a', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'catppuccin', name: 'Catppuccin', desc: 'Cozy Mocha Dark', icon: '☕', bg: '#181825', card: '#1e1e2e', border: '#313244', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'tokyonight', name: 'Tokyo Night', desc: 'Cyberpunk Neon Dark', icon: '🌃', bg: '#1a1b26', card: '#1f2335', border: '#292e42', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'dracula', name: 'Dracula', desc: 'Classic Vampire Contrast', icon: '🧛', bg: '#21222c', card: '#282a36', border: '#44475a', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'emerald', name: 'Emerald', desc: 'Forest Pine Obsidian', icon: '🌲', bg: '#061a14', card: '#0d2820', border: '#1b4337', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'rosepine', name: 'Rosé Pine', desc: 'All Natural Dark Aesthetic', icon: '🌹', bg: '#191724', card: '#21202e', border: '#393552', text: '#f8fafc', muted: '#94a3b8' }
        ];

        const ACCENTS = [
            { id: 'sky', name: 'Sky', hex: '#38bdf8' },
            { id: 'amber', name: 'Amber', hex: 'var(--status-paused)' },
            { id: 'trakt', name: 'Trakt Red', hex: '#ed1c24' },
            { id: 'plex', name: 'Plex Gold', hex: '#e5a00d' },
            { id: 'jellyfin', name: 'Jellyfin Purple', hex: '#aa5cc3' },
            { id: 'emerald', name: 'Emerald', hex: 'var(--status-playing)' },
            { id: 'cyan', name: 'Cyan', hex: '#06b6d4' },
            { id: 'rose', name: 'Rosé', hex: '#eb6f92' },
            { id: 'mauve', name: 'Mauve', hex: '#cba6f7' }
        ];

        function getCurrentTheme() {
            return localStorage.getItem('omniscrobble_theme') || 'slate';
        }

        function getCurrentAccent() {
            return localStorage.getItem('omniscrobble_accent') || 'sky';
        }

        function setTheme(themeId) {
            const root = document.documentElement;
            THEMES.forEach(t => root.classList.remove('theme-' + t.id));
            const selectedTheme = THEMES.some(theme => theme.id === themeId) ? themeId : 'slate';
            root.classList.remove('theme-light');
            if (selectedTheme === 'light' || (selectedTheme === 'system' && window.matchMedia?.('(prefers-color-scheme: light)').matches)) root.classList.add('theme-light');
            else if (selectedTheme !== 'slate' && selectedTheme !== 'system') root.classList.add('theme-' + selectedTheme);
            localStorage.setItem('omniscrobble_theme', selectedTheme);
            updateThemeUI();
        }

        function syncSystemTheme(event) {
            if (getCurrentTheme() !== 'system') return;
            document.documentElement.classList.toggle('theme-light', Boolean(event?.matches ?? window.matchMedia?.('(prefers-color-scheme: light)').matches));
        }

        function setAccent(accentId) {
            const root = document.documentElement;
            ACCENTS.forEach(a => root.classList.remove('accent-' + a.id));
            if (accentId) {
                root.classList.add('accent-' + accentId);
            }
            localStorage.setItem('omniscrobble_accent', accentId);
            updateThemeUI();
        }

        function cycleTheme() {
            const current = getCurrentTheme();
            const idx = THEMES.findIndex(t => t.id === current);
            const nextIdx = (idx + 1) % THEMES.length;
            setTheme(THEMES[nextIdx].id);
        }

        function toggleTheme() {
            // Backward-compatible helper
            const current = getCurrentTheme();
            setTheme(current === 'oled' ? 'slate' : 'oled');
        }

        function updateThemeUI() {
            const currentTheme = getCurrentTheme();
            const themeObj = THEMES.find(t => t.id === currentTheme) || THEMES[0];

            // Header button update
            const btnLabel = document.getElementById('theme-btn-label');
            if (btnLabel) {
                btnLabel.textContent = themeObj.name;
            }
            const themeBtn = document.getElementById('theme-toggle-btn');
            if (themeBtn) {
                themeBtn.title = `Current Theme: ${themeObj.name} (Press 'T' to cycle, click to configure)`;
            }

            renderThemePickers();
            if (typeof updateDensityUI === 'function') updateDensityUI();
            if (typeof renderCardVisibilityPickers === 'function') renderCardVisibilityPickers();
        }

        function renderThemePickers() {
            const currentTheme = getCurrentTheme();
            const currentAccent = getCurrentAccent();

            const themeContainers = [
                document.getElementById('theme-modal-palette-grid'),
                document.getElementById('settings-theme-grid')
            ];

            themeContainers.forEach(container => {
                if (!container) return;
                container.innerHTML = THEMES.map(t => {
                    const isSelected = t.id === currentTheme;
                    return `
                            <div onclick="setTheme('${t.id}')" class="theme-preview-card${isSelected ? ' is-selected' : ''}" style="--theme-card:${t.card};--theme-border:${t.border};--theme-swatch:${t.bg};">
                            <div class="theme-preview-swatch">
                                ${t.icon}
                            </div>
                            <div class="u-min-width-0 u-flex-1">
                                <div class="u-font-size-13px u-font-weight-600 u-color-text-main u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis"${t.text ? ` style="color:${t.text};"` : ''}>
                                    ${t.name} ${isSelected ? '✓' : ''}
                                </div>
                                <div class="u-font-size-11px u-color-text-muted u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis"${t.muted ? ` style="color:${t.muted};"` : ''}>
                                    ${t.desc}
                                </div>
                            </div>
                        </div>
                    `;
                }).join('');
            });

            const accentContainers = [
                document.getElementById('theme-modal-accent-grid'),
                document.getElementById('settings-accent-grid')
            ];

            accentContainers.forEach(container => {
                if (!container) return;
                container.innerHTML = ACCENTS.map(a => {
                    const isSelected = a.id === currentAccent;
                    return `
                        <button type="button" onclick="setAccent('${a.id}')" class="accent-preview-button${isSelected ? ' is-selected' : ''}" style="--accent-preview:${a.hex};">
                            <span class="accent-preview-swatch"></span>
                            <span>${a.name}</span>
                            ${isSelected ? '<span class="u-font-size-11px">✓</span>' : ''}
                        </button>
                    `;
                }).join('');
            });
        }

        // Display Density (Comfortable vs Compact)
        function getDensity() {
            return localStorage.getItem('omniscrobble_density') || 'comfortable';
        }

        function setDensity(mode) {
            const root = document.documentElement;
            if (mode === 'compact') {
                root.classList.add('density-compact');
                localStorage.setItem('omniscrobble_density', 'compact');
            } else {
                root.classList.remove('density-compact');
                localStorage.setItem('omniscrobble_density', 'comfortable');
            }
            updateDensityUI();
        }

        function setTextSize(size) {
            const selected = ['small', 'default', 'large'].includes(size) ? size : 'default';
            document.documentElement.classList.remove('text-size-small', 'text-size-large');
            if (selected !== 'default') document.documentElement.classList.add(`text-size-${selected}`);
            localStorage.setItem('omniscrobble_text_size', selected);
            updateAppearanceControls();
        }

        function setAppearancePreference(preference, enabled) {
            const config = {
                'reduce-motion': {className: 'reduce-motion', storageKey: 'omniscrobble_reduce_motion', controlId: 'appearance-reduce-motion'},
                'high-contrast': {className: 'high-contrast', storageKey: 'omniscrobble_high_contrast', controlId: 'appearance-high-contrast'}
            }[preference];
            if (!config) return;
            document.documentElement.classList.toggle(config.className, Boolean(enabled));
            localStorage.setItem(config.storageKey, String(Boolean(enabled)));
            const control = document.getElementById(config.controlId);
            if (control) control.checked = Boolean(enabled);
        }

        function updateAppearanceControls() {
            const textSize = ['small', 'large'].find(size => document.documentElement.classList.contains(`text-size-${size}`)) || 'default';
            document.querySelectorAll('[data-text-size]').forEach(button => {
                const selected = button.dataset.textSize === textSize;
                button.setAttribute('aria-pressed', String(selected));
                button.classList.toggle('is-selected', selected);
            });
            const reduceMotion = document.getElementById('appearance-reduce-motion');
            const highContrast = document.getElementById('appearance-high-contrast');
            if (reduceMotion) reduceMotion.checked = document.documentElement.classList.contains('reduce-motion');
            if (highContrast) highContrast.checked = document.documentElement.classList.contains('high-contrast');
        }

        function updateDensityUI() {
            const mode = getDensity();
            const btnComf = document.getElementById('density-btn-comfortable');
            const btnComp = document.getElementById('density-btn-compact');
            if (btnComf) {
                if (mode === 'comfortable') {
                    btnComf.style.background = 'var(--accent-color, var(--accent-color))';
                    btnComf.style.color = 'var(--accent-text)';
                    btnComf.style.borderColor = 'var(--accent-color, var(--accent-color))';
                } else {
                    btnComf.style.background = 'var(--bg-surface)';
                    btnComf.style.color = 'var(--text-muted)';
                    btnComf.style.borderColor = 'var(--border-color)';
                }
            }
            if (btnComp) {
                if (mode === 'compact') {
                    btnComp.style.background = 'var(--accent-color, var(--accent-color))';
                    btnComp.style.color = 'var(--accent-text)';
                    btnComp.style.borderColor = 'var(--accent-color, var(--accent-color))';
                } else {
                    btnComp.style.background = 'var(--bg-surface)';
                    btnComp.style.color = 'var(--text-muted)';
                    btnComp.style.borderColor = 'var(--border-color)';
                }
            }
        }

        // Dashboard Card Visibility Controls
        const DASHBOARD_CARDS = [
            { id: 'active-playback-card', workspace: 'operations', label: 'Active Playback Stream', desc: 'Live sessions, progress bar, ambient backdrop' },
            { id: 'card-up-next', workspace: 'operations', label: 'Up Next & Upcoming', desc: 'Next episodes from watch history and 7-day Sonarr/Radarr drops' },
            { id: 'card-activity', workspace: 'operations', label: 'Live Activity History', desc: 'Real-time telemetry event stream and search' },
            { id: 'card-watch-lists', workspace: 'watch-lists', label: 'Shared Watch Lists', desc: 'Household lists and collection tools' },
            { id: 'card-server-config', workspace: 'trackers', label: 'Server & Account Status', desc: 'Account pairing, endpoints, and sync controls' },
            { id: 'card-ecosystem', workspace: 'trackers', label: 'Multi-Server Ecosystem', desc: 'Plex, Jellyfin, and Emby ingest status' },
            { id: 'card-multi-tracker', workspace: 'trackers', label: 'Multi-Tracker Cloud Hub', desc: 'Supported tracker connections and sync status' },
            { id: 'card-reconciliation', workspace: 'trackers', label: 'Two-Way Library Reconciliation', desc: 'Scan and sync discrepancies across libraries' },
            { id: 'card-cowatch', workspace: 'automation', label: 'Watch Together & Household', desc: 'Partner scrobbling, co-watch, and routing' },
            { id: 'automation-rules-card', workspace: 'automation', label: 'Event Automation Rules', desc: 'Rule editor, review queue, and event previews' },
            { id: 'card-arr-bridge', workspace: 'automation', label: 'Automation & Content Bridge', desc: 'Sonarr and Radarr webhook monitoring' },
            { id: 'card-analytics', workspace: 'analytics', label: 'Analytics', desc: 'Playback trends and viewing summaries' },
            { id: 'card-backup', workspace: 'diagnostics', label: 'System Operations & Backup', desc: 'Snapshots, restore, and maintenance' }
        ];

        function dashboardCardPreference(key, fallback) {
            try {
                const parsed = JSON.parse(localStorage.getItem(key) || 'null');
                if (Array.isArray(fallback)) return Array.isArray(parsed) ? parsed : fallback;
                return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : fallback;
            } catch (_e) { return fallback; }
        }

        function orderedDashboardCards(workspace, ids) {
            const storedOrder = dashboardCardPreference('omniscrobble_card_order', {});
            const stored = Array.isArray(storedOrder[workspace]) ? storedOrder[workspace] : [];
            const order = [...stored.filter(id => ids.includes(id)), ...ids.filter(id => !stored.includes(id))];
            const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []);
            return order.filter(id => pinned.includes(id)).concat(order.filter(id => !pinned.includes(id)));
        }

        const workspaceCards = {
            operations: ['active-playback-card', 'card-up-next', 'card-activity'],
            'watch-lists': ['card-watch-lists'],
            trackers: ['card-server-config', 'card-ecosystem', 'card-multi-tracker', 'card-reconciliation'],
            automation: ['card-cowatch', 'automation-rules-card', 'card-arr-bridge'],
            analytics: ['card-analytics'],
            diagnostics: ['card-backup']
        };

        function applyDashboardCardLayout() {
            Object.entries(workspaceCards).forEach(([workspace, ids]) => {
                const panel = document.getElementById(`view-${workspace}`);
                if (!panel) return;
                orderedDashboardCards(workspace, ids).forEach(id => {
                    const card = document.getElementById(id);
                    if (card) panel.appendChild(card);
                });
            });
        }

        function moveDashboardCard(cardId, direction) {
            const workspace = Object.keys(workspaceCards).find(name => workspaceCards[name].includes(cardId));
            if (!workspace) return;
            const orderPrefs = dashboardCardPreference('omniscrobble_card_order', {});
            const ids = workspaceCards[workspace];
            const storedOrder = Array.isArray(orderPrefs[workspace]) ? orderPrefs[workspace].filter(id => ids.includes(id)) : [];
            const order = [...storedOrder, ...ids.filter(id => !storedOrder.includes(id))];
            const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []);
            const group = order.filter(id => pinned.includes(id) === pinned.includes(cardId));
            const index = group.indexOf(cardId);
            const next = index + direction;
            if (index < 0 || next < 0 || next >= group.length) return;
            const swap = group[next];
            const a = order.indexOf(cardId); const b = order.indexOf(swap);
            [order[a], order[b]] = [order[b], order[a]];
            orderPrefs[workspace] = order;
            localStorage.setItem('omniscrobble_card_order', JSON.stringify(orderPrefs));
            applyDashboardCardLayout();
            renderCardVisibilityPickers();
        }

        function setDashboardCardPinned(cardId, pinnedState) {
            const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []).filter(id => DASHBOARD_CARDS.some(card => card.id === id));
            const next = pinned.filter(id => id !== cardId);
            if (pinnedState) next.push(cardId);
            localStorage.setItem('omniscrobble_pinned_cards', JSON.stringify(next));
            applyDashboardCardLayout();
            renderCardVisibilityPickers();
        }

        function resetDashboardCardLayout() {
            localStorage.removeItem('omniscrobble_card_order');
            localStorage.removeItem('omniscrobble_pinned_cards');
            applyDashboardCardLayout();
            renderCardVisibilityPickers();
        }

        function getHiddenCards() {
            try {
                const stored = localStorage.getItem('omniscrobble_hidden_cards');
                return stored ? JSON.parse(stored) : [];
            } catch (_e) {
                return [];
            }
        }

        function setCardVisibility(cardId, isVisible) {
            let hidden = getHiddenCards();
            if (isVisible) {
                hidden = hidden.filter(id => id !== cardId);
            } else {
                if (!hidden.includes(cardId)) {
                    hidden.push(cardId);
                }
            }
            localStorage.setItem('omniscrobble_hidden_cards', JSON.stringify(hidden));
            applyCardVisibility();
            renderCardVisibilityPickers();
        }

        function resetCardVisibility() {
            localStorage.removeItem('omniscrobble_hidden_cards');
            applyCardVisibility();
            renderCardVisibilityPickers();
        }

        function applyCardVisibility() {
            const hidden = getHiddenCards();
            let foucStyle = document.getElementById('fouc-card-style');
            if (!foucStyle) {
                foucStyle = document.createElement('style');
                foucStyle.id = 'fouc-card-style';
                document.head.appendChild(foucStyle);
            }
            if (hidden.length > 0) {
                foucStyle.textContent = hidden.map(id => '#' + id + ' { display: none !important; }').join(' ');
            } else {
                foucStyle.textContent = '';
            }
        }

        function renderCardVisibilityPickers() {
            const container = document.getElementById('settings-card-visibility-grid');
            if (!container) return;
            const hidden = getHiddenCards();

            const cards = DASHBOARD_CARDS.slice().sort((a, b) => {
                if (a.workspace !== b.workspace) return DASHBOARD_CARDS.indexOf(a) - DASHBOARD_CARDS.indexOf(b);
                const ordered = orderedDashboardCards(a.workspace, workspaceCards[a.workspace] || []);
                return ordered.indexOf(a.id) - ordered.indexOf(b.id);
            });
            container.innerHTML = cards.map(card => {
                const isVisible = !hidden.includes(card.id);
                const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []).includes(card.id);
                const ids = workspaceCards[card.workspace] || [];
                const ordered = orderedDashboardCards(card.workspace, ids);
                const sameGroup = ordered.filter(id => dashboardCardPreference('omniscrobble_pinned_cards', []).includes(id) === pinned);
                const index = sameGroup.indexOf(card.id);
                return `
                    <div class="appearance-card-row">
                        <div class="u-min-width-0 u-flex-1">
                            <div class="u-font-size-13px u-font-weight-600 u-color-text-main u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis">
                                ${card.label}
                            </div>
                            <div class="u-font-size-11px u-color-text-muted u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis">
                                ${card.desc}
                            </div>
                        </div>
                        <div class="appearance-card-actions">
                            <button type="button" class="btn-sm appearance-pin-button${pinned ? ' is-selected' : ''}" aria-pressed="${pinned}" title="${pinned ? 'Unpin card' : 'Pin card to top of workspace'}" onclick="setDashboardCardPinned('${card.id}', ${!pinned})">${pinned ? '📌 Pinned' : 'Pin'}</button>
                            <button type="button" class="btn-sm appearance-move-button" aria-label="Move ${card.label} up" title="Move up" onclick="moveDashboardCard('${card.id}', -1)" ${index <= 0 ? 'disabled' : ''}>↑</button>
                            <button type="button" class="btn-sm appearance-move-button" aria-label="Move ${card.label} down" title="Move down" onclick="moveDashboardCard('${card.id}', 1)" ${index === sameGroup.length - 1 ? 'disabled' : ''}>↓</button>
                        </div>
                        <label class="appearance-visibility-switch">
                            <input type="checkbox" aria-label="Show ${card.label} card" ${isVisible ? 'checked' : ''} onchange="setCardVisibility('${card.id}', this.checked)">
                            <span class="card-visibility-track" data-visible="${isVisible}">
                                <span class="card-visibility-thumb"></span>
                            </span>
                        </label>
                    </div>
                `;
            }).join('');
        }

        function openThemeModal() {
            if (openModal('theme-modal')) {
                renderThemePickers();
            }
        }

        function closeThemeModal() {
            closeModal('theme-modal');
        }

        function openShortcutsModal() {
            openModal('shortcuts-modal');
        }

        function closeShortcutsModal() {
            closeModal('shortcuts-modal');
        }

        // Global Keyboard Shortcuts
        document.addEventListener('keydown', function(e) {
            const target = e.target;
            const tag = target.tagName ? target.tagName.toUpperCase() : '';
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) {
                return;
            }

            if (e.key === 'Escape') {
                closeAllModals();
                return;
            }

            if (e.key === 't' || e.key === 'T') {
                e.preventDefault();
                cycleTheme();
            } else if (e.key === '?' || (e.shiftKey && e.key === '/')) {
                e.preventDefault();
                openShortcutsModal();
            } else if (e.key === 's' || e.key === 'S') {
                e.preventDefault();
                openSettingsModal('servers');
            } else if (e.key === 'l' || e.key === 'L') {
                e.preventDefault();
                openLogsModal();
            } else if (e.key === 'r' || e.key === 'R') {
                e.preventDefault();
                fetchEvents();
            }
        });

        // Initialize Theme, Density & Card Visibility UI on load
        function initAppearance() {
            updateThemeUI();
            updateDensityUI();
            applyCardVisibility();
            applyDashboardCardLayout();
            updateAppearanceControls();
            syncSystemTheme();
        }

        window.matchMedia?.('(prefers-color-scheme: light)')?.addEventListener?.('change', syncSystemTheme);

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', initAppearance);
        } else {
            initAppearance();
        }

        // Multi-Server Webhook URL Tab Switching
        function switchWebhookTab(platform) {
            const input = document.getElementById('webhook-url-input');
            const instructions = document.getElementById('webhook-instructions');
            const btnPlex = document.getElementById('btn-tab-plex');
            const btnJelly = document.getElementById('btn-tab-jellyfin');
            const btnEmby = document.getElementById('btn-tab-emby');
            if (!input) return;

            [btnPlex, btnJelly, btnEmby].forEach(b => {
                if (b) b.setAttribute('aria-pressed', 'false');
            });

            if (platform === 'jellyfin') {
                input.value = input.dataset.jellyfin || '';
                if (btnJelly) btnJelly.setAttribute('aria-pressed', 'true');
                if (instructions) instructions.innerHTML = 'In Jellyfin: Install the <strong>Webhook plugin</strong> &rarr; Add Generic Destination with this URL &rarr; Select Playback Start, Progress, Stop.';
            } else if (platform === 'emby') {
                input.value = input.dataset.emby || '';
                if (btnEmby) btnEmby.setAttribute('aria-pressed', 'true');
                if (instructions) instructions.innerHTML = 'In Emby: Go to <strong>Server Settings &rarr; Webhooks &rarr; Add Webhook</strong> with this URL &rarr; Check Playback events.';
            } else {
                input.value = input.dataset.plex || '';
                if (btnPlex) btnPlex.setAttribute('aria-pressed', 'true');
                if (instructions) instructions.innerHTML = 'Add in Plex: <strong>Settings &rarr; Webhooks &rarr; Add Webhook</strong> &bull; Jellyfin (<code>/webhook/jellyfin</code>) &bull; Emby (<code>/webhook/emby</code>) &bull; Sonarr (<code>/sonarr</code>) &bull; Radarr (<code>/radarr</code>).';
            }
        }

        // Two-Way Library Reconciliation Logic
        let activeReconcileMode = 'server_to_trakt';
        let activeReconcileServer = 'plex';
        let activeReconcileSource = 'plex';
        let activeReconcileTarget = 'jellyfin';
        let activeReconcileS2SDirection = 'all';
        let reconcileDiffItems = [];
        let reconcileScanWarnings = [];
        let reconcileFetchSeq = 0;
        let reconcileActiveFilter = 'all';
        let reconcileSelectedIds = new Set();

        function openActiveReconcileSettings() {
            const srv = activeReconcileMode === 'server_to_server' ? activeReconcileSource : activeReconcileServer;
            openReconcileSettingsModal(srv);
        }

        function resetReconcileSelectionUI() {
            reconcileSelectedIds.clear();
            const selectAll = document.getElementById('reconcile-select-all');
            if (selectAll) selectAll.checked = false;
            updateSelectedCount();
        }

        function setReconcileFilterTabUI(filterType, tabBtn) {
            reconcileActiveFilter = filterType;
            document.querySelectorAll('.reconcile-tab').forEach(b => {
                b.style.background = 'var(--bg-surface)';
                b.style.color = 'var(--text-heading)';
                b.style.border = '1px solid var(--border-color)';
            });
            if (tabBtn) {
                tabBtn.style.background = 'var(--accent-color)';
                tabBtn.style.color = 'var(--accent-text)';
                tabBtn.style.border = 'none';
            }
        }

        function serverDisplayName(srv) {
            if (srv === 'jellyfin') return 'Jellyfin';
            if (srv === 'emby') return 'Emby';
            return 'Plex';
        }

        function setModeButtonStyle(btn, active) {
            if (!btn) return;
            if (active) {
                btn.style.background = 'var(--accent-color)';
                btn.style.color = 'var(--accent-text)';
                btn.style.fontWeight = '600';
                btn.style.borderColor = 'transparent';
            } else {
                btn.style.background = 'var(--bg-surface)';
                btn.style.border = '1px solid var(--border-color)';
                btn.style.color = 'var(--text-heading)';
                btn.style.fontWeight = 'normal';
            }
        }

        function updateReconcileModeUI() {
            const isS2S = activeReconcileMode === 'server_to_server';
            const isSimkl = activeReconcileMode === 'server_to_simkl';
            const traktBtn = document.getElementById('recon-mode-btn-trakt');
            const simklBtn = document.getElementById('recon-mode-btn-simkl');
            const serverBtn = document.getElementById('recon-mode-btn-server');
            setModeButtonStyle(traktBtn, !isS2S && !isSimkl);
            setModeButtonStyle(simklBtn, isSimkl);
            setModeButtonStyle(serverBtn, isS2S);

            const traktControls = document.getElementById('recon-trakt-controls');
            const s2sControls = document.getElementById('recon-s2s-controls');
            if (traktControls) traktControls.style.display = isS2S ? 'none' : 'flex';
            if (s2sControls) s2sControls.style.display = isS2S ? 'flex' : 'none';

            const srcSel = document.getElementById('recon-source-select');
            const tgtSel = document.getElementById('recon-target-select');
            const dirSel = document.getElementById('recon-s2s-direction-select');
            if (srcSel) srcSel.value = activeReconcileSource;
            if (tgtSel) tgtSel.value = activeReconcileTarget;
            if (dirSel) {
                dirSel.value = activeReconcileS2SDirection;
                const srcName = serverDisplayName(activeReconcileSource);
                const tgtName = serverDisplayName(activeReconcileTarget);
                if (dirSel.options[1]) dirSel.options[1].text = `${srcName} → ${tgtName}`;
                if (dirSel.options[2]) dirSel.options[2].text = `${tgtName} → ${srcName}`;
            }

            const subtitle = document.getElementById('reconcile-modal-subtitle');
            const rescanBtn = document.getElementById('reconcile-rescan-btn');
            const leftHeader = document.getElementById('reconcile-server-col-header');
            const rightHeader = document.getElementById('reconcile-right-col-header');
            const leftTabText = document.getElementById('recon-tab-left-text');
            const rightTabText = document.getElementById('recon-tab-right-text');

            if (isS2S) {
                const srcName = serverDisplayName(activeReconcileSource);
                const tgtName = serverDisplayName(activeReconcileTarget);
                if (subtitle) {
                    subtitle.innerText = `Direct synchronization between ${srcName} and ${tgtName} using strict canonical external IDs (IMDb, TMDB, TVDB). Echo webhooks are suppressed automatically.`;
                }
                if (rescanBtn) rescanBtn.title = `Rescan ${srcName} and ${tgtName}`;
                if (leftHeader) leftHeader.innerText = `${srcName} (Source)`;
                if (rightHeader) rightHeader.innerText = `${tgtName} (Target)`;
                if (leftTabText) {
                    leftTabText.innerHTML = `${escapeHtml(srcName)} Only &bull; Mark ${escapeHtml(tgtName)}`;
                }
                if (rightTabText) {
                    rightTabText.innerHTML = `${escapeHtml(tgtName)} Only &bull; Mark ${escapeHtml(srcName)}`;
                }
            } else if (isSimkl) {
                const srvName = serverDisplayName(activeReconcileServer);
                if (subtitle) {
                    subtitle.innerText = `Synchronize watched history and ratings directly between ${srvName} and Simkl (no Trakt account required). Echo webhooks are suppressed automatically.`;
                }
                if (rescanBtn) rescanBtn.title = `Rescan ${srvName} and Simkl`;
                if (leftHeader) leftHeader.innerText = `${srvName} Server`;
                if (rightHeader) rightHeader.innerText = 'Simkl Profile';
                if (leftTabText) {
                    leftTabText.innerHTML = `Simkl Only &bull; Mark <span id="label-filter-dest">${escapeHtml(srvName)}</span>`;
                }
                if (rightTabText) {
                    rightTabText.innerHTML = `<span id="label-filter-src">${escapeHtml(srvName)}</span> Only &bull; Push Simkl`;
                }
            } else {
                const srvName = serverDisplayName(activeReconcileServer);
                if (subtitle) {
                    subtitle.innerText = 'Select items to synchronize between your media server and Trakt or Simkl, or directly between Plex, Jellyfin, and Emby. Echo webhooks are suppressed automatically during reconciliation.';
                }
                if (rescanBtn) rescanBtn.title = `Rescan ${srvName} and Trakt`;
                if (leftHeader) leftHeader.innerText = `${srvName} Server`;
                if (rightHeader) rightHeader.innerText = 'Trakt Profile';
                if (leftTabText) {
                    leftTabText.innerHTML = `Tracker Only &bull; Mark <span id="label-filter-dest">${escapeHtml(srvName)}</span>`;
                }
                if (rightTabText) {
                    rightTabText.innerHTML = `<span id="label-filter-src">${escapeHtml(srvName)}</span> Only &bull; Push Tracker`;
                }
            }
        }

        function switchReconcileMode(mode) {
            const nextMode = (mode === 'server_to_server' || mode === 'server_to_simkl') ? mode : 'server_to_trakt';
            activeReconcileMode = nextMode;
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            updateReconcileModeUI();
            fetchDiscrepancies(true);
        }

        function onReconcileServerPairChange(changedSide) {
            const srcSel = document.getElementById('recon-source-select');
            const tgtSel = document.getElementById('recon-target-select');
            if (!srcSel || !tgtSel) return;
            const prevSrc = activeReconcileSource;
            const prevTgt = activeReconcileTarget;
            let nextSrc = srcSel.value || 'plex';
            let nextTgt = tgtSel.value || 'jellyfin';
            if (nextSrc === nextTgt) {
                const servers = ['plex', 'jellyfin', 'emby'];
                if (changedSide === 'source') {
                    nextTgt = prevSrc !== nextSrc ? prevSrc : servers.find(s => s !== nextSrc) || 'jellyfin';
                } else {
                    nextSrc = prevTgt !== nextTgt ? prevTgt : servers.find(s => s !== nextTgt) || 'plex';
                }
            }
            activeReconcileSource = nextSrc;
            activeReconcileTarget = nextTgt;
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            updateReconcileModeUI();
            fetchDiscrepancies(true);
        }

        function swapReconcileServers() {
            const prevSrc = activeReconcileSource;
            activeReconcileSource = activeReconcileTarget;
            activeReconcileTarget = prevSrc;
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            updateReconcileModeUI();
            fetchDiscrepancies(true);
        }

        function onReconcileS2SDirectionChange() {
            const dirSel = document.getElementById('recon-s2s-direction-select');
            activeReconcileS2SDirection = dirSel ? (dirSel.value || 'all') : 'all';
            resetReconcileSelectionUI();
            updateReconcileCounts();
            renderDiscrepanciesTable();
        }

        function switchReconcileServer(srv) {
            activeReconcileServer = srv;
            ['plex', 'jellyfin', 'emby'].forEach(s => {
                const btn = document.getElementById(`recon-srv-btn-${s}`);
                if (btn) {
                    if (s === srv) {
                        btn.style.background = s === 'plex' ? 'var(--accent-color)' : s === 'jellyfin' ? '#7c3aed' : 'var(--status-playing)';
                        btn.style.color = 'var(--accent-text)';
                        btn.style.fontWeight = '600';
                        btn.style.borderColor = 'transparent';
                    } else {
                        btn.style.background = 'var(--bg-surface)';
                        btn.style.border = '1px solid var(--border-color)';
                        btn.style.color = 'var(--text-heading)';
                        btn.style.fontWeight = 'normal';
                    }
                }
            });

            const srvDisplayName = serverDisplayName(srv);
            const colHeader = document.getElementById('reconcile-server-col-header');
            if (colHeader && activeReconcileMode !== 'server_to_server') colHeader.innerText = `${srvDisplayName} Server`;

            const labelDest = document.getElementById('label-filter-dest');
            if (labelDest) labelDest.innerText = srvDisplayName;

            const labelSrc = document.getElementById('label-filter-src');
            if (labelSrc) labelSrc.innerText = srvDisplayName;

            fetchDiscrepancies(false, srv);
        }

        function openReconcileModal(force = false, server = null, mode = null) {
            if (!openModal('reconcile-modal')) return;
            const prevMode = activeReconcileMode;
            if (mode === 'server_to_server' || mode === 'server_to_simkl' || mode === 'server_to_trakt') {
                activeReconcileMode = mode;
            } else if (server) {
                activeReconcileMode = 'server_to_trakt';
            }
            if (activeReconcileMode !== prevMode) {
                setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            }
            updateReconcileModeUI();
            if (activeReconcileMode === 'server_to_server') {
                fetchDiscrepancies(force);
            } else if (server && ['plex', 'jellyfin', 'emby'].includes(String(server).toLowerCase())) {
                switchReconcileServer(String(server).toLowerCase());
            } else {
                fetchDiscrepancies(force, activeReconcileServer);
            }
        }

        function closeReconcileModal() {
            closeModal('reconcile-modal');
        }

        async function fetchDiscrepancies(force = false, srv = null) {
            const seq = ++reconcileFetchSeq;
            const isS2S = activeReconcileMode === 'server_to_server';
            const isSimkl = activeReconcileMode === 'server_to_simkl';
            const targetSrv = srv || activeReconcileServer || 'plex';
            const tbody = document.getElementById('reconcile-tbody');
            const badge = document.getElementById('reconcile-count-badge');
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            if (tbody) {
                const scanTargetLabel = isS2S
                    ? `${serverDisplayName(activeReconcileSource).toUpperCase()} & ${serverDisplayName(activeReconcileTarget).toUpperCase()}`
                    : `${targetSrv.toUpperCase()} & ${isSimkl ? 'Simkl' : 'Trakt'}`;
                tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-accent-color">Scanning ${escapeHtml(scanTargetLabel)} libraries...</td></tr>`;
            }
            if (badge) badge.innerText = 'Scanning...';

            try {
                const base = isDemo ? '/api/sync/diff?demo=true' : '/api/sync/diff';
                const sep = base.includes('?') ? '&' : '?';
                const url = isS2S
                    ? `${base}${sep}mode=server_to_server&source_server=${encodeURIComponent(activeReconcileSource)}&target_server=${encodeURIComponent(activeReconcileTarget)}${force ? '&force=true' : ''}`
                    : isSimkl
                        ? `${base}${sep}mode=server_to_simkl&server=${targetSrv}${force ? '&force=true' : ''}`
                        : `${base}${sep}server=${targetSrv}${force ? '&force=true' : ''}`;
                const res = await apiFetch(url);
                if (seq !== reconcileFetchSeq) return;
                if (res.ok) {
                    const data = await res.json();
                    if (seq !== reconcileFetchSeq) return;
                    reconcileDiffItems = data.diff || [];
                    reconcileScanWarnings = data.scan_warnings || [];
                    resetReconcileSelectionUI();
                    updateReconcileCounts();
                    renderDiscrepanciesTable();
                    const cardBadge = document.getElementById('reconcile-diff-badge');
                    if (cardBadge && !isS2S) cardBadge.innerText = reconcileDiffItems.length;
                } else {
                    const err = await res.json();
                    if (seq !== reconcileFetchSeq) return;
                    reconcileScanWarnings = [];
                    if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-ef4444">Failed to scan discrepancies: ${escapeHtml(err.detail || 'Error')}</td></tr>`;
                    if (badge) badge.innerText = 'Error';
                }
            } catch (e) {
                if (seq !== reconcileFetchSeq) return;
                reconcileScanWarnings = [];
                if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-ef4444">Error connecting to server: ${escapeHtml(e.message)}</td></tr>`;
                if (badge) badge.innerText = 'Error';
            }
        }

        function getScopedDiffItems() {
            if (activeReconcileMode !== 'server_to_server' || activeReconcileS2SDirection === 'all') {
                return reconcileDiffItems;
            }
            return reconcileDiffItems.filter(i => i.direction === activeReconcileS2SDirection);
        }

        function getFilteredDiffItems() {
            const scoped = getScopedDiffItems();
            if (activeReconcileMode === 'server_to_server') {
                if (reconcileActiveFilter === 'trakt_only') {
                    return scoped.filter(i => i.status === 'source_only');
                }
                if (reconcileActiveFilter === 'server_only') {
                    return scoped.filter(i => i.status === 'target_only');
                }
                if (reconcileActiveFilter !== 'all') {
                    return scoped.filter(i => i.status === reconcileActiveFilter);
                }
                return scoped;
            }
            if (reconcileActiveFilter === 'trakt_only' && activeReconcileMode === 'server_to_simkl') {
                return scoped.filter(i => i.status === 'simkl_only');
            }
            if (reconcileActiveFilter === 'server_only') {
                return scoped.filter(i => i.status === 'plex_only' || i.status === 'jellyfin_only' || i.status === 'emby_only' || i.status === 'server_only');
            }
            if (reconcileActiveFilter !== 'all') {
                return scoped.filter(i => i.status === reconcileActiveFilter);
            }
            return scoped;
        }

        function updateReconcileCounts() {
            const scoped = getScopedDiffItems();
            const isS2S = activeReconcileMode === 'server_to_server';
            const isSimkl = activeReconcileMode === 'server_to_simkl';
            const allCount = scoped.length;
            const leftCount = isS2S
                ? scoped.filter(i => i.status === 'source_only').length
                : isSimkl
                    ? scoped.filter(i => i.status === 'simkl_only').length
                    : scoped.filter(i => i.status === 'trakt_only').length;
            const rightCount = isS2S
                ? scoped.filter(i => i.status === 'target_only').length
                : scoped.filter(i => i.status === 'plex_only' || i.status === 'jellyfin_only' || i.status === 'emby_only' || i.status === 'server_only').length;
            const ratingCount = scoped.filter(i => i.status === 'rating_mismatch').length;

            const cAll = document.getElementById('count-all');
            const cTrakt = document.getElementById('count-trakt');
            const cPlex = document.getElementById('count-plex');
            const cRatings = document.getElementById('count-ratings');
            const badge = document.getElementById('reconcile-count-badge');

            if (cAll) cAll.innerText = allCount;
            if (cTrakt) cTrakt.innerText = leftCount;
            if (cPlex) cPlex.innerText = rightCount;
            if (cRatings) cRatings.innerText = ratingCount;
            if (badge) badge.innerText = `${allCount} Discrepanc${allCount === 1 ? 'y' : 'ies'}`;
        }

        function filterReconcile(filterType, tabBtn) {
            setReconcileFilterTabUI(filterType, tabBtn);
            renderDiscrepanciesTable();
        }

        function renderDiscrepanciesTable() {
            const tbody = document.getElementById('reconcile-tbody');
            if (!tbody) return;

            const isS2S = activeReconcileMode === 'server_to_server';
            const items = getFilteredDiffItems();

            if (items.length === 0) {
                const unconfiguredServers = reconcileScanWarnings
                    .filter(w => w.endsWith('_unconfigured'))
                    .map(w => serverDisplayName(w.replace('_unconfigured', '')));
                const scanFailed = reconcileScanWarnings.some(w => w.startsWith('scan_failed:'));
                if (scanFailed) {
                    tbody.innerHTML = '<tr><td colspan="6" class="u-text-align-center u-padding-28px u-color-ef4444 u-font-weight-500">Failed to scan one or more media servers. Check server connectivity and try rescanning.</td></tr>';
                } else if (unconfiguredServers.length > 0) {
                    tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-28px u-color-f59e0b u-font-weight-500">⚠️ Configure direct API credentials for ${escapeHtml(unconfiguredServers.join(' and '))} in Server Settings to run direct reconciliation.</td></tr>`;
                } else {
                    tbody.innerHTML = '<tr><td colspan="6" class="u-text-align-center u-padding-28px u-color-10b981 u-font-weight-500">✓ In sync! No discrepancies found in this category.</td></tr>';
                }
                updateSelectedCount();
                return;
            }

            let html = '';
            for (const item of items) {
                const isChecked = reconcileSelectedIds.has(item.id);
                const titleStr = escapeHtml(item.type === 'episode'
                    ? `${item.series_title} S${String(item.season).padStart(2, '0')}E${String(item.episode).padStart(2, '0')} • ${item.title}`
                    : `${item.title} (${item.year || 'N/A'})`);
                const matchedByHtml = (isS2S && Array.isArray(item.matched_by) && item.matched_by.length)
                    ? ` <span class="u-background-bg-page u-color-text-muted u-padding-1px-5px u-border-radius-4px u-font-size-10px">${escapeHtml(item.matched_by.join('+').toUpperCase())}</span>`
                    : '';

                const leftWatched = isS2S
                    ? Boolean(item.source_watched)
                    : (item.server_watched !== undefined ? item.server_watched : item.plex_watched);
                const leftRating = isS2S
                    ? item.source_rating
                    : (item.server_rating !== undefined ? item.server_rating : item.plex_rating);

                let leftStatusHtml = leftWatched
                    ? '<span class="u-color-10b981 u-font-weight-600">✓ Watched</span>'
                    : '<span class="u-color-text-muted">Unwatched</span>';
                if (leftRating !== null && leftRating !== undefined) {
                    leftStatusHtml += ` <span class="u-background-bg-surface u-border-1px-solid-var-border-color u-color-facc15 u-padding-1px-5px u-border-radius-4px u-font-size-11px">★ ${escapeHtml(leftRating)}</span>`;
                }

                const isSimkl = activeReconcileMode === 'server_to_simkl';
                const rightWatched = isS2S ? Boolean(item.target_watched) : isSimkl ? Boolean(item.simkl_watched) : Boolean(item.trakt_watched);
                const rightRating = isS2S ? item.target_rating : isSimkl ? item.simkl_rating : item.trakt_rating;

                let rightStatusHtml = rightWatched
                    ? '<span class="u-color-10b981 u-font-weight-600">✓ Watched</span>'
                    : '<span class="u-color-text-muted">Unwatched</span>';
                if (rightRating !== null && rightRating !== undefined) {
                    rightStatusHtml += ` <span class="u-background-bg-surface u-border-1px-solid-var-border-color u-color-facc15 u-padding-1px-5px u-border-radius-4px u-font-size-11px">★ ${escapeHtml(rightRating)}</span>`;
                }

                const itemSrvName = isS2S
                    ? (item.destination_server || item.server || activeReconcileTarget)
                    : (item.server || activeReconcileServer || 'Plex');
                const capSrv = escapeHtml(serverDisplayName(String(itemSrvName).toLowerCase()));
                let actionBadge;
                if (item.action_recommended && item.action_recommended.startsWith('mark_')) {
                    actionBadge = `<span class="u-background-065f46 u-color-a7f3d0 u-border-1px-solid-059669 u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Mark ${capSrv}</span>`;
                } else if (item.action_recommended === 'sync_to_simkl') {
                    actionBadge = '<span class="u-background-1e3a8a u-color-93c5fd u-border-1px-solid-var-accent-color u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Push Simkl</span>';
                } else if (item.action_recommended === 'sync_to_trakt') {
                    actionBadge = '<span class="u-background-1e3a8a u-color-93c5fd u-border-1px-solid-var-accent-color u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Push Trakt</span>';
                } else if (isS2S && item.action_recommended && item.action_recommended.startsWith('sync_rating_to_')) {
                    const ratingVal = item.rating_to_apply !== null && item.rating_to_apply !== undefined ? ` ★ ${escapeHtml(item.rating_to_apply)}` : '';
                    actionBadge = `<span class="u-background-78350f u-color-fde68a u-border-1px-solid-d97706 u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Rate ${capSrv}${ratingVal}</span>`;
                } else {
                    actionBadge = '<span class="u-background-78350f u-color-fde68a u-border-1px-solid-d97706 u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Sync Rating</span>';
                }

                html += `
                    <tr class="u-border-bottom-1px-solid-1e293b">
                    <td class="u-text-align-center u-padding-10px-14px">
                        <input type="checkbox" class="reconcile-item-cb" data-id="${escapeHtml(String(item.id ?? ''))}" ${isChecked ? 'checked' : ''} onchange="onReconcileItemCheckboxChange(this)" />
                    </td>
                    <td class="u-padding-10px-14px u-color-text-main u-font-weight-500 u-font-size-13px">${titleStr}${matchedByHtml}</td>
                    <td class="u-padding-10px-14px"><span class="u-background-bg-page u-color-93c5fd u-padding-2px-6px u-border-radius-4px u-font-size-11px u-text-transform-uppercase">${escapeHtml(item.type)}</span></td>
                    <td class="u-padding-10px-14px u-font-size-13px">${leftStatusHtml}</td>
                    <td class="u-padding-10px-14px u-font-size-13px">${rightStatusHtml}</td>
                    <td class="u-padding-10px-14px">${actionBadge}</td>
                </tr>
                `;
            }

            tbody.innerHTML = html;
            updateSelectedCount();
        }

        function toggleSelectAllReconcile(masterCb) {
            const isChecked = masterCb.checked;
            const items = getFilteredDiffItems();
            items.forEach(item => {
                if (isChecked) reconcileSelectedIds.add(item.id);
                else reconcileSelectedIds.delete(item.id);
            });
            renderDiscrepanciesTable();
        }

        function onReconcileItemCheckboxChange(cb) {
            const id = cb.dataset.id;
            if (cb.checked) reconcileSelectedIds.add(id);
            else reconcileSelectedIds.delete(id);
            updateSelectedCount();
        }

        function updateSelectedCount() {
            const totalCount = activeReconcileMode === 'server_to_server'
                ? getScopedDiffItems().length
                : reconcileDiffItems.length;
            syncSelectionState({
                totalCount,
                selectedIds: reconcileSelectedIds,
                countElementId: 'reconcile-selected-count',
                actionButtonId: 'reconcile-selected-btn',
                actionButtonLabel: (count) => `⚡ Sync Selected (${count})`,
            });
        }

        async function executeSelectedReconcile() {
            const ids = Array.from(reconcileSelectedIds);
            if (ids.length === 0) return;
            if (activeReconcileMode === 'server_to_server') {
                await runReconciliation({
                    item_ids: ids,
                    mode: 'server_to_server',
                    source_server: activeReconcileSource,
                    target_server: activeReconcileTarget,
                    direction: activeReconcileS2SDirection,
                });
                return;
            }
            const payload = { item_ids: ids, server: activeReconcileServer };
            if (activeReconcileMode === 'server_to_simkl') payload.mode = 'server_to_simkl';
            await runReconciliation(payload);
        }

        async function executeAllReconcile() {
            if (activeReconcileMode === 'server_to_server') {
                const scoped = getScopedDiffItems();
                if (scoped.length === 0) {
                    alert('No discrepancies to reconcile.');
                    return;
                }
                const srcName = serverDisplayName(activeReconcileSource);
                const tgtName = serverDisplayName(activeReconcileTarget);
                if (!confirmAction(`Reconcile all ${scoped.length} discrepancies between ${srcName} and ${tgtName}?`)) return;
                await runReconciliation({
                    mode: 'server_to_server',
                    source_server: activeReconcileSource,
                    target_server: activeReconcileTarget,
                    direction: activeReconcileS2SDirection,
                });
                return;
            }
            if (reconcileDiffItems.length === 0) {
                alert('No discrepancies to reconcile.');
                return;
            }
            const srvDisplayName = serverDisplayName(activeReconcileServer);
            const trackerLabel = activeReconcileMode === 'server_to_simkl' ? 'Simkl' : 'Trakt';
            if (!confirmAction(`Reconcile all ${reconcileDiffItems.length} discrepancies between ${srvDisplayName} and ${trackerLabel}?`)) return;
            const payload = { direction: 'all', server: activeReconcileServer };
            if (activeReconcileMode === 'server_to_simkl') payload.mode = 'server_to_simkl';
            await runReconciliation(payload);
        }

        async function quickReconcileTraktToPlex(btn, server = null) {
            const srv = server || activeReconcileServer || 'plex';
            const capSrv = srv.charAt(0).toUpperCase() + srv.slice(1);
            if (btn) {
                btn.disabled = true;
                btn.innerText = 'Syncing...';
            }
            try {
                const url = isDemo ? '/api/sync/reconcile?demo=true' : '/api/sync/reconcile';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ direction: 'trakt_to_server', server: srv }),
                });
                if (res.ok) {
                    const data = await res.json();
                    if (btn) {
                        btn.innerText = `✓ Synced (${data.reconciled || 0})`;
                        btn.style.background = 'var(--status-playing)';
                    }
                    const badge = document.getElementById('reconcile-diff-badge');
                    if (badge) {
                        const cur = parseInt(badge.innerText, 10) || 0;
                        badge.innerText = Math.max(0, cur - (data.reconciled || 0));
                    }
                    setTimeout(() => {
                        if (btn) {
                            btn.innerText = `⚡ Quick Sync (Trakt → ${capSrv})`;
                            btn.style.background = 'var(--status-playing)';
                            btn.disabled = false;
                        }
                    }, 2500);
                } else {
                    const err = await res.json();
                    alert('Reconciliation failed: ' + (err.detail || 'Error'));
                    if (btn) {
                        btn.innerText = 'Error';
                        btn.style.background = 'var(--status-error)';
                        btn.disabled = false;
                    }
                }
            } catch (e) {
                alert('Error: ' + e.message);
                if (btn) btn.disabled = false;
            }
        }

        async function runReconciliation(payload) {
            const pBox = document.getElementById('reconcile-progress-box');
            const pBar = document.getElementById('reconcile-progress-bar');
            const pMsg = document.getElementById('reconcile-progress-msg');
            const pStats = document.getElementById('reconcile-progress-stats');
            const syncBtn = document.getElementById('reconcile-selected-btn');
            const allBtn = document.getElementById('reconcile-all-btn');

            if (pBox) pBox.style.display = 'block';
            if (pBar) {
                pBar.style.background = 'var(--accent-color)';
                pBar.style.width = '10%';
            }
            if (pMsg) pMsg.innerText = 'Starting reconciliation...';
            if (pStats) pStats.innerText = 'Processing';
            if (syncBtn) syncBtn.disabled = true;
            if (allBtn) allBtn.disabled = true;

            try {
                const previewUrl = isDemo ? '/api/sync/reconcile/preview?demo=true' : '/api/sync/reconcile/preview';
                const previewResponse = await apiFetch(previewUrl, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                const preview = await previewResponse.json();
                if (!previewResponse.ok) throw new Error(preview.detail || 'Preview failed');
                if (!preview.total) {
                    if (pMsg) pMsg.innerText = 'Preview found no eligible changes.';
                    if (pBar) pBar.style.width = '100%';
                    return;
                }
                const actionSummary = Object.entries(preview.actions || {}).map(([action, count]) => `${count} ${action.replaceAll('_', ' ')}`).join(', ');
                const uncertain = (preview.warnings || []).map(item => item.title).filter(Boolean);
                const caution = uncertain.length ? `\n\n${uncertain.length} item(s) rely on title matching and need careful review: ${uncertain.slice(0, 5).join(', ')}${uncertain.length > 5 ? ', …' : ''}.` : '';
                if (!confirmAction(`Review ${preview.total} proposed reconciliation change(s): ${actionSummary}.${caution}\n\nApply this exact preview?`)) {
                    if (pMsg) pMsg.innerText = 'Preview reviewed; no changes applied.';
                    if (pBar) pBar.style.width = '100%';
                    return;
                }
                const url = isDemo ? '/api/sync/reconcile?demo=true' : '/api/sync/reconcile';
                const demoItemIds = (isDemo && payload.item_ids) ? { item_ids: payload.item_ids } : {};
                const applyBody = payload.mode === 'server_to_server'
                    ? {
                        preview_id: preview.preview_id,
                        mode: 'server_to_server',
                        source_server: payload.source_server,
                        target_server: payload.target_server,
                        direction: payload.direction || 'all',
                        ...demoItemIds,
                    }
                    : { preview_id: preview.preview_id, server: payload.server, ...demoItemIds };
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(applyBody),
                });
                if (res.ok) {
                    const data = await res.json();
                    if (pBar) pBar.style.width = '100%';
                    if (pMsg) pMsg.innerText = `Reconciliation completed: ${data.reconciled || 0} succeeded, ${data.failed || 0} failed.`;
                    if (pStats) pStats.innerText = '100%';
                    setTimeout(async () => {
                        if (pBox) pBox.style.display = 'none';
                        const modal = document.getElementById('reconcile-modal');
                        if (modal && getComputedStyle(modal).display !== 'none') {
                            await fetchDiscrepancies(false);
                        }
                    }, 2000);
                } else {
                    const err = await res.json();
                    if (pMsg) pMsg.innerText = 'Reconciliation error: ' + (err.detail || 'Failed');
                    if (pBar) pBar.style.background = 'var(--status-error)';
                }
            } catch (e) {
                if (pMsg) pMsg.innerText = 'Network error: ' + e.message;
                if (pBar) pBar.style.background = 'var(--status-error)';
            } finally {
                if (allBtn) allBtn.disabled = false;
                updateSelectedCount();
            }
        }
});

// ---- arr.js ----
__registerModule('./arr.js', (__exports, __require, __export) => {
    __export(__exports, { openArrModal: () => openArrModal, loadArrAddConfig: () => loadArrAddConfig, closeAddArrModal: () => closeAddArrModal, closeArrModal: () => closeArrModal, closeArrReleasePicker: () => closeArrReleasePicker, filterAndRenderArrReleases: () => filterAndRenderArrReleases, grabArrRelease: () => grabArrRelease, openAddArrModal: () => openAddArrModal, openArrReleasePicker: () => openArrReleasePicker, openArrReleasePickerFromCandidate: () => openArrReleasePickerFromCandidate, reloadArrReleases: () => reloadArrReleases, scheduleArrLookup: () => scheduleArrLookup, selectArrCandidate: () => selectArrCandidate, setArrAddType: () => setArrAddType, submitArrAdd: () => submitArrAdd, triggerArrWatchlistSync: () => triggerArrWatchlistSync });
    const { apiFetch, escapeHtml, isAdmin, isDemo } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeModal, openModal, registerModal } = __require('./ui.js');

        registerModal('arr-modal');
        registerModal('add-arr-modal');

        // Arr Watchlist Automation & Ecosystem
        function openArrModal() {
            openModal('arr-modal');
            fetchArrStatus();
        }

        let arrAddType = 'series';
        let arrAddCandidate = null;
        let arrAddTimer = null;
        let arrAddConfig = null;
        let arrAddConfigPromise = null;
        let arrReleaseContext = null;
        let arrReleasesRaw = [];
        let arrReleasesVisible = [];
        let arrReleaseRequestSeq = 0;
        function loadArrAddConfig(forceRefresh = false) {
            if (forceRefresh) { arrAddConfig = null; arrAddConfigPromise = null; }
            if (arrAddConfig) return Promise.resolve(arrAddConfig);
            if (!arrAddConfigPromise) {
                arrAddConfigPromise = apiFetch('/api/arr/config' + (isDemo ? '?demo=true' : ''))
                    .then(async response => {
                        const data = await response.json();
                        if (!response.ok) throw new Error(data.detail || 'Could not load Sonarr/Radarr options');
                        arrAddConfig = data;
                        const label = document.getElementById('arr-add-cowatch-label');
                        if (label && data.co_watch_user) label.textContent = `Enable Co-Watching with @${data.co_watch_user} (optional)`;
                        updateArrAddOptionVisibility();
                        return data;
                    })
                    .catch(error => { arrAddConfigPromise = null; throw error; });
            }
            return arrAddConfigPromise;
        }

        function updateArrAddOptionVisibility() {
            const wrap = document.getElementById('arr-add-cowatch-wrap');
            if (wrap) wrap.style.display = arrAddType === 'series' && Boolean(arrAddConfig && arrAddConfig.co_watch_user) ? 'inline-flex' : 'none';
            const minAvailWrap = document.getElementById('arr-add-min-availability-wrap');
            if (minAvailWrap) minAvailWrap.style.display = arrAddType === 'movie' ? 'inline-flex' : 'none';
        }
        function openAddArrModal(mediaType, initialTerm) {
            if (!isAdmin && !isDemo) { openUnlockModal(); return; }
            openModal('add-arr-modal');
            const searchInput = document.getElementById('arr-add-search');
            if (mediaType === 'series' || mediaType === 'movie') setArrAddType(mediaType);
            if (initialTerm) searchInput.value = initialTerm;
            else if (!mediaType) searchInput.value = '';
            searchInput.focus();
            loadArrAddConfig().catch(error => {
                const message = document.getElementById('arr-add-message');
                if (message) message.textContent = error.message;
            });
            if (!mediaType) setArrAddType('series');
            if (initialTerm) scheduleArrLookup();
        }
        function closeAddArrModal() { closeModal('add-arr-modal'); }
        function setArrAddType(type) {
            arrAddType = type; arrAddCandidate = null;
            document.getElementById('arr-kind-series').style.background = type === 'series' ? 'var(--accent-hover)' : 'var(--bg-surface)';
            document.getElementById('arr-kind-movie').style.background = type === 'movie' ? 'var(--accent-hover)' : 'var(--bg-surface)';
            updateArrAddOptionVisibility();
            document.getElementById('arr-add-monitor-mode-wrap').style.display = type === 'series' ? 'inline-flex' : 'none';
            document.getElementById('arr-add-options').style.display = 'none';
            closeArrReleasePicker();
            scheduleArrLookup();
        }
        function scheduleArrLookup() { clearTimeout(arrAddTimer); arrAddTimer = setTimeout(fetchArrCandidates, 350); }
        async function fetchArrCandidates() {
            const term = document.getElementById('arr-add-search').value.trim();
            const box = document.getElementById('arr-add-results');
            if (!term) { box.innerHTML = ''; return; }
            box.innerHTML = '<div class="u-color-text-muted u-padding-10px">Searching…</div>';
            try {
                const res = await apiFetch(`/api/arr/lookup?type=${arrAddType}&term=${encodeURIComponent(term)}${isDemo ? '&demo=true' : ''}`);
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || 'Search failed');
                if (!data.results.length) { box.innerHTML = '<div class="u-color-text-muted u-padding-10px">No results found (or this service is not configured).</div>'; return; }
                box.innerHTML = data.results.map((item, i) => {
                    const poster = /^https?:\/\//i.test(item.poster_url || '') ? `<img src="${escapeHtml(item.poster_url)}" alt="" loading="lazy" class="u-width-48px u-height-68px u-object-fit-cover u-border-radius-5px u-background-bg-surface">` : `<span class="u-font-size-24px u-width-48px u-text-align-center u-align-self-center">${arrAddType === 'series' ? '📺' : '🎬'}</span>`;
                    const studio = item.network ? `<small class="u-display-block u-color-accent-color">${escapeHtml(item.network)}</small>` : '';
                    if (item.in_library && item.library_id) {
                        return `<div class="arr-candidate-button is-in-library" style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center;">${poster}<span class="u-flex-1 u-min-width-180px"><strong>${escapeHtml(item.title)}${item.year ? ` (${escapeHtml(String(item.year))})` : ''}</strong>${studio}<small class="u-display-block u-color-text-muted">${escapeHtml(item.overview || '')}</small></span><span style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center;"><span class="arr-candidate-status is-in-library">In Library</span><button type="button" class="btn-sm u-background-0369a1 u-color-fff" onclick="openArrReleasePickerFromCandidate(${i})">🔍 Pick Release</button></span></div>`;
                    }
                    return `<button onclick="selectArrCandidate(${i})" ${item.in_library ? 'disabled' : ''} class="arr-candidate-button${item.in_library ? ' is-in-library' : ''}">${poster}<span><strong>${escapeHtml(item.title)}${item.year ? ` (${escapeHtml(String(item.year))})` : ''}</strong>${studio}<small class="u-display-block u-color-text-muted">${escapeHtml(item.overview || '')}</small></span><span class="arr-candidate-status${item.in_library ? ' is-in-library' : ''}">${item.in_library ? 'In Library' : 'Select'}</span></button>`;
                }).join('');
                window.arrAddResults = data.results;
            } catch (err) { box.innerHTML = `<div class="u-color-f87171 u-padding-10px">${escapeHtml(err.message)}</div>`; }
        }
        async function selectArrCandidate(index) {
            arrAddCandidate = window.arrAddResults[index];
            const message = document.getElementById('arr-add-message');
            message.style.color = 'var(--text-muted)';
            message.textContent = 'Loading service options…';
            let config;
            try { config = await loadArrAddConfig(); }
            catch (error) { message.style.color = 'var(--status-error)'; message.textContent = error.message; return; }
            const opts = config[arrAddType === 'series' ? 'sonarr' : 'radarr'];
            if (!opts || !opts.configured) { document.getElementById('arr-add-message').textContent = 'Configure this service in Settings first.'; return; }
            const fill = (id, rows, key, labelKey, defaultValue) => {
                const el = document.getElementById(id); el.innerHTML = (rows || []).map(x => `<option value="${escapeHtml(String(x[key] ?? ''))}" ${String(x[key]) === String(defaultValue) ? 'selected' : ''}>${escapeHtml(String(x[labelKey] || x[key]))}</option>`).join('');
            };
            fill('arr-add-root', opts.root_folders, 'path', 'path', opts.default_root || (opts.root_folders[0] || {}).path);
            fill('arr-add-profile', opts.quality_profiles, 'id', 'name', opts.default_profile || (opts.quality_profiles[0] || {}).id);
            const searchNowEl = document.getElementById('arr-add-search-now');
            if (searchNowEl) searchNowEl.checked = config.search_on_add !== false;
            const tagsWrap = document.getElementById('arr-add-tags-wrap');
            const tagsEl = document.getElementById('arr-add-tags');
            const tags = Array.isArray(opts.tags) ? opts.tags : [];
            if (tagsWrap && tagsEl) {
                if (tags.length > 0) {
                    tagsEl.innerHTML = tags.map(tag => `<label class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-9999px u-padding-2px-8px u-font-size-11px u-color-text-heading u-cursor-pointer"><input type="checkbox" class="arr-add-tag-check" value="${escapeHtml(String(tag.id))}"> ${escapeHtml(String(tag.label || tag.id))}</label>`).join('');
                    tagsWrap.style.display = 'block';
                } else {
                    tagsEl.innerHTML = '';
                    tagsWrap.style.display = 'none';
                }
            }
            updateArrAddOptionVisibility();
            document.getElementById('arr-add-selected').textContent = `${arrAddCandidate.title}${arrAddCandidate.year ? ` (${arrAddCandidate.year})` : ''}`;
            document.getElementById('arr-add-message').textContent = '';
            document.getElementById('arr-add-cowatch').checked = false;
            document.getElementById('arr-add-options').style.display = 'block';
            closeArrReleasePicker();
        }
        async function submitArrAdd(pickRelease = false) {
            if (!arrAddCandidate) return;
            const btn = document.getElementById('arr-add-submit');
            const pickBtn = document.getElementById('arr-add-pick-submit');
            const msg = document.getElementById('arr-add-message');
            if (btn) btn.disabled = true;
            if (pickBtn) pickBtn.disabled = true;
            msg.style.color = 'var(--text-muted)';
            msg.textContent = 'Adding…';
            const selectedTags = Array.from(document.querySelectorAll('#arr-add-tags .arr-add-tag-check:checked'))
                .map(el => Number(el.value))
                .filter(n => Number.isFinite(n) && n > 0);
            const payload = {
                type: arrAddType,
                item_data: arrAddCandidate.payload,
                root_folder_path: document.getElementById('arr-add-root').value,
                quality_profile_id: Number(document.getElementById('arr-add-profile').value),
                monitored: document.getElementById('arr-add-monitored').checked,
                monitor_option: document.getElementById('arr-add-monitor-mode').value,
                search_now: pickRelease ? false : document.getElementById('arr-add-search-now').checked,
                enable_cowatch: arrAddType === 'series' && document.getElementById('arr-add-cowatch').checked,
                tags: selectedTags,
            };
            if (arrAddType === 'movie') {
                const minAvailEl = document.getElementById('arr-add-min-availability');
                if (minAvailEl && minAvailEl.value) payload.minimum_availability = minAvailEl.value;
            }
            try {
                const res = await apiFetch('/api/arr/add' + (isDemo ? '?demo=true' : ''), {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
                const data = await res.json(); if (!res.ok) throw new Error(data.detail || 'Addition failed');
                const safeUrl = data.item_url && /^https?:\/\//i.test(data.item_url) ? data.item_url : null;
                const svcLabel = escapeHtml(data.service || (arrAddType === 'series' ? 'Sonarr' : 'Radarr'));
                const openHtml = safeUrl ? ` <a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="u-color-accent-color u-text-decoration-underline">Open in ${svcLabel} ↗</a>` : '';
                msg.style.color = 'var(--status-playing)';
                msg.innerHTML = `${data.cowatch_enrolled ? 'Added and enrolled in Co-Watch.' : 'Added successfully.'}${openHtml}`;
                document.getElementById('arr-add-options').style.display = 'none';
                if (pickRelease && data.item_id) {
                    openArrReleasePicker(arrAddType, data.item_id, arrAddCandidate.title, safeUrl);
                }
            } catch (err) { msg.style.color = 'var(--status-error)'; msg.textContent = err.message; }
            finally {
                if (btn) btn.disabled = false;
                if (pickBtn) pickBtn.disabled = false;
            }
        }

        function _formatBytesGb(bytes) {
            const num = Number(bytes || 0);
            if (!Number.isFinite(num) || num <= 0) return '—';
            if (num >= 1024 ** 3) return `${(num / 1024 ** 3).toFixed(2)} GB`;
            return `${(num / 1024 ** 2).toFixed(0)} MB`;
        }

        function openArrReleasePicker(mediaType, itemId, title, itemUrl = null) {
            arrReleaseContext = { mediaType, itemId: Number(itemId), title: String(title || ''), itemUrl: itemUrl || null };
            const picker = document.getElementById('arr-release-picker');
            const titleEl = document.getElementById('arr-release-title');
            const openLink = document.getElementById('arr-release-open-link');
            const seasonWrap = document.getElementById('arr-release-season-wrap');
            const seasonInput = document.getElementById('arr-release-season');
            if (titleEl) titleEl.textContent = arrReleaseContext.title;
            if (openLink) {
                if (itemUrl && /^https?:\/\//i.test(itemUrl)) {
                    openLink.href = itemUrl;
                    openLink.textContent = `Open in ${mediaType === 'series' ? 'Sonarr' : 'Radarr'} ↗`;
                    openLink.style.display = 'inline-flex';
                } else {
                    openLink.style.display = 'none';
                }
            }
            if (seasonWrap) seasonWrap.style.display = mediaType === 'series' ? 'inline-flex' : 'none';
            if (seasonInput) seasonInput.value = '';
            if (picker) picker.style.display = 'block';
            reloadArrReleases();
        }

        function openArrReleasePickerFromCandidate(index) {
            const item = (window.arrAddResults || [])[index];
            if (!item || !item.library_id) return;
            openArrReleasePicker(arrAddType, item.library_id, item.title || '', null);
        }

        function closeArrReleasePicker() {
            arrReleaseRequestSeq += 1;
            arrReleaseContext = null;
            arrReleasesRaw = [];
            arrReleasesVisible = [];
            const picker = document.getElementById('arr-release-picker');
            if (picker) picker.style.display = 'none';
        }

        async function reloadArrReleases() {
            if (!arrReleaseContext) return;
            const requestId = ++arrReleaseRequestSeq;
            const statusEl = document.getElementById('arr-release-status');
            const listEl = document.getElementById('arr-release-list');
            if (statusEl) {
                statusEl.style.color = 'var(--text-muted)';
                statusEl.textContent = 'Searching indexers…';
            }
            if (listEl) listEl.innerHTML = '';
            const params = new URLSearchParams({
                type: arrReleaseContext.mediaType,
                item_id: String(arrReleaseContext.itemId),
            });
            const seasonInput = document.getElementById('arr-release-season');
            if (arrReleaseContext.mediaType === 'series' && seasonInput && seasonInput.value.trim() !== '') {
                params.set('season_number', seasonInput.value.trim());
            }
            if (isDemo) params.set('demo', 'true');
            try {
                const res = await apiFetch(`/api/arr/releases?${params.toString()}`);
                const data = await res.json();
                if (requestId !== arrReleaseRequestSeq) return;
                if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not load releases');
                arrReleasesRaw = Array.isArray(data.releases) ? data.releases : [];
                filterAndRenderArrReleases();
            } catch (err) {
                if (requestId !== arrReleaseRequestSeq) return;
                if (statusEl) {
                    statusEl.style.color = 'var(--status-error)';
                    statusEl.textContent = err.message || 'Could not load releases';
                }
            }
        }

        function filterAndRenderArrReleases() {
            const statusEl = document.getElementById('arr-release-status');
            const listEl = document.getElementById('arr-release-list');
            if (!listEl) return;
            const sortBy = document.getElementById('arr-release-sort')?.value || 'best';
            const maxGbRaw = document.getElementById('arr-release-max-gb')?.value || '';
            const maxBytes = maxGbRaw.trim() !== '' && Number(maxGbRaw) > 0 ? Number(maxGbRaw) * (1024 ** 3) : null;
            const minSeedRaw = document.getElementById('arr-release-min-seeders')?.value || '';
            const minSeeders = minSeedRaw.trim() !== '' && Number(minSeedRaw) >= 0 ? Number(minSeedRaw) : null;
            const hideRejected = Boolean(document.getElementById('arr-release-hide-rejected')?.checked);

            let items = arrReleasesRaw.filter(rel => {
                if (hideRejected && rel.rejected) return false;
                if (maxBytes !== null && Number(rel.size_bytes || 0) > maxBytes) return false;
                if (minSeeders !== null && rel.seeders !== null && rel.seeders !== undefined && Number(rel.seeders) < minSeeders) return false;
                return true;
            });

            items = items.slice().sort((a, b) => {
                if (sortBy === 'seeders') return Number(b.seeders ?? -1) - Number(a.seeders ?? -1);
                if (sortBy === 'size_asc') return Number(a.size_bytes || 0) - Number(b.size_bytes || 0);
                if (sortBy === 'size_desc') return Number(b.size_bytes || 0) - Number(a.size_bytes || 0);
                if (sortBy === 'cf_score') return Number(b.custom_format_score || 0) - Number(a.custom_format_score || 0);
                if (Boolean(a.rejected) !== Boolean(b.rejected)) return a.rejected ? 1 : -1;
                const cfDiff = Number(b.custom_format_score || 0) - Number(a.custom_format_score || 0);
                if (cfDiff !== 0) return cfDiff;
                return Number(b.seeders ?? -1) - Number(a.seeders ?? -1);
            });

            if (statusEl) {
                statusEl.style.color = 'var(--text-muted)';
                statusEl.textContent = `Showing ${items.length} of ${arrReleasesRaw.length} release(s).`;
            }
            arrReleasesVisible = items;
            if (!items.length) {
                listEl.innerHTML = '<div class="u-color-text-muted u-font-size-12px u-padding-10px">No releases match the current filters.</div>';
                return;
            }
            listEl.innerHTML = items.map((rel, idx) => {
                const sizeLabel = _formatBytesGb(rel.size_bytes);
                const peersLabel = rel.seeders !== null && rel.seeders !== undefined
                    ? `${rel.seeders}S / ${rel.leechers ?? 0}L`
                    : (rel.protocol || 'usenet');
                const cf = Number(rel.custom_format_score || 0);
                const cfBadge = cf !== 0 ? ` • CF ${cf > 0 ? '+' : ''}${cf}` : '';
                const rejText = rel.rejected && Array.isArray(rel.rejections) && rel.rejections.length
                    ? `<div class="u-color-f87171 u-font-size-11px u-margin-top-2px">⚠ ${escapeHtml(rel.rejections.join('; '))}</div>`
                    : '';
                const canGrab = Boolean(rel.guid && Number(rel.indexer_id) > 0);
                const disabledAttr = canGrab ? '' : ' disabled title="Indexer did not provide a grab identifier"';
                return `<div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-6px u-padding-8px-10px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
                    <div class="u-flex-1 u-min-width-180px">
                        <div class="u-color-text-main u-font-size-12px u-font-weight-600" style="word-break: break-word;">${escapeHtml(rel.title || '')}</div>
                        <div class="u-color-text-muted u-font-size-11px u-margin-top-2px">${escapeHtml(rel.quality || 'Unknown')} • ${escapeHtml(sizeLabel)} • ${escapeHtml(peersLabel)} • ${escapeHtml(rel.indexer || '')}${escapeHtml(cfBadge)}</div>
                        ${rejText}
                    </div>
                    <button type="button" id="arr-grab-btn-${idx}"${disabledAttr} onclick="grabArrRelease(${idx}, this)" class="btn-sm ${rel.rejected || !canGrab ? 'u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading' : 'u-background-10b981 u-color-fff'} u-font-weight-600">Grab</button>
                </div>`;
            }).join('');
        }

        async function grabArrRelease(index, btn) {
            const rel = arrReleasesVisible[index];
            if (!arrReleaseContext || !rel || !rel.guid || !(Number(rel.indexer_id) > 0)) return;
            const statusEl = document.getElementById('arr-release-status');
            if (btn) { btn.disabled = true; btn.textContent = 'Grabbing…'; }
            try {
                const res = await apiFetch('/api/arr/releases/grab' + (isDemo ? '?demo=true' : ''), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        type: arrReleaseContext.mediaType,
                        guid: String(rel.guid),
                        indexer_id: Number(rel.indexer_id),
                    }),
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || 'Could not grab release');
                if (btn) btn.textContent = '✓ Sent';
                if (statusEl) {
                    statusEl.style.color = 'var(--status-playing)';
                    statusEl.textContent = `Release sent to ${data.service || 'service'}.`;
                }
            } catch (err) {
                if (btn) { btn.disabled = false; btn.textContent = 'Grab'; }
                if (statusEl) {
                    statusEl.style.color = 'var(--status-error)';
                    statusEl.textContent = err.message || 'Could not grab release';
                }
            }
        }

        function closeArrModal() {
            closeModal('arr-modal');
        }

        async function fetchArrStatus() {
            const container = document.getElementById('arr-modal-content');
            const badge = document.getElementById('arr-modal-status-badge');
            try {
                const url = isDemo ? '/api/arr/status?demo=true' : '/api/arr/status';
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to fetch status');
                const data = await res.json();
                renderArrModalContent(data);
                if (badge) {
                    badge.innerText = data.is_syncing ? 'Syncing...' : 'Ready';
                    badge.style.color = data.is_syncing ? 'var(--status-paused)' : 'var(--status-finished)';
                }
            } catch (err) {
                if (container) container.innerHTML = `<div class="u-color-f87171 u-text-align-center u-padding-16px">Failed to load Arr status: ${escapeHtml(err.message)}</div>`;
            }
        }

        function renderArrModalContent(data) {
            const container = document.getElementById('arr-modal-content');
            if (!container) return;
            const res = data.last_result;
            if (!res || !res.items || res.items.length === 0) {
                container.innerHTML = '<div class="u-color-text-muted u-text-align-center u-padding-24px u-font-size-13px">No items processed in the most recent sync. Click "Sync Watchlist Now" to poll Trakt.</div>';
                return;
            }

            let htmlStr = '';
            for (const item of res.items) {
                const isAdded = item.status === 'added';
                const stText = isAdded ? 'Added' : (item.reason || 'Skipped');
                const appName = item.app || (item.type === 'movie' ? 'Radarr' : 'Sonarr');
                const yearStr = item.year ? ` (${escapeHtml(item.year)})` : '';
                const typeIcon = item.type === 'movie' ? '🍿' : '📺';

                htmlStr += `
                <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-10px-14px u-display-flex u-justify-content-space-between u-align-items-center u-flex-wrap-wrap u-gap-8px">
                    <div class="u-display-flex u-align-items-center u-gap-10px">
                        <span>${typeIcon}</span>
                        <div>
                            <strong class="u-color-text-main u-font-size-13px">${escapeHtml(item.title)}${yearStr}</strong>
                            <div class="u-color-text-muted u-font-size-11px">Target: ${escapeHtml(appName)} &bull; ${escapeHtml(item.type || 'media')}</div>
                        </div>
                    </div>
                    <span class="arr-sync-status ${isAdded ? 'is-added' : 'is-skipped'}">
                        ${escapeHtml(stText)}
                    </span>
                </div>
                `;
            }
            container.innerHTML = htmlStr;
        }

        async function triggerArrWatchlistSync(btn) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const modalBtn = document.getElementById('arr-modal-sync-btn');
            const targetBtn = btn || modalBtn;
            const origText = targetBtn ? targetBtn.innerHTML : '';
            if (targetBtn) {
                targetBtn.disabled = true;
                targetBtn.innerHTML = '⚡ Syncing...';
            }

            try {
                const url = isDemo ? '/api/arr/sync?demo=true' : '/api/arr/sync';
                const res = await apiFetch(url, { method: 'POST' });
                if (res.status === 401) {
                    openUnlockModal();
                    return;
                }
                await res.json();
                if (targetBtn) {
                    targetBtn.innerHTML = '✓ Synced!';
                    targetBtn.style.background = 'var(--status-playing)';
                }
                setTimeout(() => {
                    if (targetBtn) {
                        targetBtn.innerHTML = origText;
                        targetBtn.style.background = 'var(--status-playing)';
                        targetBtn.disabled = false;
                    }
                }, 2000);
                fetchArrStatus();
            } catch (err) {
                alert('Sync failed: ' + err.message);
                if (targetBtn) {
                    targetBtn.innerHTML = origText;
                    targetBtn.disabled = false;
                }
            }
        }
});

// ---- tracker_auth.js ----
__registerModule('./tracker_auth.js', (__exports, __require, __export) => {
    __export(__exports, { closeAnilistModal: () => closeAnilistModal, closeCrossSyncModal: () => closeCrossSyncModal, closeMalModal: () => closeMalModal, closeSimklModal: () => closeSimklModal, disconnectAnilist: () => disconnectAnilist, disconnectMal: () => disconnectMal, disconnectSimkl: () => disconnectSimkl, disconnectTrakt: () => disconnectTrakt, executeAllCrossSync: () => executeAllCrossSync, executeSelectedCrossSync: () => executeSelectedCrossSync, fetchCrossSyncDiscrepancies: () => fetchCrossSyncDiscrepancies, fetchSimklStatus: () => fetchSimklStatus, filterCrossSync: () => filterCrossSync, openAnilistModal: () => openAnilistModal, openCrossSyncModal: () => openCrossSyncModal, openMalModal: () => openMalModal, openPartnerTrackerAuth: () => openPartnerTrackerAuth, openSimklModal: () => openSimklModal, startSimklPinFlow: () => startSimklPinFlow, submitAnilistToken: () => submitAnilistToken, submitMalToken: () => submitMalToken, toggleCrossSyncItem: () => toggleCrossSyncItem, toggleSelectAllCrossSync: () => toggleSelectAllCrossSync, triggerBackgroundCloudSync: () => triggerBackgroundCloudSync, updateDynamicSubtitle: () => updateDynamicSubtitle });
    const { openAccountModal } = __require('./accounts.js');
    const { apiFetch, appUrl, escapeHtml, isAdmin, isDemo, isMember } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeModal, confirmAction, openModal, registerModal, syncSelectionState } = __require('./ui.js');

        let simklPollInterval = null;

        registerModal('simkl-modal', {
            onClose: () => {
                if (simklPollInterval) {
                    clearInterval(simklPollInterval);
                    simklPollInterval = null;
                }
            },
        });
        registerModal('anilist-modal');
        registerModal('mal-modal');

        function openSimklModal() {
            if (isMember) { openAccountModal(); return; }
            openModal('simkl-modal');
            fetchSimklStatus();
        }

        function closeSimklModal() {
            closeModal('simkl-modal');
        }

        async function fetchSimklStatus() {
            const container = document.getElementById('simkl-modal-content');
            if (!container) return;
            try {
                const url = isDemo ? '/api/simkl/status?demo=true' : '/api/simkl/status';
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to load status');
                const data = await res.json();
                renderSimklModal(data);
            } catch (err) {
                container.innerHTML = `<div class="u-color-f87171 u-text-align-center u-padding-16px">Failed to load Simkl status: ${escapeHtml(err.message)}</div>`;
            }
        }

        function renderSimklModal(data) {
            const container = document.getElementById('simkl-modal-content');
            if (!container) return;

            if (data.authenticated) {
                const userDisp = data.user || 'Linked Account';
                const accId = data.account_id ? ` (ID: #${escapeHtml(String(data.account_id))})` : '';
                container.innerHTML = `
                    <div class="u-background-064e3b u-border-1px-solid-059669 u-color-a7f3d0 u-padding-12px-14px u-border-radius-8px u-font-size-13px u-display-flex u-align-items-center u-gap-8px">
                        <span>✓</span>
                        <span>Connected to Simkl as <strong>@${escapeHtml(userDisp)}</strong>${accId}</span>
                    </div>
                    <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-14px u-font-size-13px u-line-height-1-6 u-color-text-heading">
                        <div class="u-font-weight-600 u-color-text-main u-margin-bottom-6px">Multi-Tracker Features:</div>
                        <ul class="u-margin-0 u-padding-left-20px u-color-text-muted">
                            <li>Simultaneous scrobbling on media playback (start, pause, scrobble)</li>
                            <li>Multi-type support: Movies, TV Shows, Anime</li>
                            <li>Two-way rating synchronization</li>
                            <li>Zero-latency decoupled background dispatch</li>
                        </ul>
                    </div>
                    <div class="u-display-flex u-justify-content-space-between u-align-items-center u-margin-top-8px">
                        <button onclick="startSimklPinFlow()" class="btn-sm u-background-bg-surface u-border-1px-solid-var-border-color u-color-accent-color">🔄 Re-authenticate PIN</button>
                        <button onclick="disconnectSimkl()" class="btn-sm u-background-7f1d1d u-border-1px-solid-ef4444 u-color-fee2e2">Disconnect Account</button>
                    </div>
                `;
            } else if (!data.configured) {
                container.innerHTML = `
                    <div class="u-background-bg-surface u-border-1px-solid-var-border-color u-border-radius-8px u-padding-14px u-font-size-13px u-color-text-heading u-line-height-1-6">
                        <p class="u-margin-0-0-10px-0">To connect Simkl, configure your Simkl API client credentials in <code>.env</code>:</p>
                        <pre class="u-background-bg-subtle u-padding-10px u-border-radius-6px u-font-size-12px u-overflow-x-auto u-color-accent-color u-border-1px-solid-var-border-subtle">SIMKL_CLIENT_ID=your_client_id_here
SIMKL_ENABLED=true</pre>
                        <p class="u-margin-10px-0-0-0 u-font-size-12px u-color-text-muted">Create an app at <a href="https://simkl.com/settings/developer/new" target="_blank" rel="noopener" class="u-color-accent-color">simkl.com/settings/developer</a> to get your Client ID.</p>
                    </div>
                `;
            } else {
                container.innerHTML = `
                    <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-16px u-text-align-center">
                        <p class="u-margin-0-0-14px-0 u-font-size-13px u-color-text-heading">Click below to generate a quick activation PIN to link your Simkl account without typing passwords.</p>
                        <button onclick="startSimklPinFlow()" id="simkl-gen-pin-btn" class="btn-sm u-background-accent-color u-color-accent-text u-font-weight-600 u-padding-10px-20px u-font-size-13px">🔑 Generate Activation PIN</button>
                    </div>
                `;
            }
        }

        async function startSimklPinFlow() {
            if (isMember) { openAccountModal(); return; }
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const container = document.getElementById('simkl-modal-content');
            if (container) {
                container.innerHTML = '<div class="u-color-accent-color u-text-align-center u-padding-24px u-font-size-13px">Requesting Device PIN from Simkl...</div>';
            }
            try {
                if (isDemo) {
                    setTimeout(() => {
                        renderSimklModal({
                            authenticated: true,
                            user: 'demo_viewer',
                            account_id: 987654,
                            configured: true,
                            enabled: true
                        });
                    }, 1200);
                    return;
                }
                const res = await apiFetch('/api/simkl/pin', { method: 'POST' });
                if (res.status === 401) {
                    openUnlockModal();
                    return;
                }
                const data = await res.json().catch(() => ({}));
                if (!res.ok || data.error || !data.user_code) {
                    throw new Error(data.detail || data.error || 'Simkl Client ID is not configured. Please add your credentials in Settings Hub or .env.');
                }
                const userCode = data.user_code;
                const deviceCode = data.device_code || '';
                const verifyUrl = data.verification_url || `https://simkl.com/pin?user_code=${encodeURIComponent(userCode)}`;

                container.innerHTML = `
                    <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-18px u-text-align-center">
                        <div class="u-font-size-12px u-color-text-muted u-margin-bottom-8px">Enter this PIN code on Simkl:</div>
                        <div class="u-font-size-32px u-font-weight-700 u-letter-spacing-4px u-color-accent-color u-margin-10px-0 u-user-select-all u-font-family-monospace">${escapeHtml(userCode)}</div>
                        <div class="u-margin-14px-0-16px">
                            <a href="${escapeHtml(verifyUrl)}" target="_blank" rel="noopener" class="btn-sm u-background-accent-color u-color-accent-text u-font-weight-600 u-padding-8px-16px u-text-decoration-none u-display-inline-block">Open Simkl Activation Page ↗</a>
                        </div>
                        <div id="simkl-poll-indicator" class="u-font-size-12px u-color-text-muted u-display-flex u-align-items-center u-justify-content-center u-gap-6px">
                            <span class="pulse-indicator"></span> Waiting for approval on Simkl...
                        </div>
                    </div>
                `;

                if (simklPollInterval) clearInterval(simklPollInterval);
                simklPollInterval = setInterval(async () => {
                    try {
                        const pRes = await apiFetch('/api/simkl/poll', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ user_code: userCode, device_code: deviceCode })
                        });
                        const pollData = await pRes.json();
                        if (pRes.ok && (pollData.result === 'OK' || pollData.status === 'success')) {
                            clearInterval(simklPollInterval);
                            simklPollInterval = null;
                            container.innerHTML = `
                                <div class="u-background-064e3b u-border-1px-solid-059669 u-color-a7f3d0 u-padding-16px u-border-radius-8px u-text-align-center">
                                    <div class="u-font-size-18px u-font-weight-700 u-margin-bottom-6px">✓ Simkl Connected!</div>
                                    <div class="u-font-size-13px">Your account is linked. Reloading dashboard...</div>
                                </div>
                            `;
                            setTimeout(() => {
                                window.location.reload();
                            }, 1500);
                        } else if (pollData.status === 'error') {
                            clearInterval(simklPollInterval);
                            simklPollInterval = null;
                            const errDetail = pollData.detail && pollData.detail !== pollData.error ? `<div class="u-font-size-12px u-color-text-muted u-margin-top-6px">${escapeHtml(pollData.detail)}</div>` : '';
                            container.innerHTML = `
                                <div class="u-color-f87171 u-text-align-center u-padding-16px">
                                    <div class="u-font-weight-600 u-margin-bottom-6px">Authorization Error</div>
                                    <div class="u-font-size-13px u-line-height-1-5">${escapeHtml(pollData.error || pollData.message || 'Polling failed')}</div>
                                    ${errDetail}
                                    <div class="u-margin-top-14px">
                                        <button onclick="fetchSimklStatus()" class="btn-sm u-background-border-color u-color-accent-text">Try Again</button>
                                    </div>
                                </div>
                            `;
                        }
                    } catch (_e) {}
                }, 4000);
            } catch (err) {
                if (container) {
                    container.innerHTML = `<div class="u-color-f87171 u-text-align-center u-padding-16px">Error initiating PIN flow: ${escapeHtml(err.message)}</div>`;
                }
            }
        }

        async function disconnectTrakt(_btn) {
            if (isMember) { openAccountModal(); return; }
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            if (!confirmAction('Are you sure you want to disconnect your Trakt account? This will remove saved Trakt tokens.')) return;
            if (isDemo) {
                alert('Trakt disconnected (Demo simulation)');
                window.location.reload();
                return;
            }
            try {
                const res = await apiFetch('/api/trakt/disconnect', { method: 'POST' });
                if (res.ok) {
                    window.location.reload();
                } else {
                    alert('Failed to disconnect Trakt');
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        async function disconnectSimkl(_btn) {
            if (isMember) { openAccountModal(); return; }
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            if (!confirmAction('Are you sure you want to disconnect your Simkl account?')) return;
            if (isDemo) {
                alert('Simkl disconnected (Demo simulation)');
                fetchSimklStatus();
                return;
            }
            try {
                const res = await apiFetch('/api/simkl/disconnect', { method: 'POST' });
                if (res.ok) {
                    window.location.reload();
                } else {
                    alert('Failed to disconnect Simkl');
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        // -------------------------------------------------------------
        // AniList Integration
        // -------------------------------------------------------------
        function openAnilistModal() {
            openModal('anilist-modal');
            fetchAnilistStatus();
        }

        function closeAnilistModal() {
            closeModal('anilist-modal');
        }

        async function fetchAnilistStatus() {
            const container = document.getElementById('anilist-modal-content');
            if (!container) return;
            try {
                const url = isDemo ? '/api/anilist/status?demo=true' : '/api/anilist/status';
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to load AniList status');
                const data = await res.json();
                renderAnilistModal(data);
            } catch (err) {
                container.innerHTML = `<div class="u-color-f87171 u-text-align-center u-padding-16px">Failed to load AniList status: ${escapeHtml(err.message)}</div>`;
            }
        }

        function renderAnilistModal(data) {
            const container = document.getElementById('anilist-modal-content');
            if (!container) return;

            if (data.authenticated) {
                const userDisp = data.user || 'Linked Account';
                const avatarImg = data.avatar ? `<img src="${escapeHtml(data.avatar)}" class="u-width-36px u-height-36px u-border-radius-50 u-border-1px-solid-059669" />` : '';
                container.innerHTML = `
                    <div class="u-background-064e3b u-border-1px-solid-059669 u-color-a7f3d0 u-padding-12px-14px u-border-radius-8px u-font-size-13px u-display-flex u-align-items-center u-justify-content-space-between u-gap-10px">
                        <div class="u-display-flex u-align-items-center u-gap-10px">
                            ${avatarImg}
                            <div>
                                <div class="u-font-weight-700">Connected to AniList</div>
                                <div class="u-font-size-12px u-opacity-0-9">@${escapeHtml(userDisp)} (ID: #${escapeHtml(String(data.id || ''))})</div>
                            </div>
                        </div>
                        <span class="u-background-059669 u-color-accent-text u-font-size-11px u-padding-2px-8px u-border-radius-4px u-font-weight-600">Active</span>
                    </div>
                    <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-14px u-font-size-13px u-line-height-1-6 u-color-text-heading">
                        <div class="u-font-weight-600 u-color-text-main u-margin-bottom-6px">AniList Scrobbler Features:</div>
                        <ul class="u-margin-0 u-padding-left-20px u-color-text-muted">
                            <li>Live GraphQL mutation scrobbling (<code>SaveMediaListEntry</code>)</li>
                            <li>Heuristic detection &amp; title normalization for anime</li>
                            <li>Two-way score and rating synchronization</li>
                            <li>Zero impact on media playback latency</li>
                        </ul>
                    </div>
                    <div class="u-display-flex u-justify-content-space-between u-align-items-center u-margin-top-8px">
                        <a href="${isDemo ? 'javascript:void(0)' : appUrl('/auth/anilist')}" ${isDemo ? 'onclick="alert(\'Token portal is simulated in demo mode.\')"' : ''} class="btn-sm u-background-bg-surface u-border-1px-solid-var-border-color u-color-accent-color u-text-decoration-none u-padding-6px-12px u-font-size-12px">Update Token Portal ↗</a>
                        <button onclick="disconnectAnilist(this)" class="btn-sm u-background-7f1d1d u-border-1px-solid-ef4444 u-color-fee2e2">Disconnect AniList</button>
                    </div>
                `;
            } else {
                container.innerHTML = `
                    <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-16px">
                        <p class="u-margin-0-0-12px-0 u-font-size-13px u-color-text-heading">Enter your AniList Personal Access Token to link your account:</p>
                        <form onsubmit="submitAnilistToken(event)" class="u-display-flex u-flex-direction-column u-gap-10px">
                            <input type="password" id="anilist-modal-token-input" placeholder="Paste your Bearer token here..." class="u-background-bg-surface u-border-1px-solid-var-border-color u-border-radius-6px u-padding-10px-12px u-color-text-main u-font-size-13px u-font-family-monospace" required autocomplete="off" />
                            <div class="u-display-flex u-justify-content-space-between u-align-items-center u-margin-top-4px">
                                <a href="https://anilist.co/api/v2/oauth/authorize?client_id=27495&response_type=token" target="_blank" rel="noopener" class="u-color-accent-color u-font-size-12px u-text-decoration-none">Get Token from AniList ↗</a>
                                <button type="submit" id="anilist-modal-save-btn" class="btn-sm u-background-02a9ff u-color-accent-text u-font-weight-600 u-padding-8px-16px">⚡ Connect AniList</button>
                            </div>
                        </form>
                        <div id="anilist-modal-status" class="u-margin-top-10px u-font-size-12px u-min-height-16px"></div>
                    </div>
                `;
            }
        }

        async function submitAnilistToken(e) {
            e.preventDefault();
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const input = document.getElementById('anilist-modal-token-input');
            const token = input ? input.value.trim() : '';
            const statusEl = document.getElementById('anilist-modal-status');
            const btn = document.getElementById('anilist-modal-save-btn');
            if (!token) return;

            if (isDemo) {
                if (btn) btn.disabled = true;
                if (statusEl) statusEl.innerHTML = '<span class="u-color-accent-color">Connecting to AniList GraphQL...</span>';
                setTimeout(() => {
                    renderAnilistModal({
                        authenticated: true,
                        user: 'demo_otaku',
                        id: 842105,
                        avatar: 'https://s4.anilist.co/file/anilistcdn/user/avatar/large/default.png',
                    });
                }, 1000);
                return;
            }

            if (btn) { btn.disabled = true; btn.textContent = 'Verifying...'; }
            if (statusEl) statusEl.innerHTML = '<span class="u-color-accent-color">Verifying token with AniList GraphQL...</span>';

            try {
                const res = await apiFetch('/api/anilist/token', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ token: token })
                });
                const data = await res.json();
                if (res.ok && data.status === 'success') {
                    if (statusEl) statusEl.innerHTML = `<span class="u-color-10b981 u-font-weight-600">✓ Connected as @${escapeHtml(data.user || 'user')}!</span>`;
                    setTimeout(() => { window.location.reload(); }, 1200);
                } else {
                    if (statusEl) statusEl.innerHTML = `<span class="u-color-ef4444">Error: ${escapeHtml(data.error || data.detail || 'Invalid token')}</span>`;
                    if (btn) { btn.disabled = false; btn.textContent = '⚡ Connect AniList'; }
                }
            } catch (err) {
                if (statusEl) statusEl.innerHTML = `<span class="u-color-ef4444">Network error: ${escapeHtml(err.message)}</span>`;
                if (btn) { btn.disabled = false; btn.textContent = '⚡ Connect AniList'; }
            }
        }

        async function disconnectAnilist(_btn) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            if (!confirmAction('Are you sure you want to disconnect your AniList account?')) return;
            if (isDemo) {
                alert('AniList disconnected (Demo simulation)');
                fetchAnilistStatus();
                return;
            }
            try {
                const res = await apiFetch('/api/anilist/disconnect', { method: 'POST' });
                if (res.ok) {
                    window.location.reload();
                } else {
                    alert('Failed to disconnect AniList');
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        // -------------------------------------------------------------
        // MyAnimeList (MAL) Integration
        // -------------------------------------------------------------
        function openMalModal() {
            if (isMember) { openAccountModal(); return; }
            openModal('mal-modal');
            fetchMalStatus();
        }

        function closeMalModal() {
            closeModal('mal-modal');
        }

        async function fetchMalStatus() {
            const container = document.getElementById('mal-modal-content');
            if (!container) return;
            try {
                const url = isDemo ? '/api/mal/status?demo=true' : '/api/mal/status';
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to load MAL status');
                const data = await res.json();
                renderMalModal(data);
            } catch (err) {
                container.innerHTML = `<div class="u-color-f87171 u-text-align-center u-padding-16px">Failed to load MAL status: ${escapeHtml(err.message)}</div>`;
            }
        }

        function renderMalModal(data) {
            const container = document.getElementById('mal-modal-content');
            if (!container) return;

            if (data.authenticated) {
                const userDisp = data.user || 'Linked Account';
                const avatarImg = data.avatar ? `<img src="${escapeHtml(data.avatar)}" class="u-width-36px u-height-36px u-border-radius-50 u-border-1px-solid-2e51a2" />` : '';
                container.innerHTML = `
                    <div class="u-background-064e3b u-border-1px-solid-059669 u-color-a7f3d0 u-padding-12px-14px u-border-radius-8px u-font-size-13px u-display-flex u-align-items-center u-justify-content-space-between u-gap-10px">
                        <div class="u-display-flex u-align-items-center u-gap-10px">
                            ${avatarImg}
                            <div>
                                <div class="u-font-weight-700">Connected to MyAnimeList</div>
                                <div class="u-font-size-12px u-opacity-0-9">@${escapeHtml(userDisp)} (ID: #${escapeHtml(String(data.id || ''))})</div>
                            </div>
                        </div>
                        <span class="u-background-059669 u-color-accent-text u-font-size-11px u-padding-2px-8px u-border-radius-4px u-font-weight-600">Active</span>
                    </div>
                    <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-14px u-font-size-13px u-line-height-1-6 u-color-text-heading">
                        <div class="u-font-weight-600 u-color-text-main u-margin-bottom-6px">MyAnimeList Scrobbler Features:</div>
                        <ul class="u-margin-0 u-padding-left-20px u-color-text-muted">
                            <li>Official MAL API v2 user status synchronization</li>
                            <li>Episode progress tracking and rating synchronization</li>
                            <li>Automatic translation from TVDB / AniList IDs to MAL IDs</li>
                            <li>Zero-latency decoupled background dispatch</li>
                        </ul>
                    </div>
                    <div class="u-display-flex u-justify-content-space-between u-align-items-center u-margin-top-8px">
                        <a href="${isDemo ? 'javascript:void(0)' : appUrl('/auth/mal')}" ${isDemo ? 'onclick="alert(\'Token portal is simulated in demo mode.\')"' : ''} class="btn-sm u-background-bg-surface u-border-1px-solid-var-border-color u-color-818cf8 u-text-decoration-none u-padding-6px-12px u-font-size-12px">Update Token Portal ↗</a>
                        <button onclick="disconnectMal(this)" class="btn-sm u-background-7f1d1d u-border-1px-solid-ef4444 u-color-fee2e2">Disconnect MAL</button>
                    </div>
                `;
            } else {
                container.innerHTML = `
                    <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-16px">
                        <p class="u-margin-0-0-12px-0 u-font-size-13px u-color-text-heading">Enter your MyAnimeList Bearer Access Token to link your account:</p>
                        <form onsubmit="submitMalToken(event)" class="u-display-flex u-flex-direction-column u-gap-10px">
                            <input type="password" id="mal-modal-token-input" placeholder="Paste your MAL access token here..." class="u-background-bg-surface u-border-1px-solid-var-border-color u-border-radius-6px u-padding-10px-12px u-color-text-main u-font-size-13px u-font-family-monospace" required autocomplete="off" />
                            <div class="u-display-flex u-justify-content-space-between u-align-items-center u-margin-top-4px">
                                <a href="https://myanimelist.net/apiconfig" target="_blank" rel="noopener" class="u-color-818cf8 u-font-size-12px u-text-decoration-none">MAL API Config ↗</a>
                                <button type="submit" id="mal-modal-save-btn" class="btn-sm u-background-2e51a2 u-color-accent-text u-font-weight-600 u-padding-8px-16px">🎌 Connect MAL</button>
                            </div>
                        </form>
                        <div id="mal-modal-status" class="u-margin-top-10px u-font-size-12px u-min-height-16px"></div>
                    </div>
                `;
            }
        }

        async function submitMalToken(e) {
            if (isMember) { openAccountModal(); return; }
            e.preventDefault();
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const input = document.getElementById('mal-modal-token-input');
            const token = input ? input.value.trim() : '';
            const statusEl = document.getElementById('mal-modal-status');
            const btn = document.getElementById('mal-modal-save-btn');
            if (!token) return;

            if (isDemo) {
                if (btn) btn.disabled = true;
                if (statusEl) statusEl.innerHTML = '<span class="u-color-818cf8">Connecting to MyAnimeList API...</span>';
                setTimeout(() => {
                    renderMalModal({
                        authenticated: true,
                        user: 'demo_otaku',
                        id: 1492084,
                        avatar: 'https://cdn.myanimelist.net/images/userimages/default.jpg',
                    });
                }, 1000);
                return;
            }

            if (btn) { btn.disabled = true; btn.textContent = 'Verifying...'; }
            if (statusEl) statusEl.innerHTML = '<span class="u-color-818cf8">Verifying token with MyAnimeList API v2...</span>';

            try {
                const res = await apiFetch('/api/mal/token', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ token: token })
                });
                const data = await res.json();
                if (res.ok && data.status === 'success') {
                    if (statusEl) statusEl.innerHTML = `<span class="u-color-10b981 u-font-weight-600">✓ Connected as @${escapeHtml(data.user || 'user')}!</span>`;
                    setTimeout(() => { window.location.reload(); }, 1200);
                } else {
                    if (statusEl) statusEl.innerHTML = `<span class="u-color-ef4444">Error: ${escapeHtml(data.error || data.detail || 'Invalid token')}</span>`;
                    if (btn) { btn.disabled = false; btn.textContent = '🎌 Connect MAL'; }
                }
            } catch (err) {
                if (statusEl) statusEl.innerHTML = `<span class="u-color-ef4444">Network error: ${escapeHtml(err.message)}</span>`;
                if (btn) { btn.disabled = false; btn.textContent = '🎌 Connect MAL'; }
            }
        }

        async function disconnectMal(_btn) {
            if (isMember) { openAccountModal(); return; }
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            if (!confirmAction('Are you sure you want to disconnect your MyAnimeList account?')) return;
            if (isDemo) {
                alert('MyAnimeList disconnected (Demo simulation)');
                fetchMalStatus();
                return;
            }
            try {
                const res = await apiFetch('/api/mal/disconnect', { method: 'POST' });
                if (res.ok) {
                    window.location.reload();
                } else {
                    alert('Failed to disconnect MyAnimeList');
                }
            } catch (e) {
                alert('Error: ' + e.message);
            }
        }

        // -------------------------------------------------------------
        // Cross-Tracker Synchronization (Trakt <-> Simkl)
        // -------------------------------------------------------------
        let crossSyncDiffItems = [];
        let crossSyncScanId = null;
        let crossSyncSelectedIds = new Set();
        let crossSyncActiveFilter = 'all';
        let crossSyncProgressTimer = null;

        registerModal('cross-sync-modal', {
            onClose: () => {
                if (crossSyncProgressTimer) {
                    clearInterval(crossSyncProgressTimer);
                    crossSyncProgressTimer = null;
                }
            },
        });

        function openCrossSyncModal(force = false) {
            if (!openModal('cross-sync-modal')) return;
            fetchCrossSyncDiscrepancies(force);
        }

        function closeCrossSyncModal() {
            closeModal('cross-sync-modal');
        }

        async function fetchCrossSyncDiscrepancies(force = false) {
            crossSyncScanId = null;
            const tbody = document.getElementById('cross-sync-tbody');
            const badge = document.getElementById('cross-sync-count-badge');
            if (tbody) {
                tbody.innerHTML = '<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-accent-color">Scanning configured tracker accounts...</td></tr>';
            }
            if (badge) badge.innerText = 'Scanning...';

            try {
                const url = (isDemo ? '/api/cross-sync/diff?demo=true' : '/api/cross-sync/diff') + (force ? '?force=true' : '');
                const res = await apiFetch(url);
                if (res.ok) {
                    const data = await res.json();
                    crossSyncDiffItems = data.diff || [];
                    crossSyncScanId = data.scan_id || null;
                    crossSyncSelectedIds.clear();
                    updateCrossSyncCounts();
                    renderCrossSyncTable();
                } else {
                    const err = await res.json();
                    if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-ef4444">Failed to scan discrepancies: ${escapeHtml(err.detail || 'Error')}</td></tr>`;
                    if (badge) badge.innerText = 'Error';
                }
            } catch (e) {
                if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-ef4444">Error connecting to server: ${escapeHtml(e.message)}</td></tr>`;
                if (badge) badge.innerText = 'Error';
            }
        }

        function updateCrossSyncCounts() {
            const allCount = crossSyncDiffItems.length;
            const t2sCount = crossSyncDiffItems.filter(i => i.direction === 'trakt_to_simkl').length;
            const s2tCount = crossSyncDiffItems.filter(i => i.direction === 'simkl_to_trakt').length;
            const t2tmdbCount = crossSyncDiffItems.filter(i => i.direction === 'trakt_to_tmdb').length;
            const tmdb2tCount = crossSyncDiffItems.filter(i => i.direction === 'tmdb_to_trakt').length;
            const t2alCount = crossSyncDiffItems.filter(i => i.direction === 'trakt_to_anilist').length;
            const s2alCount = crossSyncDiffItems.filter(i => i.direction === 'simkl_to_anilist').length;
            const t2malCount = crossSyncDiffItems.filter(i => i.direction === 'trakt_to_mal').length;
            const s2malCount = crossSyncDiffItems.filter(i => i.direction === 'simkl_to_mal').length;
            const ratingCount = crossSyncDiffItems.filter(i => i.sync_type === 'rating').length;

            const cAll = document.getElementById('cross-count-all');
            const cT2s = document.getElementById('cross-count-t2s');
            const cS2t = document.getElementById('cross-count-s2t');
            const cT2tmdb = document.getElementById('cross-count-t2tmdb');
            const cTmdb2t = document.getElementById('cross-count-tmdb2t');
            const cT2al = document.getElementById('cross-count-t2al');
            const cS2al = document.getElementById('cross-count-s2al');
            const cT2mal = document.getElementById('cross-count-t2mal');
            const cS2mal = document.getElementById('cross-count-s2mal');
            const cRatings = document.getElementById('cross-count-ratings');
            const badge = document.getElementById('cross-sync-count-badge');

            if (cAll) cAll.innerText = allCount;
            if (cT2s) cT2s.innerText = t2sCount;
            if (cS2t) cS2t.innerText = s2tCount;
            if (cT2tmdb) cT2tmdb.innerText = t2tmdbCount;
            if (cTmdb2t) cTmdb2t.innerText = tmdb2tCount;
            if (cT2al) cT2al.innerText = t2alCount;
            if (cS2al) cS2al.innerText = s2alCount;
            if (cT2mal) cT2mal.innerText = t2malCount;
            if (cS2mal) cS2mal.innerText = s2malCount;
            if (cRatings) cRatings.innerText = ratingCount;
            if (badge) badge.innerText = `${allCount} Discrepanc${allCount === 1 ? 'y' : 'ies'}`;
        }

        function filterCrossSync(filterType, tabBtn) {
            crossSyncActiveFilter = filterType;
            document.querySelectorAll('.cross-sync-tab').forEach(b => {
                b.style.background = 'var(--bg-surface)';
                b.style.color = 'var(--text-heading)';
                b.style.border = '1px solid var(--border-color)';
            });
            if (tabBtn) {
                tabBtn.style.background = 'var(--accent-color)';
                tabBtn.style.color = 'var(--accent-text)';
                tabBtn.style.border = 'none';
            }
            renderCrossSyncTable();
        }

        function renderCrossSyncTable() {
            const tbody = document.getElementById('cross-sync-tbody');
            if (!tbody) return;

            let items = crossSyncDiffItems;
            if (crossSyncActiveFilter === 'rating') {
                items = items.filter(i => i.sync_type === 'rating');
            } else if (crossSyncActiveFilter !== 'all') {
                items = items.filter(i => i.direction === crossSyncActiveFilter);
            }

            if (items.length === 0) {
                tbody.innerHTML = '<tr><td colspan="6" class="u-text-align-center u-padding-28px u-color-10b981 u-font-weight-500">✓ In sync! No cross-tracker discrepancies in this category.</td></tr>';
                updateCrossSyncSelectedCount();
                return;
            }

            let html = '';
            for (const item of items) {
                const isChecked = crossSyncSelectedIds.has(item.id);
                const titleStr = item.media_type === 'episode'
                    ? `${escapeHtml(item.show_title || '')} S${String(item.season || 1).padStart(2, '0')}E${String(item.episode || 1).padStart(2, '0')} &bull; ${escapeHtml(item.title || '')}`
                    : `${escapeHtml(item.title || '')} (${item.year || 'N/A'})`;
                const detailNotes = [];
                if (item.match_reason) detailNotes.push(`${item.match_reason}; ${item.source_of_truth === 'tmdb' ? 'TMDb' : 'Trakt'} is the source`);
                if (item.rating_conflict_key) {
                    const otherTracker = item.rating_conflict_key.includes(':tmdb:') ? 'TMDb' : 'Simkl';
                    detailNotes.push(`Trakt rated: ${item.trakt_rated_at || 'timestamp unavailable'} · ${otherTracker} rated: ${item[otherTracker.toLowerCase() + '_rated_at'] || 'timestamp unavailable'}`);
                }
                const matchNote = detailNotes.length
                    ? `<div class="u-font-size-10px u-color-text-muted u-margin-top-3px">${detailNotes.map(note => escapeHtml(note)).join('<br>')}</div>`
                    : '';

                const dirBadges = {
                    trakt_to_simkl: '<span class="u-background-1e1b4b u-border-1px-solid-4338ca u-color-a5b4fc u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Trakt &rarr; Simkl</span>',
                    simkl_to_trakt: '<span class="u-background-064e3b u-border-1px-solid-059669 u-color-a7f3d0 u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Simkl &rarr; Trakt</span>',
                    trakt_to_tmdb: '<span class="u-background-164e63 u-border-1px-solid-0891b2 u-color-a5f3fc u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Trakt &rarr; TMDb</span>',
                    tmdb_to_trakt: '<span class="u-background-164e63 u-border-1px-solid-0891b2 u-color-a5f3fc u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">TMDb &rarr; Trakt</span>',
                    trakt_to_anilist: '<span class="u-background-1e3a8a u-border-1px-solid-var-accent-color u-color-93c5fd u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Trakt &rarr; AniList</span>',
                    simkl_to_anilist: '<span class="u-background-1e3a8a u-border-1px-solid-var-accent-color u-color-93c5fd u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Simkl &rarr; AniList</span>',
                    trakt_to_mal: '<span class="u-background-1e1b4b u-border-1px-solid-4338ca u-color-a5b4fc u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Trakt &rarr; MAL</span>',
                    simkl_to_mal: '<span class="u-background-1e1b4b u-border-1px-solid-4338ca u-color-a5b4fc u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Simkl &rarr; MAL</span>',
                };
                const dirBadge = dirBadges[item.direction] || dirBadges.simkl_to_trakt;

                const typeBadge = item.sync_type === 'rating'
                    ? '<span class="u-background-451a03 u-border-1px-solid-b45309 u-color-fde68a u-padding-2px-6px u-border-radius-4px u-font-size-10px u-font-weight-600">Rating</span>'
                    : '<span class="u-background-bg-page u-border-1px-solid-var-border-color u-color-text-muted u-padding-2px-6px u-border-radius-4px u-font-size-10px">' + (item.media_type || 'Media') + '</span>';

                html += `
                    <tr class="u-border-bottom-1px-solid-1e293b">
                        <td class="u-text-align-center u-padding-10px-14px">
                            <input type="checkbox" data-id="${escapeHtml(item.id)}" ${isChecked ? 'checked' : ''} onchange="toggleCrossSyncItem(this, '${escapeHtml(item.id)}')" />
                        </td>
                        <td class="u-padding-10px-14px u-white-space-nowrap">${dirBadge}</td>
                        <td class="u-padding-10px-14px u-color-text-main u-font-weight-500">${titleStr}${matchNote}</td>
                        <td class="u-padding-10px-14px">${typeBadge}</td>
                        <td class="u-padding-10px-14px u-color-10b981 u-font-weight-600">${escapeHtml(item.source_status || 'watched')}</td>
                        <td class="u-padding-10px-14px u-color-text-muted">${escapeHtml(item.target_status || 'unwatched')}</td>
                    </tr>
                `;
            }
            tbody.innerHTML = html;
            updateCrossSyncSelectedCount();
        }

        function toggleCrossSyncItem(cb, id) {
            if (cb.checked) {
                crossSyncSelectedIds.add(id);
            } else {
                crossSyncSelectedIds.delete(id);
            }
            updateCrossSyncSelectedCount();
        }

        function toggleSelectAllCrossSync(masterCb) {
            let items = crossSyncDiffItems;
            if (crossSyncActiveFilter === 'rating') {
                items = items.filter(i => i.sync_type === 'rating');
            } else if (crossSyncActiveFilter !== 'all') {
                items = items.filter(i => i.direction === crossSyncActiveFilter);
            }

            if (masterCb.checked) {
                items.forEach(i => crossSyncSelectedIds.add(i.id));
            } else {
                items.forEach(i => crossSyncSelectedIds.delete(i.id));
            }
            renderCrossSyncTable();
        }

        function updateCrossSyncSelectedCount() {
            syncSelectionState({
                totalCount: crossSyncDiffItems.length,
                selectedIds: crossSyncSelectedIds,
                countElementId: 'cross-sync-selected-count',
                actionButtonId: 'cross-sync-selected-btn',
                actionButtonLabel: (count) => `⚡ Sync Selected (${count})`,
            });
        }

        async function executeSelectedCrossSync() {
            if (crossSyncSelectedIds.size === 0) return;
            const ids = Array.from(crossSyncSelectedIds);
            await triggerCrossSyncExecution({ item_ids: ids });
        }

        async function executeAllCrossSync() {
            await triggerCrossSyncExecution({ direction: 'both' });
        }

        async function triggerCrossSyncExecution(payload) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }

            const pBox = document.getElementById('cross-sync-progress-box');
            const pMsg = document.getElementById('cross-sync-progress-msg');
            const pBar = document.getElementById('cross-sync-progress-bar');
            const pStats = document.getElementById('cross-sync-progress-stats');
            const conflictPolicy = document.getElementById('cross-sync-conflict-policy')?.value || 'manual';

            if (pBox) pBox.style.display = 'block';
            if (pMsg) pMsg.innerText = 'Starting cross-tracker synchronization...';
            if (pBar) pBar.style.width = '10%';
            if (pStats) pStats.innerText = 'Initializing';

            try {
                const url = isDemo ? '/api/cross-sync/execute?demo=true' : '/api/cross-sync/execute';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ ...payload, conflict_policy: conflictPolicy, scan_id: crossSyncScanId })
                });
                const data = await res.json();

                if (!res.ok || data.status === 'error') {
                    if (pBar) pBar.style.width = '100%';
                    if (pMsg) pMsg.innerText = data.detail || data.message || 'Cross-tracker synchronization could not start.';
                    if (pStats) pStats.innerText = 'Needs review';
                    return;
                }

                if (isDemo || data.status === 'completed') {
                    if (pBar) pBar.style.width = '100%';
                    if (pStats) pStats.innerText = '100%';
                    if (pMsg) pMsg.innerText = data.message || 'Sync complete!';
                    setTimeout(() => {
                        fetchCrossSyncDiscrepancies(true);
                    }, 1200);
                } else {
                    pollCrossSyncProgress();
                }
            } catch (e) {
                if (pMsg) pMsg.innerText = `Sync failed: ${escapeHtml(e.message)}`;
            }
        }

        function pollCrossSyncProgress() {
            if (crossSyncProgressTimer) clearInterval(crossSyncProgressTimer);
            crossSyncProgressTimer = setInterval(async () => {
                try {
                    const res = await apiFetch('/api/cross-sync/progress');
                    const prog = await res.json();
                    const pBar = document.getElementById('cross-sync-progress-bar');
                    const pMsg = document.getElementById('cross-sync-progress-msg');
                    const pStats = document.getElementById('cross-sync-progress-stats');

                    if (prog.total > 0) {
                        const pct = Math.round((prog.current / prog.total) * 100);
                        if (pBar) pBar.style.width = `${pct}%`;
                        if (pStats) pStats.innerText = `${pct}% (${prog.current}/${prog.total})`;
                    }
                    if (pMsg) pMsg.innerText = prog.message || 'Synchronizing...';

                    if (!prog.in_progress) {
                        clearInterval(crossSyncProgressTimer);
                        crossSyncProgressTimer = null;
                        setTimeout(() => {
                            fetchCrossSyncDiscrepancies(true);
                        }, 1200);
                    }
                } catch (_e) {}
            }, 1000);
        }

        // Dynamically update header subtitle reflecting active media servers -> connected cloud trackers
        async function updateDynamicSubtitle() {
            if (isMember) {
                const subtitle = document.getElementById("header-title-sub");
                if (subtitle) subtitle.textContent = "My activity, tracker connections, and shared watch lists";
                return;
            }
            try {
                const subEl = document.getElementById('header-title-sub');
                if (!subEl) return;
                const res = await apiFetch(isDemo ? '/api/trackers/status?demo=true' : '/api/trackers/status');
                if (!res.ok) return;
                const data = await res.json();
                const trackerMap = {
                    trakt: 'Trakt',
                    simkl: 'Simkl',
                    anilist: 'AniList',
                    mal: 'MAL',
                    myanimelist: 'MAL',
                    tmdb: 'TMDb',
                    letterboxd: 'Letterboxd'
                };
                const trackers = (data.active_trackers || []).map(t => trackerMap[t.toLowerCase()] || (t.charAt(0).toUpperCase() + t.slice(1)));

                let servers = ['Plex'];
                try {
                    const sRes = await apiFetch(isDemo ? '/api/settings?demo=true' : '/api/settings');
                    if (sRes.ok) {
                        const sData = await sRes.json();
                        const srvObj = sData.servers || {};
                        const activeSrvs = Object.keys(srvObj).filter(k => srvObj[k]);
                        if (activeSrvs.length > 0) {
                            servers = activeSrvs.map(s => s.charAt(0).toUpperCase() + s.slice(1));
                        }
                    }
                } catch (_) {}

                if (trackers.length > 0) {
                    subEl.innerHTML = `${servers.join(' • ')} &rarr; ${trackers.join(' • ')}`;
                }
            } catch (_) {}
        }

        async function triggerBackgroundCloudSync(btn) {
            if (btn) { btn.disabled = true; btn.textContent = 'Syncing...'; }
            try {
                const url = isDemo ? '/api/sync/background/run?demo=true' : '/api/sync/background/run';
                const res = await apiFetch(url, { method: 'POST' });
                const data = await res.json();
                if (res.ok) {
                    alert('Automated cloud synchronization completed successfully! ' + (data.items_reconciled || 0) + ' items reconciled.');
                    window.location.reload();
                } else {
                    alert('Cloud sync failed: ' + (data.detail || data.message || 'Unknown error'));
                    if (btn) { btn.disabled = false; btn.textContent = '⚡ Run Cloud Sync Now'; }
                }
            } catch (e) {
                alert('Network error: ' + e.message);
                if (btn) { btn.disabled = false; btn.textContent = '⚡ Run Cloud Sync Now'; }
            }
        }

        async function openPartnerTrackerAuth(tracker, user) {
            if (tracker === 'trakt') {
                window.location.href = appUrl(`/auth?user=${encodeURIComponent(user)}`);
                return;
            }
            if (tracker === 'simkl') {
                try {
                    const res = await apiFetch(`/api/simkl/pin?user=${encodeURIComponent(user)}`, { method: 'POST' });
                    const data = await res.json();
                    if (res.ok && data.user_code) {
                        const url = data.verification_url || 'https://simkl.com/pin';
                        window.open(url, '_blank');
                        const confirmPoll = confirmAction(`Simkl PIN: ${data.user_code}\n\nAuthorize Omniscrobble on Simkl at ${url} with code ${data.user_code}, then click OK to verify.`);
                        if (confirmPoll) {
                            const pollRes = await apiFetch('/api/simkl/poll', {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ user_code: data.user_code, device_code: data.device_code, user: user })
                            });
                            const pollData = await pollRes.json();
                            if (pollRes.ok && (pollData.result === 'OK' || pollData.status === 'success')) {
                                alert(`✓ Simkl successfully linked for partner @${user}!`);
                                window.location.reload();
                            } else {
                                alert(`Simkl authorization not completed: ${pollData.message || 'Pending authorization'}`);
                            }
                        }
                    } else {
                        alert(`Failed to get Simkl PIN: ${data.detail || data.error || 'Error'}`);
                    }
                } catch (e) {
                    alert(`Network error: ${e.message}`);
                }
                return;
            }
            if (tracker === 'anilist') {
                const token = prompt(`Enter AniList Personal Access Token for partner @${user}:\n(Generated from AniList Settings > Developer)`);
                if (!token || !token.trim()) return;
                try {
                    const res = await apiFetch('/api/anilist/token', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ token: token.trim(), user: user })
                    });
                    const data = await res.json();
                    if (res.ok && data.status === 'success') {
                        alert(`✓ AniList connected for @${user} (@${data.user || 'user'})!`);
                        window.location.reload();
                    } else {
                        alert(`Failed to link AniList: ${data.detail || data.error || 'Invalid token'}`);
                    }
                } catch (e) {
                    alert(`Network error: ${e.message}`);
                }
                return;
            }
            if (tracker === 'mal') {
                const token = prompt(`Enter MyAnimeList Access Token for partner @${user}:`);
                if (!token || !token.trim()) return;
                try {
                    const res = await apiFetch('/api/mal/token', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ token: token.trim(), user: user })
                    });
                    const data = await res.json();
                    if (res.ok && data.status === 'success') {
                        alert(`✓ MyAnimeList connected for @${user} (@${data.user || 'user'})!`);
                        window.location.reload();
                    } else {
                        alert(`Failed to link MyAnimeList: ${data.detail || data.error || 'Invalid token'}`);
                    }
                } catch (e) {
                    alert(`Network error: ${e.message}`);
                }
                return;
            }
        }
});

// ---- webhook_inspector.js ----
__registerModule('./webhook_inspector.js', (__exports, __require, __export) => {
    __export(__exports, { clearDebugWebhooks: () => clearDebugWebhooks, closeWebhookDebuggerModal: () => closeWebhookDebuggerModal, copyVisibleWebhookPayloads: () => copyVisibleWebhookPayloads, filterDebugWebhooks: () => filterDebugWebhooks, loadDebugWebhooks: () => loadDebugWebhooks, openFixMatchFromWebhook: () => openFixMatchFromWebhook, openWebhookDebuggerModal: () => openWebhookDebuggerModal, renderDebugWebhooksList: () => renderDebugWebhooksList, replayPayloadFromDebugger: () => replayPayloadFromDebugger, togglePayloadViewer: () => togglePayloadViewer });
    const { apiFetch, apiJson, encodeURIComponentForInlineJs, escapeHtml, isAbortError, isAdmin, isDemo } = __require('./api.js');
    const { openFixMatchWithPrefill } = __require('./activity.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeDiagnosticsDrawer, openDiagnosticsDrawer } = __require('./diagnostics.js');
    const { confirmAction, renderDecisionTrace, summarizeDecisionTrace } = __require('./ui.js');
    const { openTestWebhookModal, toggleTestMediaFields } = __require('./webhook_tests.js');

        let currentDebugWebhooks = [];
        let debugWebhookRequest = 0;

        Object.defineProperty(window, 'currentDebugWebhooks', {
            configurable: true,
            get: () => currentDebugWebhooks,
            set: (value) => { currentDebugWebhooks = value; },
        });

        function formatLocalTimestamp(value) {
            const date = new Date(value);
            if (!value || Number.isNaN(date.getTime())) return value || 'Time unavailable';
            return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' }).format(date);
        }

        function openWebhookDebuggerModal() {
            if (!isAdmin && !isDemo) { openUnlockModal(); return; }
            openDiagnosticsDrawer('inspector');
        }

        function closeWebhookDebuggerModal() {
            closeDiagnosticsDrawer();
        }

        async function loadDebugWebhooks() {
            const listEl = document.getElementById('webhook-debugger-list');
            const countBadge = document.getElementById('webhook-debugger-count');
            if (!listEl) return false;
            const request = ++debugWebhookRequest;
            currentDebugWebhooks = [];
            listEl.innerHTML = '<div class="u-color-text-muted u-font-size-12px u-font-style-italic u-padding-12px-0">Loading webhook history...</div>';
            try {
                const url = isDemo ? '/api/debug/webhooks?demo=true' : '/api/debug/webhooks';
                const data = await apiJson(url, {
                    cache: 'no-store',
                    cancelKey: 'webhook_inspector:load',
                    errorMessage: 'Failed to load webhook history.',
                });
                if (request !== debugWebhookRequest) return false;
                currentDebugWebhooks = data.webhooks || [];
                if (countBadge) countBadge.innerText = `${currentDebugWebhooks.length} events`;
                filterDebugWebhooks();
                return true;
            } catch (e) {
                if (isAbortError(e) || request !== debugWebhookRequest) return false;
                currentDebugWebhooks = [];
                if (countBadge) countBadge.innerText = '0 events';
                listEl.innerHTML = `<div class="u-color-f87171 u-font-size-12px u-padding-8px-0">Error: ${escapeHtml(e.message)}</div>`;
                return false;
            }
        }

        async function clearDebugWebhooks() {
            if (!isAdmin && !isDemo) { openUnlockModal(); return; }
            if (!confirmAction('Are you sure you want to clear the captured webhook history?')) return;
            try {
                const url = isDemo ? '/api/debug/webhooks?demo=true' : '/api/debug/webhooks';
                const res = await apiFetch(url, { method: 'DELETE' });
                if (res.ok) {
                    loadDebugWebhooks();
                }
            } catch (e) {
                alert('Error clearing webhooks: ' + e.message);
            }
        }

        function renderDebugWebhooksList(webhooks) {
            const listEl = document.getElementById('webhook-debugger-list');
            if (!listEl) return;
            if (!webhooks.length) {
                const visibleCount = document.getElementById('webhook-debugger-visible-count');
                if (visibleCount) visibleCount.textContent = '0 shown';
                const message = currentDebugWebhooks.length
                    ? 'No webhook events match these filters.'
                    : 'No webhook events to show.';
                listEl.innerHTML = `<div class="u-color-text-muted u-font-size-12px u-font-style-italic u-padding-12px-0">${message}</div>`;
                return;
            }

            const visibleCount = document.getElementById('webhook-debugger-visible-count');
            if (visibleCount) visibleCount.textContent = `${webhooks.length} shown`;
            listEl.innerHTML = webhooks.map((wh, idx) => {
                const wid = encodeURIComponentForInlineJs(wh.id || `wh_${idx}`);
                const sourceName = String(wh.source || 'webhook').toLowerCase();
                const srcKey = ['plex', 'jellyfin', 'emby', 'standalone'].includes(sourceName) ? sourceName : 'default';
                const src = escapeHtml(sourceName.toUpperCase());
                const event = escapeHtml(wh.event || 'media.event');
                const title = escapeHtml(wh.media_title || 'Media Event');
                const rawTimestamp = wh.iso_timestamp || wh.timestamp || '';
                const ts = escapeHtml(formatLocalTimestamp(rawTimestamp));
                const utcTimestamp = escapeHtml(rawTimestamp);
                const status = escapeHtml(wh.status || 'received');
                const reason = escapeHtml(wh.reason || '');
                const payloadJson = escapeHtml(JSON.stringify(wh.payload || {}, null, 2));

                let statusBadge = '<span class="u-background-bg-surface u-border-1px-solid-var-border-color u-color-text-muted u-padding-1px-6px u-border-radius-4px u-font-size-10px">Received</span>';
                if (status === 'processed') {
                    statusBadge = '<span class="u-background-065f46 u-color-34d399 u-padding-1px-6px u-border-radius-4px u-font-size-10px u-font-weight-600">Processed</span>';
                } else if (status === 'ignored') {
                    statusBadge = '<span class="u-background-451a03 u-color-fbbf24 u-padding-1px-6px u-border-radius-4px u-font-size-10px">Ignored</span>';
                } else if (status === 'error') {
                    statusBadge = '<span class="u-background-7f1d1d u-color-fca5a5 u-padding-1px-6px u-border-radius-4px u-font-size-10px">Error</span>';
                }

                const traceSteps = (Array.isArray(wh.decision_trace) ? wh.decision_trace : []).filter(
                    (step) => step && typeof step === 'object' && typeof step.gate === 'string' && step.gate.trim()
                );
                const traceRendered = renderDecisionTrace(traceSteps, { showLabel: false });
                const traceHasStop = traceSteps.some((step) => ['skip', 'hold', 'fail'].includes(String(step.status || '').toLowerCase()));
                const traceSummary = summarizeDecisionTrace(traceSteps);
                const traceHtml = traceRendered
                    ? `<details class="webhook-trace-details"${traceHasStop ? ' open' : ''}><summary>Pipeline trace (${traceSteps.length} gate${traceSteps.length === 1 ? '' : 's'}${traceSummary ? ` — ${escapeHtml(traceSummary)}` : ''})</summary>${traceRendered}</details>`
                    : '';

                return `
                <div class="debug-webhook-card u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-10px-12px u-margin-bottom-8px">
                    <div class="debug-webhook-heading">
                        <div class="debug-webhook-metadata">
                            <span class="webhook-source-badge webhook-source-${srcKey}">${src}</span>
                            <strong class="u-color-text-main u-font-size-13px">${title}</strong>
                            ${statusBadge}
                            <span class="u-font-size-11px u-color-text-muted">${event}</span>
                        </div>
                        <div class="debug-webhook-actions">
                            <time class="u-font-size-10px u-color-text-muted" datetime="${utcTimestamp}" title="UTC: ${utcTimestamp}">${ts}</time>
                            ${isAdmin ? `<button type="button" onclick="openFixMatchFromWebhook(decodeURIComponent('${wid}'))" class="btn-sm u-padding-2px-8px u-font-size-11px u-background-bg-surface u-border-1px-solid-var-border-color u-color-text-heading u-cursor-pointer" title="Fix match metadata/IDs and remember override">
                                🔧 Fix Match
                            </button>` : ''}
                            <button type="button" onclick="togglePayloadViewer(decodeURIComponent('${wid}'))" class="btn-sm u-padding-2px-8px u-font-size-11px u-background-bg-surface u-border-1px-solid-var-border-color u-color-text-heading u-cursor-pointer">
                                View Payload
                            </button>
                            ${wh.payload_truncated ? '' : `<button type="button" onclick="replayPayloadFromDebugger(decodeURIComponent('${wid}'))" class="btn-sm u-padding-2px-8px u-font-size-11px u-background-accent-color u-color-accent-text u-border-none u-cursor-pointer u-font-weight-600">
                                Test Payload
                            </button>`}
                        </div>
                    </div>
                    ${reason ? `<div class="u-font-size-11px u-color-text-muted u-margin-bottom-6px">${reason}</div>` : ''}
                    ${traceHtml}
                    <div id="payload-viewer-${wid}" class="u-display-none u-margin-top-8px u-background-bg-subtle u-border-1px-solid-var-border-subtle u-border-radius-6px u-padding-8px-10px">
                        <pre class="u-margin-0 u-font-size-11px u-color-accent-color u-font-family-monospace u-white-space-pre-wrap u-word-break-break-all u-max-height-220px u-overflow-y-auto">${payloadJson}</pre>
                    </div>
                </div>`;
            }).join('');
        }

        function filterDebugWebhooks() {
            const query = (document.getElementById('webhook-debugger-search')?.value || '').trim().toLowerCase();
            const source = document.getElementById('webhook-debugger-source')?.value || '';
            const status = document.getElementById('webhook-debugger-status')?.value || '';
            const filtered = currentDebugWebhooks.filter((wh) => {
                const text = `${wh.media_title || ''} ${wh.event || ''} ${wh.reason || ''}`.toLowerCase();
                return (!query || text.includes(query)) && (!source || String(wh.source || '').toLowerCase() === source) && (!status || String(wh.status || 'received').toLowerCase() === status);
            });
            renderDebugWebhooksList(filtered);
        }

        async function copyVisibleWebhookPayloads() {
            if (!await loadDebugWebhooks()) return;
            const query = (document.getElementById('webhook-debugger-search')?.value || '').trim().toLowerCase();
            const source = document.getElementById('webhook-debugger-source')?.value || '';
            const status = document.getElementById('webhook-debugger-status')?.value || '';
            const items = currentDebugWebhooks.filter((wh) => {
                const text = `${wh.media_title || ''} ${wh.event || ''} ${wh.reason || ''}`.toLowerCase();
                return (!query || text.includes(query)) && (!source || String(wh.source || '').toLowerCase() === source) && (!status || String(wh.status || 'received').toLowerCase() === status);
            });
            try {
                await navigator.clipboard.writeText(items.map((wh) => JSON.stringify(wh.payload || {}, null, 2)).join('\n\n'));
                const count = document.getElementById('webhook-debugger-visible-count');
                if (count) count.textContent = `${items.length} payloads copied`;
            } catch (_) {
                const count = document.getElementById('webhook-debugger-visible-count');
                if (count) count.textContent = 'Clipboard unavailable';
            }
        }

        async function togglePayloadViewer(wid) {
            const current = document.getElementById(`payload-viewer-${wid}`);
            if (current?.style.display === 'block') {
                current.style.display = 'none';
                return;
            }
            if (!await loadDebugWebhooks()) return;
            const visible = document.getElementById(`payload-viewer-${wid}`);
            if (visible) visible.style.display = 'block';
        }

        async function replayPayloadFromDebugger(wid) {
            if (!await loadDebugWebhooks()) return;
            const wh = currentDebugWebhooks.find(w => w.id === wid);
            if (!wh || wh.payload_truncated) return;
            closeWebhookDebuggerModal();
            openTestWebhookModal();
            const payload = wh.payload || {};
            const metadata = payload.Metadata || payload.Item || payload;
            const titleInput = document.getElementById('test-title-input');
            if (titleInput) {
                titleInput.value = metadata.title || metadata.Name || payload.title || wh.media_title || '';
            }
            const typeInput = document.getElementById('test-type-select');
            if (typeInput) {
                const mediaType = String(metadata.type || metadata.Type || payload.media_type || '').toLowerCase();
                typeInput.value = mediaType === 'movie' ? 'movie' : 'episode';
                toggleTestMediaFields(typeInput.value);
            }
        }

        function openFixMatchFromWebhook(wid) {
            if (!isAdmin) { openUnlockModal(); return; }
            const wh = currentDebugWebhooks.find(w => String(w.id || '') === String(wid));
            if (!wh) return;
            const payload = wh.payload && typeof wh.payload === 'object' ? wh.payload : {};
            const metadata = (payload.Metadata && typeof payload.Metadata === 'object' && payload.Metadata)
                || (payload.Item && typeof payload.Item === 'object' && payload.Item)
                || payload;
            const rawType = String(metadata.type || metadata.Type || payload.media_type || wh.media_type || '').toLowerCase();
            const isEpisode = rawType === 'episode' || Boolean(metadata.grandparentTitle || metadata.SeriesName || payload.show_title || payload.show_name);
            const showTitle = isEpisode
                ? String(metadata.grandparentTitle || metadata.SeriesName || payload.show_title || payload.show_name || '')
                : '';
            const title = String(metadata.title || metadata.Name || payload.episode_name || payload.title || wh.media_title || '');
            // Episode metadata scoping invariant: never fall back from show_year to episode year
            const yearValue = isEpisode
                ? (metadata.grandparentYear ?? payload.show_year ?? '')
                : (metadata.year ?? metadata.ProductionYear ?? payload.year ?? '');
            const showRatingKey = isEpisode
                ? String(metadata.grandparentRatingKey || metadata.SeriesId || '')
                : String(metadata.ratingKey || metadata.Id || '');
            // Episode metadata scoping invariant: never leak episode-scoped IDs into show IDs
            const ids = isEpisode
                ? ((payload.series_ids && typeof payload.series_ids === 'object' && payload.series_ids)
                    || (payload.show_ids && typeof payload.show_ids === 'object' && payload.show_ids)
                    || {})
                : ((payload.ids && typeof payload.ids === 'object' && payload.ids) || {});
            openFixMatchWithPrefill({
                eventId: '',
                mediaType: isEpisode ? 'episode' : 'movie',
                title,
                showTitle,
                year: yearValue,
                season: metadata.parentIndex ?? metadata.ParentIndexNumber ?? payload.season ?? payload.season_num ?? 1,
                episode: metadata.index ?? metadata.IndexNumber ?? payload.episode ?? payload.episode_num ?? 1,
                serverType: String(wh.source || 'any').toLowerCase(),
                showRatingKey,
                ids,
                watchedAt: wh.iso_timestamp || wh.timestamp || '',
                remember: true,
                subtitle: `From Webhook Inspector (${String(wh.source || 'webhook').toUpperCase()}): ${wh.media_title || title || 'Media event'}. Remember is enabled by default to save a persistent match override.`,
            });
        }
});

// ---- analytics_export.js ----
__registerModule('./analytics_export.js', (__exports, __require, __export) => {
    __export(__exports, { closeWrappedModal: () => closeWrappedModal, downloadAnalyticsExport: () => downloadAnalyticsExport, loadWrappedSummary: () => loadWrappedSummary, openWrappedModal: () => openWrappedModal });
    const { apiFetch, escapeHtml, isAdmin, isDemo, isMember } = __require('./api.js');
    const { openUnlockModal } = __require('./core.js');
    const { closeModal, openModal, registerModal } = __require('./ui.js');

        registerModal('wrapped-modal');

        async function downloadAnalyticsExport(kind, format) {
            const status = document.getElementById('analytics-export-status');
            if (isDemo) {
                if (status) status.textContent = 'Exports are available in an authenticated Omniscrobble instance.';
                return;
            }
            const params = new URLSearchParams({kind, format});
            const filters = {
                start_date: 'analytics-export-start',
                end_date: 'analytics-export-end',
                profile: 'analytics-export-profile',
                media_type: 'analytics-export-media',
                server: 'analytics-export-server',
                tracker: 'analytics-export-tracker',
                viewing: 'analytics-export-viewing',
            };
            for (const [name, id] of Object.entries(filters)) {
                const value = document.getElementById(id)?.value?.trim();
                if (value) params.set(name, value);
            }
            if (status) status.textContent = 'Preparing export…';
            try {
                const response = await apiFetch(`/api/analytics/export?${params.toString()}`);
                if (!response.ok) {
                    let message = 'Export failed.';
                    try { message = (await response.json()).detail || message; } catch (_error) {}
                    throw new Error(message);
                }
                const blob = await response.blob();
                const url = URL.createObjectURL(blob);
                const link = document.createElement('a');
                const disposition = response.headers.get('Content-Disposition') || '';
                const match = disposition.match(/filename=([^;]+)/i);
                link.download = match ? match[1].replaceAll('"', '') : `omniscrobble_${kind}.${format}`;
                link.href = url;
                document.body.append(link);
                link.click();
                link.remove();
                window.setTimeout(() => URL.revokeObjectURL(url), 1000);
                if (status) status.textContent = 'Export downloaded.';
            } catch (error) {
                if (status) status.textContent = error.message || 'Export failed.';
            }
        }

        function openWrappedModal(period = 'month') {
            if (!isAdmin && !isMember && !isDemo) {
                openUnlockModal();
                return;
            }
            openModal('wrapped-modal');
            loadWrappedSummary(period);
        }

        function closeWrappedModal() {
            closeModal('wrapped-modal');
        }

        async function loadWrappedSummary(period = 'month') {
            const labelEl = document.getElementById('wrapped-label');
            const contentEl = document.getElementById('wrapped-content');
            const monthBtn = document.getElementById('wrapped-btn-month');
            const yearBtn = document.getElementById('wrapped-btn-year');
            if (monthBtn) monthBtn.setAttribute('aria-pressed', String(period === 'month'));
            if (yearBtn) yearBtn.setAttribute('aria-pressed', String(period === 'year'));
            if (labelEl) labelEl.textContent = 'Loading summary…';
            if (contentEl) contentEl.textContent = '';
            try {
                const params = new URLSearchParams({ period });
                if (isDemo) params.set('demo', 'true');
                const res = await apiFetch(`/api/analytics/wrapped?${params.toString()}`);
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (labelEl) labelEl.textContent = data.detail || 'Could not load Wrapped summary.';
                    return;
                }
                if (labelEl) {
                    labelEl.textContent = `${data.label || period} (${data.start_date || ''} → ${data.end_date || ''})${data.profile ? ` • @${data.profile}` : ''}`;
                }
                const topMovies = Array.isArray(data.top_movies) && data.top_movies.length
                    ? data.top_movies.map((m) => `<li>${escapeHtml(m.title)} (${Number(m.count || 0)})</li>`).join('')
                    : '<li>None yet</li>';
                const topShows = Array.isArray(data.top_shows) && data.top_shows.length
                    ? data.top_shows.map((s) => `<li>${escapeHtml(s.title)} (${Number(s.count || 0)})</li>`).join('')
                    : '<li>None yet</li>';
                if (contentEl) {
                    contentEl.innerHTML = `
                        <div class="u-display-grid u-grid-template-columns-repeat-auto-fit-minmax-130px-1fr u-gap-10px">
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Watch Time</div>
                                <div class="u-font-size-18px u-font-weight-700">${escapeHtml(data.watch_time_formatted || '0h 0m')}</div>
                            </div>
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Completed</div>
                                <div class="u-font-size-18px u-font-weight-700">${Number(data.total_scrobbles || 0)}</div>
                            </div>
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Co-Watch</div>
                                <div class="u-font-size-18px u-font-weight-700">${Number(data.cowatch_ratio_pct || 0)}%</div>
                            </div>
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Longest Streak</div>
                                <div class="u-font-size-18px u-font-weight-700">${Number(data.longest_streak_days || 0)}d</div>
                            </div>
                        </div>
                        <div class="u-font-size-12px u-color-text-muted">
                            Peak day: <strong>${escapeHtml(data.peak_day_of_week || '—')}</strong> •
                            Top server: <strong>${escapeHtml(data.top_server || '—')}</strong> •
                            Ratings: <strong>${Number(data.ratings_count || 0)}</strong>
                        </div>
                        <div class="u-display-grid u-grid-template-columns-repeat-auto-fit-minmax-130px-1fr u-gap-10px u-font-size-12px">
                            <div><strong>Top Movies</strong><ul>${topMovies}</ul></div>
                            <div><strong>Top Shows</strong><ul>${topShows}</ul></div>
                        </div>
                    `;
                }
            } catch (_error) {
                if (labelEl) labelEl.textContent = 'Failed to load Wrapped summary.';
            }
        }
});

// ---- watch_lists.js ----
__registerModule('./watch_lists.js', (__exports, __require, __export) => {
    __export(__exports, { addWatchListCatalogMatch: () => addWatchListCatalogMatch, addWatchListItem: () => addWatchListItem, clearWatchListStaging: () => clearWatchListStaging, commitWatchListStaging: () => commitWatchListStaging, configureWatchListAutomation: () => configureWatchListAutomation, copyWatchLists: () => copyWatchLists, createWatchList: () => createWatchList, deleteWatchList: () => deleteWatchList, editWatchListItem: () => editWatchListItem, exportWatchLists: () => exportWatchLists, importWatchListData: () => importWatchListData, importWatchListFromArr: () => importWatchListFromArr, moveWatchListItem: () => moveWatchListItem, openWatchListPaste: () => openWatchListPaste, readWatchListImport: () => readWatchListImport, refreshWatchListAvailability: () => refreshWatchListAvailability, removeWatchListItem: () => removeWatchListItem, renameWatchList: () => renameWatchList, renderWatchListItems: () => renderWatchListItems, requestWatchListItem: () => requestWatchListItem, searchAnimeForWatchList: () => searchAnimeForWatchList, searchWatchListCatalog: () => searchWatchListCatalog, sendWatchItemToArr: () => sendWatchItemToArr, setWatchListAvailabilityFilter: () => setWatchListAvailabilityFilter, setWatchListMediaFilter: () => setWatchListMediaFilter, setWatchListSort: () => setWatchListSort, setWatchListView: () => setWatchListView, shareWatchList: () => shareWatchList, toggleStageWatchListResult: () => toggleStageWatchListResult, toggleWatchItemCowatch: () => toggleWatchItemCowatch });
    const { apiFetch, apiJson, escapeHtml, isAdmin, isDemo } = __require('./api.js');
    const { openAddArrModal } = __require('./arr.js');

        let watchLists = [];
        let watchListCowatchShows = [];
        let watchListCowatchAvailable = false;
        let watchListsCanTransfer = false;
        let watchListsCanRequest = false;
        let watchListAutomationOptions = ['manual'];
        let watchListGlobalDefaults = { auto_remove_on_finish: false, auto_remove_on_arr_delete: false };
        let watchListArrSources = { sonarr: false, radarr: false };
        let watchListRequestService = 'Overseerr';
        let watchListCatalogMatches = [];
        let activeWatchListId = null;
        let watchListSortMode = 'custom';
        let watchListViewMode = 'list';
        let watchListMediaFilter = 'all';
        let watchListAvailabilityFilter = 'all';
        let watchListDraggedId = null;
        const watchListStagedItems = new Map();
        const WATCH_LIST_VALID_SORTS = new Set(['custom', 'alpha_asc', 'alpha_desc', 'added_desc', 'year_desc']);
        const WATCH_LIST_VALID_VIEWS = new Set(['list', 'grid']);

        function readWatchListPref(key, allowed, fallback) {
            try {
                const value = window.localStorage?.getItem(key);
                return allowed.has(value) ? value : fallback;
            } catch (_) {
                return fallback;
            }
        }
        function writeWatchListPref(key, value) {
            try {
                window.localStorage?.setItem(key, value);
            } catch (_) {
                // Ignore restricted storage environments.
            }
        }
        function syncWatchListPrefsForList(listId) {
            if (!listId) return;
            watchListSortMode = readWatchListPref(`omniscrobble_wl_sort_${listId}`, WATCH_LIST_VALID_SORTS, 'custom');
            watchListViewMode = readWatchListPref(`omniscrobble_wl_view_${listId}`, WATCH_LIST_VALID_VIEWS, 'list');
            const sortSelect = document.getElementById('wl-sort-select');
            if (sortSelect) sortSelect.value = watchListSortMode;
            syncWatchListToolbarUI();
        }
        function syncWatchListToolbarUI() {
            const sortSelect = document.getElementById('wl-sort-select');
            if (sortSelect) sortSelect.value = watchListSortMode;
            document.querySelectorAll('#card-watch-lists .wl-view-btn').forEach(btn => {
                btn.setAttribute('aria-pressed', String(btn.dataset.view === watchListViewMode));
            });
            document.querySelectorAll('#card-watch-lists [data-wl-media]').forEach(btn => {
                btn.setAttribute('aria-pressed', String(btn.dataset.wlMedia === watchListMediaFilter));
            });
            document.querySelectorAll('#card-watch-lists [data-wl-avail]').forEach(btn => {
                btn.setAttribute('aria-pressed', String(btn.dataset.wlAvail === watchListAvailabilityFilter));
            });
        }
        function setWatchListSort(mode) {
            if (!WATCH_LIST_VALID_SORTS.has(mode)) return;
            watchListSortMode = mode;
            const list = selectedWatchList();
            if (list) writeWatchListPref(`omniscrobble_wl_sort_${list.id}`, mode);
            syncWatchListToolbarUI();
            renderWatchListItems();
        }
        function setWatchListView(mode) {
            if (!WATCH_LIST_VALID_VIEWS.has(mode)) return;
            watchListViewMode = mode;
            const list = selectedWatchList();
            if (list) writeWatchListPref(`omniscrobble_wl_view_${list.id}`, mode);
            syncWatchListToolbarUI();
            renderWatchListItems();
        }
        function setWatchListMediaFilter(filter) {
            watchListMediaFilter = filter || 'all';
            syncWatchListToolbarUI();
            renderWatchListItems();
        }
        function setWatchListAvailabilityFilter(filter) {
            watchListAvailabilityFilter = filter || 'all';
            syncWatchListToolbarUI();
            renderWatchListItems();
        }
        function normalizeSortTitle(title) {
            return String(title || '').trim().replace(/^(?:the|a|an)\s+/i, '').toLowerCase();
        }
        const watchListNameCollator = new Intl.Collator(undefined, {
            sensitivity: 'base',
            numeric: true,
        });
        function compareWatchListNames(a, b) {
            return watchListNameCollator.compare(String(a?.name ?? ''), String(b?.name ?? ''));
        }
        function safePosterUrl(url) {
            if (typeof url !== 'string') return '';
            const trimmed = url.trim();
            return /^https?:\/\//i.test(trimmed) ? trimmed : '';
        }
        function watchListItemKey(item) {
            const mediaType = String(item?.media_type || 'movie').toLowerCase();
            const ids = item?.ids || {};
            for (const provider of ['tmdb', 'tvdb', 'imdb', 'anilist', 'mal']) {
                if (ids[provider]) return `${mediaType}:${provider}:${String(ids[provider]).toLowerCase()}`;
            }
            return `${mediaType}:title:${String(item?.title || '').trim().toLowerCase()}:${item?.year || ''}`;
        }
        function findWatchListItemById(list, itemId) {
            return list?.items?.find(item => String(item.id) === String(itemId)) || null;
        }
        function availabilityBucket(item) {
            const status = String(item?.availability?.status || '').toLowerCase();
            if (status === 'available') return 'available';
            if (status === 'requested') return 'requested';
            return 'missing';
        }
        function getVisibleWatchListItems(list) {
            const filtered = (list?.items || []).filter(item => {
                if (watchListMediaFilter !== 'all' && item.media_type !== watchListMediaFilter) return false;
                if (watchListAvailabilityFilter === 'available' && availabilityBucket(item) !== 'available') return false;
                if (watchListAvailabilityFilter === 'missing' && availabilityBucket(item) === 'available') return false;
                return true;
            });
            const items = [...filtered];
            if (watchListSortMode === 'alpha_asc') {
                items.sort((a, b) => normalizeSortTitle(a.title).localeCompare(normalizeSortTitle(b.title)));
            } else if (watchListSortMode === 'alpha_desc') {
                items.sort((a, b) => normalizeSortTitle(b.title).localeCompare(normalizeSortTitle(a.title)));
            } else if (watchListSortMode === 'added_desc') {
                items.sort((a, b) => String(b.added_at || '').localeCompare(String(a.added_at || '')));
            } else if (watchListSortMode === 'year_desc') {
                items.sort((a, b) => {
                    const ay = Number.isFinite(Number(a.year)) && a.year ? Number(a.year) : -Infinity;
                    const by = Number.isFinite(Number(b.year)) && b.year ? Number(b.year) : -Infinity;
                    return by !== ay ? by - ay : normalizeSortTitle(a.title).localeCompare(normalizeSortTitle(b.title));
                });
            } else {
                items.sort((a, b) => (Number(a.position) || 0) - (Number(b.position) || 0));
            }
            return items;
        }
        function canReorderWatchList(list) {
            return Boolean(
                list && !isDemo && list.can_edit
                && watchListSortMode === 'custom'
                && watchListMediaFilter === 'all'
                && watchListAvailabilityFilter === 'all'
            );
        }
        function updateWatchListStagingBar() {
            const list = selectedWatchList();
            const editable = Boolean(list?.can_edit) && !isDemo;
            const bar = document.getElementById('wl-staging-bar');
            const countEl = document.getElementById('wl-staging-count');
            const commitBtn = document.getElementById('wl-staging-commit');
            const count = watchListStagedItems.size;
            if (bar) bar.hidden = !editable || count === 0;
            if (countEl) countEl.textContent = `${count} item${count === 1 ? '' : 's'} selected`;
            if (commitBtn) {
                commitBtn.textContent = `Add ${count} Item${count === 1 ? '' : 's'}`;
                commitBtn.disabled = !editable || count === 0;
            }
        }
        function clearWatchListStaging() {
            watchListStagedItems.clear();
            updateWatchListStagingBar();
            renderWatchListSearchResults();
        }
        function toggleStageWatchListResult(index) {
            const match = watchListCatalogMatches[index];
            if (!match) return;
            const key = watchListItemKey(match);
            if (watchListStagedItems.has(key)) {
                watchListStagedItems.delete(key);
            } else {
                if (watchListStagedItems.size >= 100) {
                    watchListMessage('You can stage up to 100 items at a time.', true);
                    return;
                }
                watchListStagedItems.set(key, match);
            }
            updateWatchListStagingBar();
            renderWatchListSearchResults();
        }
        async function commitWatchListStaging() {
            const list = selectedWatchList();
            if (!list || isDemo) { watchListMessage('Create or select a list first.', true); return; }
            if (!list.can_edit) { watchListMessage('You have read-only access to this list.', true); return; }
            if (!watchListStagedItems.size) return;
            const tags = (document.getElementById('watch-item-tags')?.value || '').split(',').map(tag => tag.trim()).filter(Boolean);
            const notes = document.getElementById('watch-item-notes')?.value.trim() || null;
            const items = [...watchListStagedItems.values()].map(entry => ({
                title: entry.title,
                media_type: entry.media_type,
                year: entry.year || null,
                ids: entry.ids || {},
                poster_url: entry.poster_url || null,
                tags,
                notes,
            }));
            const commitBtn = document.getElementById('wl-staging-commit');
            if (commitBtn) commitBtn.disabled = true;
            try {
                const result = await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/items/batch`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ items }),
                });
                watchListStagedItems.clear();
                watchListCatalogMatches = [];
                document.getElementById('watch-list-search-results')?.replaceChildren();
                for (const id of ['watch-item-title', 'watch-item-year', 'watch-item-tags', 'watch-item-notes']) {
                    const el = document.getElementById(id);
                    if (el) el.value = '';
                }
                updateWatchListStagingBar();
                await loadWatchLists();
                const parts = [`Added ${result.added} item${result.added === 1 ? '' : 's'}`];
                if (result.skipped_duplicates) parts.push(`${result.skipped_duplicates} duplicate(s) skipped`);
                if (result.errors?.length) parts.push(`Errors: ${result.errors.join('; ')}`);
                if (result.automation_skipped) parts.push('list automation is skipped on batch add');
                watchListMessage(`${parts.join(' · ')}.`, Boolean(result.errors?.length));
            } catch (error) {
                watchListMessage(error.message, true);
            } finally {
                updateWatchListStagingBar();
            }
        }
        function renderWatchListSearchResults() {
            const box = document.getElementById('watch-list-search-results');
            if (!box) return;
            if (!watchListCatalogMatches.length) { box.replaceChildren(); return; }
            box.innerHTML = watchListCatalogMatches.map((match, index) => {
                const key = watchListItemKey(match);
                const selected = watchListStagedItems.has(key);
                const meta = [match.media_type?.toUpperCase(), match.network].filter(Boolean).join(' · ');
                return `<button type="button" class="wl-search-result${selected ? ' is-selected' : ''}" aria-pressed="${selected}" onclick="toggleStageWatchListResult(${index})"><span><strong>${escapeHtml(match.title)}${match.year ? ` (${escapeHtml(match.year)})` : ''}</strong>${meta ? ` <span class="u-color-text-muted u-font-size-11px">· ${escapeHtml(meta)}</span>` : ''}</span><span class="wl-search-result-state">${selected ? '✓ Selected' : (match.in_library ? 'In library · Select' : '+ Select')}</span></button>`;
            }).join('');
        }
        function watchListDialog({title, message, value = '', type = 'text', confirmLabel = 'Continue', danger = false, options = [], fields = []}) {
            return new Promise(resolve => {
                const returnFocus = document.activeElement;
                const modal = document.getElementById('watch-list-modal');
                const heading = document.getElementById('watch-list-dialog-title');
                const description = document.getElementById('watch-list-dialog-message');
                const field = document.getElementById('watch-list-dialog-field');
                const confirm = document.getElementById('watch-list-dialog-confirm');
                const cancel = document.getElementById('watch-list-dialog-cancel');
                heading.textContent = title; description.textContent = message;
                field.replaceChildren();
                const formControls = {};
                if (type === 'form') {
                    field.style.display = 'flex';
                    field.style.flexDirection = 'column';
                    field.style.gap = '10px';
                    fields.forEach(def => {
                        const row = document.createElement('label');
                        row.style.display = 'flex';
                        row.style.flexDirection = def.type === 'checkbox' ? 'row' : 'column';
                        row.style.alignItems = def.type === 'checkbox' ? 'center' : 'stretch';
                        row.style.gap = def.type === 'checkbox' ? '8px' : '4px';
                        row.style.fontSize = '12px';
                        row.style.color = 'var(--text-main)';
                        const labelText = document.createElement('span');
                        labelText.textContent = def.label;
                        const control = document.createElement(def.type === 'select' ? 'select' : 'input');
                        if (def.type === 'checkbox') {
                            control.type = 'checkbox';
                            control.checked = Boolean(def.value);
                            row.append(control, labelText);
                        } else {
                            if (def.type === 'text') {
                                control.type = 'text';
                                if (def.placeholder) control.placeholder = def.placeholder;
                                control.value = def.value ?? '';
                            } else if (def.type === 'select') {
                                (def.options || []).forEach(option => {
                                    const node = document.createElement('option');
                                    node.value = option.value;
                                    node.textContent = option.label;
                                    control.append(node);
                                });
                                control.value = def.value ?? '';
                            }
                            control.className = 'watch-list-dialog-input';
                            control.setAttribute('aria-label', def.label);
                            row.append(labelText, control);
                        }
                        formControls[def.name] = { control, type: def.type };
                        field.append(row);
                    });
                } else {
                    field.style.display = '';
                    field.style.flexDirection = '';
                    field.style.gap = '';
                    if (type === 'text' || type === 'select' || type === 'textarea') {
                        const control = document.createElement(type === 'textarea' ? 'textarea' : type === 'select' ? 'select' : 'input');
                        if (type === 'text') control.type = 'text';
                        control.id = 'watch-list-dialog-input'; control.className = 'watch-list-dialog-input';
                        control.setAttribute('aria-label', title);
                        if (type === 'select') options.forEach(option => { const node = document.createElement('option'); node.value = option.value; node.textContent = option.label; control.append(node); });
                        else control.value = value;
                        field.append(control);
                    }
                }
                confirm.textContent = confirmLabel;
                confirm.classList.toggle('is-danger', danger);
                modal.style.display = 'flex';
                const input = field.querySelector('input, select, textarea');
                (input || confirm).focus();
                const finish = result => {
                    modal.style.display = 'none';
                    confirm.removeEventListener('click', accept); cancel.removeEventListener('click', decline);
                    modal.removeEventListener('click', outside); document.removeEventListener('keydown', keydown);
                    if (returnFocus?.isConnected) returnFocus.focus();
                    resolve(result);
                };
                const accept = () => {
                    if (type === 'form') {
                        const values = {};
                        Object.entries(formControls).forEach(([name, entry]) => {
                            values[name] = entry.type === 'checkbox' ? entry.control.checked : entry.control.value;
                        });
                        finish(values);
                        return;
                    }
                    finish(type === 'confirm' ? true : (input ? input.value : true));
                };
                const decline = () => finish(null);
                const outside = event => { if (event.target === modal) decline(); };
                const keydown = event => { if (event.key === 'Escape') decline(); else if (event.key === 'Enter' && event.target === input && type !== 'textarea' && type !== 'form') { event.preventDefault(); accept(); } };
                confirm.addEventListener('click', accept); cancel.addEventListener('click', decline);
                modal.addEventListener('click', outside); document.addEventListener('keydown', keydown);
            });
        }
        function watchListMessage(message, error = false) {
            const node = document.getElementById('watch-list-message');
            if (node) { node.textContent = message; node.style.color = error ? 'var(--status-error)' : 'var(--text-muted)'; }
        }
        async function watchListRequest(url, options = {}) {
            return apiJson(url, { ...options, errorMessage: 'Watch-list request failed' });
        }
        async function loadWatchLists() {
            if (isDemo) {
                const demoNow = '2026-12-01T20:00:00Z';
                watchLists = [{id:'demo-watch-list', name:'Weekend picks', items:[
                    {id:'demo-movie', title:'Arrival', media_type:'movie', year:2016, ids:{}, position:0, added_at:'2026-12-01T18:00:00Z', availability:{status:'available', checked_at:demoNow}},
                    {id:'demo-tv', title:'The Expanse', media_type:'tv', year:2015, ids:{}, position:1, added_at:'2026-11-28T12:00:00Z', availability:{status:'requested', checked_at:demoNow}},
                    {id:'demo-anime', title:'Frieren: Beyond Journey’s End', media_type:'anime', year:2023, ids:{anilist:154587}, position:2, added_at:'2026-12-01T19:00:00Z', availability:{status:'missing', checked_at:demoNow}}
                ]}];
                watchListCowatchShows = ['Frieren: Beyond Journey’s End'];
                watchListCowatchAvailable = true;
                watchListsCanTransfer = false;
                watchListsCanRequest = false;
                watchListAutomationOptions = ['manual'];
                watchListGlobalDefaults = { auto_remove_on_finish: false, auto_remove_on_arr_delete: false };
                watchListArrSources = { sonarr: false, radarr: false };
                document.querySelectorAll('#card-watch-lists button, #card-watch-lists input, #card-watch-lists select').forEach(control => {
                    const isReadOnlyTool = control.id === 'wl-sort-select'
                        || control.classList.contains('wl-view-btn')
                        || control.classList.contains('wl-chip');
                    control.disabled = !isReadOnlyTool;
                });
                document.getElementById('watch-list-select').innerHTML = '<option value="demo-watch-list">Weekend picks</option>';
                syncWatchListPrefsForList('demo-watch-list');
                renderWatchListItems();
                watchListMessage('Sample data shown in demo mode.');
                return;
            }
            try {
                const [data, shows] = await Promise.all([
                    watchListRequest('/api/watch-lists'),
                    isAdmin ? watchListRequest('/api/cowatch') : Promise.resolve({status:{shows:[]}})
                ]);
                watchLists = Array.isArray(data?.lists) ? [...data.lists].sort(compareWatchListNames) : [];
                watchListsCanTransfer = Boolean(data.can_transfer);
                watchListsCanRequest = Boolean(data.can_request);
                watchListAutomationOptions = data.automation_options || ['manual'];
                watchListGlobalDefaults = data.global_defaults || { auto_remove_on_finish: false, auto_remove_on_arr_delete: false };
                watchListArrSources = data.arr_import_sources || { sonarr: false, radarr: false };
                watchListRequestService = data.request_service_name || 'Overseerr';
                watchListCowatchShows = shows.status?.shows || [];
                watchListCowatchAvailable = Boolean(data.cowatch_available);
                const select = document.getElementById('watch-list-select');
                const previous = select.value;
                select.innerHTML = watchLists.map(list => `<option value="${escapeHtml(list.id)}">${escapeHtml(list.name)}</option>`).join('');
                if (watchLists.some(list => list.id === previous)) select.value = previous;
                const transferActions = document.getElementById('watch-list-transfer-actions');
                if (transferActions) transferActions.hidden = !watchListsCanTransfer;
                syncWatchListPrefsForList(select.value);
                renderWatchListItems();
                watchListMessage(watchLists.length ? `${watchLists.length} shared or personal list${watchLists.length === 1 ? '' : 's'} available.` : 'Create a list to get started.');
            } catch (error) { watchListMessage(error.message, true); }
        }
        function selectedWatchList() { return watchLists.find(list => list.id === document.getElementById('watch-list-select')?.value); }
        function updateWatchListControls() {
            const list = selectedWatchList();
            const editable = Boolean(list?.can_edit) && !isDemo;
            const manageable = Boolean(list?.can_manage) && !isDemo;
            for (const id of ['watch-list-rename', 'watch-list-delete', 'watch-list-share', 'watch-list-automation']) {
                const button = document.getElementById(id);
                if (button) button.disabled = !manageable;
            }
            const refreshButton = document.getElementById('watch-list-refresh-availability');
            if (refreshButton) refreshButton.disabled = !list || isDemo;
            const automationButton = document.getElementById('watch-list-automation');
            if (automationButton) {
                const actionLabel = {manual:'Manual',request:'Request',acquire:'Acquire'}[list?.auto_action || 'manual'];
                const extras = [];
                if (list?.auto_add_from_arr && list.auto_add_from_arr !== 'none') extras.push(`+Arr:${list.auto_add_from_arr}`);
                automationButton.textContent = `Automation: ${actionLabel}${extras.length ? ` (${extras.join(', ')})` : ''}`;
            }
            for (const id of ['watch-item-title', 'watch-item-type', 'watch-item-year', 'watch-item-tags', 'watch-item-notes']) {
                const field = document.getElementById(id);
                if (field) field.disabled = !editable;
            }
            document.querySelectorAll('#card-watch-lists [data-watch-list-edit]').forEach(button => {
                if (button.dataset.watchListEdit === 'order') {
                    button.disabled = !canReorderWatchList(list) || button.dataset.wlBoundary === 'true';
                    return;
                }
                button.disabled = !editable;
            });
            document.querySelectorAll('#card-watch-lists [data-watch-list-admin-action]').forEach(button => {
                if (button.dataset.wlAction === 'cowatch') {
                    button.disabled = !isAdmin || isDemo || !watchListCowatchAvailable;
                    return;
                }
                button.disabled = !isAdmin || isDemo;
            });
            const stagingBar = document.getElementById('wl-staging-bar');
            const stagingCommit = document.getElementById('wl-staging-commit');
            if (stagingCommit) stagingCommit.disabled = !editable || watchListStagedItems.size === 0;
            if (stagingBar) stagingBar.hidden = !editable || watchListStagedItems.size === 0;
            const importArrButton = document.getElementById('watch-list-import-arr');
            if (importArrButton) {
                importArrButton.disabled = !isAdmin || isDemo || !list || !(watchListArrSources.sonarr || watchListArrSources.radarr);
            }
            for (const id of ['watch-list-add-item', 'watch-list-search-catalog', 'watch-list-search-anime']) {
                const button = document.getElementById(id);
                if (button) button.disabled = !editable;
            }
        }
        async function createWatchList() {
            const name = await watchListDialog({title:'Create a watch list', message:'Choose a name for this list.', confirmLabel:'Create list'});
            if (!name?.trim()) return;
            try { await watchListRequest('/api/watch-lists', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name})}); await loadWatchLists(); }
            catch (error) { watchListMessage(error.message, true); }
        }
        async function shareWatchList() {
            const list = selectedWatchList(); if (!list?.can_manage) return;
            const current = Object.entries(list.members || {}).map(([username, role]) => `${username}=${role}`).join('\n');
            const value = await watchListDialog({title:'Share watch list', message:'Enter one dashboard member per line as username=editor or username=viewer. Clear the field to remove all shared access.', value:current, type:'textarea', confirmLabel:'Save access'});
            if (value === null) return;
            const members = {};
            for (const rawLine of value.split('\n').map(line => line.trim()).filter(Boolean)) {
                const [username, role, ...extra] = rawLine.split('=').map(part => part.trim());
                if (!username || !['editor', 'viewer'].includes(role) || extra.length) { watchListMessage('Use one username=editor or username=viewer entry per line.', true); return; }
                members[username] = role;
            }
            try {
                await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/access`, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({members})});
                await loadWatchLists(); watchListMessage('Shared list access updated.');
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function configureWatchListAutomation() {
            const list = selectedWatchList(); if (!list?.can_manage || isDemo) return;
            const labels = {manual:'Manual — no automatic action', request:'Request through Overseerr/Jellyseerr', acquire:'Add to Sonarr/Radarr and search'};
            const finishDefaultLabel = watchListGlobalDefaults.auto_remove_on_finish ? 'On' : 'Off';
            const deleteDefaultLabel = watchListGlobalDefaults.auto_remove_on_arr_delete ? 'On' : 'Off';
            const currentAction = list.auto_action || 'manual';
            const availableActionValues = [...watchListAutomationOptions];
            if (!availableActionValues.includes(currentAction)) {
                availableActionValues.push(currentAction);
            }
            const actionOptions = availableActionValues.map(value => ({
                value,
                label: watchListAutomationOptions.includes(value)
                    ? labels[value]
                    : `${labels[value] || value} (integration currently disabled)`,
            }));
            const values = await watchListDialog({
                title:'Watch list automation',
                message:'Configure what happens when items are added, finished, or added/deleted in Sonarr and Radarr. Per-list remove settings override the global defaults in Settings Hub.',
                type:'form',
                confirmLabel:'Save automation',
                fields:[
                    {name:'action', label:'On item added manually', type:'select', value:currentAction, options:actionOptions},
                    {name:'auto_remove_on_finish', label:'Auto-remove finished movies & ended shows', type:'select', value:list.auto_remove_on_finish || 'inherit', options:[{value:'inherit', label:`Use global default (${finishDefaultLabel})`},{value:'on', label:'Always on'},{value:'off', label:'Always off'}]},
                    {name:'auto_remove_on_arr_delete', label:'Auto-remove when deleted in Sonarr/Radarr', type:'select', value:list.auto_remove_on_arr_delete || 'inherit', options:[{value:'inherit', label:`Use global default (${deleteDefaultLabel})`},{value:'on', label:'Always on'},{value:'off', label:'Always off'}]},
                    {name:'auto_add_from_arr', label:'Auto-add new items from Sonarr/Radarr webhooks', type:'select', value:list.auto_add_from_arr || 'none', options:[{value:'none', label:'None (disabled)'},{value:'sonarr', label:'Sonarr only (SeriesAdd)'},{value:'radarr', label:'Radarr only (MovieAdded)'},{value:'both', label:'Both Sonarr & Radarr'}]},
                ],
            });
            if (!values) return;
            const payload = {
                auto_remove_on_finish: values.auto_remove_on_finish,
                auto_remove_on_arr_delete: values.auto_remove_on_arr_delete,
                auto_add_from_arr: values.auto_add_from_arr,
            };
            if (values.action && values.action !== currentAction) {
                payload.action = values.action;
            }
            try {
                await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/automation`, {method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
                await loadWatchLists(); watchListMessage('Watch list automation settings updated.');
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function importWatchListFromArr() {
            const list = selectedWatchList(); if (!list || !isAdmin || isDemo) return;
            const sourceOptions = [];
            if (watchListArrSources.sonarr && watchListArrSources.radarr) sourceOptions.push({value:'both', label:'Both Sonarr & Radarr'});
            if (watchListArrSources.sonarr) sourceOptions.push({value:'sonarr', label:'Sonarr (TV & Anime)'});
            if (watchListArrSources.radarr) sourceOptions.push({value:'radarr', label:'Radarr (Movies)'});
            if (!sourceOptions.length) { watchListMessage('Configure Sonarr or Radarr first.', true); return; }
            const values = await watchListDialog({
                title:'Import from Sonarr / Radarr',
                message:`Import existing library items into “${list.name}”. Duplicates are skipped automatically and per-list add automation is bypassed.`,
                type:'form',
                confirmLabel:'Import items',
                fields:[
                    {name:'source', label:'Source service', type:'select', value:sourceOptions[0].value, options:sourceOptions},
                    {name:'tag', label:'Filter by tag label (optional)', type:'text', value:'', placeholder:'e.g. watchlist'},
                    {name:'skip_watched', label:'Skip movies & ended shows already fully watched on Trakt', type:'checkbox', value:true},
                ],
            });
            if (!values) return;
            const button = document.getElementById('watch-list-import-arr');
            if (button) { button.disabled = true; button.textContent = 'Importing…'; }
            try {
                const payload = {source:values.source, tag:values.tag.trim() || null, skip_watched:Boolean(values.skip_watched)};
                const result = await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/import-arr`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
                await loadWatchLists();
                const parts = [`Added ${result.added_count}`];
                if (result.skipped_duplicates) parts.push(`${result.skipped_duplicates} duplicate(s) skipped`);
                if (result.skipped_watched) parts.push(`${result.skipped_watched} watched skipped`);
                if (result.skipped_tag) parts.push(`${result.skipped_tag} filtered by tag`);
                if (result.errors?.length) parts.push(`Note: ${result.errors.join('; ')}`);
                if (result.status === 'error') {
                    watchListMessage(`*Arr import failed: ${parts.join(' · ')}.`, true);
                } else if (result.status === 'partial') {
                    watchListMessage(`*Arr import partially completed: ${parts.join(' · ')}.`, true);
                } else {
                    watchListMessage(`*Arr import complete: ${parts.join(' · ')}.`, false);
                }
            } catch (error) { watchListMessage(error.message, true); }
            finally { if (button) { button.textContent = 'Import from *Arr'; updateWatchListControls(); } }
        }
        async function refreshWatchListAvailability() {
            const list = selectedWatchList(); if (!list || isDemo) return;
            const button = document.getElementById('watch-list-refresh-availability');
            if (button) { button.disabled = true; button.textContent = 'Checking…'; }
            try {
                const result = await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/availability`, {method:'POST'});
                await loadWatchLists();
                watchListMessage(`Availability refreshed for ${result.checked_count} item${result.checked_count === 1 ? '' : 's'} at ${new Date(result.checked_at).toLocaleString()}.`);
            } catch (error) { watchListMessage(error.message, true); }
            finally { if (button) { button.disabled = false; button.textContent = 'Refresh availability'; updateWatchListControls(); } }
        }
        async function renameWatchList() {
            const list = selectedWatchList(); if (!list) return;
            const name = await watchListDialog({title:'Rename watch list', message:'Enter a new name for this list.', value:list.name, confirmLabel:'Save name'}); if (!name?.trim()) return;
            try { await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name})}); await loadWatchLists(); }
            catch (error) { watchListMessage(error.message, true); }
        }
        async function deleteWatchList() {
            const list = selectedWatchList(); if (!list || !await watchListDialog({title:'Delete watch list?', message:`“${list.name}” and all ${list.items.length} ${list.items.length === 1 ? 'item' : 'items'} in it will be deleted.`, type:'confirm', confirmLabel:'Delete list', danger:true})) return;
            try { await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}`, {method:'DELETE'}); await loadWatchLists(); }
            catch (error) { watchListMessage(error.message, true); }
        }
        async function addWatchListItem(item = null) {
            const list = selectedWatchList(); if (!list) { watchListMessage('Create or select a list first.', true); return; }
            const title = item?.title || document.getElementById('watch-item-title').value.trim();
            const type = item?.media_type || document.getElementById('watch-item-type').value;
            const yearValue = item?.year || document.getElementById('watch-item-year').value;
            if (!title) { watchListMessage('Enter a title first.', true); return; }
            const tags = (document.getElementById('watch-item-tags').value || '').split(',').map(tag => tag.trim()).filter(Boolean);
            const notes = document.getElementById('watch-item-notes').value.trim();
            const payload = item ? {...item, tags, notes} : {title, media_type:type, year:yearValue ? Number(yearValue) : null, tags, notes};
            try {
                const added = await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/items`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
                for (const id of ['watch-item-title', 'watch-item-year', 'watch-item-tags', 'watch-item-notes']) document.getElementById(id).value = '';
                await loadWatchLists();
                const automation = added.automation;
                watchListMessage(automation ? `Added ${title}. ${automation.status}: ${automation.reason}.` : `Added ${title}.`, automation?.status === 'failed');
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function searchAnimeForWatchList() {
            const title = document.getElementById('watch-item-title').value.trim();
            const box = document.getElementById('watch-list-search-results');
            if (!title) { watchListMessage('Enter an anime title to search.', true); return; }
            const year = document.getElementById('watch-item-year').value;
            if (box) box.textContent = 'Searching AniList…';
            try {
                const data = await watchListRequest(`/api/watch-lists/anime-search?title=${encodeURIComponent(title)}${year ? `&year=${encodeURIComponent(year)}` : ''}`);
                if (!data.match) {
                    watchListCatalogMatches = [];
                    if (box) box.textContent = 'AniList did not find a match. You can add the title manually.';
                    return;
                }
                watchListCatalogMatches = [{
                    title: data.match.title,
                    media_type: 'anime',
                    year: data.match.year || null,
                    ids: data.match.ids || {},
                    poster_url: data.match.poster_url || null,
                    in_library: false,
                }];
                renderWatchListSearchResults();
                watchListMessage('Click a result to select it for batch add.');
            } catch (error) {
                if (box) box.textContent = `${error.message}. You can still add the title manually.`;
                watchListMessage(error.message, true);
            }
        }
        async function searchWatchListCatalog() {
            const title = document.getElementById('watch-item-title').value.trim();
            const mediaType = document.getElementById('watch-item-type').value;
            const box = document.getElementById('watch-list-search-results');
            if (!title) { watchListMessage('Enter a title to search.', true); return; }
            if (mediaType === 'anime') { watchListMessage('Use the AniList search for anime, or add the title manually.'); return; }
            box.textContent = 'Searching the configured catalog…';
            try {
                const kind = mediaType === 'movie' ? 'movie' : 'series';
                const response = await watchListRequest(`/api/arr/lookup?type=${kind}&term=${encodeURIComponent(title)}`);
                watchListCatalogMatches = (response.results || []).map(match => {
                    const payload = match.payload || {};
                    const ids = {};
                    if (payload.tmdbId) ids.tmdb = payload.tmdbId;
                    if (payload.tvdbId) ids.tvdb = payload.tvdbId;
                    if (payload.imdbId) ids.imdb = payload.imdbId;
                    return {
                        title: match.title,
                        media_type: mediaType,
                        year: match.year || null,
                        ids,
                        poster_url: match.poster_url || null,
                        network: match.network || '',
                        in_library: Boolean(match.in_library),
                    };
                });
                if (!watchListCatalogMatches.length) { box.textContent = 'No catalog matches found. You can still add the title manually.'; return; }
                renderWatchListSearchResults();
                watchListMessage('Select one or more results to batch add.');
            } catch (error) { box.textContent = `${error.message}. You can still add the title manually.`; }
        }
        async function addWatchListCatalogMatch(index) {
            toggleStageWatchListResult(index);
        }
        function attachWatchListInteractions(box) {
            if (!box || box.dataset.wlListenersAttached === 'true') return;
            box.dataset.wlListenersAttached = 'true';
            const resolveElement = event => (event.target instanceof Element ? event.target : event.target?.parentElement);
            box.addEventListener('click', event => {
                const actionBtn = resolveElement(event)?.closest('[data-wl-action]');
                if (!actionBtn) return;
                const itemId = actionBtn.dataset.wlItemId;
                const action = actionBtn.dataset.wlAction;
                if (!itemId || !action) return;
                if (action === 'move-up') moveWatchListItem(itemId, -1);
                else if (action === 'move-down') moveWatchListItem(itemId, 1);
                else if (action === 'edit') editWatchListItem(itemId);
                else if (action === 'arr') sendWatchItemToArr(itemId);
                else if (action === 'request') requestWatchListItem(itemId);
                else if (action === 'cowatch') toggleWatchItemCowatch(itemId);
                else if (action === 'remove') removeWatchListItem(itemId);
            });
            box.addEventListener('dragstart', event => {
                const card = resolveElement(event)?.closest('[data-wl-draggable="true"]');
                if (!card) return;
                watchListDraggedId = card.dataset.wlItemId || null;
                card.classList.add('wl-dragging');
                if (event.dataTransfer) {
                    event.dataTransfer.effectAllowed = 'move';
                    event.dataTransfer.setData('text/plain', watchListDraggedId || '');
                }
            });
            box.addEventListener('dragend', () => {
                watchListDraggedId = null;
                box.querySelectorAll('.wl-dragging, .wl-drag-over').forEach(el => {
                    el.classList.remove('wl-dragging', 'wl-drag-over');
                });
            });
            box.addEventListener('dragover', event => {
                if (!watchListDraggedId) return;
                const card = resolveElement(event)?.closest('[data-wl-draggable="true"]');
                if (!card || card.dataset.wlItemId === watchListDraggedId) return;
                event.preventDefault();
                if (event.dataTransfer) event.dataTransfer.dropEffect = 'move';
                box.querySelectorAll('.wl-drag-over').forEach(el => {
                    if (el !== card) el.classList.remove('wl-drag-over');
                });
                card.classList.add('wl-drag-over');
            });
            box.addEventListener('dragleave', event => {
                const card = resolveElement(event)?.closest('[data-wl-draggable="true"]');
                if (card && !card.contains(event.relatedTarget)) card.classList.remove('wl-drag-over');
            });
            box.addEventListener('drop', async event => {
                if (!watchListDraggedId) return;
                const card = resolveElement(event)?.closest('[data-wl-draggable="true"]');
                const targetId = card?.dataset.wlItemId;
                const sourceId = watchListDraggedId;
                box.querySelectorAll('.wl-dragging, .wl-drag-over').forEach(el => {
                    el.classList.remove('wl-dragging', 'wl-drag-over');
                });
                watchListDraggedId = null;
                if (!targetId || sourceId === targetId) return;
                event.preventDefault();
                await reorderWatchListByDrag(sourceId, targetId);
            });
        }
        async function reorderWatchListByDrag(sourceId, targetId) {
            const list = selectedWatchList();
            if (!canReorderWatchList(list)) return;
            const ordered = [...list.items].sort((a, b) => (Number(a.position) || 0) - (Number(b.position) || 0));
            const ids = ordered.map(item => String(item.id));
            const fromIdx = ids.indexOf(String(sourceId));
            const toIdx = ids.indexOf(String(targetId));
            if (fromIdx === -1 || toIdx === -1 || fromIdx === toIdx) return;
            const [moved] = ids.splice(fromIdx, 1);
            ids.splice(toIdx, 0, moved);
            try {
                await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/items/order`, {
                    method: 'PATCH',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ item_ids: ids }),
                });
                await loadWatchLists();
            } catch (error) {
                watchListMessage(error.message, true);
            }
        }
        function renderWatchListItems() {
            const list = selectedWatchList();
            const box = document.getElementById('watch-list-items'); if (!box) return;
            syncWatchListToolbarUI();
            if (!list) {
                activeWatchListId = null;
                watchListStagedItems.clear();
                watchListCatalogMatches = [];
                document.getElementById('watch-list-search-results')?.replaceChildren();
                updateWatchListStagingBar();
                updateWatchListControls();
                box.className = 'u-display-flex u-flex-direction-column u-gap-8px u-margin-top-12px';
                box.innerHTML = '<p class="u-color-text-muted">No watch lists yet. Select New list to create one.</p>';
                return;
            }
            if (list.id !== activeWatchListId) {
                activeWatchListId = list.id;
                watchListStagedItems.clear();
                watchListCatalogMatches = [];
                document.getElementById('watch-list-search-results')?.replaceChildren();
                syncWatchListPrefsForList(list.id);
                updateWatchListStagingBar();
            }
            attachWatchListInteractions(box);
            updateWatchListControls();
            const hint = document.getElementById('wl-reorder-hint');
            const reorderAllowed = canReorderWatchList(list);
            if (hint) {
                const blockedByMode = list.items.length > 1 && (watchListSortMode !== 'custom' || watchListMediaFilter !== 'all' || watchListAvailabilityFilter !== 'all');
                hint.hidden = !blockedByMode || isDemo || !list.can_edit;
                hint.textContent = blockedByMode ? 'Switch to Custom Order and clear filters to drag & drop reorder.' : '';
            }
            if (!list.items.length) {
                box.className = 'u-display-flex u-flex-direction-column u-gap-8px u-margin-top-12px';
                box.innerHTML = `<div class="watch-list-empty"><p class="u-color-text-muted">This list is empty.</p>${list.can_edit ? '<button type="button" class="btn-sm" onclick="document.getElementById(\'watch-item-title\').focus()">Add your first movie, show, or anime</button>' : ''}</div>`;
                return;
            }
            const visibleItems = getVisibleWatchListItems(list);
            if (!visibleItems.length) {
                box.className = 'u-display-flex u-flex-direction-column u-gap-8px u-margin-top-12px';
                box.innerHTML = '<div class="watch-list-empty"><p class="u-color-text-muted">No items match the current filters.</p><button type="button" class="btn-sm" onclick="setWatchListMediaFilter(\'all\'); setWatchListAvailabilityFilter(\'all\');">Clear filters</button></div>';
                return;
            }
            const readOnly = isDemo || !list.can_edit ? 'disabled' : '';
            const reorderDisabled = !reorderAllowed ? 'disabled' : '';
            if (watchListViewMode === 'grid') {
                box.className = 'wl-items-grid u-margin-top-12px';
                box.innerHTML = visibleItems.map(item => {
                    const idAttr = escapeHtml(String(item.id));
                    const year = item.year ? ` (${item.year})` : '';
                    const poster = safePosterUrl(item.poster_url);
                    const bucket = availabilityBucket(item);
                    const availTitle = item.availability ? `${item.availability.status.replaceAll('_', ' ')}` : 'Not checked yet';
                    const typeBadge = item.media_type === 'tv' ? 'TV' : item.media_type.toUpperCase();
                    const dragAttrs = reorderAllowed ? `draggable="true" data-wl-draggable="true"` : '';
                    const posterContent = poster
                        ? `<img src="${escapeHtml(poster)}" alt="${escapeHtml(item.title)} poster" loading="lazy">`
                        : `<div class="wl-poster-fallback" aria-hidden="true"><span>${escapeHtml(String(item.title || '?').slice(0, 1).toUpperCase())}</span></div>`;
                    return `<article class="wl-poster-card" data-wl-item-id="${idAttr}" ${dragAttrs}>
                        <div class="wl-poster-frame">
                            ${posterContent}
                            <span class="wl-badge-type">${escapeHtml(typeBadge)}</span>
                            <span class="wl-availability-dot is-${bucket}" title="Availability: ${escapeHtml(availTitle)}" aria-label="Availability: ${escapeHtml(availTitle)}"></span>
                            <div class="wl-card-overlay">
                                ${reorderAllowed ? `<span class="wl-drag-handle" title="Drag to reorder" aria-hidden="true">⋮⋮</span>` : ''}
                                <div class="wl-card-overlay-actions">
                                    ${watchListsCanRequest && item.ids?.tmdb ? `<button type="button" data-watch-list-admin-action class="btn-sm" data-wl-action="request" data-wl-item-id="${idAttr}" ${isAdmin && !isDemo ? '' : 'disabled'}>Request</button>` : ''}
                                    <button type="button" data-watch-list-edit="metadata" class="btn-sm" data-wl-action="edit" data-wl-item-id="${idAttr}" ${readOnly}>Edit</button>
                                    <button type="button" data-watch-list-edit="remove" class="btn-sm" data-wl-action="remove" data-wl-item-id="${idAttr}" aria-label="Remove ${escapeHtml(item.title)}" ${readOnly}>Remove</button>
                                </div>
                            </div>
                        </div>
                        <div class="wl-poster-caption" title="${escapeHtml(item.title)}${escapeHtml(year)}">${escapeHtml(item.title)}${escapeHtml(year)}</div>
                    </article>`;
                }).join('');
                return;
            }
            box.className = 'u-display-flex u-flex-direction-column u-gap-8px u-margin-top-12px';
            box.innerHTML = visibleItems.map((item, idx) => {
                const idAttr = escapeHtml(String(item.id));
                const year = item.year ? ` (${item.year})` : '';
                const availability = item.availability;
                const availabilityLabel = availability ? `${availability.status.replaceAll('_', ' ')} · checked ${new Date(availability.checked_at).toLocaleString()}` : 'not checked yet';
                const serviceAvailability = availability?.services ? Object.entries(availability.services).map(([service, state]) => `${service}: ${String(state).replaceAll('_', ' ')}`).join(' · ') : '';
                const metadata = [...(item.tags || []).map(tag => `<span class="watch-list-tag">${escapeHtml(tag)}</span>`), item.notes ? `<div class="u-color-text-muted u-font-size-11px">Note: ${escapeHtml(item.notes)}</div>` : ''].join('');
                const autoResult = item.automation ? `<div class="u-color-text-muted u-font-size-11px">On add: ${escapeHtml(item.automation.status)} · ${new Date(item.automation.checked_at).toLocaleString()} · ${escapeHtml(item.automation.reason)}</div>` : '';
                const cw = item.media_type !== 'movie' && watchListCowatchShows.some(show => show.toLowerCase() === item.title.toLowerCase());
                const arrType = item.media_type === 'movie' ? 'movie' : 'series';
                const dragAttrs = reorderAllowed ? `draggable="true" data-wl-draggable="true"` : '';
                return `<article class="wl-list-row u-display-flex u-justify-content-space-between u-align-items-center u-flex-wrap-wrap u-gap-8px u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-10px-12px" data-wl-item-id="${idAttr}" ${dragAttrs}>
                    <div class="u-display-flex u-align-items-center u-gap-8px">
                        ${reorderAllowed ? `<span class="wl-drag-handle" title="Drag to reorder" aria-hidden="true">⋮⋮</span>` : ''}
                        <div><strong>${escapeHtml(item.title)}${escapeHtml(year)}</strong><div class="u-color-text-muted u-font-size-11px">${escapeHtml(item.media_type.toUpperCase())}${item.ids?.anilist ? ` · AniList #${escapeHtml(item.ids.anilist)}` : ''}</div>${metadata ? `<div class="u-display-flex u-flex-wrap-wrap u-gap-6px u-margin-top-4px">${metadata}</div>` : ''}<div class="u-color-text-muted u-font-size-11px">Availability: ${escapeHtml(availabilityLabel)}${serviceAvailability ? ` · ${escapeHtml(serviceAvailability)}` : ''}</div>${autoResult}</div>
                    </div>
                    <div class="u-display-flex u-flex-wrap-wrap u-gap-6px">
                        <button type="button" data-watch-list-edit="order" data-wl-boundary="${idx === 0 ? 'true' : 'false'}" data-wl-action="move-up" data-wl-item-id="${idAttr}" class="btn-sm" aria-label="Move ${escapeHtml(item.title)} up" ${reorderDisabled || (idx === 0 ? 'disabled' : '')}>↑</button><button type="button" data-watch-list-edit="order" data-wl-boundary="${idx === visibleItems.length - 1 ? 'true' : 'false'}" data-wl-action="move-down" data-wl-item-id="${idAttr}" class="btn-sm" aria-label="Move ${escapeHtml(item.title)} down" ${reorderDisabled || (idx === visibleItems.length - 1 ? 'disabled' : '')}>↓</button>
                        <button type="button" data-watch-list-edit="metadata" data-wl-action="edit" data-wl-item-id="${idAttr}" class="btn-sm" ${readOnly}>Tags / note</button>
                        <button type="button" data-watch-list-admin-action data-wl-action="arr" data-wl-item-id="${idAttr}" class="btn-sm" ${isAdmin && !isDemo ? '' : 'disabled'}>Add to ${arrType === 'movie' ? 'Radarr' : 'Sonarr'}</button>
                        ${watchListsCanRequest && item.ids?.tmdb ? `<button type="button" data-watch-list-admin-action data-wl-action="request" data-wl-item-id="${idAttr}" class="btn-sm">Request on ${escapeHtml(watchListRequestService)}</button>` : ''}
                        ${item.media_type !== 'movie' ? `<button type="button" data-watch-list-admin-action data-wl-action="cowatch" data-wl-item-id="${idAttr}" class="btn-sm" ${isAdmin && !isDemo && watchListCowatchAvailable ? '' : 'disabled title="Admin access and a Co-Watch partner account are required"'}>${cw ? 'Remove Co-Watch' : 'Add Co-Watch'}</button>` : ''}
                        <button type="button" data-watch-list-edit="remove" data-wl-action="remove" data-wl-item-id="${idAttr}" class="btn-sm" aria-label="Remove ${escapeHtml(item.title)}" ${readOnly}>Remove</button>
                    </div></article>`;
            }).join('');
        }
        async function removeWatchListItem(itemId) {
            const list = selectedWatchList(), item = findWatchListItemById(list, itemId); if (!item) return;
            try { await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/items/${encodeURIComponent(item.id)}`, {method:'DELETE'}); await loadWatchLists(); }
            catch (error) { watchListMessage(error.message, true); }
        }
        async function moveWatchListItem(itemId, delta) {
            const list = selectedWatchList(); if (!list || !canReorderWatchList(list)) return;
            const ordered = [...list.items].sort((a, b) => (Number(a.position) || 0) - (Number(b.position) || 0));
            const ids = ordered.map(item => String(item.id));
            const index = ids.indexOf(String(itemId));
            const target = index + delta;
            if (index === -1 || target < 0 || target >= ids.length) return;
            [ids[index], ids[target]] = [ids[target], ids[index]];
            try { await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/items/order`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({item_ids:ids})}); await loadWatchLists(); }
            catch (error) { watchListMessage(error.message, true); }
        }
        function sendWatchItemToArr(itemId) {
            const item = findWatchListItemById(selectedWatchList(), itemId); if (!item) return;
            openAddArrModal(item.media_type === 'movie' ? 'movie' : 'series', item.title);
        }
        async function editWatchListItem(itemId) {
            const list = selectedWatchList(), item = findWatchListItemById(list, itemId); if (!item || !list.can_edit) return;
            const tagsText = await watchListDialog({title:'Edit item tags', message:'Enter up to 20 comma-separated tags.', value:(item.tags || []).join(', '), confirmLabel:'Continue'});
            if (tagsText === null) return;
            const notes = await watchListDialog({title:'Edit item note', message:'Add an optional note (up to 1,000 characters).', value:item.notes || '', type:'textarea', confirmLabel:'Save item'});
            if (notes === null) return;
            const tags = tagsText.split(',').map(tag => tag.trim()).filter(Boolean);
            try {
                await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/items/${encodeURIComponent(item.id)}`, {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({tags, notes})});
                await loadWatchLists(); watchListMessage(`Updated ${item.title}.`);
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function requestWatchListItem(itemId) {
            const list = selectedWatchList(), item = findWatchListItemById(list, itemId); if (!item || !watchListsCanRequest || !item.ids?.tmdb) return;
            const accepted = await watchListDialog({title:'Submit media request?', message:`Send “${item.title}${item.year ? ` (${item.year})` : ''}” to ${watchListRequestService}? The service may approve it automatically or place it in its approval queue.`, type:'confirm', confirmLabel:'Submit request'});
            if (!accepted) return;
            try {
                const result = await watchListRequest(`/api/watch-lists/${encodeURIComponent(list.id)}/items/${encodeURIComponent(item.id)}/request`, {method:'POST'});
                watchListMessage(result.status === 'skipped' ? result.reason : `Request submitted to ${result.service}.`);
                await refreshWatchListAvailability();
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function toggleWatchItemCowatch(itemId) {
            const item = findWatchListItemById(selectedWatchList(), itemId); if (!item) return;
            const enrolled = watchListCowatchShows.some(show => show.toLowerCase() === item.title.toLowerCase());
            try {
                const url = `/api/cowatch/shows${enrolled ? `?show=${encodeURIComponent(item.title)}` : ''}`;
                const data = await watchListRequest(url, enrolled ? {method:'DELETE'} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({show:item.title})});
                watchListCowatchShows = data.shows || []; renderWatchListItems();
                watchListMessage(enrolled ? 'Removed from Co-Watch.' : 'Added to Co-Watch.');
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function exportWatchLists(format) {
            try {
                const response = await apiFetch(`/api/watch-lists/export?format=${format}`); if (!response.ok) throw new Error('Export failed');
                const blob = await response.blob(), link = document.createElement('a'); link.href = URL.createObjectURL(blob); link.download = `watch-lists.${format}`; link.click(); URL.revokeObjectURL(link.href);
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function copyWatchLists() {
            try { const response = await apiFetch('/api/watch-lists/export?format=txt'); if (!response.ok) throw new Error('Export failed'); await navigator.clipboard.writeText(await response.text()); watchListMessage('Watch lists copied to clipboard.'); }
            catch (error) { watchListMessage(`Clipboard access failed: ${error.message}`, true); }
        }
        async function importWatchListData(data) {
            try {
                const preview = await watchListRequest('/api/watch-lists/import/preview', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({data})});
                const summary = `${preview.list_count} list(s), ${preview.item_count} unique item(s), ${preview.duplicates_skipped} duplicate(s) skipped.`;
                const choice = await watchListDialog({title:'Import watch lists', message:`Preview: ${summary} Choose how to apply the import.`, type:'select', options:[{value:'merge',label:'Merge with saved lists'},{value:'replace',label:'Replace all saved lists'}], confirmLabel:'Continue'});
                if (!choice) return;
                const replace = choice === 'replace';
                if (replace && !await watchListDialog({title:'Replace all watch lists?', message:'Every saved list will be replaced with the imported data. This cannot be undone.', type:'confirm', confirmLabel:'Replace lists', danger:true})) return;
                const result = await watchListRequest('/api/watch-lists/import', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({data, replace})});
                await loadWatchLists(); watchListMessage(`Import complete: ${summary} ${result.duplicates_skipped} existing duplicate(s) skipped.`);
            } catch (error) { watchListMessage(error.message, true); }
        }
        async function readWatchListImport(input) {
            const file = input.files?.[0]; if (!file) return;
            if (file.size > 2_000_000) { watchListMessage('Import is too large (2 MB maximum).', true); input.value = ''; return; }
            await importWatchListData(await file.text()); input.value = '';
        }
        async function openWatchListPaste() {
            const text = await watchListDialog({title:'Paste watch-list data', message:'Paste JSON or exported watch-list text below.', type:'textarea', confirmLabel:'Preview import'});
            if (text?.trim()) await importWatchListData(text);
        }
        document.addEventListener('DOMContentLoaded', loadWatchLists);
});

// ---- automation_rules.js ----
__registerModule('./automation_rules.js', (__exports, __require, __export) => {
    __export(__exports, { addAutomationRuleDraft: () => addAutomationRuleDraft, evaluateAutomationSample: () => evaluateAutomationSample, loadAutomationReviewQueue: () => loadAutomationReviewQueue, loadAutomationRules: () => loadAutomationRules, saveAutomationRules: () => saveAutomationRules });
    const { fetchEvents } = __require('./activity.js');
    const { apiFetch, isAdmin, isDemo } = __require('./api.js');
    const { confirmAction } = __require('./ui.js');

        let automationRuleDrafts = [];

        function automationRuleList(value) {
            return String(value || '').split(',').map(item => item.trim()).filter(Boolean);
        }

        function automationRuleSummary(rule) {
            const conditions = rule.conditions || {};
            const parts = [];
            for (const key of ['servers', 'libraries', 'media_types', 'devices', 'users']) {
                if (conditions[key]?.length) parts.push(`${key.replace('_', ' ')}: ${conditions[key].join(', ')}`);
            }
            if (conditions.time_window) {
                const window = conditions.time_window;
                parts.push(`${window.days.join(', ')} ${window.start}–${window.end} ${window.timezone}`);
            }
            const destinations = rule.action === 'route'
                ? ` → ${(rule.trackers || []).concat(rule.profiles || []).join(', ')}`
                : '';
            return `${rule.action} • priority ${rule.priority} • ${parts.join(' · ')}${destinations}`;
        }

        function renderAutomationRules() {
            const list = document.getElementById('automation-rules-list');
            if (!list) return;
            list.replaceChildren();
            if (!automationRuleDrafts.length) {
                const empty = document.createElement('p');
                empty.className = 'u-color-text-muted';
                empty.textContent = 'No event rules are configured. Events pass through by default.';
                list.appendChild(empty);
                return;
            }
            automationRuleDrafts.forEach((rule, index) => {
                const row = document.createElement('div');
                row.className = 'automation-rule-row';
                const description = document.createElement('div');
                const name = document.createElement('strong');
                name.textContent = `${rule.enabled ? '' : 'Disabled · '}${rule.name}`;
                const details = document.createElement('p');
                details.textContent = automationRuleSummary(rule);
                description.append(name, details);
                row.appendChild(description);
                if (isAdmin && !isDemo) {
                    const remove = document.createElement('button');
                    remove.type = 'button';
                    remove.className = 'btn-sm';
                    remove.textContent = 'Remove';
                    remove.setAttribute('aria-label', `Remove rule ${rule.name}`);
                    remove.addEventListener('click', () => {
                        automationRuleDrafts.splice(index, 1);
                        renderAutomationRules();
                    });
                    row.appendChild(remove);
                }
                list.appendChild(row);
            });
        }

        async function loadAutomationRules(force = false) {
            const admin = document.getElementById('automation-rules-admin');
            const readonly = document.getElementById('automation-rules-readonly');
            const status = document.getElementById('automation-rules-status');
            if (admin) admin.hidden = !isAdmin || isDemo;
            if (readonly) readonly.hidden = isAdmin && !isDemo;
            if (isDemo) {
                automationRuleDrafts = [];
                renderAutomationRules();
                if (readonly) readonly.textContent = 'Automation rules are disabled in demo mode.';
                return;
            }
            if (!isAdmin) {
                if (readonly) readonly.textContent = 'Automation rules can be managed by an administrator.';
                return;
            }
            if (!force && document.getElementById('automation-rules-card')?.dataset.loaded === 'true') return;
            if (status) status.textContent = 'Loading rules…';
            try {
                const response = await apiFetch('/api/automation/rules');
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Unable to load automation rules.');
                automationRuleDrafts = data.rules || [];
                renderAutomationRules();
                if (status) status.textContent = 'No match means allow. Lower priority numbers run first; saved order breaks ties.';
                const card = document.getElementById('automation-rules-card');
                if (card) card.dataset.loaded = 'true';
                await loadAutomationReviewQueue();
            } catch (error) {
                if (status) status.textContent = error.message;
            }
        }

        function addAutomationRuleDraft() {
            const status = document.getElementById('automation-rules-status');
            const name = document.getElementById('automation-rule-name').value.trim();
            const conditions = {
                servers: automationRuleList(document.getElementById('automation-rule-servers').value),
                libraries: automationRuleList(document.getElementById('automation-rule-libraries').value),
                media_types: automationRuleList(document.getElementById('automation-rule-media-types').value),
                devices: automationRuleList(document.getElementById('automation-rule-devices').value),
                users: automationRuleList(document.getElementById('automation-rule-users').value),
            };
            const start = document.getElementById('automation-rule-window-start').value;
            const end = document.getElementById('automation-rule-window-end').value;
            const days = automationRuleList(document.getElementById('automation-rule-window-days').value);
            if (start || end || days.length) {
                conditions.time_window = {
                    start,
                    end,
                    days,
                    timezone: document.getElementById('automation-rule-window-timezone').value.trim() || 'UTC',
                };
            }
            const action = document.getElementById('automation-rule-action').value;
            const rule = {
                name,
                enabled: true,
                priority: Number(document.getElementById('automation-rule-priority').value || 100),
                conditions,
                action,
                trackers: action === 'route' ? automationRuleList(document.getElementById('automation-rule-trackers').value) : [],
                profiles: action === 'route' ? automationRuleList(document.getElementById('automation-rule-profiles').value) : [],
            };
            if (!name) {
                if (status) status.textContent = 'Enter a rule name first.';
                return;
            }
            if (!Object.values(conditions).some(value => Array.isArray(value) ? value.length : value)) {
                if (status) status.textContent = 'Add at least one condition. Match-all rules are blocked for safety.';
                return;
            }
            automationRuleDrafts.push(rule);
            renderAutomationRules();
            if (status) status.textContent = 'Rule added to the draft. Save rules to activate it.';
            document.getElementById('automation-rule-name').value = '';
        }

        async function saveAutomationRules() {
            const status = document.getElementById('automation-rules-status');
            if (!isAdmin || isDemo) return;
            try {
                const response = await apiFetch('/api/automation/rules', {
                    method: 'PUT',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify(automationRuleDrafts),
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Unable to save automation rules.');
                automationRuleDrafts = data.rules || [];
                renderAutomationRules();
                if (status) status.textContent = 'Rules saved. Suppress and review matches will be held before tracker dispatch.';
            } catch (error) {
                if (status) status.textContent = error.message;
            }
        }

        function automationSampleEvent() {
            return {
                server: document.getElementById('automation-sample-server').value.trim(),
                library: document.getElementById('automation-sample-library').value.trim(),
                media_type: document.getElementById('automation-sample-media-type').value,
                device: document.getElementById('automation-sample-device').value.trim(),
                user: document.getElementById('automation-sample-user').value.trim(),
            };
        }

        async function evaluateAutomationSample(previewDrafts) {
            const output = document.getElementById('automation-rules-preview-result');
            if (!output) return;
            if (!isAdmin || isDemo) {
                output.textContent = 'Sign in as an administrator to evaluate automation rules.';
                return;
            }
            try {
                const url = previewDrafts ? '/api/automation/rules/preview' : '/api/automation/rules/evaluate';
                const body = previewDrafts ? {rules: automationRuleDrafts, event: automationSampleEvent()} : {event: automationSampleEvent()};
                const response = await apiFetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Evaluation failed.');
                output.textContent = JSON.stringify(data, null, 2);
            } catch (error) {
                output.textContent = error.message;
            }
        }

        async function loadAutomationReviewQueue() {
            const list = document.getElementById('automation-review-list');
            if (!list || !isAdmin || isDemo) return;
            list.replaceChildren(Object.assign(document.createElement('p'), {textContent: 'Loading held events…'}));
            try {
                const response = await apiFetch('/api/automation/review');
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Unable to load the review queue.');
                list.replaceChildren();
                if (!data.pending?.length) {
                    list.appendChild(Object.assign(document.createElement('p'), {className: 'u-color-text-muted', textContent: 'No events are waiting for review.'}));
                    return;
                }
                data.pending.forEach((event) => {
                    const row = document.createElement('article');
                    row.className = 'automation-review-row';
                    const title = document.createElement('strong');
                    title.textContent = `${event.title || 'Untitled'} · ${event.user || 'unknown user'}`;
                    const reason = document.createElement('p');
                    reason.textContent = event.rule_evaluation?.reason || 'Held by an automation rule.';
                    const actions = document.createElement('div');
                    actions.className = 'u-display-flex u-flex-wrap-wrap u-gap-8px';
                    const approve = document.createElement('button');
                    approve.type = 'button'; approve.className = 'btn-sm'; approve.textContent = 'Approve & dispatch';
                    approve.addEventListener('click', () => decideAutomationReview(event.event_id, 'approve', actions));
                    const reject = document.createElement('button');
                    reject.type = 'button'; reject.className = 'btn-sm'; reject.textContent = 'Reject';
                    reject.addEventListener('click', () => decideAutomationReview(event.event_id, 'reject', actions));
                    actions.append(approve, reject);
                    row.append(title, reason, actions);
                    list.appendChild(row);
                });
            } catch (error) {
                list.replaceChildren(Object.assign(document.createElement('p'), {textContent: error.message}));
            }
        }

        async function decideAutomationReview(eventId, decision, actions) {
            const verb = decision === 'approve' ? 'dispatch this held event' : 'reject this held event';
            if (!confirmAction(`Are you sure you want to ${verb}?`)) return;
            const buttons = actions ? [...actions.querySelectorAll("button")] : [];
            buttons.forEach(button => { button.disabled = true; });
            try {
                const response = await apiFetch(`/api/automation/review/${encodeURIComponent(eventId)}`, {
                    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({decision}),
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Unable to resolve held event.');
                await loadAutomationReviewQueue();
                if (typeof fetchEvents === 'function') await fetchEvents();
            } catch (error) {
                const status = document.getElementById('automation-rules-status');
                if (status) status.textContent = error.message;
            } finally {
                buttons.forEach(button => { button.disabled = false; });
            }
        }
});

// ---- command_palette.js ----
__registerModule('./command_palette.js', (__exports, __require, __export) => {
    __export(__exports, { closeCommandPalette: () => closeCommandPalette, dismissSetupChecklist: () => dismissSetupChecklist, handleCommandPaletteKeydown: () => handleCommandPaletteKeydown, initModalAccessibility: () => initModalAccessibility, openCommandPalette: () => openCommandPalette, openListenerRecovery: () => openListenerRecovery, openQueueRecovery: () => openQueueRecovery, openTrackerRecovery: () => openTrackerRecovery, refreshRecoveryChecks: () => refreshRecoveryChecks, renderCommandPalette: () => renderCommandPalette, restoreSetupChecklist: () => restoreSetupChecklist, switchWorkspace: () => switchWorkspace, toggleCommandPalette: () => toggleCommandPalette, updateSetupChecklist: () => updateSetupChecklist });
    const { fetchEvents, getAllEvents, isFailedEvent, retryQueue, setActivityFilter, setActivitySearch, setActivityUser } = __require('./activity.js');
    const { apiFetch, appUrl, isAdmin, isDemo } = __require('./api.js');
    const { openAddArrModal } = __require('./arr.js');
    const { fetchUpNext } = __require('./up_next.js');
    const { loadAutomationRules } = __require('./automation_rules.js');
    const { openManualScrobbleModal } = __require('./core.js');
    const { loadBackupSnapshotStatus } = __require('./cowatch.js');
    const { openLogsModal } = __require('./diagnostics.js');
    const { openIncognitoControls } = __require('./incognito.js');
    const { openSettingsModal, refreshNotificationIncidents } = __require('./settings.js');
    const { updateDynamicSubtitle } = __require('./tracker_auth.js');
    const { closeModal, isModalOpen, openModal, registerModal } = __require('./ui.js');
    const { openWebhookDebuggerModal } = __require('./webhook_inspector.js');
    const { applyDashboardCardLayout, openReconcileModal, openThemeModal, workspaceCards } = __require('./webhook_tests.js');

        function resetCowatchScroll() {
            const cwChips = document.getElementById('cowatch-chips-container');
            if (cwChips) cwChips.scrollTop = 0;
            const devChips = document.getElementById('cowatch-devices-chips-container');
            if (devChips) devChips.scrollTop = 0;
        }
        function switchWorkspace(name, moveFocus = false) {
            if (!workspaceCards[name]) return;
            document.querySelectorAll('.workspace-tab').forEach((tab) => {
                const selected = tab.id === `tab-${name}`;
                tab.setAttribute('aria-selected', String(selected));
                tab.tabIndex = selected ? 0 : -1;
                if (selected && moveFocus) tab.focus();
            });
            document.querySelectorAll('.workspace-panel').forEach((panel) => {
                panel.hidden = panel.id !== `view-${name}`;
            });
            try { localStorage.setItem('omniscrobble_workspace', name); } catch (_e) {}
            if (name === 'diagnostics' && isAdmin) {
                if (!document.getElementById('recovery-checks-list')?.dataset.loaded) refreshRecoveryChecks();
                loadBackupSnapshotStatus();
            }
            if (name === 'automation') loadAutomationRules();
        }
        function openRecoveryAction(action) {
            if (action === 'compatibility') return;
            if (action === 'servers') return openSettingsModal('servers');
            if (action === 'trackers') return openSettingsModal('trackers');
            if (action === 'notifications') return openSettingsModal('notifications');
            if (action === 'queue') return openQueueRecovery();
            if (action === 'incognito') return openIncognitoControls();
            if (action === 'logs') return openLogsModal();
            if (action === 'webhook') return openWebhookDebuggerModal();
            openSettingsModal('servers');
        }
        function recoveryFindingAction(finding) {
            if (['threshold_out_of_range', 'invalid_threshold', 'negative_min_duration', 'invalid_min_duration'].includes(finding.code)) {
                return {tab: 'rules', label: 'Open scrobble rules'};
            }
            if (['invalid_digest_day', 'invalid_digest_hour', 'incomplete_notification', 'digest_without_channel'].includes(finding.code)) {
                return {tab: 'notifications', label: 'Open notification settings'};
            }
            if (['incomplete_arr_connection', 'arr_automation_unconfigured'].includes(finding.code)) {
                return {tab: 'automation', section: 'arr', label: 'Open acquisition settings'};
            }
            if (['configured_tracker_disabled', 'tracker_not_authenticated'].includes(finding.code)) {
                const section = /^[a-z0-9_-]+$/.test(finding.setting || '') ? finding.setting : null;
                return {tab: 'trackers', section, label: 'Open tracker settings'};
            }
            if (finding.code === 'invalid_scrobble_mode') {
                return {instruction: 'Update Scrobble Mode in Settings Hub → Rules & Filters (or set SCROBBLE_MODE in .env).'};
            }
            return null;
        }
        async function refreshRecoveryChecks(testResultNotice = null) {
            refreshNotificationIncidents();
            const list = document.getElementById('recovery-checks-list');
            const updated = document.getElementById('recovery-checks-updated');
            if (!list || !updated) return;
            list.replaceChildren(Object.assign(document.createElement('p'), {textContent: 'Loading checks…'}));
            try {
                const response = await apiFetch('/api/health/recovery');
                if (!response.ok) throw new Error(response.status === 401 ? 'Admin access is required to view recovery checks.' : 'Could not load recovery checks.');
                const data = await response.json();
                list.replaceChildren();
                (data.checks || []).forEach((check) => {
                    const item = document.createElement('article');
                    item.className = `recovery-check recovery-check-${check.status}`;
                    item.dataset.checkId = check.id;
                    const heading = document.createElement('div');
                    heading.className = 'recovery-check-heading';
                    const title = document.createElement('strong');
                    title.textContent = check.label;
                    const badge = document.createElement('span');
                    badge.className = 'recovery-check-status';
                    badge.textContent = check.status.replaceAll('_', ' ');
                    heading.append(title, badge);
                    const summary = document.createElement('p');
                    summary.textContent = check.summary;
                    if (Array.isArray(check.compatibility_items) && check.compatibility_items.length) {
                        const formatList = document.createElement('ul');
                        formatList.className = 'recovery-capability-list';
                        check.compatibility_items.forEach((format) => {
                            const row = document.createElement('li');
                            const observed = format.observed_version === null ? 'not present' : `v${format.observed_version}`;
                            row.textContent = `${format.id.replaceAll('_', ' ')}: ${format.status.replaceAll('_', ' ')} (${observed}; current v${format.current_version}). ${format.action}`;
                            formatList.append(row);
                        });
                        item.append(heading, summary, formatList);
                    } else if (Array.isArray(check.findings) && check.findings.length) {
                        const findingsList = document.createElement('ul');
                        findingsList.className = 'recovery-capability-list';
                        check.findings.forEach((finding) => {
                            const row = document.createElement('li');
                            row.className = 'recovery-finding-row';
                            const message = document.createElement('span');
                            message.textContent = `${finding.severity.toUpperCase()}: ${finding.message}`;
                            row.append(message);
                            const recoveryAction = recoveryFindingAction(finding);
                            if (recoveryAction?.tab) {
                                const action = document.createElement('button');
                                action.type = 'button';
                                action.className = 'btn-sm';
                                action.textContent = recoveryAction.label;
                                action.addEventListener('click', () => openSettingsModal(recoveryAction.tab, recoveryAction.section || null));
                                row.append(action);
                            } else if (recoveryAction?.instruction) {
                                const instruction = document.createElement('small');
                                instruction.className = 'recovery-finding-instruction';
                                instruction.textContent = recoveryAction.instruction;
                                row.append(instruction);
                            }
                            findingsList.append(row);
                        });
                        item.append(heading, summary, findingsList);
                    } else {
                        item.append(heading, summary);
                    }
                    if (Array.isArray(check.workers) && check.workers.length) {
                        const workerList = document.createElement('ul');
                        workerList.className = 'recovery-capability-list recovery-worker-list';
                        check.workers.forEach((worker) => {
                            const row = document.createElement('li');
                            row.className = 'recovery-worker-row';
                            const identity = document.createElement('div');
                            const name = document.createElement('span');
                            name.textContent = worker.name;
                            const state = document.createElement('span');
                            state.className = `recovery-worker-state recovery-worker-${worker.status}`;
                            state.textContent = worker.status.replaceAll('_', ' ');
                            identity.append(name, state);
                            row.append(identity);
                            const details = [];
                            if (typeof worker.heartbeat_age_seconds === 'number') {
                                details.push(`Last cycle ${Math.round(worker.heartbeat_age_seconds)}s ago`);
                            }
                            if (typeof worker.restart_count === 'number' && worker.restart_count > 0) {
                                details.push(`Restarts ${worker.restart_count}/3`);
                            }
                            if (worker.last_error) details.push(`Error: ${worker.last_error}`);
                            if (details.length) {
                                const detail = document.createElement('small');
                                detail.textContent = details.join(' · ');
                                row.append(detail);
                            }
                            workerList.append(row);
                        });
                        item.append(workerList);
                    }
                    if (check.dispatches) {
                        const dispatchDetails = document.createElement('small');
                        const dispatches = check.dispatches;
                        const pendingAge = typeof dispatches.oldest_pending_age_seconds === 'number'
                            ? `; oldest pending ${Math.round(dispatches.oldest_pending_age_seconds)}s`
                            : '';
                        dispatchDetails.textContent = `Pending ${dispatches.pending}${pendingAge}; completed ${dispatches.completed}; failed ${dispatches.failed}; cancelled ${dispatches.cancelled}${dispatches.last_failure ? ` · Recent error: ${dispatches.last_failure}` : ''}`;
                        item.append(dispatchDetails);
                    }
                    if (check.id === 'compatibility') {
                        const details = document.createElement('small');
                        const integrations = Object.entries(check.integrations || {}).map(([name, value]) => `${name}: ${value.version || 'unknown'} (${value.status}; ${value.compatibility})`);
                        const ruleset = check.ruleset || {};
                        details.textContent = `${check.application?.name} ${check.application?.version} · Python ${check.runtime?.python_version} (${check.runtime?.status}) · Integration versions are learned from explicit connection tests${integrations.length ? `: ${integrations.join('; ')}` : ''}. Ruleset v${ruleset.version}, reviewed ${ruleset.last_reviewed}.`;
                        item.append(details);
                    }
                    if (Array.isArray(check.effective_settings) && check.effective_settings.length) {
                        const details = document.createElement('details');
                        const detailsHeading = document.createElement('summary');
                        detailsHeading.textContent = 'Effective settings and sources';
                        const sourceList = document.createElement('ul');
                        sourceList.className = 'recovery-capability-list';
                        check.effective_settings.forEach((setting) => {
                            const row = document.createElement('li');
                            row.textContent = `${setting.name}: ${setting.value} (from ${setting.source})`;
                            sourceList.append(row);
                        });
                        details.append(detailsHeading, sourceList);
                        item.append(details);
                    }
                    if (Array.isArray(check.tracker_capabilities) && check.tracker_capabilities.length) {
                        const capabilityList = document.createElement('ul');
                        capabilityList.className = 'recovery-capability-list';
                        check.tracker_capabilities.forEach((tracker) => {
                            const capabilityLabels = {
                                realtime_playback: 'live playback', history: 'watched history', progress: 'progress',
                                ratings: 'ratings', watchlist: 'watch lists', collection: 'collection', search: 'search',
                            };
                            const capabilities = (tracker.capabilities || []).map((capability) => capabilityLabels[capability] || capability);
                            const detail = document.createElement('li');
                            detail.textContent = `${tracker.name}: ${capabilities.join(', ')} (${tracker.media_types.join(', ')})`;
                            capabilityList.append(detail);
                        });
                        item.append(capabilityList);
                    }
                    if (check.auth_rejections?.count) {
                        const rejectionList = document.createElement('ul');
                        rejectionList.className = 'recovery-capability-list';
                        Object.entries(check.auth_rejections.by_endpoint || {}).forEach(([endpoint, count]) => {
                            const detail = document.createElement('li');
                            detail.textContent = `${endpoint}: ${count} rejected request${count === 1 ? '' : 's'}`;
                            rejectionList.append(detail);
                        });
                        item.append(rejectionList);
                    }
                    const footer = document.createElement('div');
                    footer.className = 'recovery-check-footer';
                    const time = document.createElement('small');
                    time.textContent = `Checked ${new Date(check.last_checked).toLocaleString()}`;
                    footer.append(time);
                    if (Array.isArray(check.test_integrations) && check.test_integrations.length) {
                        const tests = document.createElement('div');
                        tests.className = 'recovery-check-tests';
                        check.test_integrations.forEach((integration) => {
                            const button = document.createElement('button');
                            button.type = 'button';
                            button.className = 'btn-sm';
                            button.dataset.integration = integration;
                            const label = integration.startsWith('notification:') ? integration.split(':')[1] : integration;
                            button.textContent = `Test ${label.charAt(0).toUpperCase()}${label.slice(1)}`;
                            button.addEventListener('click', () => runRecoveryConnectionTest(integration, button));
                            tests.append(button);
                        });
                        item.append(tests);
                    }
                    const recoveryActionLabels = {
                        servers: 'Open server settings',
                        trackers: 'Open tracker settings',
                        notifications: 'Open notification settings',
                        queue: 'Open queue',
                        incognito: 'Open Incognito',
                        logs: 'View logs',
                        webhook: 'Inspect webhooks'
                    };
                    const actionLabel = recoveryActionLabels[check.next_action];
                    if (actionLabel && check.id !== 'configuration') {
                        const action = document.createElement('button');
                        action.type = 'button';
                        action.className = 'btn-sm';
                        action.textContent = actionLabel;
                        action.addEventListener('click', () => openRecoveryAction(check.next_action));
                        footer.append(action);
                    }
                    const testResult = document.createElement('p');
                    testResult.className = 'recovery-test-result';
                    testResult.setAttribute('aria-live', 'polite');
                    testResult.dataset.integration = check.id;
                    item.append(footer, testResult);
                    list.append(item);
                });
                list.dataset.loaded = 'true';
                updated.textContent = `Last checked ${new Date(data.checked_at).toLocaleString()}. Checks do not contact external services.`;
                if (testResultNotice) {
                    const targetCheck = Array.from(list.querySelectorAll('.recovery-check')).find((checkElement) =>
                        Array.from(checkElement.querySelectorAll('.recovery-check-tests button'))
                            .some((testButton) => testButton.dataset.integration === testResultNotice.integration)
                    );
                    const result = targetCheck?.querySelector('.recovery-test-result');
                    if (result) {
                        result.className = `recovery-test-result recovery-test-${testResultNotice.status}`;
                        result.textContent = `${testResultNotice.integration}: ${testResultNotice.message} Checked ${new Date(testResultNotice.checked_at).toLocaleString()}.`;
                    }
                }
            } catch (error) {
                list.replaceChildren(Object.assign(document.createElement('p'), {textContent: error.message || 'Could not load recovery checks.'}));
                updated.textContent = 'Recovery checks unavailable.';
            }
        }
        async function runRecoveryConnectionTest(integration, button) {
            const result = button.closest('.recovery-check')?.querySelector('.recovery-test-result');
            button.disabled = true;
            button.textContent = 'Testing…';
            if (result) result.textContent = `Testing ${integration}…`;
            try {
                const response = await apiFetch('/api/health/recovery/test', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({integration})
                });
                const data = await response.json();
                if (!response.ok) throw new Error(data.detail || 'Connection test failed.');
                await refreshRecoveryChecks({
                    integration,
                    status: data.status,
                    message: data.message,
                    checked_at: data.checked_at
                });
            } catch (error) {
                if (result) {
                    result.className = 'recovery-test-result recovery-test-failed';
                    result.textContent = error.message || 'Connection test failed.';
                }
            } finally {
                button.disabled = false;
                const label = integration.startsWith('notification:') ? integration.split(':')[1] : integration;
                button.textContent = `Test ${label.charAt(0).toUpperCase()}${label.slice(1)}`;
            }
        }
        function openTrackerRecovery() {
            const text = document.getElementById('health-tracker-status')?.textContent || '';
            openSettingsModal('trackers', /refresh|expired/i.test(text) ? 'trakt' : null);
        }
        function openListenerRecovery() { openSettingsModal('servers'); }
        function openQueueRecovery() {
            switchWorkspace('operations');
            const status = document.getElementById('health-queue-status')?.textContent || '';
            const failedFilter = Array.from(document.querySelectorAll('.activity-filter-chip')).find((button) => button.getAttribute('onclick') === "setActivityFilter('status', 'failed', this)");
            const events = getAllEvents();
            const hasFailedEvents = (Array.isArray(events) && events.some(isFailedEvent))
                || Boolean(document.querySelector('#events-tbody .activity-status-failed, #events-tbody .tracker-delivery-failed'));
            if (hasFailedEvents && failedFilter) {
                const allTypesFilter = Array.from(document.querySelectorAll('#card-activity .activity-filter-group[aria-label="Media type"] .activity-filter-chip')).find((button) => button.getAttribute('onclick') === "setActivityFilter('type', 'all', this)");
                if (allTypesFilter) setActivityFilter('type', 'all', allTypesFilter);
                const allOriginsFilter = Array.from(document.querySelectorAll('#card-activity .activity-filter-group[aria-label="Filter by playback source"] .activity-filter-chip')).find((button) => button.getAttribute('onclick') === "setActivityFilter('sourceType', 'all', this)");
                if (allOriginsFilter) setActivityFilter('sourceType', 'all', allOriginsFilter);
                const userFilter = document.getElementById('activity-user-filter');
                if (userFilter) userFilter.value = '';
                setActivityUser('');
                const search = document.getElementById('activity-search');
                if (search) search.value = '';
                setActivitySearch('');
                setActivityFilter('status', 'failed', failedFilter);
                document.querySelector('#events-tbody .activity-row')?.scrollIntoView({behavior:'smooth', block:'center'});
            } else if (/\d+ pending/i.test(status) && typeof retryQueue === 'function') {
                const retryButton = document.querySelector('#card-activity button[onclick="retryQueue()"]');
                if (retryButton) retryButton.focus();
                else document.getElementById('card-activity')?.scrollIntoView({behavior:'smooth', block:'start'});
            } else {
                document.getElementById('activity-search')?.focus();
            }
        }
        const SETUP_CHECKLIST_DISMISSED_KEY = 'omniscrobble_setup_checklist_dismissed';

        function isSetupChecklistDismissed() {
            try { return localStorage.getItem(SETUP_CHECKLIST_DISMISSED_KEY) === 'true'; } catch (_e) { return false; }
        }

        function dismissSetupChecklist() {
            try { localStorage.setItem(SETUP_CHECKLIST_DISMISSED_KEY, 'true'); } catch (_e) {}
            updateSetupChecklist();
        }

        function restoreSetupChecklist() {
            try { localStorage.removeItem(SETUP_CHECKLIST_DISMISSED_KEY); } catch (_e) {}
            updateSetupChecklist();
        }

        function updateSetupChecklist() {
            const checklist = document.getElementById('setup-checklist');
            if (!checklist) return;
            const serverCards = Array.from(document.querySelectorAll('#card-ecosystem .eco-card'));
            const serverReady = serverCards.some((card) => {
                const name = card.querySelector('.eco-card-name')?.textContent || '';
                const badge = card.querySelector('.eco-status-badge');
                return /plex|jellyfin|emby/i.test(name) && (badge?.classList.contains('is-connected') || badge?.classList.contains('is-available'));
            });
            const trackerReady = Array.from(document.querySelectorAll('#hub-trackers-grid .hub-tracker-item')).some((item) => {
                const status = item.querySelector(':scope > div:last-child > span:first-child')?.textContent || '';
                return /\b(active|ready)\b/i.test(status);
            });
            const successfulScrobbleActions = new Set(['scrobble', 'watched']);
            const events = getAllEvents();
            const activityReady = Array.isArray(events) && events.some((event) => {
                const status = String(event.result_status || '').toLowerCase();
                const action = String(event.action || '').toLowerCase();
                const succeeded = ['ok', 'success', '200', '201'].includes(status);
                const isScrobble = successfulScrobbleActions.has(action) || action.startsWith('mark_watched') || action.startsWith('scrobble_stop') || action.startsWith('manual_scrobble');
                return succeeded && isScrobble;
            });
            const states = {server:serverReady, tracker:trackerReady, activity:activityReady};
            let complete = 0;
            Object.entries(states).forEach(([step, done]) => {
                const item = checklist.querySelector(`[data-setup-step="${step}"]`);
                if (!item) return;
                item.classList.toggle('is-complete', done);
                item.querySelector('.setup-step-state').textContent = done ? '✓' : String(Object.keys(states).indexOf(step) + 1);
                if (done) complete += 1;
            });
            const progress = document.getElementById('setup-checklist-progress');
            if (progress) progress.textContent = `${complete} of 3 complete`;
            const dismissed = isSetupChecklistDismissed();
            checklist.hidden = complete === 3 || dismissed;
            const restore = document.getElementById('setup-checklist-restore');
            if (restore) restore.hidden = !(dismissed && complete < 3);
        }
        const dashboardCommands = [
            { label: 'Manual Scrobble', detail: 'Search and mark media watched', run: () => openManualScrobbleModal() },
            { label: 'Retry Offline Queue', detail: 'Retry pending tracker deliveries', run: () => retryQueue() },
            { label: 'View Live Logs', detail: 'Open server diagnostics', run: () => openLogsModal() },
            { label: 'Switch Theme', detail: 'Choose a dashboard palette', run: () => openThemeModal() },
            { label: 'Reconcile Trakt and Media Server', detail: 'Scan library watch history', run: () => { switchWorkspace('trackers'); openReconcileModal(); } },
            { label: 'Direct Server-to-Server Reconciliation', detail: 'Sync watched history between Plex, Jellyfin, and Emby', run: () => { switchWorkspace('trackers'); openReconcileModal(true, null, 'server_to_server'); } },
            { label: 'Add Media with Sonarr or Radarr', detail: 'Search the acquisition catalog', run: () => openAddArrModal() },
            { label: 'Webhook Inspector', detail: 'Inspect recent incoming events', run: () => openWebhookDebuggerModal() },
            ...Object.entries({ operations: 'Operations', 'watch-lists': 'Watch Lists', trackers: 'Trackers & Hub', automation: 'Automation', analytics: 'Analytics', diagnostics: 'System' }).map(([id, label]) => ({ label: `Go to ${label}`, detail: 'Switch dashboard workspace', run: () => switchWorkspace(id) }))
        ];
        let commandPaletteMatches = [];
        let commandPaletteIndex = 0;
        registerModal('command-palette-modal');

        function openCommandPalette() {
            if (!openModal('command-palette-modal')) return;
            const input = document.getElementById('command-palette-search');
            input.value = '';
            renderCommandPalette('');
            window.setTimeout(() => input.focus(), 20);
        }
        function closeCommandPalette() {
            closeModal('command-palette-modal');
        }
        function toggleCommandPalette() {
            if (!document.getElementById('command-palette-modal')) return;
            if (isModalOpen('command-palette-modal')) closeCommandPalette();
            else openCommandPalette();
        }
        function renderCommandPalette(query) {
            const q = String(query || '').trim().toLowerCase();
            commandPaletteMatches = dashboardCommands.map((command) => {
                const haystack = `${command.label} ${command.detail}`.toLowerCase();
                const tokens = q.split(/\s+/).filter(Boolean);
                const matched = tokens.every((token) => haystack.includes(token));
                const score = q ? (command.label.toLowerCase().startsWith(q) ? 0 : command.label.toLowerCase().includes(q) ? 1 : 2) : 0;
                return { ...command, matched, score };
            }).filter((command) => command.matched).sort((a, b) => a.score - b.score || a.label.localeCompare(b.label));
            commandPaletteIndex = 0;
            const list = document.getElementById('command-palette-results');
            list.replaceChildren();
            if (!commandPaletteMatches.length) {
                const empty = document.createElement('div');
                empty.textContent = 'No matching commands';
                empty.style.cssText = 'padding:14px;color:var(--text-muted);font-size:13px;';
                list.appendChild(empty);
                return;
            }
            commandPaletteMatches.forEach((command, index) => {
                const button = document.createElement('button');
                button.type = 'button';
                button.setAttribute('role', 'option');
                button.setAttribute('aria-selected', String(index === commandPaletteIndex));
                button.className = 'command-palette-option';
                button.style.cssText = `display:flex;flex-direction:column;align-items:flex-start;gap:3px;width:100%;padding:11px 12px;border:1px solid ${index === commandPaletteIndex ? 'var(--accent-color)' : 'transparent'};border-radius:7px;background:${index === commandPaletteIndex ? 'var(--bg-subtle)' : 'transparent'};color:var(--text-main);text-align:left;cursor:pointer;`;
                const title = document.createElement('span');
                title.textContent = command.label;
                title.style.fontWeight = '600';
                const detail = document.createElement('span');
                detail.textContent = command.detail;
                detail.style.cssText = 'font-size:11px;color:var(--text-muted);';
                button.append(title, detail);
                button.addEventListener('mouseenter', () => highlightCommandPalette(index));
                button.addEventListener('click', () => runCommandPaletteCommand(index));
                list.appendChild(button);
            });
        }
        function highlightCommandPalette(index) {
            commandPaletteIndex = index;
            document.querySelectorAll('#command-palette-results [role="option"]').forEach((option, optionIndex) => {
                const selected = optionIndex === index;
                option.setAttribute('aria-selected', String(selected));
                option.style.borderColor = selected ? 'var(--accent-color)' : 'transparent';
                option.style.background = selected ? 'var(--bg-subtle)' : 'transparent';
            });
        }
        function runCommandPaletteCommand(index = commandPaletteIndex) {
            const command = commandPaletteMatches[index];
            if (!command) return;
            closeCommandPalette();
            command.run();
        }
        function handleCommandPaletteKeydown(event) {
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                const delta = event.key === 'ArrowDown' ? 1 : -1;
                if (commandPaletteMatches.length) highlightCommandPalette((commandPaletteIndex + delta + commandPaletteMatches.length) % commandPaletteMatches.length);
            } else if (event.key === 'Enter') {
                event.preventDefault();
                runCommandPaletteCommand();
            } else if (event.key === 'Escape') {
                event.preventDefault();
                closeCommandPalette();
            }
        }
        function initWorkspaces() {
            const logsDialog = document.querySelector('#logs-modal > .modal-dialog');
            const inspectorDialog = document.querySelector('#webhook-debugger-modal > .modal-dialog');
            if (logsDialog) document.getElementById('diagnostics-pane-logs')?.appendChild(logsDialog);
            if (inspectorDialog) document.getElementById('diagnostics-pane-inspector')?.appendChild(inspectorDialog);
            applyDashboardCardLayout();
            document.getElementById('workspace-nav')?.addEventListener('keydown', (event) => {
                if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
                const tabs = Array.from(document.querySelectorAll('.workspace-tab'));
                const current = tabs.indexOf(document.activeElement);
                const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (current + (event.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length;
                event.preventDefault();
                switchWorkspace(tabs[next].id.replace('tab-', ''), true);
            });
            let saved = 'operations';
            try { saved = localStorage.getItem('omniscrobble_workspace') || saved; } catch (_e) {}
            switchWorkspace(saved);
            updateSetupChecklist();
            const serverCard = document.getElementById('card-server-config');
            if (serverCard) {
                const labels = Array.from(serverCard.querySelectorAll('.info-item'));
                const tracker = labels.find((item) => item.textContent.includes('Trakt Connection'));
                const queue = serverCard.textContent.match(/Queue:\s*\d+\s*pending/i);
                const tokenStatus = tracker?.textContent.match(/Healthy|Token Expired\s*\/\s*Refresh Needed|Not Linked/i);
                const trackerStatus = document.getElementById('health-tracker-status');
                if (trackerStatus && tokenStatus) trackerStatus.textContent = tokenStatus[0].replace('Token Expired / Refresh Needed', 'Refresh needed');
                const queueStatus = document.getElementById('health-queue-status');
                if (queueStatus && queue) queueStatus.textContent = queue[0].replace(/^Queue:\s*/i, '');
            }
            const listeners = Array.from(document.querySelectorAll('#card-ecosystem .eco-card:not(.eco-card-disabled)')).filter((card) => /plex|jellyfin|emby/i.test(card.querySelector('.eco-card-name')?.textContent || '')).length;
            const listenerStatus = document.getElementById('health-listener-status');
            if (listenerStatus) listenerStatus.textContent = listeners ? `${listeners} active` : 'None active';
            updateSetupChecklist();
            document.documentElement.dataset.workspacesReady = 'true';
        }
        function initModalAccessibility() {
            const activeDialogs = new Map();
            const getDialog = (overlay) => overlay.querySelector('.modal-dialog, [role="dialog"]') || overlay;
            const focusableSelector = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), details > summary:first-of-type, [tabindex]:not([tabindex="-1"])';
            const syncOverlay = (overlay) => {
                const dialog = getDialog(overlay);
                const isOpen = getComputedStyle(overlay).display !== 'none';
                if (isOpen && !activeDialogs.has(overlay)) {
                    activeDialogs.set(overlay, document.activeElement);
                    dialog.setAttribute('role', 'dialog');
                    dialog.setAttribute('aria-modal', 'true');
                    if (!dialog.hasAttribute('tabindex')) dialog.tabIndex = -1;
                    if (!dialog.hasAttribute('aria-labelledby') && !dialog.hasAttribute('aria-label')) {
                        const heading = dialog.querySelector('h1, h2, h3, [data-dialog-title]');
                        if (heading) {
                            if (!heading.id) heading.id = `dialog-title-${overlays.indexOf(overlay)}`;
                            dialog.setAttribute('aria-labelledby', heading.id);
                        }
                    }
                    window.setTimeout(() => {
                        if (getComputedStyle(overlay).display === 'none') return;
                        const first = Array.from(dialog.querySelectorAll(focusableSelector)).find((el) => el.getClientRects().length && !el.closest('[hidden]'));
                        (first || dialog).focus({ preventScroll: true });
                    }, 0);
                } else if (!isOpen && activeDialogs.has(overlay)) {
                    const opener = activeDialogs.get(overlay);
                    activeDialogs.delete(overlay);
                    if (opener?.isConnected && typeof opener.focus === 'function') opener.focus({ preventScroll: true });
                }
            };
            const overlays = Array.from(document.querySelectorAll('.modal, #command-palette-modal'));
            overlays.forEach(syncOverlay);
            const observer = new MutationObserver((records) => records.forEach((record) => syncOverlay(record.target)));
            overlays.forEach((overlay) => observer.observe(overlay, { attributes: true, attributeFilter: ['style', 'hidden'] }));
            document.addEventListener('keydown', (event) => {
                if (event.key !== 'Tab') return;
                const overlay = overlays.filter((item) => getComputedStyle(item).display !== 'none').at(-1);
                if (!overlay) return;
                const dialog = getDialog(overlay);
                const focusable = Array.from(dialog.querySelectorAll(focusableSelector)).filter((el) => el.getClientRects().length && !el.closest('[hidden]'));
                if (!focusable.length) { event.preventDefault(); dialog.focus(); return; }
                const first = focusable[0];
                const last = focusable[focusable.length - 1];
                if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
                else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
            }, true);
        }
        function bootstrapDashboard() {
            initModalAccessibility();
            initWorkspaces();
            resetCowatchScroll();
            fetchEvents();
            fetchUpNext();
            updateDynamicSubtitle();
        }
        window.addEventListener('pageshow', resetCowatchScroll);
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', bootstrapDashboard);
        } else {
            bootstrapDashboard();
        }

        // PWA Service Worker Registration
        if (!isDemo && 'serviceWorker' in navigator) {
            window.addEventListener('load', () => {
                navigator.serviceWorker.register(appUrl('/sw.js')).then((reg) => {
                    reg.update().catch(() => {});
                }).catch(() => {});
            });
        }
});

// ---- stream.js ----
__registerModule('./stream.js', (__exports, __require, __export) => {
    __export(__exports, { setLiveStreamEnabled: () => setLiveStreamEnabled, isLiveStreamConnected: () => isLiveStreamConnected, getLiveStreamState: () => getLiveStreamState });
    const { fetchEvents, loadQueueInspector } = __require('./activity.js');
    const { appUrl, isDemo } = __require('./api.js');
    const { refreshIncognitoModalData, refreshIncognitoStatus } = __require('./incognito.js');
    const { fetchPlayback } = __require('./playback.js');
    const { fetchUpNext } = __require('./up_next.js');

        let streamEnabled = false;
        let eventSource = null;
        let streamConnected = false;
        let fallbackTimer = null;
        let reconnectTimer = null;
        let consecutiveErrors = 0;
        const debounceTimers = new Map();

        function clearDebounceTimers() {
            for (const timer of debounceTimers.values()) {
                clearTimeout(timer);
            }
            debounceTimers.clear();
        }

        function scheduleChannel(key, fn, delayMs = 150) {
            const existing = debounceTimers.get(key);
            if (existing) clearTimeout(existing);
            const timer = setTimeout(() => {
                debounceTimers.delete(key);
                void fn();
            }, delayMs);
            debounceTimers.set(key, timer);
        }

        function updateLiveStreamBadge(mode) {
            const badge = document.getElementById('live-stream-badge');
            if (!badge) return;
            badge.classList.remove('is-live', 'is-polling');
            if (mode === 'live') {
                badge.hidden = false;
                badge.textContent = '● Live';
                badge.classList.add('is-live');
                badge.title = 'Real-time Server-Sent Events connected';
            } else if (mode === 'polling') {
                badge.hidden = false;
                badge.textContent = 'Polling (30s)';
                badge.classList.add('is-polling');
                badge.title = 'Using 30-second polling fallback';
            } else {
                badge.hidden = true;
                badge.textContent = '';
                badge.removeAttribute('title');
            }
        }

        function startFallbackPolling() {
            if (fallbackTimer) return;
            fallbackTimer = setInterval(() => {
                void fetchEvents();
                void fetchPlayback();
            }, 30000);
        }

        function stopFallbackPolling() {
            if (!fallbackTimer) return;
            clearInterval(fallbackTimer);
            fallbackTimer = null;
        }

        function closeEventSource() {
            if (eventSource) {
                eventSource.close();
                eventSource = null;
            }
            streamConnected = false;
        }

        function parseEventData(event) {
            if (!event || typeof event.data !== 'string' || !event.data) return {};
            try {
                const parsed = JSON.parse(event.data);
                return parsed && typeof parsed === 'object' ? parsed : {};
            } catch (_e) {
                return {};
            }
        }

        function scheduleReconnect() {
            if (!streamEnabled || isDemo || document.visibilityState === 'hidden' || reconnectTimer) {
                return;
            }
            const delayMs = Math.min(60000, 1000 * (2 ** Math.min(Math.max(0, consecutiveErrors - 1), 6)));
            reconnectTimer = setTimeout(() => {
                reconnectTimer = null;
                connectStream();
            }, delayMs);
        }

        function connectStream() {
            if (!streamEnabled || isDemo || typeof EventSource !== 'function') {
                return;
            }
            if (reconnectTimer) {
                clearTimeout(reconnectTimer);
                reconnectTimer = null;
            }
            closeEventSource();
            const source = new EventSource(appUrl('/api/stream'));
            eventSource = source;

            const markConnected = () => {
                if (eventSource !== source || !streamEnabled) return;
                streamConnected = true;
                consecutiveErrors = 0;
                stopFallbackPolling();
                updateLiveStreamBadge('live');
            };

            source.onopen = markConnected;
            source.addEventListener('connected', markConnected);
            source.addEventListener('playback', () => {
                scheduleChannel('playback', () => fetchPlayback());
            });
            source.addEventListener('activity', () => {
                scheduleChannel('activity', () => {
                    fetchEvents();
                    fetchUpNext();
                });
            });
            source.addEventListener('incognito', () => {
                scheduleChannel('incognito', async () => {
                    await refreshIncognitoStatus();
                    refreshIncognitoModalData();
                });
            });
            source.addEventListener('queue', () => {
                scheduleChannel('queue', () => {
                    if (document.getElementById('queue-inspector')?.open) {
                        return loadQueueInspector();
                    }
                    return Promise.resolve();
                });
            });
            source.addEventListener('webhook_listen', (event) => {
                window.dispatchEvent(new CustomEvent('omniscrobble:webhook-listen', {
                    detail: parseEventData(event),
                }));
            });
            source.addEventListener('reconciliation', (event) => {
                window.dispatchEvent(new CustomEvent('omniscrobble:reconciliation-progress', {
                    detail: parseEventData(event),
                }));
            });
            source.onerror = () => {
                if (eventSource !== source) return;
                closeEventSource();
                if (!streamEnabled) {
                    updateLiveStreamBadge('off');
                    return;
                }
                consecutiveErrors += 1;
                startFallbackPolling();
                updateLiveStreamBadge('polling');
                scheduleReconnect();
            };
        }

        function setLiveStreamEnabled(enabled) {
            streamEnabled = Boolean(enabled);
            if (reconnectTimer) {
                clearTimeout(reconnectTimer);
                reconnectTimer = null;
            }
            clearDebounceTimers();
            if (!streamEnabled) {
                closeEventSource();
                stopFallbackPolling();
                updateLiveStreamBadge('off');
                return;
            }
            if (isDemo || typeof EventSource !== 'function') {
                closeEventSource();
                startFallbackPolling();
                updateLiveStreamBadge(isDemo ? 'off' : 'polling');
                return;
            }
            connectStream();
        }

        function isLiveStreamConnected() {
            return Boolean(streamEnabled && streamConnected);
        }

        function getLiveStreamState() {
            return {
                enabled: streamEnabled,
                connected: streamConnected,
                polling: Boolean(fallbackTimer),
                consecutiveErrors,
            };
        }

        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible' && streamEnabled && !isDemo && !eventSource) {
                consecutiveErrors = 0;
                connectStream();
            }
        });

        window.addEventListener('pagehide', () => {
            if (reconnectTimer) {
                clearTimeout(reconnectTimer);
                reconnectTimer = null;
            }
            clearDebounceTimers();
            closeEventSource();
            stopFallbackPolling();
        });
});

    // Initialize ES modules in declared order and publish explicit DOM/public function exports.
    __exposeModuleFunctions(__require('./api.js'));
    __exposeModuleFunctions(__require('./ui.js'));
    __exposeModuleFunctions(__require('./up_next.js'));
    __exposeModuleFunctions(__require('./incognito.js'));
    __exposeModuleFunctions(__require('./core.js'));
    __exposeModuleFunctions(__require('./accounts.js'));
    __exposeModuleFunctions(__require('./settings_notifications.js'));
    __exposeModuleFunctions(__require('./settings_reconcile.js'));
    __exposeModuleFunctions(__require('./settings_rules.js'));
    __exposeModuleFunctions(__require('./settings_trackers.js'));
    __exposeModuleFunctions(__require('./settings.js'));
    __exposeModuleFunctions(__require('./reconciliation.js'));
    __exposeModuleFunctions(__require('./playback.js'));
    __exposeModuleFunctions(__require('./activity.js'));
    __exposeModuleFunctions(__require('./cowatch.js'));
    __exposeModuleFunctions(__require('./diagnostics.js'));
    __exposeModuleFunctions(__require('./webhook_tests.js'));
    __exposeModuleFunctions(__require('./arr.js'));
    __exposeModuleFunctions(__require('./tracker_auth.js'));
    __exposeModuleFunctions(__require('./webhook_inspector.js'));
    __exposeModuleFunctions(__require('./analytics_export.js'));
    __exposeModuleFunctions(__require('./watch_lists.js'));
    __exposeModuleFunctions(__require('./automation_rules.js'));
    __exposeModuleFunctions(__require('./command_palette.js'));
    __exposeModuleFunctions(__require('./stream.js'));
    window.OmniscrobbleModules = Object.freeze(__omniExports);
})();
