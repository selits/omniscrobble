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
        import { setLiveStreamEnabled } from './stream.js';
        import { closeModal, confirmAction, openModal, paginateList, renderDecisionTrace, setStatusBanner } from './ui.js';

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

        export function toggleAutoRefresh(cb) {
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

        export {
            applyFixMatchCandidate,
            changeEventsPageSize,
            clearHistory,
            closeFixMatchModal,
            fetchEvents,
            isFailedEvent,
            nextEventsPage,
            openFixMatchModal,
            openFixMatchWithPrefill,
            prevEventsPage,
            renderRows,
            retryEventDelivery,
            retryQueue,
            searchFixMatchCatalog,
            setActivityFilter,
            setActivitySearch,
            setActivityUser,
            submitFixMatchResend,
            toggleActivityGroup,
            toggleEventDetails,
            toggleFixMatchFields,
        };
