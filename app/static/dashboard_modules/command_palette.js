        import {
            fetchEvents,
            getAllEvents,
            isFailedEvent,
            retryQueue,
            setActivityFilter,
            setActivitySearch,
            setActivityUser,
        } from './activity.js';
        import { apiFetch, appUrl, isAdmin, isDemo } from './api.js';
        import { openAddArrModal } from './arr.js';
        import { fetchUpNext } from './up_next.js';
        import { loadAutomationRules } from './automation_rules.js';
        import { openManualScrobbleModal } from './core.js';
        import { loadBackupSnapshotStatus } from './cowatch.js';
        import { openLogsModal } from './diagnostics.js';
        import { openIncognitoControls } from './incognito.js';
        import { openSettingsModal, refreshNotificationIncidents } from './settings.js';
        import { updateDynamicSubtitle } from './tracker_auth.js';
        import { closeModal, isModalOpen, openModal, registerModal } from './ui.js';
        import { openWebhookDebuggerModal } from './webhook_inspector.js';
        import { applyDashboardCardLayout, openReconcileModal, openThemeModal, workspaceCards } from './webhook_tests.js';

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

        export {
            closeCommandPalette,
            dismissSetupChecklist,
            handleCommandPaletteKeydown,
            initModalAccessibility,
            openCommandPalette,
            openListenerRecovery,
            openQueueRecovery,
            openTrackerRecovery,
            refreshRecoveryChecks,
            renderCommandPalette,
            restoreSetupChecklist,
            switchWorkspace,
            toggleCommandPalette,
            updateSetupChecklist,
        };
