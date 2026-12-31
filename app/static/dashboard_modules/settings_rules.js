        import { apiFetch, apiJson, escapeHtml, isAdmin, isDemo } from './api.js';
        import { openUnlockModal } from './core.js';
        import { setStatusBanner } from './ui.js';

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

        export {
            addArrListSource,
            copyTautulliTemplate,
            deleteArrListSource,
            deleteMatchOverride,
            loadArrListSources,
            loadMatchOverrides,
            triggerKeepSafeSyncNow,
        };
