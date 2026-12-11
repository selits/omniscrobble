        import { escapeHtml } from './api.js';

        const modalRegistry = new Map();
        const closingModals = new Set();

        function resolveElement(target) {
            if (!target) return null;
            return typeof target === 'string' ? document.getElementById(target) : target;
        }

        export function registerModal(modalId, options = {}) {
            if (!modalId) return;
            modalRegistry.set(modalId, {
                onClose: typeof options.onClose === 'function' ? options.onClose : null,
            });
        }

        export function openModal(modalId, options = {}) {
            const modal = resolveElement(modalId);
            if (!modal) return null;
            modal.style.display = options.display || 'flex';
            return modal;
        }

        export function closeModal(modalId) {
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

        export function isModalOpen(modalId) {
            const modal = resolveElement(modalId);
            if (!modal) return false;
            return modal.style.display !== '' && modal.style.display !== 'none';
        }

        export function closeAllModals() {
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

        export function setStatusBanner(target, message, options = {}) {
            const el = resolveElement(target);
            if (!el) return;
            const tone = options.tone || 'info';
            const palette = STATUS_BANNER_STYLES[tone] || STATUS_BANNER_STYLES.info;
            el.style.display = options.display || 'block';
            el.style.background = palette.bg;
            el.style.color = palette.color;
            el.textContent = String(message ?? '');
        }

        export function hideStatusBanner(target) {
            const el = resolveElement(target);
            if (el) el.style.display = 'none';
        }

        export function setStatusText(target, message) {
            const el = resolveElement(target);
            if (el) el.textContent = String(message ?? '');
        }

        export function confirmAction(message) {
            return window.confirm(String(message ?? ''));
        }

        export function syncSelectionState({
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

        export function toggleAllSelection({ checkboxSelector, checked, selectedIds, getId }) {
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

        export function filterElementsByQuery(selector, query, options = {}) {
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

        export function paginateList(items, currentPage, pageSize) {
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

        export function summarizeDecisionTrace(trace) {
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

        export function renderDecisionTrace(trace, { showLabel = true } = {}) {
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
