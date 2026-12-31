        import { apiFetch, escapeHtml, isAdmin, isDemo } from './api.js';
        import { openUnlockModal } from './core.js';
        import { closeModal, openModal, registerModal } from './ui.js';

        registerModal('arr-modal');
        registerModal('add-arr-modal');

        // Arr Watchlist Automation & Ecosystem
        export function openArrModal() {
            openModal('arr-modal');
            fetchArrStatus();
        }

        let arrAddType = 'series';
        let arrAddCandidate = null;
        let arrAddTimer = null;
        let arrAddConfig = null;
        let arrAddConfigPromise = null;
        let arrReleaseContext = null;
        let arrReleasesRaw = [];
        let arrReleasesVisible = [];
        let arrReleaseRequestSeq = 0;
        export function loadArrAddConfig(forceRefresh = false) {
            if (forceRefresh) { arrAddConfig = null; arrAddConfigPromise = null; }
            if (arrAddConfig) return Promise.resolve(arrAddConfig);
            if (!arrAddConfigPromise) {
                arrAddConfigPromise = apiFetch('/api/arr/config' + (isDemo ? '?demo=true' : ''))
                    .then(async response => {
                        const data = await response.json();
                        if (!response.ok) throw new Error(data.detail || 'Could not load Sonarr/Radarr options');
                        arrAddConfig = data;
                        const label = document.getElementById('arr-add-cowatch-label');
                        if (label && data.co_watch_user) label.textContent = `Enable Co-Watching with @${data.co_watch_user} (optional)`;
                        updateArrAddOptionVisibility();
                        return data;
                    })
                    .catch(error => { arrAddConfigPromise = null; throw error; });
            }
            return arrAddConfigPromise;
        }

        function updateArrAddOptionVisibility() {
            const wrap = document.getElementById('arr-add-cowatch-wrap');
            if (wrap) wrap.style.display = arrAddType === 'series' && Boolean(arrAddConfig && arrAddConfig.co_watch_user) ? 'inline-flex' : 'none';
            const minAvailWrap = document.getElementById('arr-add-min-availability-wrap');
            if (minAvailWrap) minAvailWrap.style.display = arrAddType === 'movie' ? 'inline-flex' : 'none';
        }
        function openAddArrModal(mediaType, initialTerm) {
            if (!isAdmin && !isDemo) { openUnlockModal(); return; }
            openModal('add-arr-modal');
            const searchInput = document.getElementById('arr-add-search');
            if (mediaType === 'series' || mediaType === 'movie') setArrAddType(mediaType);
            if (initialTerm) searchInput.value = initialTerm;
            else if (!mediaType) searchInput.value = '';
            searchInput.focus();
            loadArrAddConfig().catch(error => {
                const message = document.getElementById('arr-add-message');
                if (message) message.textContent = error.message;
            });
            if (!mediaType) setArrAddType('series');
            if (initialTerm) scheduleArrLookup();
        }
        function closeAddArrModal() { closeModal('add-arr-modal'); }
        function setArrAddType(type) {
            arrAddType = type; arrAddCandidate = null;
            document.getElementById('arr-kind-series').style.background = type === 'series' ? 'var(--accent-hover)' : 'var(--bg-surface)';
            document.getElementById('arr-kind-movie').style.background = type === 'movie' ? 'var(--accent-hover)' : 'var(--bg-surface)';
            updateArrAddOptionVisibility();
            document.getElementById('arr-add-monitor-mode-wrap').style.display = type === 'series' ? 'inline-flex' : 'none';
            document.getElementById('arr-add-options').style.display = 'none';
            closeArrReleasePicker();
            scheduleArrLookup();
        }
        function scheduleArrLookup() { clearTimeout(arrAddTimer); arrAddTimer = setTimeout(fetchArrCandidates, 350); }
        async function fetchArrCandidates() {
            const term = document.getElementById('arr-add-search').value.trim();
            const box = document.getElementById('arr-add-results');
            if (!term) { box.innerHTML = ''; return; }
            box.innerHTML = '<div class="u-color-text-muted u-padding-10px">Searching…</div>';
            try {
                const res = await apiFetch(`/api/arr/lookup?type=${arrAddType}&term=${encodeURIComponent(term)}${isDemo ? '&demo=true' : ''}`);
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || 'Search failed');
                if (!data.results.length) { box.innerHTML = '<div class="u-color-text-muted u-padding-10px">No results found (or this service is not configured).</div>'; return; }
                box.innerHTML = data.results.map((item, i) => {
                    const poster = /^https?:\/\//i.test(item.poster_url || '') ? `<img src="${escapeHtml(item.poster_url)}" alt="" loading="lazy" class="u-width-48px u-height-68px u-object-fit-cover u-border-radius-5px u-background-bg-surface">` : `<span class="u-font-size-24px u-width-48px u-text-align-center u-align-self-center">${arrAddType === 'series' ? '📺' : '🎬'}</span>`;
                    const studio = item.network ? `<small class="u-display-block u-color-accent-color">${escapeHtml(item.network)}</small>` : '';
                    if (item.in_library && item.library_id) {
                        return `<div class="arr-candidate-button is-in-library" style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center;">${poster}<span class="u-flex-1 u-min-width-180px"><strong>${escapeHtml(item.title)}${item.year ? ` (${escapeHtml(String(item.year))})` : ''}</strong>${studio}<small class="u-display-block u-color-text-muted">${escapeHtml(item.overview || '')}</small></span><span style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center;"><span class="arr-candidate-status is-in-library">In Library</span><button type="button" class="btn-sm u-background-0369a1 u-color-fff" onclick="openArrReleasePickerFromCandidate(${i})">🔍 Pick Release</button></span></div>`;
                    }
                    return `<button onclick="selectArrCandidate(${i})" ${item.in_library ? 'disabled' : ''} class="arr-candidate-button${item.in_library ? ' is-in-library' : ''}">${poster}<span><strong>${escapeHtml(item.title)}${item.year ? ` (${escapeHtml(String(item.year))})` : ''}</strong>${studio}<small class="u-display-block u-color-text-muted">${escapeHtml(item.overview || '')}</small></span><span class="arr-candidate-status${item.in_library ? ' is-in-library' : ''}">${item.in_library ? 'In Library' : 'Select'}</span></button>`;
                }).join('');
                window.arrAddResults = data.results;
            } catch (err) { box.innerHTML = `<div class="u-color-f87171 u-padding-10px">${escapeHtml(err.message)}</div>`; }
        }
        async function selectArrCandidate(index) {
            arrAddCandidate = window.arrAddResults[index];
            const message = document.getElementById('arr-add-message');
            message.style.color = 'var(--text-muted)';
            message.textContent = 'Loading service options…';
            let config;
            try { config = await loadArrAddConfig(); }
            catch (error) { message.style.color = 'var(--status-error)'; message.textContent = error.message; return; }
            const opts = config[arrAddType === 'series' ? 'sonarr' : 'radarr'];
            if (!opts || !opts.configured) { document.getElementById('arr-add-message').textContent = 'Configure this service in Settings first.'; return; }
            const fill = (id, rows, key, labelKey, defaultValue) => {
                const el = document.getElementById(id); el.innerHTML = (rows || []).map(x => `<option value="${escapeHtml(String(x[key] ?? ''))}" ${String(x[key]) === String(defaultValue) ? 'selected' : ''}>${escapeHtml(String(x[labelKey] || x[key]))}</option>`).join('');
            };
            fill('arr-add-root', opts.root_folders, 'path', 'path', opts.default_root || (opts.root_folders[0] || {}).path);
            fill('arr-add-profile', opts.quality_profiles, 'id', 'name', opts.default_profile || (opts.quality_profiles[0] || {}).id);
            const searchNowEl = document.getElementById('arr-add-search-now');
            if (searchNowEl) searchNowEl.checked = config.search_on_add !== false;
            const tagsWrap = document.getElementById('arr-add-tags-wrap');
            const tagsEl = document.getElementById('arr-add-tags');
            const tags = Array.isArray(opts.tags) ? opts.tags : [];
            if (tagsWrap && tagsEl) {
                if (tags.length > 0) {
                    tagsEl.innerHTML = tags.map(tag => `<label class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-9999px u-padding-2px-8px u-font-size-11px u-color-text-heading u-cursor-pointer"><input type="checkbox" class="arr-add-tag-check" value="${escapeHtml(String(tag.id))}"> ${escapeHtml(String(tag.label || tag.id))}</label>`).join('');
                    tagsWrap.style.display = 'block';
                } else {
                    tagsEl.innerHTML = '';
                    tagsWrap.style.display = 'none';
                }
            }
            updateArrAddOptionVisibility();
            document.getElementById('arr-add-selected').textContent = `${arrAddCandidate.title}${arrAddCandidate.year ? ` (${arrAddCandidate.year})` : ''}`;
            document.getElementById('arr-add-message').textContent = '';
            document.getElementById('arr-add-cowatch').checked = false;
            document.getElementById('arr-add-options').style.display = 'block';
            closeArrReleasePicker();
        }
        async function submitArrAdd(pickRelease = false) {
            if (!arrAddCandidate) return;
            const btn = document.getElementById('arr-add-submit');
            const pickBtn = document.getElementById('arr-add-pick-submit');
            const msg = document.getElementById('arr-add-message');
            if (btn) btn.disabled = true;
            if (pickBtn) pickBtn.disabled = true;
            msg.style.color = 'var(--text-muted)';
            msg.textContent = 'Adding…';
            const selectedTags = Array.from(document.querySelectorAll('#arr-add-tags .arr-add-tag-check:checked'))
                .map(el => Number(el.value))
                .filter(n => Number.isFinite(n) && n > 0);
            const payload = {
                type: arrAddType,
                item_data: arrAddCandidate.payload,
                root_folder_path: document.getElementById('arr-add-root').value,
                quality_profile_id: Number(document.getElementById('arr-add-profile').value),
                monitored: document.getElementById('arr-add-monitored').checked,
                monitor_option: document.getElementById('arr-add-monitor-mode').value,
                search_now: pickRelease ? false : document.getElementById('arr-add-search-now').checked,
                enable_cowatch: arrAddType === 'series' && document.getElementById('arr-add-cowatch').checked,
                tags: selectedTags,
            };
            if (arrAddType === 'movie') {
                const minAvailEl = document.getElementById('arr-add-min-availability');
                if (minAvailEl && minAvailEl.value) payload.minimum_availability = minAvailEl.value;
            }
            try {
                const res = await apiFetch('/api/arr/add' + (isDemo ? '?demo=true' : ''), {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
                const data = await res.json(); if (!res.ok) throw new Error(data.detail || 'Addition failed');
                const safeUrl = data.item_url && /^https?:\/\//i.test(data.item_url) ? data.item_url : null;
                const svcLabel = escapeHtml(data.service || (arrAddType === 'series' ? 'Sonarr' : 'Radarr'));
                const openHtml = safeUrl ? ` <a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="u-color-accent-color u-text-decoration-underline">Open in ${svcLabel} ↗</a>` : '';
                msg.style.color = 'var(--status-playing)';
                msg.innerHTML = `${data.cowatch_enrolled ? 'Added and enrolled in Co-Watch.' : 'Added successfully.'}${openHtml}`;
                document.getElementById('arr-add-options').style.display = 'none';
                if (pickRelease && data.item_id) {
                    openArrReleasePicker(arrAddType, data.item_id, arrAddCandidate.title, safeUrl);
                }
            } catch (err) { msg.style.color = 'var(--status-error)'; msg.textContent = err.message; }
            finally {
                if (btn) btn.disabled = false;
                if (pickBtn) pickBtn.disabled = false;
            }
        }

        function _formatBytesGb(bytes) {
            const num = Number(bytes || 0);
            if (!Number.isFinite(num) || num <= 0) return '—';
            if (num >= 1024 ** 3) return `${(num / 1024 ** 3).toFixed(2)} GB`;
            return `${(num / 1024 ** 2).toFixed(0)} MB`;
        }

        function openArrReleasePicker(mediaType, itemId, title, itemUrl = null) {
            arrReleaseContext = { mediaType, itemId: Number(itemId), title: String(title || ''), itemUrl: itemUrl || null };
            const picker = document.getElementById('arr-release-picker');
            const titleEl = document.getElementById('arr-release-title');
            const openLink = document.getElementById('arr-release-open-link');
            const seasonWrap = document.getElementById('arr-release-season-wrap');
            const seasonInput = document.getElementById('arr-release-season');
            if (titleEl) titleEl.textContent = arrReleaseContext.title;
            if (openLink) {
                if (itemUrl && /^https?:\/\//i.test(itemUrl)) {
                    openLink.href = itemUrl;
                    openLink.textContent = `Open in ${mediaType === 'series' ? 'Sonarr' : 'Radarr'} ↗`;
                    openLink.style.display = 'inline-flex';
                } else {
                    openLink.style.display = 'none';
                }
            }
            if (seasonWrap) seasonWrap.style.display = mediaType === 'series' ? 'inline-flex' : 'none';
            if (seasonInput) seasonInput.value = '';
            if (picker) picker.style.display = 'block';
            reloadArrReleases();
        }

        function openArrReleasePickerFromCandidate(index) {
            const item = (window.arrAddResults || [])[index];
            if (!item || !item.library_id) return;
            openArrReleasePicker(arrAddType, item.library_id, item.title || '', null);
        }

        function closeArrReleasePicker() {
            arrReleaseRequestSeq += 1;
            arrReleaseContext = null;
            arrReleasesRaw = [];
            arrReleasesVisible = [];
            const picker = document.getElementById('arr-release-picker');
            if (picker) picker.style.display = 'none';
        }

        async function reloadArrReleases() {
            if (!arrReleaseContext) return;
            const requestId = ++arrReleaseRequestSeq;
            const statusEl = document.getElementById('arr-release-status');
            const listEl = document.getElementById('arr-release-list');
            if (statusEl) {
                statusEl.style.color = 'var(--text-muted)';
                statusEl.textContent = 'Searching indexers…';
            }
            if (listEl) listEl.innerHTML = '';
            const params = new URLSearchParams({
                type: arrReleaseContext.mediaType,
                item_id: String(arrReleaseContext.itemId),
            });
            const seasonInput = document.getElementById('arr-release-season');
            if (arrReleaseContext.mediaType === 'series' && seasonInput && seasonInput.value.trim() !== '') {
                params.set('season_number', seasonInput.value.trim());
            }
            if (isDemo) params.set('demo', 'true');
            try {
                const res = await apiFetch(`/api/arr/releases?${params.toString()}`);
                const data = await res.json();
                if (requestId !== arrReleaseRequestSeq) return;
                if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not load releases');
                arrReleasesRaw = Array.isArray(data.releases) ? data.releases : [];
                filterAndRenderArrReleases();
            } catch (err) {
                if (requestId !== arrReleaseRequestSeq) return;
                if (statusEl) {
                    statusEl.style.color = 'var(--status-error)';
                    statusEl.textContent = err.message || 'Could not load releases';
                }
            }
        }

        function filterAndRenderArrReleases() {
            const statusEl = document.getElementById('arr-release-status');
            const listEl = document.getElementById('arr-release-list');
            if (!listEl) return;
            const sortBy = document.getElementById('arr-release-sort')?.value || 'best';
            const maxGbRaw = document.getElementById('arr-release-max-gb')?.value || '';
            const maxBytes = maxGbRaw.trim() !== '' && Number(maxGbRaw) > 0 ? Number(maxGbRaw) * (1024 ** 3) : null;
            const minSeedRaw = document.getElementById('arr-release-min-seeders')?.value || '';
            const minSeeders = minSeedRaw.trim() !== '' && Number(minSeedRaw) >= 0 ? Number(minSeedRaw) : null;
            const hideRejected = Boolean(document.getElementById('arr-release-hide-rejected')?.checked);

            let items = arrReleasesRaw.filter(rel => {
                if (hideRejected && rel.rejected) return false;
                if (maxBytes !== null && Number(rel.size_bytes || 0) > maxBytes) return false;
                if (minSeeders !== null && rel.seeders !== null && rel.seeders !== undefined && Number(rel.seeders) < minSeeders) return false;
                return true;
            });

            items = items.slice().sort((a, b) => {
                if (sortBy === 'seeders') return Number(b.seeders ?? -1) - Number(a.seeders ?? -1);
                if (sortBy === 'size_asc') return Number(a.size_bytes || 0) - Number(b.size_bytes || 0);
                if (sortBy === 'size_desc') return Number(b.size_bytes || 0) - Number(a.size_bytes || 0);
                if (sortBy === 'cf_score') return Number(b.custom_format_score || 0) - Number(a.custom_format_score || 0);
                if (Boolean(a.rejected) !== Boolean(b.rejected)) return a.rejected ? 1 : -1;
                const cfDiff = Number(b.custom_format_score || 0) - Number(a.custom_format_score || 0);
                if (cfDiff !== 0) return cfDiff;
                return Number(b.seeders ?? -1) - Number(a.seeders ?? -1);
            });

            if (statusEl) {
                statusEl.style.color = 'var(--text-muted)';
                statusEl.textContent = `Showing ${items.length} of ${arrReleasesRaw.length} release(s).`;
            }
            arrReleasesVisible = items;
            if (!items.length) {
                listEl.innerHTML = '<div class="u-color-text-muted u-font-size-12px u-padding-10px">No releases match the current filters.</div>';
                return;
            }
            listEl.innerHTML = items.map((rel, idx) => {
                const sizeLabel = _formatBytesGb(rel.size_bytes);
                const peersLabel = rel.seeders !== null && rel.seeders !== undefined
                    ? `${rel.seeders}S / ${rel.leechers ?? 0}L`
                    : (rel.protocol || 'usenet');
                const cf = Number(rel.custom_format_score || 0);
                const cfBadge = cf !== 0 ? ` • CF ${cf > 0 ? '+' : ''}${cf}` : '';
                const rejText = rel.rejected && Array.isArray(rel.rejections) && rel.rejections.length
                    ? `<div class="u-color-f87171 u-font-size-11px u-margin-top-2px">⚠ ${escapeHtml(rel.rejections.join('; '))}</div>`
                    : '';
                const canGrab = Boolean(rel.guid && Number(rel.indexer_id) > 0);
                const disabledAttr = canGrab ? '' : ' disabled title="Indexer did not provide a grab identifier"';
                return `<div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-6px u-padding-8px-10px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
                    <div class="u-flex-1 u-min-width-180px">
                        <div class="u-color-text-main u-font-size-12px u-font-weight-600" style="word-break: break-word;">${escapeHtml(rel.title || '')}</div>
                        <div class="u-color-text-muted u-font-size-11px u-margin-top-2px">${escapeHtml(rel.quality || 'Unknown')} • ${escapeHtml(sizeLabel)} • ${escapeHtml(peersLabel)} • ${escapeHtml(rel.indexer || '')}${escapeHtml(cfBadge)}</div>
                        ${rejText}
                    </div>
                    <button type="button" id="arr-grab-btn-${idx}"${disabledAttr} onclick="grabArrRelease(${idx}, this)" class="btn-sm ${rel.rejected || !canGrab ? 'u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading' : 'u-background-10b981 u-color-fff'} u-font-weight-600">Grab</button>
                </div>`;
            }).join('');
        }

        async function grabArrRelease(index, btn) {
            const rel = arrReleasesVisible[index];
            if (!arrReleaseContext || !rel || !rel.guid || !(Number(rel.indexer_id) > 0)) return;
            const statusEl = document.getElementById('arr-release-status');
            if (btn) { btn.disabled = true; btn.textContent = 'Grabbing…'; }
            try {
                const res = await apiFetch('/api/arr/releases/grab' + (isDemo ? '?demo=true' : ''), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        type: arrReleaseContext.mediaType,
                        guid: String(rel.guid),
                        indexer_id: Number(rel.indexer_id),
                    }),
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || 'Could not grab release');
                if (btn) btn.textContent = '✓ Sent';
                if (statusEl) {
                    statusEl.style.color = 'var(--status-playing)';
                    statusEl.textContent = `Release sent to ${data.service || 'service'}.`;
                }
            } catch (err) {
                if (btn) { btn.disabled = false; btn.textContent = 'Grab'; }
                if (statusEl) {
                    statusEl.style.color = 'var(--status-error)';
                    statusEl.textContent = err.message || 'Could not grab release';
                }
            }
        }

        function closeArrModal() {
            closeModal('arr-modal');
        }

        async function fetchArrStatus() {
            const container = document.getElementById('arr-modal-content');
            const badge = document.getElementById('arr-modal-status-badge');
            try {
                const url = isDemo ? '/api/arr/status?demo=true' : '/api/arr/status';
                const res = await apiFetch(url);
                if (!res.ok) throw new Error('Failed to fetch status');
                const data = await res.json();
                renderArrModalContent(data);
                if (badge) {
                    badge.innerText = data.is_syncing ? 'Syncing...' : 'Ready';
                    badge.style.color = data.is_syncing ? 'var(--status-paused)' : 'var(--status-finished)';
                }
            } catch (err) {
                if (container) container.innerHTML = `<div class="u-color-f87171 u-text-align-center u-padding-16px">Failed to load Arr status: ${escapeHtml(err.message)}</div>`;
            }
        }

        function renderArrModalContent(data) {
            const container = document.getElementById('arr-modal-content');
            if (!container) return;
            const res = data.last_result;
            if (!res || !res.items || res.items.length === 0) {
                container.innerHTML = '<div class="u-color-text-muted u-text-align-center u-padding-24px u-font-size-13px">No items processed in the most recent sync. Click "Sync Watchlist Now" to poll Trakt.</div>';
                return;
            }

            let htmlStr = '';
            for (const item of res.items) {
                const isAdded = item.status === 'added';
                const stText = isAdded ? 'Added' : (item.reason || 'Skipped');
                const appName = item.app || (item.type === 'movie' ? 'Radarr' : 'Sonarr');
                const yearStr = item.year ? ` (${escapeHtml(item.year)})` : '';
                const typeIcon = item.type === 'movie' ? '🍿' : '📺';

                htmlStr += `
                <div class="u-background-bg-page u-border-1px-solid-var-border-color u-border-radius-8px u-padding-10px-14px u-display-flex u-justify-content-space-between u-align-items-center u-flex-wrap-wrap u-gap-8px">
                    <div class="u-display-flex u-align-items-center u-gap-10px">
                        <span>${typeIcon}</span>
                        <div>
                            <strong class="u-color-text-main u-font-size-13px">${escapeHtml(item.title)}${yearStr}</strong>
                            <div class="u-color-text-muted u-font-size-11px">Target: ${escapeHtml(appName)} &bull; ${escapeHtml(item.type || 'media')}</div>
                        </div>
                    </div>
                    <span class="arr-sync-status ${isAdded ? 'is-added' : 'is-skipped'}">
                        ${escapeHtml(stText)}
                    </span>
                </div>
                `;
            }
            container.innerHTML = htmlStr;
        }

        async function triggerArrWatchlistSync(btn) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const modalBtn = document.getElementById('arr-modal-sync-btn');
            const targetBtn = btn || modalBtn;
            const origText = targetBtn ? targetBtn.innerHTML : '';
            if (targetBtn) {
                targetBtn.disabled = true;
                targetBtn.innerHTML = '⚡ Syncing...';
            }

            try {
                const url = isDemo ? '/api/arr/sync?demo=true' : '/api/arr/sync';
                const res = await apiFetch(url, { method: 'POST' });
                if (res.status === 401) {
                    openUnlockModal();
                    return;
                }
                await res.json();
                if (targetBtn) {
                    targetBtn.innerHTML = '✓ Synced!';
                    targetBtn.style.background = 'var(--status-playing)';
                }
                setTimeout(() => {
                    if (targetBtn) {
                        targetBtn.innerHTML = origText;
                        targetBtn.style.background = 'var(--status-playing)';
                        targetBtn.disabled = false;
                    }
                }, 2000);
                fetchArrStatus();
            } catch (err) {
                alert('Sync failed: ' + err.message);
                if (targetBtn) {
                    targetBtn.innerHTML = origText;
                    targetBtn.disabled = false;
                }
            }
        }

        export {
            closeAddArrModal,
            closeArrModal,
            closeArrReleasePicker,
            filterAndRenderArrReleases,
            grabArrRelease,
            openAddArrModal,
            openArrReleasePicker,
            openArrReleasePickerFromCandidate,
            reloadArrReleases,
            scheduleArrLookup,
            selectArrCandidate,
            setArrAddType,
            submitArrAdd,
            triggerArrWatchlistSync,
        };
