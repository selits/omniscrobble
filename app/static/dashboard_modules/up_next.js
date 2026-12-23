import { apiFetch, escapeHtml, isDemo } from './api.js';

let upNextData = { up_next: [], upcoming: [], up_next_count: 0, upcoming_count: 0, masked: false, sources: {} };
let activeUpNextTab = 'up_next';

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

function renderUpNextCard() {
    const container = document.getElementById('up-next-content');
    const nextCount = document.getElementById('up-next-count');
    const upcomingCount = document.getElementById('upcoming-count');
    if (nextCount) nextCount.textContent = String(upNextData.up_next_count ?? (upNextData.up_next || []).length);
    if (upcomingCount) upcomingCount.textContent = String(upNextData.upcoming_count ?? (upNextData.upcoming || []).length);
    if (!container) return;

    if (upNextData.masked) {
        container.innerHTML = '<div class="u-color-text-muted u-font-size-12px">Sign in to view Up Next episodes and upcoming releases.</div>';
        return;
    }

    if (activeUpNextTab === 'upcoming') {
        const rows = Array.isArray(upNextData.upcoming) ? upNextData.upcoming : [];
        if (rows.length === 0) {
            const hasArr = Boolean(upNextData.sources && (upNextData.sources.sonarr || upNextData.sources.radarr));
            container.innerHTML = hasArr
                ? '<div class="u-color-text-muted u-font-size-12px">No upcoming Sonarr or Radarr releases in the next 7 days.</div>'
                : '<div class="u-color-text-muted u-font-size-12px">Connect Sonarr or Radarr to display upcoming 7-day releases here.</div>';
            return;
        }
        container.innerHTML = rows.map(item => {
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

    const rows = Array.isArray(upNextData.up_next) ? upNextData.up_next : [];
    if (rows.length === 0) {
        container.innerHTML = '<div class="u-color-text-muted u-font-size-12px">No recent episode history yet. Watch an episode to see what is up next.</div>';
        return;
    }
    container.innerHTML = rows.map(item => {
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
        return `
        <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px" style="display: flex; flex-wrap: wrap; gap: 6px; justify-content: space-between; align-items: center;">
            <div>
                <div class="u-font-size-13px u-font-weight-600 u-color-text-heading">${escapeHtml(item.show_title || '')}</div>
                <div class="u-font-size-11px u-color-text-muted" style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 2px;"><span>${metaHtml}</span>${renderCowatchBadge(item.cowatch)}${renderWatchListBadges(item.watch_lists)}</div>
            </div>
            <div class="u-background-bg-surface u-border-1px-solid-334155 u-color-text-heading u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Next: ${escapeHtml(item.next_code || '')}</div>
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
