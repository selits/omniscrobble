        import { apiFetch, escapeHtml, isAdmin, isDemo, isMember } from './api.js';
        import { openUnlockModal } from './core.js';
        import { closeModal, openModal, registerModal } from './ui.js';

        registerModal('wrapped-modal');

        async function downloadAnalyticsExport(kind, format) {
            const status = document.getElementById('analytics-export-status');
            if (isDemo) {
                if (status) status.textContent = 'Exports are available in an authenticated Omniscrobble instance.';
                return;
            }
            const params = new URLSearchParams({kind, format});
            const filters = {
                start_date: 'analytics-export-start',
                end_date: 'analytics-export-end',
                profile: 'analytics-export-profile',
                media_type: 'analytics-export-media',
                server: 'analytics-export-server',
                tracker: 'analytics-export-tracker',
                viewing: 'analytics-export-viewing',
            };
            for (const [name, id] of Object.entries(filters)) {
                const value = document.getElementById(id)?.value?.trim();
                if (value) params.set(name, value);
            }
            if (status) status.textContent = 'Preparing export…';
            try {
                const response = await apiFetch(`/api/analytics/export?${params.toString()}`);
                if (!response.ok) {
                    let message = 'Export failed.';
                    try { message = (await response.json()).detail || message; } catch (_error) {}
                    throw new Error(message);
                }
                const blob = await response.blob();
                const url = URL.createObjectURL(blob);
                const link = document.createElement('a');
                const disposition = response.headers.get('Content-Disposition') || '';
                const match = disposition.match(/filename=([^;]+)/i);
                link.download = match ? match[1].replaceAll('"', '') : `omniscrobble_${kind}.${format}`;
                link.href = url;
                document.body.append(link);
                link.click();
                link.remove();
                window.setTimeout(() => URL.revokeObjectURL(url), 1000);
                if (status) status.textContent = 'Export downloaded.';
            } catch (error) {
                if (status) status.textContent = error.message || 'Export failed.';
            }
        }

        function openWrappedModal(period = 'month') {
            if (!isAdmin && !isMember && !isDemo) {
                openUnlockModal();
                return;
            }
            openModal('wrapped-modal');
            loadWrappedSummary(period);
        }

        function closeWrappedModal() {
            closeModal('wrapped-modal');
        }

        async function loadWrappedSummary(period = 'month') {
            const labelEl = document.getElementById('wrapped-label');
            const contentEl = document.getElementById('wrapped-content');
            const monthBtn = document.getElementById('wrapped-btn-month');
            const yearBtn = document.getElementById('wrapped-btn-year');
            if (monthBtn) monthBtn.setAttribute('aria-pressed', String(period === 'month'));
            if (yearBtn) yearBtn.setAttribute('aria-pressed', String(period === 'year'));
            if (labelEl) labelEl.textContent = 'Loading summary…';
            if (contentEl) contentEl.textContent = '';
            try {
                const params = new URLSearchParams({ period });
                if (isDemo) params.set('demo', 'true');
                const res = await apiFetch(`/api/analytics/wrapped?${params.toString()}`);
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (labelEl) labelEl.textContent = data.detail || 'Could not load Wrapped summary.';
                    return;
                }
                if (labelEl) {
                    labelEl.textContent = `${data.label || period} (${data.start_date || ''} → ${data.end_date || ''})${data.profile ? ` • @${data.profile}` : ''}`;
                }
                const topMovies = Array.isArray(data.top_movies) && data.top_movies.length
                    ? data.top_movies.map((m) => `<li>${escapeHtml(m.title)} (${Number(m.count || 0)})</li>`).join('')
                    : '<li>None yet</li>';
                const topShows = Array.isArray(data.top_shows) && data.top_shows.length
                    ? data.top_shows.map((s) => `<li>${escapeHtml(s.title)} (${Number(s.count || 0)})</li>`).join('')
                    : '<li>None yet</li>';
                if (contentEl) {
                    contentEl.innerHTML = `
                        <div class="u-display-grid u-grid-template-columns-repeat-auto-fit-minmax-130px-1fr u-gap-10px">
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Watch Time</div>
                                <div class="u-font-size-18px u-font-weight-700">${escapeHtml(data.watch_time_formatted || '0h 0m')}</div>
                            </div>
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Completed</div>
                                <div class="u-font-size-18px u-font-weight-700">${Number(data.total_scrobbles || 0)}</div>
                            </div>
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Co-Watch</div>
                                <div class="u-font-size-18px u-font-weight-700">${Number(data.cowatch_ratio_pct || 0)}%</div>
                            </div>
                            <div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px">
                                <div class="u-font-size-11px u-color-text-muted">Longest Streak</div>
                                <div class="u-font-size-18px u-font-weight-700">${Number(data.longest_streak_days || 0)}d</div>
                            </div>
                        </div>
                        <div class="u-font-size-12px u-color-text-muted">
                            Peak day: <strong>${escapeHtml(data.peak_day_of_week || '—')}</strong> •
                            Top server: <strong>${escapeHtml(data.top_server || '—')}</strong> •
                            Ratings: <strong>${Number(data.ratings_count || 0)}</strong>
                        </div>
                        <div class="u-display-grid u-grid-template-columns-repeat-auto-fit-minmax-130px-1fr u-gap-10px u-font-size-12px">
                            <div><strong>Top Movies</strong><ul>${topMovies}</ul></div>
                            <div><strong>Top Shows</strong><ul>${topShows}</ul></div>
                        </div>
                    `;
                }
            } catch (_error) {
                if (labelEl) labelEl.textContent = 'Failed to load Wrapped summary.';
            }
        }

        export { closeWrappedModal, downloadAnalyticsExport, loadWrappedSummary, openWrappedModal };
