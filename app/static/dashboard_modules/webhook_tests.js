        import { fetchEvents } from './activity.js';
        import { apiFetch, escapeHtml, isAdmin, isDemo } from './api.js';
        import { openUnlockModal } from './core.js';
        import { loadHouseholdRules } from './cowatch.js';
        import { openLogsModal } from './diagnostics.js';
        import { openReconcileSettingsModal, openSettingsModal } from './settings.js';
        import { closeAllModals, closeModal, confirmAction, openModal, registerModal, syncSelectionState } from './ui.js';

        registerModal('test-modal');
        registerModal('theme-modal');
        registerModal('shortcuts-modal');
        registerModal('reconcile-modal');

        function openTestWebhookModal() {
            if (!isAdmin && !isDemo) { openUnlockModal(); return; }
            openModal('test-modal');
        }

        function closeTestWebhookModal() {
            closeModal('test-modal');
        }

        function toggleTestMediaFields(type) {
            const showRow = document.getElementById('test-show-row');
            const sCol = document.getElementById('test-season-col');
            const eCol = document.getElementById('test-episode-col');
            if (type === 'movie') {
                if (showRow) showRow.style.display = 'none';
                if (sCol) sCol.style.display = 'none';
                if (eCol) eCol.style.display = 'none';
            } else {
                if (showRow) showRow.style.display = 'block';
                if (sCol) sCol.style.display = 'block';
                if (eCol) eCol.style.display = 'block';
            }
        }

        async function submitTestWebhook() {
            const btn = document.getElementById('test-submit-btn');
            const resBox = document.getElementById('test-result-box');
            const eventVal = document.getElementById('test-event-select').value;
            const typeVal = document.getElementById('test-type-select').value;
            const showTitle = document.getElementById('test-show-input').value.trim();
            const titleVal = document.getElementById('test-title-input').value.trim();
            const seasonVal = parseInt(document.getElementById('test-season-input').value) || 1;
            const episodeVal = parseInt(document.getElementById('test-episode-input').value) || 1;
            const execTrakt = document.getElementById('test-execute-trakt').checked;

            if (btn) {
                btn.disabled = true;
                btn.textContent = 'Simulating...';
            }
            if (resBox) resBox.style.display = 'none';

            try {
                if (isDemo) {
                    if (resBox) {
                        resBox.style.display = 'block';
                        resBox.innerHTML = '<span class="u-color-10b981">✓ Simulated webhook passed in Demo mode.</span>';
                    }
                    if (btn) { btn.disabled = false; btn.textContent = '▶ Run Simulation'; }
                    return;
                }
                const res = await apiFetch('/api/test/webhook', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        event: eventVal,
                        media_type: typeVal,
                        title: titleVal || (typeVal === 'movie' ? 'Synthetic Movie' : 'Synthetic Episode'),
                        show_title: typeVal === 'episode' ? showTitle : null,
                        season: seasonVal,
                        episode: episodeVal,
                        execute_trakt: execTrakt
                    })
                });
                const data = await res.json();
                if (btn) { btn.disabled = false; btn.textContent = '▶ Run Simulation'; }
                if (resBox) {
                    resBox.style.display = 'block';
                    const cw = data.cowatch || {};
                        resBox.innerHTML = `<div>Status: <strong class="u-color-10b981">${escapeHtml(data.status)}</strong></div>` +
                        `<div>Parsed: ${escapeHtml(data.parsed.title)} (${escapeHtml(data.parsed.media_type)})</div>` +
                        `<div>Co-Watch: <span class="webhook-test-eligibility ${cw.eligible ? 'is-eligible' : 'is-ineligible'}">${cw.eligible ? 'Eligible' : 'Not Eligible'}</span> &bull; ${escapeHtml(cw.reason || '')}</div>`;
                }
                fetchEvents();
            } catch (e) {
                if (btn) { btn.disabled = false; btn.textContent = '▶ Run Simulation'; }
                if (resBox) {
                    resBox.style.display = 'block';
                    resBox.innerHTML = `<span class="u-color-ef4444">Error: ${escapeHtml(e.message)}</span>`;
                }
            }
        }

        async function toggleCowatchMovies() {
            if (!isAdmin) { openUnlockModal(); return; }
            const statusEl = document.getElementById('cowatch-movies-status');
            const btn = document.getElementById('cowatch-movies-btn');
            const currentEnabled = statusEl ? statusEl.textContent.trim().toLowerCase() === 'enabled' : false;
            const newTarget = !currentEnabled;
            if (btn) {
                btn.disabled = true;
                btn.textContent = 'Updating...';
            }
            try {
                const url = isDemo ? '/api/cowatch/settings?demo=true' : '/api/cowatch/settings';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ co_watch_movies: newTarget })
                });
                if (res.ok) {
                    const data = await res.json();
                    const isNowEnabled = data.co_watch_movies;
                    if (statusEl) statusEl.textContent = isNowEnabled ? 'Enabled' : 'Disabled';
                    if (btn) {
                        btn.textContent = `Toggle Movies (${isNowEnabled ? 'Disable' : 'Enable'})`;
                        btn.disabled = false;
                    }
                    loadHouseholdRules();
                } else {
                    alert('Failed to update co-watch movie settings');
                    if (btn) btn.disabled = false;
                }
            } catch (e) {
                alert('Error: ' + e.message);
                if (btn) btn.disabled = false;
            }
        }

        // -------------------------------------------------------------
        // Multi-Theme Palette Engine & Accents (Phase 1)
        // -------------------------------------------------------------
        const THEMES = [
            { id: 'system', name: 'System', desc: 'Match your browser appearance', icon: '🌓', bg: 'linear-gradient(135deg, #ffffff 50%, #0f172a 50%)', card: 'var(--bg-surface)', border: 'var(--border-color)' },
            { id: 'light', name: 'Light', desc: 'Bright neutral palette', icon: '☀️', bg: '#f8fafc', card: '#ffffff', border: '#cbd5e1', text: '#0f172a', muted: '#475569' },
            { id: 'slate', name: 'Slate', desc: 'Oceanic Slate (Default)', icon: '🌊', bg: '#0f172a', card: 'var(--bg-surface)', border: 'var(--border-color)' },
            { id: 'oled', name: 'OLED', desc: 'True Black (#000000)', icon: '⬛', bg: '#000000', card: '#09090b', border: '#27272a', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'nord', name: 'Nord', desc: 'Arctic Frost & Polar Night', icon: '❄️', bg: '#242933', card: '#2e3440', border: '#4c566a', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'catppuccin', name: 'Catppuccin', desc: 'Cozy Mocha Dark', icon: '☕', bg: '#181825', card: '#1e1e2e', border: '#313244', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'tokyonight', name: 'Tokyo Night', desc: 'Cyberpunk Neon Dark', icon: '🌃', bg: '#1a1b26', card: '#1f2335', border: '#292e42', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'dracula', name: 'Dracula', desc: 'Classic Vampire Contrast', icon: '🧛', bg: '#21222c', card: '#282a36', border: '#44475a', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'emerald', name: 'Emerald', desc: 'Forest Pine Obsidian', icon: '🌲', bg: '#061a14', card: '#0d2820', border: '#1b4337', text: '#f8fafc', muted: '#94a3b8' },
            { id: 'rosepine', name: 'Rosé Pine', desc: 'All Natural Dark Aesthetic', icon: '🌹', bg: '#191724', card: '#21202e', border: '#393552', text: '#f8fafc', muted: '#94a3b8' }
        ];

        const ACCENTS = [
            { id: 'sky', name: 'Sky', hex: '#38bdf8' },
            { id: 'amber', name: 'Amber', hex: 'var(--status-paused)' },
            { id: 'trakt', name: 'Trakt Red', hex: '#ed1c24' },
            { id: 'plex', name: 'Plex Gold', hex: '#e5a00d' },
            { id: 'jellyfin', name: 'Jellyfin Purple', hex: '#aa5cc3' },
            { id: 'emerald', name: 'Emerald', hex: 'var(--status-playing)' },
            { id: 'cyan', name: 'Cyan', hex: '#06b6d4' },
            { id: 'rose', name: 'Rosé', hex: '#eb6f92' },
            { id: 'mauve', name: 'Mauve', hex: '#cba6f7' }
        ];

        function getCurrentTheme() {
            return localStorage.getItem('omniscrobble_theme') || 'slate';
        }

        function getCurrentAccent() {
            return localStorage.getItem('omniscrobble_accent') || 'sky';
        }

        function setTheme(themeId) {
            const root = document.documentElement;
            THEMES.forEach(t => root.classList.remove('theme-' + t.id));
            const selectedTheme = THEMES.some(theme => theme.id === themeId) ? themeId : 'slate';
            root.classList.remove('theme-light');
            if (selectedTheme === 'light' || (selectedTheme === 'system' && window.matchMedia?.('(prefers-color-scheme: light)').matches)) root.classList.add('theme-light');
            else if (selectedTheme !== 'slate' && selectedTheme !== 'system') root.classList.add('theme-' + selectedTheme);
            localStorage.setItem('omniscrobble_theme', selectedTheme);
            updateThemeUI();
        }

        function syncSystemTheme(event) {
            if (getCurrentTheme() !== 'system') return;
            document.documentElement.classList.toggle('theme-light', Boolean(event?.matches ?? window.matchMedia?.('(prefers-color-scheme: light)').matches));
        }

        function setAccent(accentId) {
            const root = document.documentElement;
            ACCENTS.forEach(a => root.classList.remove('accent-' + a.id));
            if (accentId) {
                root.classList.add('accent-' + accentId);
            }
            localStorage.setItem('omniscrobble_accent', accentId);
            updateThemeUI();
        }

        function cycleTheme() {
            const current = getCurrentTheme();
            const idx = THEMES.findIndex(t => t.id === current);
            const nextIdx = (idx + 1) % THEMES.length;
            setTheme(THEMES[nextIdx].id);
        }

        function toggleTheme() {
            // Backward-compatible helper
            const current = getCurrentTheme();
            setTheme(current === 'oled' ? 'slate' : 'oled');
        }

        function updateThemeUI() {
            const currentTheme = getCurrentTheme();
            const themeObj = THEMES.find(t => t.id === currentTheme) || THEMES[0];

            // Header button update
            const btnLabel = document.getElementById('theme-btn-label');
            if (btnLabel) {
                btnLabel.textContent = themeObj.name;
            }
            const themeBtn = document.getElementById('theme-toggle-btn');
            if (themeBtn) {
                themeBtn.title = `Current Theme: ${themeObj.name} (Press 'T' to cycle, click to configure)`;
            }

            renderThemePickers();
            if (typeof updateDensityUI === 'function') updateDensityUI();
            if (typeof renderCardVisibilityPickers === 'function') renderCardVisibilityPickers();
        }

        function renderThemePickers() {
            const currentTheme = getCurrentTheme();
            const currentAccent = getCurrentAccent();

            const themeContainers = [
                document.getElementById('theme-modal-palette-grid'),
                document.getElementById('settings-theme-grid')
            ];

            themeContainers.forEach(container => {
                if (!container) return;
                container.innerHTML = THEMES.map(t => {
                    const isSelected = t.id === currentTheme;
                    return `
                            <div onclick="setTheme('${t.id}')" class="theme-preview-card${isSelected ? ' is-selected' : ''}" style="--theme-card:${t.card};--theme-border:${t.border};--theme-swatch:${t.bg};">
                            <div class="theme-preview-swatch">
                                ${t.icon}
                            </div>
                            <div class="u-min-width-0 u-flex-1">
                                <div class="u-font-size-13px u-font-weight-600 u-color-text-main u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis"${t.text ? ` style="color:${t.text};"` : ''}>
                                    ${t.name} ${isSelected ? '✓' : ''}
                                </div>
                                <div class="u-font-size-11px u-color-text-muted u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis"${t.muted ? ` style="color:${t.muted};"` : ''}>
                                    ${t.desc}
                                </div>
                            </div>
                        </div>
                    `;
                }).join('');
            });

            const accentContainers = [
                document.getElementById('theme-modal-accent-grid'),
                document.getElementById('settings-accent-grid')
            ];

            accentContainers.forEach(container => {
                if (!container) return;
                container.innerHTML = ACCENTS.map(a => {
                    const isSelected = a.id === currentAccent;
                    return `
                        <button type="button" onclick="setAccent('${a.id}')" class="accent-preview-button${isSelected ? ' is-selected' : ''}" style="--accent-preview:${a.hex};">
                            <span class="accent-preview-swatch"></span>
                            <span>${a.name}</span>
                            ${isSelected ? '<span class="u-font-size-11px">✓</span>' : ''}
                        </button>
                    `;
                }).join('');
            });
        }

        // Display Density (Comfortable vs Compact)
        function getDensity() {
            return localStorage.getItem('omniscrobble_density') || 'comfortable';
        }

        function setDensity(mode) {
            const root = document.documentElement;
            if (mode === 'compact') {
                root.classList.add('density-compact');
                localStorage.setItem('omniscrobble_density', 'compact');
            } else {
                root.classList.remove('density-compact');
                localStorage.setItem('omniscrobble_density', 'comfortable');
            }
            updateDensityUI();
        }

        function setTextSize(size) {
            const selected = ['small', 'default', 'large'].includes(size) ? size : 'default';
            document.documentElement.classList.remove('text-size-small', 'text-size-large');
            if (selected !== 'default') document.documentElement.classList.add(`text-size-${selected}`);
            localStorage.setItem('omniscrobble_text_size', selected);
            updateAppearanceControls();
        }

        function setAppearancePreference(preference, enabled) {
            const config = {
                'reduce-motion': {className: 'reduce-motion', storageKey: 'omniscrobble_reduce_motion', controlId: 'appearance-reduce-motion'},
                'high-contrast': {className: 'high-contrast', storageKey: 'omniscrobble_high_contrast', controlId: 'appearance-high-contrast'}
            }[preference];
            if (!config) return;
            document.documentElement.classList.toggle(config.className, Boolean(enabled));
            localStorage.setItem(config.storageKey, String(Boolean(enabled)));
            const control = document.getElementById(config.controlId);
            if (control) control.checked = Boolean(enabled);
        }

        function updateAppearanceControls() {
            const textSize = ['small', 'large'].find(size => document.documentElement.classList.contains(`text-size-${size}`)) || 'default';
            document.querySelectorAll('[data-text-size]').forEach(button => {
                const selected = button.dataset.textSize === textSize;
                button.setAttribute('aria-pressed', String(selected));
                button.classList.toggle('is-selected', selected);
            });
            const reduceMotion = document.getElementById('appearance-reduce-motion');
            const highContrast = document.getElementById('appearance-high-contrast');
            if (reduceMotion) reduceMotion.checked = document.documentElement.classList.contains('reduce-motion');
            if (highContrast) highContrast.checked = document.documentElement.classList.contains('high-contrast');
        }

        function updateDensityUI() {
            const mode = getDensity();
            const btnComf = document.getElementById('density-btn-comfortable');
            const btnComp = document.getElementById('density-btn-compact');
            if (btnComf) {
                if (mode === 'comfortable') {
                    btnComf.style.background = 'var(--accent-color, var(--accent-color))';
                    btnComf.style.color = 'var(--accent-text)';
                    btnComf.style.borderColor = 'var(--accent-color, var(--accent-color))';
                } else {
                    btnComf.style.background = 'var(--bg-surface)';
                    btnComf.style.color = 'var(--text-muted)';
                    btnComf.style.borderColor = 'var(--border-color)';
                }
            }
            if (btnComp) {
                if (mode === 'compact') {
                    btnComp.style.background = 'var(--accent-color, var(--accent-color))';
                    btnComp.style.color = 'var(--accent-text)';
                    btnComp.style.borderColor = 'var(--accent-color, var(--accent-color))';
                } else {
                    btnComp.style.background = 'var(--bg-surface)';
                    btnComp.style.color = 'var(--text-muted)';
                    btnComp.style.borderColor = 'var(--border-color)';
                }
            }
        }

        // Dashboard Card Visibility Controls
        const DASHBOARD_CARDS = [
            { id: 'active-playback-card', workspace: 'operations', label: 'Active Playback Stream', desc: 'Live sessions, progress bar, ambient backdrop' },
            { id: 'card-up-next', workspace: 'operations', label: 'Up Next & Upcoming', desc: 'Next episodes from watch history and 7-day Sonarr/Radarr drops' },
            { id: 'card-activity', workspace: 'operations', label: 'Live Activity History', desc: 'Real-time telemetry event stream and search' },
            { id: 'card-watch-lists', workspace: 'watch-lists', label: 'Shared Watch Lists', desc: 'Household lists and collection tools' },
            { id: 'card-server-config', workspace: 'trackers', label: 'Server & Account Status', desc: 'Account pairing, endpoints, and sync controls' },
            { id: 'card-ecosystem', workspace: 'trackers', label: 'Multi-Server Ecosystem', desc: 'Plex, Jellyfin, and Emby ingest status' },
            { id: 'card-multi-tracker', workspace: 'trackers', label: 'Multi-Tracker Cloud Hub', desc: 'Supported tracker connections and sync status' },
            { id: 'card-reconciliation', workspace: 'trackers', label: 'Two-Way Library Reconciliation', desc: 'Scan and sync discrepancies across libraries' },
            { id: 'card-cowatch', workspace: 'automation', label: 'Watch Together & Household', desc: 'Partner scrobbling, co-watch, and routing' },
            { id: 'automation-rules-card', workspace: 'automation', label: 'Event Automation Rules', desc: 'Rule editor, review queue, and event previews' },
            { id: 'card-arr-bridge', workspace: 'automation', label: 'Automation & Content Bridge', desc: 'Sonarr and Radarr webhook monitoring' },
            { id: 'card-analytics', workspace: 'analytics', label: 'Analytics', desc: 'Playback trends and viewing summaries' },
            { id: 'card-backup', workspace: 'diagnostics', label: 'System Operations & Backup', desc: 'Snapshots, restore, and maintenance' }
        ];

        function dashboardCardPreference(key, fallback) {
            try {
                const parsed = JSON.parse(localStorage.getItem(key) || 'null');
                if (Array.isArray(fallback)) return Array.isArray(parsed) ? parsed : fallback;
                return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : fallback;
            } catch (_e) { return fallback; }
        }

        function orderedDashboardCards(workspace, ids) {
            const storedOrder = dashboardCardPreference('omniscrobble_card_order', {});
            const stored = Array.isArray(storedOrder[workspace]) ? storedOrder[workspace] : [];
            const order = [...stored.filter(id => ids.includes(id)), ...ids.filter(id => !stored.includes(id))];
            const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []);
            return order.filter(id => pinned.includes(id)).concat(order.filter(id => !pinned.includes(id)));
        }

        export const workspaceCards = {
            operations: ['active-playback-card', 'card-up-next', 'card-activity'],
            'watch-lists': ['card-watch-lists'],
            trackers: ['card-server-config', 'card-ecosystem', 'card-multi-tracker', 'card-reconciliation'],
            automation: ['card-cowatch', 'automation-rules-card', 'card-arr-bridge'],
            analytics: ['card-analytics'],
            diagnostics: ['card-backup']
        };

        function applyDashboardCardLayout() {
            Object.entries(workspaceCards).forEach(([workspace, ids]) => {
                const panel = document.getElementById(`view-${workspace}`);
                if (!panel) return;
                orderedDashboardCards(workspace, ids).forEach(id => {
                    const card = document.getElementById(id);
                    if (card) panel.appendChild(card);
                });
            });
        }

        function moveDashboardCard(cardId, direction) {
            const workspace = Object.keys(workspaceCards).find(name => workspaceCards[name].includes(cardId));
            if (!workspace) return;
            const orderPrefs = dashboardCardPreference('omniscrobble_card_order', {});
            const ids = workspaceCards[workspace];
            const storedOrder = Array.isArray(orderPrefs[workspace]) ? orderPrefs[workspace].filter(id => ids.includes(id)) : [];
            const order = [...storedOrder, ...ids.filter(id => !storedOrder.includes(id))];
            const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []);
            const group = order.filter(id => pinned.includes(id) === pinned.includes(cardId));
            const index = group.indexOf(cardId);
            const next = index + direction;
            if (index < 0 || next < 0 || next >= group.length) return;
            const swap = group[next];
            const a = order.indexOf(cardId); const b = order.indexOf(swap);
            [order[a], order[b]] = [order[b], order[a]];
            orderPrefs[workspace] = order;
            localStorage.setItem('omniscrobble_card_order', JSON.stringify(orderPrefs));
            applyDashboardCardLayout();
            renderCardVisibilityPickers();
        }

        function setDashboardCardPinned(cardId, pinnedState) {
            const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []).filter(id => DASHBOARD_CARDS.some(card => card.id === id));
            const next = pinned.filter(id => id !== cardId);
            if (pinnedState) next.push(cardId);
            localStorage.setItem('omniscrobble_pinned_cards', JSON.stringify(next));
            applyDashboardCardLayout();
            renderCardVisibilityPickers();
        }

        function resetDashboardCardLayout() {
            localStorage.removeItem('omniscrobble_card_order');
            localStorage.removeItem('omniscrobble_pinned_cards');
            applyDashboardCardLayout();
            renderCardVisibilityPickers();
        }

        function getHiddenCards() {
            try {
                const stored = localStorage.getItem('omniscrobble_hidden_cards');
                return stored ? JSON.parse(stored) : [];
            } catch (_e) {
                return [];
            }
        }

        function setCardVisibility(cardId, isVisible) {
            let hidden = getHiddenCards();
            if (isVisible) {
                hidden = hidden.filter(id => id !== cardId);
            } else {
                if (!hidden.includes(cardId)) {
                    hidden.push(cardId);
                }
            }
            localStorage.setItem('omniscrobble_hidden_cards', JSON.stringify(hidden));
            applyCardVisibility();
            renderCardVisibilityPickers();
        }

        function resetCardVisibility() {
            localStorage.removeItem('omniscrobble_hidden_cards');
            applyCardVisibility();
            renderCardVisibilityPickers();
        }

        function applyCardVisibility() {
            const hidden = getHiddenCards();
            let foucStyle = document.getElementById('fouc-card-style');
            if (!foucStyle) {
                foucStyle = document.createElement('style');
                foucStyle.id = 'fouc-card-style';
                document.head.appendChild(foucStyle);
            }
            if (hidden.length > 0) {
                foucStyle.textContent = hidden.map(id => '#' + id + ' { display: none !important; }').join(' ');
            } else {
                foucStyle.textContent = '';
            }
        }

        function renderCardVisibilityPickers() {
            const container = document.getElementById('settings-card-visibility-grid');
            if (!container) return;
            const hidden = getHiddenCards();

            const cards = DASHBOARD_CARDS.slice().sort((a, b) => {
                if (a.workspace !== b.workspace) return DASHBOARD_CARDS.indexOf(a) - DASHBOARD_CARDS.indexOf(b);
                const ordered = orderedDashboardCards(a.workspace, workspaceCards[a.workspace] || []);
                return ordered.indexOf(a.id) - ordered.indexOf(b.id);
            });
            container.innerHTML = cards.map(card => {
                const isVisible = !hidden.includes(card.id);
                const pinned = dashboardCardPreference('omniscrobble_pinned_cards', []).includes(card.id);
                const ids = workspaceCards[card.workspace] || [];
                const ordered = orderedDashboardCards(card.workspace, ids);
                const sameGroup = ordered.filter(id => dashboardCardPreference('omniscrobble_pinned_cards', []).includes(id) === pinned);
                const index = sameGroup.indexOf(card.id);
                return `
                    <div class="appearance-card-row">
                        <div class="u-min-width-0 u-flex-1">
                            <div class="u-font-size-13px u-font-weight-600 u-color-text-main u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis">
                                ${card.label}
                            </div>
                            <div class="u-font-size-11px u-color-text-muted u-white-space-nowrap u-overflow-hidden u-text-overflow-ellipsis">
                                ${card.desc}
                            </div>
                        </div>
                        <div class="appearance-card-actions">
                            <button type="button" class="btn-sm appearance-pin-button${pinned ? ' is-selected' : ''}" aria-pressed="${pinned}" title="${pinned ? 'Unpin card' : 'Pin card to top of workspace'}" onclick="setDashboardCardPinned('${card.id}', ${!pinned})">${pinned ? '📌 Pinned' : 'Pin'}</button>
                            <button type="button" class="btn-sm appearance-move-button" aria-label="Move ${card.label} up" title="Move up" onclick="moveDashboardCard('${card.id}', -1)" ${index <= 0 ? 'disabled' : ''}>↑</button>
                            <button type="button" class="btn-sm appearance-move-button" aria-label="Move ${card.label} down" title="Move down" onclick="moveDashboardCard('${card.id}', 1)" ${index === sameGroup.length - 1 ? 'disabled' : ''}>↓</button>
                        </div>
                        <label class="appearance-visibility-switch">
                            <input type="checkbox" aria-label="Show ${card.label} card" ${isVisible ? 'checked' : ''} onchange="setCardVisibility('${card.id}', this.checked)">
                            <span class="card-visibility-track" data-visible="${isVisible}">
                                <span class="card-visibility-thumb"></span>
                            </span>
                        </label>
                    </div>
                `;
            }).join('');
        }

        function openThemeModal() {
            if (openModal('theme-modal')) {
                renderThemePickers();
            }
        }

        function closeThemeModal() {
            closeModal('theme-modal');
        }

        function openShortcutsModal() {
            openModal('shortcuts-modal');
        }

        function closeShortcutsModal() {
            closeModal('shortcuts-modal');
        }

        // Global Keyboard Shortcuts
        document.addEventListener('keydown', function(e) {
            const target = e.target;
            const tag = target.tagName ? target.tagName.toUpperCase() : '';
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable) {
                return;
            }

            if (e.key === 'Escape') {
                closeAllModals();
                return;
            }

            if (e.key === 't' || e.key === 'T') {
                e.preventDefault();
                cycleTheme();
            } else if (e.key === '?' || (e.shiftKey && e.key === '/')) {
                e.preventDefault();
                openShortcutsModal();
            } else if (e.key === 's' || e.key === 'S') {
                e.preventDefault();
                openSettingsModal('servers');
            } else if (e.key === 'l' || e.key === 'L') {
                e.preventDefault();
                openLogsModal();
            } else if (e.key === 'r' || e.key === 'R') {
                e.preventDefault();
                fetchEvents();
            }
        });

        // Initialize Theme, Density & Card Visibility UI on load
        function initAppearance() {
            updateThemeUI();
            updateDensityUI();
            applyCardVisibility();
            applyDashboardCardLayout();
            updateAppearanceControls();
            syncSystemTheme();
        }

        window.matchMedia?.('(prefers-color-scheme: light)')?.addEventListener?.('change', syncSystemTheme);

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', initAppearance);
        } else {
            initAppearance();
        }

        // Multi-Server Webhook URL Tab Switching
        function switchWebhookTab(platform) {
            const input = document.getElementById('webhook-url-input');
            const instructions = document.getElementById('webhook-instructions');
            const btnPlex = document.getElementById('btn-tab-plex');
            const btnJelly = document.getElementById('btn-tab-jellyfin');
            const btnEmby = document.getElementById('btn-tab-emby');
            if (!input) return;

            [btnPlex, btnJelly, btnEmby].forEach(b => {
                if (b) b.setAttribute('aria-pressed', 'false');
            });

            if (platform === 'jellyfin') {
                input.value = input.dataset.jellyfin || '';
                if (btnJelly) btnJelly.setAttribute('aria-pressed', 'true');
                if (instructions) instructions.innerHTML = 'In Jellyfin: Install the <strong>Webhook plugin</strong> &rarr; Add Generic Destination with this URL &rarr; Select Playback Start, Progress, Stop.';
            } else if (platform === 'emby') {
                input.value = input.dataset.emby || '';
                if (btnEmby) btnEmby.setAttribute('aria-pressed', 'true');
                if (instructions) instructions.innerHTML = 'In Emby: Go to <strong>Server Settings &rarr; Webhooks &rarr; Add Webhook</strong> with this URL &rarr; Check Playback events.';
            } else {
                input.value = input.dataset.plex || '';
                if (btnPlex) btnPlex.setAttribute('aria-pressed', 'true');
                if (instructions) instructions.innerHTML = 'Add in Plex: <strong>Settings &rarr; Webhooks &rarr; Add Webhook</strong> &bull; Jellyfin (<code>/webhook/jellyfin</code>) &bull; Emby (<code>/webhook/emby</code>) &bull; Sonarr (<code>/sonarr</code>) &bull; Radarr (<code>/radarr</code>).';
            }
        }

        // Two-Way Library Reconciliation Logic
        let activeReconcileMode = 'server_to_trakt';
        let activeReconcileServer = 'plex';
        let activeReconcileSource = 'plex';
        let activeReconcileTarget = 'jellyfin';
        let activeReconcileS2SDirection = 'all';
        let reconcileDiffItems = [];
        let reconcileScanWarnings = [];
        let reconcileFetchSeq = 0;
        let reconcileActiveFilter = 'all';
        let reconcileSelectedIds = new Set();

        function openActiveReconcileSettings() {
            const srv = activeReconcileMode === 'server_to_server' ? activeReconcileSource : activeReconcileServer;
            openReconcileSettingsModal(srv);
        }

        function resetReconcileSelectionUI() {
            reconcileSelectedIds.clear();
            const selectAll = document.getElementById('reconcile-select-all');
            if (selectAll) selectAll.checked = false;
            updateSelectedCount();
        }

        function setReconcileFilterTabUI(filterType, tabBtn) {
            reconcileActiveFilter = filterType;
            document.querySelectorAll('.reconcile-tab').forEach(b => {
                b.style.background = 'var(--bg-surface)';
                b.style.color = 'var(--text-heading)';
                b.style.border = '1px solid var(--border-color)';
            });
            if (tabBtn) {
                tabBtn.style.background = 'var(--accent-color)';
                tabBtn.style.color = 'var(--accent-text)';
                tabBtn.style.border = 'none';
            }
        }

        function serverDisplayName(srv) {
            if (srv === 'jellyfin') return 'Jellyfin';
            if (srv === 'emby') return 'Emby';
            return 'Plex';
        }

        function setModeButtonStyle(btn, active) {
            if (!btn) return;
            if (active) {
                btn.style.background = 'var(--accent-color)';
                btn.style.color = 'var(--accent-text)';
                btn.style.fontWeight = '600';
                btn.style.borderColor = 'transparent';
            } else {
                btn.style.background = 'var(--bg-surface)';
                btn.style.border = '1px solid var(--border-color)';
                btn.style.color = 'var(--text-heading)';
                btn.style.fontWeight = 'normal';
            }
        }

        function updateReconcileModeUI() {
            const isS2S = activeReconcileMode === 'server_to_server';
            const isSimkl = activeReconcileMode === 'server_to_simkl';
            const traktBtn = document.getElementById('recon-mode-btn-trakt');
            const simklBtn = document.getElementById('recon-mode-btn-simkl');
            const serverBtn = document.getElementById('recon-mode-btn-server');
            setModeButtonStyle(traktBtn, !isS2S && !isSimkl);
            setModeButtonStyle(simklBtn, isSimkl);
            setModeButtonStyle(serverBtn, isS2S);

            const traktControls = document.getElementById('recon-trakt-controls');
            const s2sControls = document.getElementById('recon-s2s-controls');
            if (traktControls) traktControls.style.display = isS2S ? 'none' : 'flex';
            if (s2sControls) s2sControls.style.display = isS2S ? 'flex' : 'none';

            const srcSel = document.getElementById('recon-source-select');
            const tgtSel = document.getElementById('recon-target-select');
            const dirSel = document.getElementById('recon-s2s-direction-select');
            if (srcSel) srcSel.value = activeReconcileSource;
            if (tgtSel) tgtSel.value = activeReconcileTarget;
            if (dirSel) {
                dirSel.value = activeReconcileS2SDirection;
                const srcName = serverDisplayName(activeReconcileSource);
                const tgtName = serverDisplayName(activeReconcileTarget);
                if (dirSel.options[1]) dirSel.options[1].text = `${srcName} → ${tgtName}`;
                if (dirSel.options[2]) dirSel.options[2].text = `${tgtName} → ${srcName}`;
            }

            const subtitle = document.getElementById('reconcile-modal-subtitle');
            const rescanBtn = document.getElementById('reconcile-rescan-btn');
            const leftHeader = document.getElementById('reconcile-server-col-header');
            const rightHeader = document.getElementById('reconcile-right-col-header');
            const leftTabText = document.getElementById('recon-tab-left-text');
            const rightTabText = document.getElementById('recon-tab-right-text');

            if (isS2S) {
                const srcName = serverDisplayName(activeReconcileSource);
                const tgtName = serverDisplayName(activeReconcileTarget);
                if (subtitle) {
                    subtitle.innerText = `Direct synchronization between ${srcName} and ${tgtName} using strict canonical external IDs (IMDb, TMDB, TVDB). Echo webhooks are suppressed automatically.`;
                }
                if (rescanBtn) rescanBtn.title = `Rescan ${srcName} and ${tgtName}`;
                if (leftHeader) leftHeader.innerText = `${srcName} (Source)`;
                if (rightHeader) rightHeader.innerText = `${tgtName} (Target)`;
                if (leftTabText) {
                    leftTabText.innerHTML = `${escapeHtml(srcName)} Only &bull; Mark ${escapeHtml(tgtName)}`;
                }
                if (rightTabText) {
                    rightTabText.innerHTML = `${escapeHtml(tgtName)} Only &bull; Mark ${escapeHtml(srcName)}`;
                }
            } else if (isSimkl) {
                const srvName = serverDisplayName(activeReconcileServer);
                if (subtitle) {
                    subtitle.innerText = `Synchronize watched history and ratings directly between ${srvName} and Simkl (no Trakt account required). Echo webhooks are suppressed automatically.`;
                }
                if (rescanBtn) rescanBtn.title = `Rescan ${srvName} and Simkl`;
                if (leftHeader) leftHeader.innerText = `${srvName} Server`;
                if (rightHeader) rightHeader.innerText = 'Simkl Profile';
                if (leftTabText) {
                    leftTabText.innerHTML = `Simkl Only &bull; Mark <span id="label-filter-dest">${escapeHtml(srvName)}</span>`;
                }
                if (rightTabText) {
                    rightTabText.innerHTML = `<span id="label-filter-src">${escapeHtml(srvName)}</span> Only &bull; Push Simkl`;
                }
            } else {
                const srvName = serverDisplayName(activeReconcileServer);
                if (subtitle) {
                    subtitle.innerText = 'Select items to synchronize between your media server and Trakt or Simkl, or directly between Plex, Jellyfin, and Emby. Echo webhooks are suppressed automatically during reconciliation.';
                }
                if (rescanBtn) rescanBtn.title = `Rescan ${srvName} and Trakt`;
                if (leftHeader) leftHeader.innerText = `${srvName} Server`;
                if (rightHeader) rightHeader.innerText = 'Trakt Profile';
                if (leftTabText) {
                    leftTabText.innerHTML = `Tracker Only &bull; Mark <span id="label-filter-dest">${escapeHtml(srvName)}</span>`;
                }
                if (rightTabText) {
                    rightTabText.innerHTML = `<span id="label-filter-src">${escapeHtml(srvName)}</span> Only &bull; Push Tracker`;
                }
            }
        }

        function switchReconcileMode(mode) {
            const nextMode = (mode === 'server_to_server' || mode === 'server_to_simkl') ? mode : 'server_to_trakt';
            activeReconcileMode = nextMode;
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            updateReconcileModeUI();
            fetchDiscrepancies(true);
        }

        function onReconcileServerPairChange(changedSide) {
            const srcSel = document.getElementById('recon-source-select');
            const tgtSel = document.getElementById('recon-target-select');
            if (!srcSel || !tgtSel) return;
            const prevSrc = activeReconcileSource;
            const prevTgt = activeReconcileTarget;
            let nextSrc = srcSel.value || 'plex';
            let nextTgt = tgtSel.value || 'jellyfin';
            if (nextSrc === nextTgt) {
                const servers = ['plex', 'jellyfin', 'emby'];
                if (changedSide === 'source') {
                    nextTgt = prevSrc !== nextSrc ? prevSrc : servers.find(s => s !== nextSrc) || 'jellyfin';
                } else {
                    nextSrc = prevTgt !== nextTgt ? prevTgt : servers.find(s => s !== nextTgt) || 'plex';
                }
            }
            activeReconcileSource = nextSrc;
            activeReconcileTarget = nextTgt;
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            updateReconcileModeUI();
            fetchDiscrepancies(true);
        }

        function swapReconcileServers() {
            const prevSrc = activeReconcileSource;
            activeReconcileSource = activeReconcileTarget;
            activeReconcileTarget = prevSrc;
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            updateReconcileModeUI();
            fetchDiscrepancies(true);
        }

        function onReconcileS2SDirectionChange() {
            const dirSel = document.getElementById('recon-s2s-direction-select');
            activeReconcileS2SDirection = dirSel ? (dirSel.value || 'all') : 'all';
            resetReconcileSelectionUI();
            updateReconcileCounts();
            renderDiscrepanciesTable();
        }

        function switchReconcileServer(srv) {
            activeReconcileServer = srv;
            ['plex', 'jellyfin', 'emby'].forEach(s => {
                const btn = document.getElementById(`recon-srv-btn-${s}`);
                if (btn) {
                    if (s === srv) {
                        btn.style.background = s === 'plex' ? 'var(--accent-color)' : s === 'jellyfin' ? '#7c3aed' : 'var(--status-playing)';
                        btn.style.color = 'var(--accent-text)';
                        btn.style.fontWeight = '600';
                        btn.style.borderColor = 'transparent';
                    } else {
                        btn.style.background = 'var(--bg-surface)';
                        btn.style.border = '1px solid var(--border-color)';
                        btn.style.color = 'var(--text-heading)';
                        btn.style.fontWeight = 'normal';
                    }
                }
            });

            const srvDisplayName = serverDisplayName(srv);
            const colHeader = document.getElementById('reconcile-server-col-header');
            if (colHeader && activeReconcileMode !== 'server_to_server') colHeader.innerText = `${srvDisplayName} Server`;

            const labelDest = document.getElementById('label-filter-dest');
            if (labelDest) labelDest.innerText = srvDisplayName;

            const labelSrc = document.getElementById('label-filter-src');
            if (labelSrc) labelSrc.innerText = srvDisplayName;

            fetchDiscrepancies(false, srv);
        }

        function openReconcileModal(force = false, server = null, mode = null) {
            if (!openModal('reconcile-modal')) return;
            const prevMode = activeReconcileMode;
            if (mode === 'server_to_server' || mode === 'server_to_simkl' || mode === 'server_to_trakt') {
                activeReconcileMode = mode;
            } else if (server) {
                activeReconcileMode = 'server_to_trakt';
            }
            if (activeReconcileMode !== prevMode) {
                setReconcileFilterTabUI('all', document.getElementById('recon-tab-all'));
            }
            updateReconcileModeUI();
            if (activeReconcileMode === 'server_to_server') {
                fetchDiscrepancies(force);
            } else if (server && ['plex', 'jellyfin', 'emby'].includes(String(server).toLowerCase())) {
                switchReconcileServer(String(server).toLowerCase());
            } else {
                fetchDiscrepancies(force, activeReconcileServer);
            }
        }

        function closeReconcileModal() {
            closeModal('reconcile-modal');
        }

        async function fetchDiscrepancies(force = false, srv = null) {
            const seq = ++reconcileFetchSeq;
            const isS2S = activeReconcileMode === 'server_to_server';
            const isSimkl = activeReconcileMode === 'server_to_simkl';
            const targetSrv = srv || activeReconcileServer || 'plex';
            const tbody = document.getElementById('reconcile-tbody');
            const badge = document.getElementById('reconcile-count-badge');
            reconcileDiffItems = [];
            reconcileScanWarnings = [];
            resetReconcileSelectionUI();
            if (tbody) {
                const scanTargetLabel = isS2S
                    ? `${serverDisplayName(activeReconcileSource).toUpperCase()} & ${serverDisplayName(activeReconcileTarget).toUpperCase()}`
                    : `${targetSrv.toUpperCase()} & ${isSimkl ? 'Simkl' : 'Trakt'}`;
                tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-accent-color">Scanning ${escapeHtml(scanTargetLabel)} libraries...</td></tr>`;
            }
            if (badge) badge.innerText = 'Scanning...';

            try {
                const base = isDemo ? '/api/sync/diff?demo=true' : '/api/sync/diff';
                const sep = base.includes('?') ? '&' : '?';
                const url = isS2S
                    ? `${base}${sep}mode=server_to_server&source_server=${encodeURIComponent(activeReconcileSource)}&target_server=${encodeURIComponent(activeReconcileTarget)}${force ? '&force=true' : ''}`
                    : isSimkl
                        ? `${base}${sep}mode=server_to_simkl&server=${targetSrv}${force ? '&force=true' : ''}`
                        : `${base}${sep}server=${targetSrv}${force ? '&force=true' : ''}`;
                const res = await apiFetch(url);
                if (seq !== reconcileFetchSeq) return;
                if (res.ok) {
                    const data = await res.json();
                    if (seq !== reconcileFetchSeq) return;
                    reconcileDiffItems = data.diff || [];
                    reconcileScanWarnings = data.scan_warnings || [];
                    resetReconcileSelectionUI();
                    updateReconcileCounts();
                    renderDiscrepanciesTable();
                    const cardBadge = document.getElementById('reconcile-diff-badge');
                    if (cardBadge && !isS2S) cardBadge.innerText = reconcileDiffItems.length;
                } else {
                    const err = await res.json();
                    if (seq !== reconcileFetchSeq) return;
                    reconcileScanWarnings = [];
                    if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-ef4444">Failed to scan discrepancies: ${escapeHtml(err.detail || 'Error')}</td></tr>`;
                    if (badge) badge.innerText = 'Error';
                }
            } catch (e) {
                if (seq !== reconcileFetchSeq) return;
                reconcileScanWarnings = [];
                if (tbody) tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-24px u-color-ef4444">Error connecting to server: ${escapeHtml(e.message)}</td></tr>`;
                if (badge) badge.innerText = 'Error';
            }
        }

        function getScopedDiffItems() {
            if (activeReconcileMode !== 'server_to_server' || activeReconcileS2SDirection === 'all') {
                return reconcileDiffItems;
            }
            return reconcileDiffItems.filter(i => i.direction === activeReconcileS2SDirection);
        }

        function getFilteredDiffItems() {
            const scoped = getScopedDiffItems();
            if (activeReconcileMode === 'server_to_server') {
                if (reconcileActiveFilter === 'trakt_only') {
                    return scoped.filter(i => i.status === 'source_only');
                }
                if (reconcileActiveFilter === 'server_only') {
                    return scoped.filter(i => i.status === 'target_only');
                }
                if (reconcileActiveFilter !== 'all') {
                    return scoped.filter(i => i.status === reconcileActiveFilter);
                }
                return scoped;
            }
            if (reconcileActiveFilter === 'trakt_only' && activeReconcileMode === 'server_to_simkl') {
                return scoped.filter(i => i.status === 'simkl_only');
            }
            if (reconcileActiveFilter === 'server_only') {
                return scoped.filter(i => i.status === 'plex_only' || i.status === 'jellyfin_only' || i.status === 'emby_only' || i.status === 'server_only');
            }
            if (reconcileActiveFilter !== 'all') {
                return scoped.filter(i => i.status === reconcileActiveFilter);
            }
            return scoped;
        }

        function updateReconcileCounts() {
            const scoped = getScopedDiffItems();
            const isS2S = activeReconcileMode === 'server_to_server';
            const isSimkl = activeReconcileMode === 'server_to_simkl';
            const allCount = scoped.length;
            const leftCount = isS2S
                ? scoped.filter(i => i.status === 'source_only').length
                : isSimkl
                    ? scoped.filter(i => i.status === 'simkl_only').length
                    : scoped.filter(i => i.status === 'trakt_only').length;
            const rightCount = isS2S
                ? scoped.filter(i => i.status === 'target_only').length
                : scoped.filter(i => i.status === 'plex_only' || i.status === 'jellyfin_only' || i.status === 'emby_only' || i.status === 'server_only').length;
            const ratingCount = scoped.filter(i => i.status === 'rating_mismatch').length;

            const cAll = document.getElementById('count-all');
            const cTrakt = document.getElementById('count-trakt');
            const cPlex = document.getElementById('count-plex');
            const cRatings = document.getElementById('count-ratings');
            const badge = document.getElementById('reconcile-count-badge');

            if (cAll) cAll.innerText = allCount;
            if (cTrakt) cTrakt.innerText = leftCount;
            if (cPlex) cPlex.innerText = rightCount;
            if (cRatings) cRatings.innerText = ratingCount;
            if (badge) badge.innerText = `${allCount} Discrepanc${allCount === 1 ? 'y' : 'ies'}`;
        }

        function filterReconcile(filterType, tabBtn) {
            setReconcileFilterTabUI(filterType, tabBtn);
            renderDiscrepanciesTable();
        }

        function renderDiscrepanciesTable() {
            const tbody = document.getElementById('reconcile-tbody');
            if (!tbody) return;

            const isS2S = activeReconcileMode === 'server_to_server';
            const items = getFilteredDiffItems();

            if (items.length === 0) {
                const unconfiguredServers = reconcileScanWarnings
                    .filter(w => w.endsWith('_unconfigured'))
                    .map(w => serverDisplayName(w.replace('_unconfigured', '')));
                const scanFailed = reconcileScanWarnings.some(w => w.startsWith('scan_failed:'));
                if (scanFailed) {
                    tbody.innerHTML = '<tr><td colspan="6" class="u-text-align-center u-padding-28px u-color-ef4444 u-font-weight-500">Failed to scan one or more media servers. Check server connectivity and try rescanning.</td></tr>';
                } else if (unconfiguredServers.length > 0) {
                    tbody.innerHTML = `<tr><td colspan="6" class="u-text-align-center u-padding-28px u-color-f59e0b u-font-weight-500">⚠️ Configure direct API credentials for ${escapeHtml(unconfiguredServers.join(' and '))} in Server Settings to run direct reconciliation.</td></tr>`;
                } else {
                    tbody.innerHTML = '<tr><td colspan="6" class="u-text-align-center u-padding-28px u-color-10b981 u-font-weight-500">✓ In sync! No discrepancies found in this category.</td></tr>';
                }
                updateSelectedCount();
                return;
            }

            let html = '';
            for (const item of items) {
                const isChecked = reconcileSelectedIds.has(item.id);
                const titleStr = escapeHtml(item.type === 'episode'
                    ? `${item.series_title} S${String(item.season).padStart(2, '0')}E${String(item.episode).padStart(2, '0')} • ${item.title}`
                    : `${item.title} (${item.year || 'N/A'})`);
                const matchedByHtml = (isS2S && Array.isArray(item.matched_by) && item.matched_by.length)
                    ? ` <span class="u-background-bg-page u-color-text-muted u-padding-1px-5px u-border-radius-4px u-font-size-10px">${escapeHtml(item.matched_by.join('+').toUpperCase())}</span>`
                    : '';

                const leftWatched = isS2S
                    ? Boolean(item.source_watched)
                    : (item.server_watched !== undefined ? item.server_watched : item.plex_watched);
                const leftRating = isS2S
                    ? item.source_rating
                    : (item.server_rating !== undefined ? item.server_rating : item.plex_rating);

                let leftStatusHtml = leftWatched
                    ? '<span class="u-color-10b981 u-font-weight-600">✓ Watched</span>'
                    : '<span class="u-color-text-muted">Unwatched</span>';
                if (leftRating !== null && leftRating !== undefined) {
                    leftStatusHtml += ` <span class="u-background-bg-surface u-border-1px-solid-var-border-color u-color-facc15 u-padding-1px-5px u-border-radius-4px u-font-size-11px">★ ${escapeHtml(leftRating)}</span>`;
                }

                const isSimkl = activeReconcileMode === 'server_to_simkl';
                const rightWatched = isS2S ? Boolean(item.target_watched) : isSimkl ? Boolean(item.simkl_watched) : Boolean(item.trakt_watched);
                const rightRating = isS2S ? item.target_rating : isSimkl ? item.simkl_rating : item.trakt_rating;

                let rightStatusHtml = rightWatched
                    ? '<span class="u-color-10b981 u-font-weight-600">✓ Watched</span>'
                    : '<span class="u-color-text-muted">Unwatched</span>';
                if (rightRating !== null && rightRating !== undefined) {
                    rightStatusHtml += ` <span class="u-background-bg-surface u-border-1px-solid-var-border-color u-color-facc15 u-padding-1px-5px u-border-radius-4px u-font-size-11px">★ ${escapeHtml(rightRating)}</span>`;
                }

                const itemSrvName = isS2S
                    ? (item.destination_server || item.server || activeReconcileTarget)
                    : (item.server || activeReconcileServer || 'Plex');
                const capSrv = escapeHtml(serverDisplayName(String(itemSrvName).toLowerCase()));
                let actionBadge;
                if (item.action_recommended && item.action_recommended.startsWith('mark_')) {
                    actionBadge = `<span class="u-background-065f46 u-color-a7f3d0 u-border-1px-solid-059669 u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Mark ${capSrv}</span>`;
                } else if (item.action_recommended === 'sync_to_simkl') {
                    actionBadge = '<span class="u-background-1e3a8a u-color-93c5fd u-border-1px-solid-var-accent-color u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Push Simkl</span>';
                } else if (item.action_recommended === 'sync_to_trakt') {
                    actionBadge = '<span class="u-background-1e3a8a u-color-93c5fd u-border-1px-solid-var-accent-color u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Push Trakt</span>';
                } else if (isS2S && item.action_recommended && item.action_recommended.startsWith('sync_rating_to_')) {
                    const ratingVal = item.rating_to_apply !== null && item.rating_to_apply !== undefined ? ` ★ ${escapeHtml(item.rating_to_apply)}` : '';
                    actionBadge = `<span class="u-background-78350f u-color-fde68a u-border-1px-solid-d97706 u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">&rarr; Rate ${capSrv}${ratingVal}</span>`;
                } else {
                    actionBadge = '<span class="u-background-78350f u-color-fde68a u-border-1px-solid-d97706 u-padding-2px-8px u-border-radius-4px u-font-size-11px u-font-weight-600">Sync Rating</span>';
                }

                html += `
                    <tr class="u-border-bottom-1px-solid-1e293b">
                    <td class="u-text-align-center u-padding-10px-14px">
                        <input type="checkbox" class="reconcile-item-cb" data-id="${escapeHtml(String(item.id ?? ''))}" ${isChecked ? 'checked' : ''} onchange="onReconcileItemCheckboxChange(this)" />
                    </td>
                    <td class="u-padding-10px-14px u-color-text-main u-font-weight-500 u-font-size-13px">${titleStr}${matchedByHtml}</td>
                    <td class="u-padding-10px-14px"><span class="u-background-bg-page u-color-93c5fd u-padding-2px-6px u-border-radius-4px u-font-size-11px u-text-transform-uppercase">${escapeHtml(item.type)}</span></td>
                    <td class="u-padding-10px-14px u-font-size-13px">${leftStatusHtml}</td>
                    <td class="u-padding-10px-14px u-font-size-13px">${rightStatusHtml}</td>
                    <td class="u-padding-10px-14px">${actionBadge}</td>
                </tr>
                `;
            }

            tbody.innerHTML = html;
            updateSelectedCount();
        }

        function toggleSelectAllReconcile(masterCb) {
            const isChecked = masterCb.checked;
            const items = getFilteredDiffItems();
            items.forEach(item => {
                if (isChecked) reconcileSelectedIds.add(item.id);
                else reconcileSelectedIds.delete(item.id);
            });
            renderDiscrepanciesTable();
        }

        function onReconcileItemCheckboxChange(cb) {
            const id = cb.dataset.id;
            if (cb.checked) reconcileSelectedIds.add(id);
            else reconcileSelectedIds.delete(id);
            updateSelectedCount();
        }

        function updateSelectedCount() {
            const totalCount = activeReconcileMode === 'server_to_server'
                ? getScopedDiffItems().length
                : reconcileDiffItems.length;
            syncSelectionState({
                totalCount,
                selectedIds: reconcileSelectedIds,
                countElementId: 'reconcile-selected-count',
                actionButtonId: 'reconcile-selected-btn',
                actionButtonLabel: (count) => `⚡ Sync Selected (${count})`,
            });
        }

        async function executeSelectedReconcile() {
            const ids = Array.from(reconcileSelectedIds);
            if (ids.length === 0) return;
            if (activeReconcileMode === 'server_to_server') {
                await runReconciliation({
                    item_ids: ids,
                    mode: 'server_to_server',
                    source_server: activeReconcileSource,
                    target_server: activeReconcileTarget,
                    direction: activeReconcileS2SDirection,
                });
                return;
            }
            const payload = { item_ids: ids, server: activeReconcileServer };
            if (activeReconcileMode === 'server_to_simkl') payload.mode = 'server_to_simkl';
            await runReconciliation(payload);
        }

        async function executeAllReconcile() {
            if (activeReconcileMode === 'server_to_server') {
                const scoped = getScopedDiffItems();
                if (scoped.length === 0) {
                    alert('No discrepancies to reconcile.');
                    return;
                }
                const srcName = serverDisplayName(activeReconcileSource);
                const tgtName = serverDisplayName(activeReconcileTarget);
                if (!confirmAction(`Reconcile all ${scoped.length} discrepancies between ${srcName} and ${tgtName}?`)) return;
                await runReconciliation({
                    mode: 'server_to_server',
                    source_server: activeReconcileSource,
                    target_server: activeReconcileTarget,
                    direction: activeReconcileS2SDirection,
                });
                return;
            }
            if (reconcileDiffItems.length === 0) {
                alert('No discrepancies to reconcile.');
                return;
            }
            const srvDisplayName = serverDisplayName(activeReconcileServer);
            const trackerLabel = activeReconcileMode === 'server_to_simkl' ? 'Simkl' : 'Trakt';
            if (!confirmAction(`Reconcile all ${reconcileDiffItems.length} discrepancies between ${srvDisplayName} and ${trackerLabel}?`)) return;
            const payload = { direction: 'all', server: activeReconcileServer };
            if (activeReconcileMode === 'server_to_simkl') payload.mode = 'server_to_simkl';
            await runReconciliation(payload);
        }

        async function quickReconcileTraktToPlex(btn, server = null) {
            const srv = server || activeReconcileServer || 'plex';
            const capSrv = srv.charAt(0).toUpperCase() + srv.slice(1);
            if (btn) {
                btn.disabled = true;
                btn.innerText = 'Syncing...';
            }
            try {
                const url = isDemo ? '/api/sync/reconcile?demo=true' : '/api/sync/reconcile';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ direction: 'trakt_to_server', server: srv }),
                });
                if (res.ok) {
                    const data = await res.json();
                    if (btn) {
                        btn.innerText = `✓ Synced (${data.reconciled || 0})`;
                        btn.style.background = 'var(--status-playing)';
                    }
                    const badge = document.getElementById('reconcile-diff-badge');
                    if (badge) {
                        const cur = parseInt(badge.innerText, 10) || 0;
                        badge.innerText = Math.max(0, cur - (data.reconciled || 0));
                    }
                    setTimeout(() => {
                        if (btn) {
                            btn.innerText = `⚡ Quick Sync (Trakt → ${capSrv})`;
                            btn.style.background = 'var(--status-playing)';
                            btn.disabled = false;
                        }
                    }, 2500);
                } else {
                    const err = await res.json();
                    alert('Reconciliation failed: ' + (err.detail || 'Error'));
                    if (btn) {
                        btn.innerText = 'Error';
                        btn.style.background = 'var(--status-error)';
                        btn.disabled = false;
                    }
                }
            } catch (e) {
                alert('Error: ' + e.message);
                if (btn) btn.disabled = false;
            }
        }

        async function runReconciliation(payload) {
            const pBox = document.getElementById('reconcile-progress-box');
            const pBar = document.getElementById('reconcile-progress-bar');
            const pMsg = document.getElementById('reconcile-progress-msg');
            const pStats = document.getElementById('reconcile-progress-stats');
            const syncBtn = document.getElementById('reconcile-selected-btn');
            const allBtn = document.getElementById('reconcile-all-btn');

            if (pBox) pBox.style.display = 'block';
            if (pBar) {
                pBar.style.background = 'var(--accent-color)';
                pBar.style.width = '10%';
            }
            if (pMsg) pMsg.innerText = 'Starting reconciliation...';
            if (pStats) pStats.innerText = 'Processing';
            if (syncBtn) syncBtn.disabled = true;
            if (allBtn) allBtn.disabled = true;

            try {
                const previewUrl = isDemo ? '/api/sync/reconcile/preview?demo=true' : '/api/sync/reconcile/preview';
                const previewResponse = await apiFetch(previewUrl, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload),
                });
                const preview = await previewResponse.json();
                if (!previewResponse.ok) throw new Error(preview.detail || 'Preview failed');
                if (!preview.total) {
                    if (pMsg) pMsg.innerText = 'Preview found no eligible changes.';
                    if (pBar) pBar.style.width = '100%';
                    return;
                }
                const actionSummary = Object.entries(preview.actions || {}).map(([action, count]) => `${count} ${action.replaceAll('_', ' ')}`).join(', ');
                const uncertain = (preview.warnings || []).map(item => item.title).filter(Boolean);
                const caution = uncertain.length ? `\n\n${uncertain.length} item(s) rely on title matching and need careful review: ${uncertain.slice(0, 5).join(', ')}${uncertain.length > 5 ? ', …' : ''}.` : '';
                if (!confirmAction(`Review ${preview.total} proposed reconciliation change(s): ${actionSummary}.${caution}\n\nApply this exact preview?`)) {
                    if (pMsg) pMsg.innerText = 'Preview reviewed; no changes applied.';
                    if (pBar) pBar.style.width = '100%';
                    return;
                }
                const url = isDemo ? '/api/sync/reconcile?demo=true' : '/api/sync/reconcile';
                const demoItemIds = (isDemo && payload.item_ids) ? { item_ids: payload.item_ids } : {};
                const applyBody = payload.mode === 'server_to_server'
                    ? {
                        preview_id: preview.preview_id,
                        mode: 'server_to_server',
                        source_server: payload.source_server,
                        target_server: payload.target_server,
                        direction: payload.direction || 'all',
                        ...demoItemIds,
                    }
                    : { preview_id: preview.preview_id, server: payload.server, ...demoItemIds };
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(applyBody),
                });
                if (res.ok) {
                    const data = await res.json();
                    if (pBar) pBar.style.width = '100%';
                    if (pMsg) pMsg.innerText = `Reconciliation completed: ${data.reconciled || 0} succeeded, ${data.failed || 0} failed.`;
                    if (pStats) pStats.innerText = '100%';
                    setTimeout(async () => {
                        if (pBox) pBox.style.display = 'none';
                        const modal = document.getElementById('reconcile-modal');
                        if (modal && getComputedStyle(modal).display !== 'none') {
                            await fetchDiscrepancies(false);
                        }
                    }, 2000);
                } else {
                    const err = await res.json();
                    if (pMsg) pMsg.innerText = 'Reconciliation error: ' + (err.detail || 'Failed');
                    if (pBar) pBar.style.background = 'var(--status-error)';
                }
            } catch (e) {
                if (pMsg) pMsg.innerText = 'Network error: ' + e.message;
                if (pBar) pBar.style.background = 'var(--status-error)';
            } finally {
                if (allBtn) allBtn.disabled = false;
                updateSelectedCount();
            }
        }

        export {
            applyCardVisibility,
            applyDashboardCardLayout,
            closeReconcileModal,
            closeShortcutsModal,
            closeTestWebhookModal,
            closeThemeModal,
            cycleTheme,
            executeAllReconcile,
            executeSelectedReconcile,
            fetchDiscrepancies,
            filterReconcile,
            getDensity,
            getHiddenCards,
            initAppearance,
            moveDashboardCard,
            onReconcileItemCheckboxChange,
            onReconcileS2SDirectionChange,
            onReconcileServerPairChange,
            openActiveReconcileSettings,
            openReconcileModal,
            openShortcutsModal,
            openTestWebhookModal,
            openThemeModal,
            quickReconcileTraktToPlex,
            renderCardVisibilityPickers,
            renderThemePickers,
            resetCardVisibility,
            resetDashboardCardLayout,
            setAccent,
            setAppearancePreference,
            setCardVisibility,
            setDashboardCardPinned,
            setDensity,
            setTextSize,
            setTheme,
            submitTestWebhook,
            swapReconcileServers,
            switchReconcileMode,
            switchReconcileServer,
            switchWebhookTab,
            toggleCowatchMovies,
            toggleSelectAllReconcile,
            toggleTestMediaFields,
            toggleTheme,
            updateAppearanceControls,
            updateDensityUI,
            updateThemeUI,
        };
