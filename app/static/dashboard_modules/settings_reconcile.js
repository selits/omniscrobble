        import { apiFetch, isAdmin, isDemo } from './api.js';
        import { openUnlockModal } from './core.js';
        import { closeModal, openModal, setStatusBanner } from './ui.js';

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

        export {
            closeReconcileSettingsModal,
            fetchReconcileSettings,
            openReconcileSettingsModal,
            saveReconcileSettings,
            switchReconSettingsTab,
            testReconcileConnection,
            toggleReconTokenVisibility,
        };
