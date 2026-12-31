        import { apiFetch, isAdmin, isDemo } from './api.js';
        import { openUnlockModal } from './core.js';
        import {
            closeSettingsModal,
            fetchSettingsModalData,
            getCurrentSettingsData,
            setCurrentSettingsData,
        } from './settings.js';
        import { openSimklModal, startSimklPinFlow } from './tracker_auth.js';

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

        export {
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
            saveSyncCollectionSetting,
            toggleSyncCollectionFromSettings,
            toggleTrackerFromSettings,
        };
