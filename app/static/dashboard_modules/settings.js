        import { openAccountModal } from './accounts.js';
        import { apiFetch, apiJson, escapeHtml, isAdmin, isDemo, isMember } from './api.js';
        import { openUnlockModal } from './core.js';
        import { openSimklModal, startSimklPinFlow } from './tracker_auth.js';
        import { closeModal, hideStatusBanner, openModal, registerModal, setStatusBanner } from './ui.js';
        import {
            renderCardVisibilityPickers,
            renderThemePickers,
            updateAppearanceControls,
            updateDensityUI,
        } from './webhook_tests.js';

        let activeReconSettingsTab = 'plex';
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

        export async function startWebhookListen() {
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
        // Omniscrobble Unified Settings Hub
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
        let syncCollectionInfo = { override: null, environment: true, effective: true, source: 'environment' };
        let syncCollectionRequestSeq = 0;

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

        async function fetchSettingsModalData() {
            const url = isDemo ? '/api/settings?demo=true' : '/api/settings';
            const loadSeq = syncCollectionRequestSeq;
            try {
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to load settings');
                const raw = await res.json();
                const data = raw.settings || raw;
                currentSettingsData = data;

                if (loadSeq === syncCollectionRequestSeq) {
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
                    currentSettingsData = settings;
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

        async function toggleTrackerFromSettings(trk) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            if (currentSettingsData?.tracker_states?.[trk] === 'unconfigured') {
                const suffix = { anilist: 'token', tmdb: 'api-key', letterboxd: 'username' }[trk] || 'client-id';
                document.getElementById(`settings-${trk}-${suffix}`)?.focus();
                return;
            }
            const currentStatus = currentSettingsData?.trackers?.[trk] ?? true;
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
                    return `
                        <div class="u-background-bg-subtle u-border-1px-solid-1e293b u-border-radius-6px u-padding-6px-8px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
                            <div class="u-font-size-11px u-color-text-main"><strong>${escapeHtml(src.name || '')}</strong> <span class="u-color-text-muted">(${escapeHtml(meta)}${escapeHtml(tagsLabel)})</span></div>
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
            const statusEl = document.getElementById('settings-modal-status-msg');
            const sourceType = typeEl ? typeEl.value : 'trakt_watchlist';
            const name = nameEl ? nameEl.value.trim() : '';
            const target = targetEl ? targetEl.value.trim() : '';
            const tags = (tagsEl && tagsEl.value.trim())
                ? tagsEl.value.split(',').map(v => parseInt(v.trim(), 10)).filter(n => Number.isFinite(n) && n > 0)
                : [];
            const payload = { source_type: sourceType, name: name || sourceType, enabled: true, tags };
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

        export {
            addArrListSource,
            closeReconcileSettingsModal,
            closeSettingsModal,
            copySettingsField,
            copyTautulliTemplate,
            deleteArrListSource,
            deleteMatchOverride,
            filterHubTrackers,
            filterSettingsTrackers,
            loadArrListSources,
            loadMatchOverrides,
            openReconcileSettingsModal,
            openSettingsModal,
            previewFailureAlertPolicy,
            previewNotificationRoute,
            refreshNotificationIncidents,
            registerServerWebhook,
            resetExternalUrlOverride,
            resetFailureTrackerOverrides,
            resetNotificationIncident,
            resetSyncCollectionOverride,
            updateFailureTrackerEffectiveLabels,
            saveAllSettingsFromModal,
            saveAniListFromSettings,
            saveMalFromSettings,
            saveReconcileSettings,
            saveSimklCredsAndStartPin,
            sendNotificationRoutePreview,
            switchReconSettingsTab,
            switchSettingsServerSubTab,
            switchSettingsTab,
            testNotificationChannel,
            testReconcileConnection,
            testSettingsArrConnection,
            testSettingsServerConnection,
            toggleReconTokenVisibility,
            toggleServerFromSettings,
            toggleSyncCollectionFromSettings,
            toggleTrackerFromSettings,
            triggerKeepSafeSyncNow,
            triggerUpcomingDropCheck,
            triggerWeeklyDigestNow,
        };
