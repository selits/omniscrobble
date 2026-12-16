        import {
            apiFetch,
            apiJson,
            encodeURIComponentForInlineJs,
            escapeHtml,
            isAbortError,
            isAdmin,
            isDemo,
        } from './api.js';
        import { updateSetupChecklist } from './command_palette.js';
        import { openUnlockModal } from './core.js';
        import { fetchPlayback } from './playback.js';
        import { confirmAction, paginateList, renderDecisionTrace } from './ui.js';

        let allEvents = null;
        let eventsCurrentPage = 1;
        let eventsPageSize = 10;
        let refreshTimer = null;
        const activityFilters = { type: 'all', status: 'all', search: '', user: '' };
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

        export function toggleQueueInspector(open) {
            clearInterval(queueCountdownTimer);
            if (open) {
                loadQueueInspector();
                queueCountdownTimer = setInterval(updateQueueCountdowns, 1000);
            }
        }

        export async function loadQueueInspector(pageChange = 0) {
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
                        item.status.replace('confirm_required', 'confirmation required'),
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

        export function getAllEvents() {
            return allEvents;
        }

        Object.defineProperty(window, 'allEvents', {
            configurable: true,
            get: () => allEvents,
            set: (value) => { allEvents = value; },
        });

        function setActivityFilter(group, value, button) {
            activityFilters[group] = value;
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

        function getFilteredActivityEvents(events) {
            return events.filter((ev) => {
                const type = String(ev.type || ev.media_payload?.media_type || '').toLowerCase();
                if (activityFilters.user && String(ev.user || '') !== activityFilters.user) return false;
                if (activityFilters.type === 'movie' && !['movie', 'film'].includes(type)) return false;
                if (activityFilters.type === 'tv' && !['episode', 'show', 'series', 'tv'].includes(type)) return false;
                if (activityFilters.type === 'anime' && !(ev.is_anime || ev.media_payload?.is_anime || type.includes('anime'))) return false;
                const deliveryStatus = String(ev.delivery_status || '').toLowerCase();
                const status = String(ev.result_status || '').toLowerCase();
                const trackerStates = Object.values(ev.tracker_delivery || {});
                if (activityFilters.status === 'queued' && deliveryStatus !== 'queued' && status !== 'queued' && !trackerStates.includes('queued')) return false;
                if (activityFilters.status === 'failed' && !(deliveryStatus === 'failed' || deliveryStatus === 'partial' || status === 'error' || status === 'failed' || status === '429' || /^4\d\d$/.test(status) || /^5\d\d$/.test(status) || trackerStates.includes('failed'))) return false;
                if (activityFilters.status === 'success' && !(deliveryStatus === 'success' || status === 'ok' || status === 'success' || status === '200' || status === '201' || trackerStates.includes('success'))) return false;
                if (activityFilters.search) {
                    const haystack = `${ev.title || ''} ${ev.user || ''}`.toLowerCase();
                    if (!haystack.includes(activityFilters.search)) return false;
                }
                return true;
            });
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
            if (clean === 'scrobble_stop') return 'scrobble';
            if (clean === 'mark_watched') return 'scrobble';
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

            if (stat === 'ok' || stat === '200' || stat === '201') {
                let label = '✓ OK';
                let tooltip = 'Action successful';
                if (cleanAct === 'scrobble' || rawAct.startsWith('mark_watched') || rawAct.startsWith('scrobble_stop')) {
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

            if (stat === 'error' || stat === '500' || stat === '502' || stat === '503' || stat === '504') {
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
                const title = `${label}: ${state[1]}`;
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
            const colSpan = isAdmin ? 7 : 6;
            const allItems = allEvents || [];
            const items = getFilteredActivityEvents(allItems);
            const total = items.length;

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

            const paged = paginateList(items, eventsCurrentPage, eventsPageSize);
            eventsCurrentPage = paged.page;
            const { totalPages, start: startIdx, end: endIdx, items: pageEvents } = paged;

            if (pageInfo) pageInfo.textContent = `Showing ${startIdx + 1}–${endIdx} of ${total} events`;
            if (pageNum) pageNum.textContent = `Page ${eventsCurrentPage} of ${totalPages}`;
            if (prevBtn) prevBtn.disabled = eventsCurrentPage <= 1;
            if (nextBtn) nextBtn.disabled = eventsCurrentPage >= totalPages;

            let html = '';
            for (const ev of pageEvents) {
                let actionBtns = '';
                if (isAdmin) {
                    const eventId = String(ev.event_id || '');
                    if (eventId) {
                        actionBtns += `<button type="button" data-event-detail-toggle="${escapeHtml(eventId)}" aria-expanded="false" aria-controls="event-details-${escapeHtml(eventId)}" onclick="toggleEventDetails('${escapeHtml(eventId)}')" class="btn-sm activity-row-button" title="View per-destination delivery details">Details</button>`;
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
                }

                const rawAction = ev.action || '';
                const cleanAction = formatActionLabel(rawAction);
                const prog = ev.progress ? String(ev.progress).trim() : '';
                let actionText = cleanAction;
                if (prog && !cleanAction.includes(prog) && !cleanAction.includes('(') && cleanAction.toLowerCase() !== 'collection' && cleanAction.toLowerCase() !== 'ignored') {
                    actionText = `${cleanAction} (${prog})`;
                }

                const rowClass = ['activity-row', activityFreshKeys.has(activityEventKey(ev)) ? 'activity-row-enter' : ''].filter(Boolean).join(' ');
                html += `
                <tr class="${rowClass}">
                    <td class="activity-time" data-label="When">${escapeHtml(ev.timestamp)}</td>
                    <td class="activity-title" data-label="Title">${escapeHtml(ev.title)}</td>
                    <td data-label="Type"><span class="activity-type">${escapeHtml(ev.type)}</span></td>
                    <td class="activity-user" data-label="User"><div class="activity-user-content">${serverBadge}<span>${escapeHtml(ev.user)}</span></div></td>
                    <td data-label="Action"><div class="activity-action-content"><span class="activity-action">${escapeHtml(actionText)}</span>${memberRule}${memberTrace}</div></td>
                    <td data-label="Status"><div class="activity-status-group">${statusBadgeHtml}${renderTrackerDeliveryBadges(ev.tracker_delivery)}</div></td>
                    ${actionCol}
                </tr>`;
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
            }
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
            const effectiveSize = eventsPageSize === 'all' ? (allEvents ? allEvents.length : 1) : parseInt(eventsPageSize, 10);
            const totalPages = Math.max(1, Math.ceil((allEvents ? allEvents.length : 0) / effectiveSize));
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

        export function toggleAutoRefresh(cb) {
            const val = cb.checked ? 'true' : 'false';
            localStorage.setItem('omniscrobble_auto_refresh', val);
            localStorage.setItem('plex_trakt_auto_refresh', val);
            if (cb.checked) {
                refreshTimer = setInterval(fetchEvents, 30000);
            } else {
                if (refreshTimer) clearInterval(refreshTimer);
                refreshTimer = null;
            }
        }

        const savedAutoRefresh = localStorage.getItem('omniscrobble_auto_refresh') || localStorage.getItem('plex_trakt_auto_refresh');
        if (savedAutoRefresh === 'true') {
            const toggle = document.getElementById('auto-refresh-toggle');
            if (toggle) toggle.checked = true;
            refreshTimer = setInterval(fetchEvents, 30000);
        }

        export {
            changeEventsPageSize,
            clearHistory,
            fetchEvents,
            nextEventsPage,
            prevEventsPage,
            renderRows,
            retryEventDelivery,
            retryQueue,
            setActivityFilter,
            setActivitySearch,
            setActivityUser,
            toggleEventDetails,
        };
