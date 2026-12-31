import { apiFetch, encodeURIComponentForInlineJs, escapeHtml, isAdmin, isDemo } from './api.js';
import { openUnlockModal } from './core.js';

let upNextData = { up_next: [], upcoming: [], up_next_count: 0, upcoming_count: 0, hidden_shows: [], hidden_count: 0, masked: false, sources: {} };
let activeUpNextTab = 'up_next';
let activeUpNextFilter = 'all';
let showHiddenList = false;
const demoHiddenItems = new Map();

function formatShortDate(raw) {
    if (!raw) return 'TBA';
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return String(raw).slice(0, 10);
    return d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
}

function renderCowatchBadge(isCowatch) {
    if (!isCowatch) return '';
    return '<span class="u-background-bg-surface u-color-text-heading u-padding-1px-6px u-border-radius-4px u-font-size-10px u-font-weight-600" style="border: 1px solid var(--accent-color);">Co-Watch</span>';
}

function renderWatchListBadges(lists) {
    if (!Array.isArray(lists) || lists.length === 0) return '';
    return lists
        .map(name => `<span class="u-background-bg-surface u-border-1px-solid-334155 u-color-text-muted u-padding-1px-6px u-border-radius-4px u-font-size-10px">${escapeHtml(name)}</span>`)
        .join(' ');
}

function matchesUpNextFilter(item) {
    if (activeUpNextFilter === 'cowatch') return Boolean(item && item.cowatch);
    if (activeUpNextFilter === 'solo') return !(item && item.cowatch);
    return true;
}

function renderHiddenShowsBar() {
    const toggleBtn = document.getElementById('up-next-hidden-toggle');
    const countEl = document.getElementById('up-next-hidden-count');
    const listEl = document.getElementById('up-next-hidden-list');
    const hidden = Array.isArray(upNextData.hidden_shows) ? upNextData.hidden_shows : [];
    const count = hidden.length;
    const canShowToggle = (isAdmin || isDemo) && count > 0;
    const showList = canShowToggle && showHiddenList;
    if (countEl) countEl.textContent = String(count);
    if (toggleBtn) {
        toggleBtn.classList.toggle('u-display-none', !canShowToggle);
        toggleBtn.setAttribute('aria-expanded', showList ? 'true' : 'false');
    }
    if (listEl) {
        listEl.classList.toggle('u-display-none', !showList);
        if (showList) {
            listEl.style.display = 'flex';
            listEl.innerHTML = hidden.map(title => {
                const encoded = encodeURIComponentForInlineJs(title);
                return `<span class="u-background-bg-surface u-border-1px-solid-334155 u-border-radius-4px u-padding-2px-8px u-font-size-11px u-color-text-heading" style="display: inline-flex; align-items: center; gap: 6px;">${escapeHtml(title)} <button type="button" class="btn-sm u-padding-1px-6px u-font-size-10px u-background-bg-page u-border-1px-solid-334155 u-color-accent-color u-cursor-pointer" onclick="unhideUpNextShow(decodeURIComponent('${encoded}'))">Restore</button></span>`;
            }).join('');
        } else {
            listEl.style.display = 'none';
            listEl.innerHTML = '';
        }
    }
}

function renderUpNextCard() {
    const container = document.getElementById('up-next-content');
    const nextCount = document.getElementById('up-next-count');
    const upcomingCount = document.getElementById('upcoming-count');
    const allUpNext = Array.isArray(upNextData.up_next) ? upNextData.up_next : [];
    const allUpcoming = Array.isArray(upNextData.upcoming) ? upNextData.upcoming : [];
    const filteredUpNext = allUpNext.filter(matchesUpNextFilter);
    const filteredUpcoming = allUpcoming.filter(matchesUpNextFilter);

    if (nextCount) nextCount.textContent = String(activeUpNextFilter === 'all' ? (upNextData.up_next_count ?? allUpNext.length) : filteredUpNext.length);
    if (upcomingCount) upcomingCount.textContent = String(activeUpNextFilter === 'all' ? (upNextData.upcoming_count ?? allUpcoming.length) : filteredUpcoming.length);
    renderHiddenShowsBar();
    if (!container) return;

    if (upNextData.masked) {
        container.innerHTML = '<div class="u-color-text-muted u-font-size-12px">Sign in to view Up Next episodes and upcoming releases.</div>';
        return;
    }

    if (activeUpNextTab === 'upcoming') {
        if (filteredUpcoming.length === 0) {
            const hasArr = Boolean(upNextData.sources && (upNextData.sources.sonarr || upNextData.sources.radarr));
            container.innerHTML = allUpcoming.length > 0
                ? '<div class="u-color-text-muted u-font-size-12px">No upcoming releases match this filter.</div>'
                : (hasArr
                    ? '<div class="u-color-text-muted u-font-size-12px">No upcoming Sonarr or Radarr releases in the next 7 days.</div>'
                    : '<div class="u-color-text-muted u-font-size-12px">Connect Sonarr or Radarr to display upcoming 7-day releases here.</div>');
            return;
        }
        container.innerHTML = filteredUpcoming.map(item => {
            const sourceBadge = item.source === 'sonarr' ? 'Sonarr' : 'Radarr';
            const statusText = item.has_file ? 'Downloaded' : 'Scheduled';
            return `
                <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
                    <div>
                        <div class="u-font-size-13px u-font-weight-600 u-color-text-heading">${escapeHtml(item.title || '')}</div>
                        <div class="u-font-size-11px u-color-text-muted" style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 2px;"><span>${escapeHtml(item.subtitle || '')} &bull; ${escapeHtml(sourceBadge)} &bull; ${escapeHtml(statusText)}</span>${renderCowatchBadge(item.cowatch)}${renderWatchListBadges(item.watch_lists)}</div>
                    </div>
                    <div class="u-font-size-11px u-color-text-heading u-font-weight-600">${escapeHtml(formatShortDate(item.date))}</div>
                </div>
            `;
        }).join('');
        return;
    }

    if (filteredUpNext.length === 0) {
        container.innerHTML = allUpNext.length > 0
            ? '<div class="u-color-text-muted u-font-size-12px">No Up Next episodes match this filter.</div>'
            : '<div class="u-color-text-muted u-font-size-12px">No recent episode history yet. Watch an episode to see what is up next.</div>';
        return;
    }
    container.innerHTML = filteredUpNext.map(item => {
        const origIndex = allUpNext.indexOf(item);
        const sourceLabels = { plex: 'Plex', jellyfin: 'Jellyfin', emby: 'Emby', sonarr: 'Sonarr' };
        const srcLabel = sourceLabels[item.source] || '';
        const metaParts = [];
        if (item.episode_title) metaParts.push(escapeHtml(item.episode_title));
        if (item.available && srcLabel) {
            metaParts.push(`Available on ${escapeHtml(srcLabel)}`);
        } else if (item.last_watched_code) {
            metaParts.push(`Last watched ${escapeHtml(item.last_watched_code)}`);
        }
        const metaHtml = metaParts.join(' &bull; ');
        const encodedShow = encodeURIComponentForInlineJs(item.show_title || '');
        const actionsHtml = (isAdmin || isDemo)
            ? `<button type="button" class="btn-sm u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading u-padding-2px-8px u-font-size-11px u-cursor-pointer" onclick="markUpNextWatched(${origIndex}, this)" title="Mark ${escapeHtml(item.next_code || '')} watched">&#x2713; Watched</button><button type="button" class="btn-sm u-background-bg-surface u-border-1px-solid-334155 u-color-text-muted u-padding-2px-8px u-font-size-11px u-cursor-pointer" onclick="hideUpNextShow(decodeURIComponent('${encodedShow}'))" title="Hide show from Up Next">Hide</button>`
            : '';
        return `
        <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
            <div>
                <div class="u-font-size-13px u-font-weight-600 u-color-text-heading">${escapeHtml(item.show_title || '')}</div>
                <div class="u-font-size-11px u-color-text-muted" style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 2px;"><span>${metaHtml}</span>${renderCowatchBadge(item.cowatch)}${renderWatchListBadges(item.watch_lists)}</div>
            </div>
            <div style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center;">
                <div class="u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Next: ${escapeHtml(item.next_code || '')}</div>
                ${actionsHtml}
            </div>
        </div>
    `;
    }).join('');
}

export function switchUpNextTab(tab, btn) {
    activeUpNextTab = tab === 'upcoming' ? 'upcoming' : 'up_next';
    document.querySelectorAll('.up-next-tab').forEach(el => {
        el.style.background = 'var(--bg-surface)';
        el.style.color = 'var(--text-heading)';
        el.style.border = '1px solid var(--border-color)';
        el.style.fontWeight = '400';
        el.setAttribute('aria-pressed', 'false');
    });
    if (btn) {
        btn.style.border = '1px solid var(--accent-color)';
        btn.style.fontWeight = '600';
        btn.setAttribute('aria-pressed', 'true');
    }
    renderUpNextCard();
}

export function setUpNextFilter(filter, btn) {
    activeUpNextFilter = ['cowatch', 'solo'].includes(filter) ? filter : 'all';
    document.querySelectorAll('.up-next-filter').forEach(el => {
        el.style.border = '1px solid var(--border-color)';
        el.style.fontWeight = '400';
        el.setAttribute('aria-pressed', 'false');
    });
    if (btn) {
        btn.style.border = '1px solid var(--accent-color)';
        btn.style.fontWeight = '600';
        btn.setAttribute('aria-pressed', 'true');
    }
    renderUpNextCard();
}

export function toggleUpNextHiddenList() {
    showHiddenList = !showHiddenList;
    renderHiddenShowsBar();
}

async function handleUpNextError(res, fallbackMessage) {
    if (res.status === 401) {
        openUnlockModal();
        return;
    }
    const err = await res.json().catch(() => ({}));
    alert(err.detail || fallbackMessage);
}

export async function markUpNextWatched(index, btn) {
    const item = (upNextData.up_next || [])[index];
    if (!item) return;
    const origText = btn ? btn.textContent : '';
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Saving...';
    }
    try {
        const url = isDemo ? '/api/scrobble/manual?demo=true' : '/api/scrobble/manual';
        const showIds = item.show_ids && typeof item.show_ids === 'object'
            ? item.show_ids
            : (item.series_ids && typeof item.series_ids === 'object' ? item.series_ids : {});
        const res = await apiFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                action: 'watched',
                media_type: 'episode',
                show_title: item.show_title || '',
                title: item.episode_title || item.show_title || '',
                season: Number(item.next_season || 1),
                episode: Number(item.next_episode || 1),
                // Episode metadata scoping: pass show-level IDs under show_ids, never ids
                ids: {},
                show_ids: showIds,
            }),
        });
        if (!res.ok) {
            if (res.status === 401) {
                openUnlockModal();
                return;
            }
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || 'Could not mark episode watched.');
        }
        const data = await res.json().catch(() => ({}));
        const outcome = String(data.status || '').toLowerCase();
        if (['skipped', 'failed', 'partial'].includes(outcome)) {
            alert(data.reason || data.message || `Episode watch outcome: ${outcome}.`);
            if (outcome !== 'partial' && btn) {
                btn.disabled = false;
                btn.textContent = origText;
            }
            if (outcome === 'skipped') return;
        }
        if (isDemo) {
            upNextData.up_next = (upNextData.up_next || []).filter((_, idx) => idx !== index);
            upNextData.up_next_count = upNextData.up_next.length;
            renderUpNextCard();
        } else {
            await fetchUpNext(true);
            if (typeof window.fetchEvents === 'function') window.fetchEvents();
        }
    } catch (err) {
        alert(err.message || 'Could not mark episode watched.');
        if (btn) {
            btn.disabled = false;
            btn.textContent = origText;
        }
    }
}

export async function hideUpNextShow(showTitle) {
    const title = String(showTitle || '').trim();
    if (!title) return;
    try {
        const url = isDemo ? '/api/up-next/hide?demo=true' : '/api/up-next/hide';
        const res = await apiFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ show_title: title }),
        });
        if (!res.ok) {
            await handleUpNextError(res, 'Could not hide show right now.');
            return;
        }
        const lower = title.toLowerCase();
        if (isDemo) {
            const removed = (upNextData.up_next || []).find(row => String(row.show_title || '').trim().toLowerCase() === lower);
            if (removed) demoHiddenItems.set(lower, removed);
        }
        upNextData.up_next = (upNextData.up_next || []).filter(row => String(row.show_title || '').trim().toLowerCase() !== lower);
        upNextData.up_next_count = upNextData.up_next.length;
        const hidden = Array.isArray(upNextData.hidden_shows) ? [...upNextData.hidden_shows] : [];
        if (!hidden.some(item => String(item).trim().toLowerCase() === lower)) hidden.push(title);
        upNextData.hidden_shows = hidden;
        upNextData.hidden_count = hidden.length;
        renderUpNextCard();
    } catch (_err) {
        alert('Could not hide show right now.');
    }
}

export async function unhideUpNextShow(showTitle) {
    const title = String(showTitle || '').trim();
    if (!title) return;
    try {
        const url = isDemo ? '/api/up-next/unhide?demo=true' : '/api/up-next/unhide';
        const res = await apiFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ show_title: title }),
        });
        if (!res.ok) {
            await handleUpNextError(res, 'Could not restore show right now.');
            return;
        }
        const lower = title.toLowerCase();
        const hidden = (Array.isArray(upNextData.hidden_shows) ? upNextData.hidden_shows : [])
            .filter(item => String(item).trim().toLowerCase() !== lower);
        upNextData.hidden_shows = hidden;
        upNextData.hidden_count = hidden.length;
        if (hidden.length === 0) showHiddenList = false;
        if (isDemo) {
            const restored = demoHiddenItems.get(lower);
            if (restored) {
                demoHiddenItems.delete(lower);
                const existing = Array.isArray(upNextData.up_next) ? [...upNextData.up_next] : [];
                if (!existing.some(row => String(row.show_title || '').trim().toLowerCase() === lower)) {
                    existing.push(restored);
                    upNextData.up_next = existing;
                    upNextData.up_next_count = existing.length;
                }
            }
            renderUpNextCard();
        } else {
            await fetchUpNext(true);
        }
    } catch (_err) {
        alert('Could not restore show right now.');
    }
}

export async function fetchUpNext(force = false) {
    try {
        const params = new URLSearchParams();
        if (isDemo) params.set('demo', 'true');
        if (force) params.set('force', 'true');
        const query = params.toString();
        const url = query ? `/api/up-next?${query}` : '/api/up-next';
        const res = await apiFetch(url);
        if (!res.ok) return;
        upNextData = await res.json();
        renderUpNextCard();
    } catch (_err) {
        const container = document.getElementById('up-next-content');
        if (container) container.innerHTML = '<div class="u-color-text-muted u-font-size-12px">Could not load Up Next data right now.</div>';
    }
}
