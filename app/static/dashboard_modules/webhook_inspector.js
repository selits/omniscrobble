        import {
            apiFetch,
            apiJson,
            encodeURIComponentForInlineJs,
            escapeHtml,
            isAbortError,
            isAdmin,
            isDemo,
        } from './api.js';
        import { openFixMatchWithPrefill } from './activity.js';
        import { openUnlockModal } from './core.js';
        import { closeDiagnosticsDrawer, openDiagnosticsDrawer } from './diagnostics.js';
        import { confirmAction, renderDecisionTrace, summarizeDecisionTrace } from './ui.js';
        import { openTestWebhookModal, toggleTestMediaFields } from './webhook_tests.js';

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

        export {
            clearDebugWebhooks,
            closeWebhookDebuggerModal,
            copyVisibleWebhookPayloads,
            filterDebugWebhooks,
            loadDebugWebhooks,
            openFixMatchFromWebhook,
            openWebhookDebuggerModal,
            renderDebugWebhooksList,
            replayPayloadFromDebugger,
            togglePayloadViewer,
        };
