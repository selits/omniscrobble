        import { openAccountModal } from './accounts.js';
        import { apiFetch, apiJson, escapeHtml, isAdmin, isDemo, isMember } from './api.js';
        import { openUnlockModal } from './core.js';
        import { closeModal, hideStatusBanner, openModal, registerModal } from './ui.js';
        import {
            renderCardVisibilityPickers,
            renderThemePickers,
            updateAppearanceControls,
            updateDensityUI,
        } from './webhook_tests.js';

        import {
            FAILURE_ALERT_CATEGORIES,
            FAILURE_ALERT_DEFAULTS,
            FAILURE_TRACKERS,
            previewFailureAlertPolicy,
            previewNotificationRoute,
            refreshNotificationIncidents,
            resetFailureTrackerOverrides,
            resetNotificationIncident,
            sendNotificationRoutePreview,
            testNotificationChannel,
            triggerUpcomingDropCheck,
            triggerWeeklyDigestNow,
            updateFailureTrackerEffectiveLabels,
        } from './settings_notifications.js';
        import {
            closeReconcileSettingsModal,
            openReconcileSettingsModal,
            saveReconcileSettings,
            switchReconSettingsTab,
            testReconcileConnection,
            toggleReconTokenVisibility,
        } from './settings_reconcile.js';
        import {
            addArrListSource,
            copyTautulliTemplate,
            deleteArrListSource,
            deleteMatchOverride,
            loadArrListSources,
            loadMatchOverrides,
            triggerKeepSafeSyncNow,
        } from './settings_rules.js';
        import {
            confirmLetterboxdCsvImport,
            filterHubTrackers,
            filterSettingsTrackers,
            getSyncCollectionRequestSeq,
            previewLetterboxdImportFile,
            renderSyncCollectionControl,
            resetSyncCollectionOverride,
            saveAniListFromSettings,
            saveMalFromSettings,
            saveSimklCredsAndStartPin,
            toggleSyncCollectionFromSettings,
            toggleTrackerFromSettings,
        } from './settings_trackers.js';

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

        export {
            dismissFirstRunWizard,
            enableWizardServer,
            getCurrentSettingsData,
            setCurrentSettingsData,
            addArrListSource,
            closeReconcileSettingsModal,
            closeSettingsModal,
            confirmLetterboxdCsvImport,
            copySettingsField,
            copyTautulliTemplate,
            deleteArrListSource,
            deleteMatchOverride,
            fetchSettingsModalData,
            filterHubTrackers,
            filterSettingsTrackers,
            loadArrListSources,
            loadMatchOverrides,
            openReconcileSettingsModal,
            openSettingsModal,
            previewFailureAlertPolicy,
            previewLetterboxdImportFile,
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
