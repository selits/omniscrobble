        import { apiFetch, apiJson, cancelApiRequest, isAbortError } from './api.js';
        import { fetchPlayback, renderPlayback } from './playback.js';
        import { isLiveStreamConnected } from './stream.js';
        import { closeModal, isModalOpen, openModal, registerModal, setStatusText } from './ui.js';

        let incognitoPauseState = null;
        let incognitoSubmitting = false;
        let incognitoSessionsRequest = 0;
        let incognitoActiveTab = 'pause';
        const personalIncognito = Boolean(window.dashboardConfig?.isMember) && !window.dashboardConfig?.isAdmin;
        const isDemoIncognito = Boolean(window.dashboardConfig?.isDemo);
        const incognitoPath = path => personalIncognito ? `/api/incognito/personal/${path}` : `/api/incognito/${path}`;

        const DEMO_SEARCH_CATALOG = [
            { media_kind: 'movie', title: 'Inception', year: 2010, canonical_ids: { imdb: 'tt1375666', tmdb: '27205' }, source: 'trakt' },
            { media_kind: 'series', title: 'Breaking Bad', year: 2008, canonical_ids: { imdb: 'tt0903747', tmdb: '1396' }, source: 'trakt' },
            { media_kind: 'series', title: 'Death Note', year: 2006, canonical_ids: { anilist: '1535', mal: '1535' }, source: 'anilist' },
        ];
        let demoRules = [
            {
                rule_id: 'inc_rule_demo0001',
                scope: 'global',
                media_kind: 'movie',
                canonical_ids: { tmdb: '27205' },
                season: null,
                episode: null,
                label: 'Inception (2010)',
                active: true,
            },
            {
                rule_id: 'inc_rule_demo0002',
                scope: 'global',
                media_kind: 'series',
                canonical_ids: { anilist: '1535' },
                season: null,
                episode: null,
                label: 'Death Note (2006)',
                active: true,
            },
        ];
        let demoSchedules = [
            {
                schedule_id: 'inc_sched_demo001',
                scope: 'global',
                name: 'Late Night Quiet Window',
                days_mask: 127,
                start_minute: 22 * 60,
                end_minute: 2 * 60,
                timezone: 'UTC',
                active: true,
            },
        ];

        const DAY_LABELS = [
            { bit: 1, label: 'Mon' },
            { bit: 2, label: 'Tue' },
            { bit: 4, label: 'Wed' },
            { bit: 8, label: 'Thu' },
            { bit: 16, label: 'Fri' },
            { bit: 32, label: 'Sat' },
            { bit: 64, label: 'Sun' },
        ];

        function canListIncognitoSessions() {
            return incognitoPauseState?.protection_coverage === 'complete'
                && !incognitoPauseState.binding_required
                && !incognitoPauseState.active
                && !(personalIncognito && incognitoPauseState.viewing_held);
        }

        function incognitoCountdown(expiresAt) {
            if (expiresAt === null || expiresAt === undefined) return 'Until resumed';
            const expirySeconds = typeof expiresAt === 'number' ? expiresAt : Date.parse(expiresAt) / 1000;
            if (!Number.isFinite(expirySeconds)) return 'Until resumed';
            const remaining = Math.max(0, Math.ceil(expirySeconds - Date.now() / 1000));
            const hours = Math.floor(remaining / 3600);
            const minutes = Math.floor((remaining % 3600) / 60);
            const seconds = remaining % 60;
            return [hours, minutes, seconds].map(value => String(value).padStart(2, '0')).join(':');
        }

        function formatMinutesToTime(totalMinutes) {
            const safe = Number.isFinite(totalMinutes) ? Math.max(0, Math.min(1439, totalMinutes)) : 0;
            const hh = String(Math.floor(safe / 60)).padStart(2, '0');
            const mm = String(safe % 60).padStart(2, '0');
            return `${hh}:${mm}`;
        }

        function parseTimeToMinutes(value) {
            if (typeof value !== 'string' || !/^\d{2}:\d{2}$/.test(value)) return null;
            const [hh, mm] = value.split(':').map(Number);
            if (!Number.isInteger(hh) || !Number.isInteger(mm) || hh < 0 || hh > 23 || mm < 0 || mm > 59) return null;
            return hh * 60 + mm;
        }

        function formatDaysMask(mask) {
            if (mask === 127) return 'Daily';
            if (mask === 31) return 'Weekdays';
            if (mask === 96) return 'Weekends';
            return DAY_LABELS.filter(day => (mask & day.bit) !== 0).map(day => day.label).join(', ') || 'None';
        }

        function formatCanonicalIds(ids) {
            if (!ids || typeof ids !== 'object') return '';
            return Object.entries(ids).map(([k, v]) => `${k}:${v}`).join(' · ');
        }

        function renderIncognitoStatus() {
            const button = document.getElementById('incognito-status-button');
            const status = document.getElementById('incognito-current-status');
            const exclusionsTab = document.getElementById('incognito-tab-exclusions');
            const coverage = incognitoPauseState?.protection_coverage;
            const active = incognitoPauseState?.active;
            const activeSource = incognitoPauseState?.active_source;
            const scheduleName = incognitoPauseState?.active_schedule_name;
            const activeRuleCount = Number(incognitoPauseState?.active_rule_count || 0);
            const ready = Boolean(incognitoPauseState) && coverage !== 'unavailable';
            const bindingRequired = Boolean(incognitoPauseState?.binding_required);
            let label = 'Incognito';
            let detail = 'Incognito status could not be verified.';
            if (coverage === 'unavailable') {
                label = 'Incognito · Viewing held';
                detail = 'Viewing writes are held because the Incognito protection database is unavailable.';
            } else if (coverage === 'incomplete') {
                label = 'Incognito · Viewing held';
                detail = 'Viewing writes are held because restored protection coverage is incomplete.';
                if (personalIncognito ? incognitoPauseState?.global_active : active) detail += ' A global pause is also active.';
                if (personalIncognito && active) detail += ' Your personal pause is also active.';
            } else if (active && activeSource === 'schedule') {
                const countdown = incognitoCountdown(incognitoPauseState.expires_at);
                const namePart = scheduleName ? ` (${scheduleName})` : '';
                label = `Incognito · Schedule ${countdown}`;
                detail = `${personalIncognito ? 'Personal' : 'Global'} schedule${namePart} is active · ${countdown} remaining.`;
            } else if (active) {
                const countdown = incognitoCountdown(incognitoPauseState.expires_at);
                label = `Incognito · ${countdown}`;
                detail = incognitoPauseState.indefinite
                    ? `${personalIncognito ? 'Personal' : 'Global'} Incognito is active until resumed.`
                    : `${personalIncognito ? 'Personal' : 'Global'} Incognito is active · ${countdown} remaining.`;
            } else if (bindingRequired) {
                label = 'Incognito · Link profile';
                detail = 'Link a verified media-server profile in My account before enabling personal Incognito.';
            } else if (!personalIncognito && incognitoPauseState?.viewing_held) {
                label = 'Incognito · Some viewing held';
                detail = 'Some viewing is held while global tracking is active.';
            } else if (ready) {
                detail = incognitoPauseState.global_active
                    ? 'Global Incognito is active; your personal pause is not active.'
                    : `${personalIncognito ? 'Your personal' : 'Global'} tracking is active.`;
            }
            if (button) {
                if (button.textContent !== label) button.textContent = label;
                const ariaLabel = `${detail} Open Incognito controls.`;
                if (button.getAttribute('aria-label') !== ariaLabel) button.setAttribute('aria-label', ariaLabel);
            }
            if (status && status.textContent !== detail) status.textContent = detail;
            if (exclusionsTab) {
                const nextTabText = activeRuleCount > 0 ? `Exclusions (${activeRuleCount})` : 'Exclusions';
                if (exclusionsTab.textContent !== nextTabText) exclusionsTab.textContent = nextTabText;
            }
            const enable = document.getElementById('incognito-enable-button');
            const disable = document.getElementById('incognito-disable-button');
            if (enable) {
                enable.disabled = incognitoSubmitting || !ready || bindingRequired || (active && activeSource !== 'schedule')
                    || (personalIncognito && incognitoPauseState?.global_active);
            }
            if (disable) {
                disable.disabled = incognitoSubmitting || !ready || !active || activeSource === 'schedule';
            }
            updateIncognitoSkipButton();
            if (!canListIncognitoSessions()) {
                const controls = document.getElementById('incognito-session-controls');
                if (controls) controls.hidden = true;
            }
        }

        function switchIncognitoTab(tab) {
            const target = (tab === 'exclusions' || tab === 'schedules') ? tab : 'pause';
            incognitoActiveTab = target;
            for (const name of ['pause', 'exclusions', 'schedules']) {
                const tabBtn = document.getElementById(`incognito-tab-${name}`);
                const pane = document.getElementById(`incognito-pane-${name}`);
                const selected = name === target;
                if (tabBtn) tabBtn.setAttribute('aria-selected', selected ? 'true' : 'false');
                if (pane) pane.hidden = !selected;
            }
            if (target === 'exclusions') void refreshIncognitoRules();
            if (target === 'schedules') void refreshIncognitoSchedules();
        }

        function onIncognitoDurationChange() {
            const select = document.getElementById('incognito-duration');
            const wrap = document.getElementById('incognito-custom-duration-wrap');
            if (wrap && select) wrap.hidden = select.value !== 'custom';
        }

        function refreshIncognitoModalData() {
            if (!isModalOpen('incognito-modal')) return;
            void refreshIncognitoSessions();
            if (incognitoActiveTab === 'exclusions') void refreshIncognitoRules();
            if (incognitoActiveTab === 'schedules') void refreshIncognitoSchedules();
        }

        async function refreshIncognitoStatus() {
            if ((!window.dashboardConfig?.isAdmin && !window.dashboardConfig?.isMember) || isDemoIncognito) return;
            try {
                incognitoPauseState = await apiJson(incognitoPath('status'), {
                    cache: 'no-store',
                    cancelKey: 'incognito:status',
                    errorMessage: 'Incognito status is unavailable.',
                });
                renderIncognitoStatus();
            } catch (error) {
                if (isAbortError(error)) return;
                incognitoPauseState = null;
                renderIncognitoStatus();
                setStatusText('incognito-message', error.message || 'Incognito status is unavailable.');
            }
        }

        async function openIncognitoControls() {
            const modal = openModal('incognito-modal');
            if (!modal) return;
            const title = document.getElementById('incognito-title');
            if (title) title.textContent = personalIncognito ? 'Personal Incognito' : 'Incognito';
            const explanation = modal.querySelector('.incognito-explanation');
            if (explanation) explanation.textContent = personalIncognito
                ? 'Pause tracking for your linked media-server profiles. Activity excluded during a pause stays private after resume.'
                : 'Global pause applies to all viewing accounts. Activity excluded during a pause will stay private after resume. Already delivered tracker history cannot be withdrawn automatically.';
            const tzInput = document.getElementById('incognito-sched-tz');
            if (tzInput && (!tzInput.value || tzInput.value === 'UTC')) {
                try {
                    const detected = Intl.DateTimeFormat().resolvedOptions().timeZone;
                    if (detected) tzInput.value = detected;
                } catch {
                    tzInput.value = 'UTC';
                }
            }
            updateIncognitoSchedulePreview();
            onIncognitoDurationChange();
            switchIncognitoTab('pause');
            setStatusText('incognito-message', '');
            if (isDemoIncognito) {
                incognitoPauseState = {
                    active: false,
                    protection_coverage: 'complete',
                    viewing_held: false,
                    active_source: null,
                    active_schedule_name: null,
                    active_rule_count: demoRules.filter(r => r.active).length,
                };
                renderIncognitoStatus();
                return;
            }
            await refreshIncognitoStatus();
            await refreshIncognitoSessions();
        }

        registerModal('incognito-modal', {
            onClose: () => {
                incognitoSessionsRequest++;
                cancelApiRequest('incognito:sessions');
            },
        });

        function closeIncognitoControls() {
            closeModal('incognito-modal');
        }

        async function submitIncognitoRequest(path, body) {
            if (incognitoSubmitting) return;
            incognitoSubmitting = true;
            renderIncognitoStatus();
            const message = document.getElementById('incognito-message');
            if (message) message.textContent = 'Updating Incognito…';
            try {
                const requestOptions = body === null
                    ? { method: 'POST', headers: { 'Content-Type': 'application/json' } }
                    : { method: 'POST', json: body };
                const response = await apiFetch(path, requestOptions);
                const data = await response.json().catch(() => null);
                if (response.status === 409 && path === incognitoPath('skip-session')) {
                    document.getElementById('incognito-session').value = '';
                    updateIncognitoSkipButton();
                    await refreshIncognitoStatus();
                    await refreshIncognitoSessions();
                    if (message) message.textContent = 'That playback is no longer available to skip. Choose another active session.';
                    return;
                }
                if (!response.ok) {
                    const detail = typeof data?.detail === 'string' && data.detail;
                    if (response.status === 503) {
                        renderPlayback({});
                        void fetchPlayback();
                        await refreshIncognitoStatus();
                        await refreshIncognitoSessions();
                    }
                    throw new Error(detail || `Could not update Incognito status (HTTP ${response.status}).`);
                }
                const feedback = {
                    paused: `${personalIncognito ? 'Personal' : 'Global'} Incognito is active.`,
                    active: `${personalIncognito ? 'Personal' : 'Global'} tracking resumed. Sessions already marked private remain protected.`,
                    held: personalIncognito
                        ? 'Your personal pause ended. Viewing writes are still held.'
                        : 'The global pause ended. Viewing writes are still held.',
                    private: 'This session is private. Tracker writes already sent may still complete.',
                }[data?.status];
                if (!feedback) throw new Error('The server returned an unreadable Incognito response.');
                if (data.status === 'private' || data.status === 'paused') {
                    renderPlayback({});
                    void fetchPlayback();
                }
                if (message) message.textContent = feedback;
                await refreshIncognitoStatus();
                await refreshIncognitoSessions();
            } catch (error) {
                if (message) message.textContent = error.message || 'Could not update Incognito status.';
            } finally {
                incognitoSubmitting = false;
                renderIncognitoStatus();
            }
        }

        function enableIncognitoPause() {
            const select = document.getElementById('incognito-duration');
            if (!select) return;
            let duration = null;
            if (select.value === 'custom') {
                const customInput = document.getElementById('incognito-custom-minutes');
                const parsed = Number(customInput?.value);
                if (!Number.isInteger(parsed) || parsed < 5 || parsed > 1440) {
                    setStatusText('incognito-message', 'Enter a whole number of minutes between 5 and 1440.');
                    return;
                }
                duration = parsed;
            } else if (select.value !== 'indefinite') {
                duration = Number(select.value);
            }
            if (isDemoIncognito) {
                const expiresAt = duration === null ? null : new Date(Date.now() + duration * 60000).toISOString();
                incognitoPauseState = {
                    ...incognitoPauseState,
                    active: true,
                    active_source: 'manual',
                    indefinite: duration === null,
                    expires_at: expiresAt,
                };
                renderIncognitoStatus();
                setStatusText('incognito-message', 'Demo Incognito pause enabled.');
                return;
            }
            submitIncognitoRequest(incognitoPath('enable'), { duration_minutes: duration });
        }

        function resumeIncognitoTracking() {
            if (isDemoIncognito) {
                incognitoPauseState = {
                    ...incognitoPauseState,
                    active: false,
                    active_source: null,
                    indefinite: false,
                    expires_at: null,
                };
                renderIncognitoStatus();
                setStatusText('incognito-message', 'Demo tracking resumed.');
                return;
            }
            submitIncognitoRequest(incognitoPath('disable'), null);
        }

        async function refreshIncognitoSessions() {
            const request = ++incognitoSessionsRequest;
            const controls = document.getElementById('incognito-session-controls');
            const select = document.getElementById('incognito-session');
            const possibleNote = document.getElementById('incognito-possible-match-note');
            if (!controls || !select) return;
            if (isDemoIncognito || !canListIncognitoSessions()) {
                controls.hidden = true;
                select.replaceChildren();
                if (possibleNote) possibleNote.hidden = true;
                return;
            }
            try {
                const { sessions } = await apiJson(incognitoPath('sessions'), {
                    cache: 'no-store',
                    cancelKey: 'incognito:sessions',
                    errorMessage: 'Could not list playback.',
                });
                if (request !== incognitoSessionsRequest || !canListIncognitoSessions()) return;
                const previousSelection = select.value;
                const hadChoices = select.options.length > 0;
                select.replaceChildren();
                if (possibleNote) possibleNote.hidden = !sessions.some(session => session.match_confidence === 'possible');
                for (const session of sessions) {
                    const label = (session.player ? session.title + ' · ' + session.player : session.title)
                        + (session.match_confidence === 'possible' ? ' · possible Plex match' : '');
                    select.add(new Option(label, session.session_id));
                }
                if (hadChoices && !sessions.some(session => session.session_id === previousSelection)) {
                    const placeholder = new Option('Choose active playback', '', true, true);
                    placeholder.disabled = true;
                    select.add(placeholder, 0);
                } else if (hadChoices) {
                    select.value = previousSelection;
                }
                updateIncognitoSkipButton();
                controls.hidden = sessions.length === 0;
            } catch {
                if (request !== incognitoSessionsRequest) return;
                controls.hidden = true;
                select.replaceChildren();
            }
        }

        function updateIncognitoSkipButton() {
            const button = document.getElementById('incognito-skip-button');
            const select = document.getElementById('incognito-session');
            if (button) button.disabled = incognitoSubmitting || !canListIncognitoSessions() || !select?.value;
        }

        function skipIncognitoSession() {
            const sessionId = document.getElementById('incognito-session').value;
            if (sessionId) submitIncognitoRequest(incognitoPath('skip-session'), { session_id: sessionId });
        }

        function appendEmptyListMessage(container, text) {
            const p = document.createElement('p');
            p.className = 'incognito-list-item-meta u-margin-0';
            p.textContent = text;
            container.appendChild(p);
        }

        function renderIncognitoRules(rules) {
            const container = document.getElementById('incognito-rules-list');
            if (!container) return;
            container.replaceChildren();
            if (!rules || rules.length === 0) {
                appendEmptyListMessage(container, 'No saved exclusion rules yet.');
                return;
            }
            for (const rule of rules) {
                const item = document.createElement('div');
                item.className = 'incognito-list-item';

                const header = document.createElement('div');
                header.className = 'incognito-list-item-header';

                const title = document.createElement('span');
                title.className = 'incognito-list-item-title';
                const coord = rule.media_kind === 'episode' && rule.season !== null && rule.episode !== null
                    ? ` · S${String(rule.season).padStart(2, '0')}E${String(rule.episode).padStart(2, '0')}`
                    : '';
                title.textContent = `${rule.label || formatCanonicalIds(rule.canonical_ids) || rule.media_kind}${coord}`;
                header.appendChild(title);

                const badge = document.createElement('span');
                badge.className = 'incognito-list-item-meta';
                badge.textContent = `${rule.media_kind} · ${rule.active ? 'active' : 'paused'}`;
                header.appendChild(badge);
                item.appendChild(header);

                const idsMeta = document.createElement('div');
                idsMeta.className = 'incognito-list-item-meta';
                idsMeta.textContent = formatCanonicalIds(rule.canonical_ids);
                item.appendChild(idsMeta);

                const actions = document.createElement('div');
                actions.className = 'incognito-list-actions';

                const toggleBtn = document.createElement('button');
                toggleBtn.type = 'button';
                toggleBtn.className = 'btn-sm';
                toggleBtn.textContent = rule.active ? 'Pause rule' : 'Resume rule';
                toggleBtn.addEventListener('click', () => {
                    void toggleIncognitoRule(rule.rule_id, !rule.active);
                });
                actions.appendChild(toggleBtn);

                const deleteBtn = document.createElement('button');
                deleteBtn.type = 'button';
                deleteBtn.className = 'btn-sm';
                deleteBtn.textContent = 'Remove';
                deleteBtn.addEventListener('click', () => {
                    void deleteIncognitoRule(rule.rule_id);
                });
                actions.appendChild(deleteBtn);

                item.appendChild(actions);
                container.appendChild(item);
            }
        }

        async function refreshIncognitoRules() {
            const showInactive = Boolean(document.getElementById('incognito-show-inactive')?.checked);
            if (isDemoIncognito) {
                const filtered = showInactive ? demoRules : demoRules.filter(r => r.active);
                renderIncognitoRules(filtered);
                return;
            }
            try {
                const suffix = showInactive ? 'exclusions?include_inactive=true' : 'exclusions';
                const data = await apiJson(incognitoPath(suffix), {
                    cache: 'no-store',
                    cancelKey: 'incognito:rules',
                    errorMessage: 'Could not load exclusion rules.',
                });
                renderIncognitoRules(data?.rules || []);
            } catch (error) {
                if (isAbortError(error)) return;
                setStatusText('incognito-message', error.message || 'Could not load exclusion rules.');
            }
        }

        function renderIncognitoSearchResults(results) {
            const container = document.getElementById('incognito-search-results');
            if (!container) return;
            container.replaceChildren();
            if (!results || results.length === 0) {
                appendEmptyListMessage(container, 'No matching items with canonical IDs found.');
                return;
            }
            for (const entry of results) {
                const item = document.createElement('div');
                item.className = 'incognito-list-item';

                const header = document.createElement('div');
                header.className = 'incognito-list-item-header';

                const title = document.createElement('span');
                title.className = 'incognito-list-item-title';
                const yearText = entry.year ? ` (${entry.year})` : '';
                title.textContent = `${entry.title}${yearText}`;
                header.appendChild(title);

                const meta = document.createElement('span');
                meta.className = 'incognito-list-item-meta';
                meta.textContent = `${entry.media_kind} · ${entry.source}`;
                header.appendChild(meta);
                item.appendChild(header);

                const idsMeta = document.createElement('div');
                idsMeta.className = 'incognito-list-item-meta';
                idsMeta.textContent = formatCanonicalIds(entry.canonical_ids);
                item.appendChild(idsMeta);

                const actions = document.createElement('div');
                actions.className = 'incognito-list-actions';

                const labelText = entry.year ? `${entry.title} (${entry.year})` : entry.title;
                const addBtn = document.createElement('button');
                addBtn.type = 'button';
                addBtn.className = 'btn-sm u-background-accent-color u-color-fff';
                addBtn.textContent = entry.media_kind === 'movie' ? 'Exclude movie' : 'Exclude entire series';
                addBtn.addEventListener('click', () => {
                    void createIncognitoRule({
                        media_kind: entry.media_kind === 'movie' ? 'movie' : 'series',
                        canonical_ids: entry.canonical_ids,
                        label: labelText,
                    });
                });
                actions.appendChild(addBtn);

                if (entry.media_kind === 'series') {
                    const epWrap = document.createElement('div');
                    epWrap.className = 'incognito-episode-form';

                    const seasonInput = document.createElement('input');
                    seasonInput.type = 'number';
                    seasonInput.min = '0';
                    seasonInput.value = '1';
                    seasonInput.className = 'incognito-input';
                    seasonInput.setAttribute('aria-label', `Season for ${entry.title}`);
                    epWrap.appendChild(seasonInput);

                    const epInput = document.createElement('input');
                    epInput.type = 'number';
                    epInput.min = '0';
                    epInput.value = '1';
                    epInput.className = 'incognito-input';
                    epInput.setAttribute('aria-label', `Episode for ${entry.title}`);
                    epWrap.appendChild(epInput);

                    const epBtn = document.createElement('button');
                    epBtn.type = 'button';
                    epBtn.className = 'btn-sm';
                    epBtn.textContent = 'Exclude episode';
                    epBtn.addEventListener('click', () => {
                        const season = Number(seasonInput.value);
                        const episode = Number(epInput.value);
                        if (!Number.isInteger(season) || season < 0 || !Number.isInteger(episode) || episode < 0) {
                            setStatusText('incognito-message', 'Enter non-negative whole numbers for season and episode.');
                            return;
                        }
                        void createIncognitoRule({
                            media_kind: 'episode',
                            canonical_ids: entry.canonical_ids,
                            season,
                            episode,
                            label: labelText,
                        });
                    });
                    epWrap.appendChild(epBtn);
                    actions.appendChild(epWrap);
                }

                item.appendChild(actions);
                container.appendChild(item);
            }
        }

        async function searchIncognitoMedia() {
            const input = document.getElementById('incognito-search-input');
            const typeSelect = document.getElementById('incognito-search-type');
            const query = (input?.value || '').trim();
            const mediaType = typeSelect?.value || 'all';
            if (!query) {
                setStatusText('incognito-message', 'Enter a title to search.');
                return;
            }
            if (isDemoIncognito) {
                const lower = query.toLowerCase();
                const matches = DEMO_SEARCH_CATALOG.filter(entry =>
                    entry.title.toLowerCase().includes(lower)
                    && (mediaType === 'all' || mediaType === 'anime' ? (mediaType !== 'anime' || entry.source === 'anilist') : entry.media_kind === mediaType)
                );
                renderIncognitoSearchResults(matches);
                return;
            }
            try {
                const params = new URLSearchParams({ query, type: mediaType });
                const data = await apiJson(`/api/incognito/media-search?${params.toString()}`, {
                    cache: 'no-store',
                    cancelKey: 'incognito:search',
                    errorMessage: 'Media search failed.',
                });
                renderIncognitoSearchResults(data?.results || []);
            } catch (error) {
                if (isAbortError(error)) return;
                setStatusText('incognito-message', error.message || 'Media search failed.');
            }
        }

        async function createIncognitoRule(payload) {
            if (isDemoIncognito) {
                demoRules.unshift({
                    rule_id: `inc_rule_demo${Date.now()}`,
                    scope: 'global',
                    ...payload,
                    season: payload.season ?? null,
                    episode: payload.episode ?? null,
                    active: true,
                });
                incognitoPauseState.active_rule_count = demoRules.filter(r => r.active).length;
                renderIncognitoStatus();
                await refreshIncognitoRules();
                setStatusText('incognito-message', 'Demo exclusion rule added.');
                return;
            }
            try {
                const response = await apiFetch(incognitoPath('exclusions'), { method: 'POST', json: payload });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not add exclusion rule (HTTP ${response.status}).`);
                setStatusText('incognito-message', 'Exclusion rule saved.');
                await refreshIncognitoStatus();
                await refreshIncognitoRules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not add exclusion rule.');
            }
        }

        async function toggleIncognitoRule(ruleId, active) {
            if (isDemoIncognito) {
                const target = demoRules.find(r => r.rule_id === ruleId);
                if (target) target.active = active;
                incognitoPauseState.active_rule_count = demoRules.filter(r => r.active).length;
                renderIncognitoStatus();
                await refreshIncognitoRules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`exclusions/${encodeURIComponent(ruleId)}`), {
                    method: 'PATCH',
                    json: { active },
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not update rule (HTTP ${response.status}).`);
                setStatusText('incognito-message', active ? 'Rule resumed for future watches.' : 'Rule paused. Past private watches stay protected.');
                await refreshIncognitoStatus();
                await refreshIncognitoRules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not update rule.');
            }
        }

        async function deleteIncognitoRule(ruleId) {
            if (isDemoIncognito) {
                demoRules = demoRules.filter(r => r.rule_id !== ruleId);
                incognitoPauseState.active_rule_count = demoRules.filter(r => r.active).length;
                renderIncognitoStatus();
                await refreshIncognitoRules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`exclusions/${encodeURIComponent(ruleId)}`), {
                    method: 'DELETE',
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not remove rule (HTTP ${response.status}).`);
                setStatusText('incognito-message', 'Rule removed. Past private watches stay protected.');
                await refreshIncognitoStatus();
                await refreshIncognitoRules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not remove rule.');
            }
        }

        function toggleIncognitoScheduleDay(button) {
            if (!button) return;
            const pressed = button.getAttribute('aria-pressed') === 'true';
            button.setAttribute('aria-pressed', pressed ? 'false' : 'true');
        }

        function selectedScheduleDaysMask() {
            const group = document.getElementById('incognito-sched-days');
            if (!group) return 0;
            let mask = 0;
            for (const btn of group.querySelectorAll('.incognito-day-pill')) {
                if (btn.getAttribute('aria-pressed') === 'true') {
                    mask |= Number(btn.getAttribute('data-day-bit') || 0);
                }
            }
            return mask;
        }

        function updateIncognitoSchedulePreview() {
            const preview = document.getElementById('incognito-sched-preview');
            if (!preview) return;
            const startMin = parseTimeToMinutes(document.getElementById('incognito-sched-start')?.value);
            const endMin = parseTimeToMinutes(document.getElementById('incognito-sched-end')?.value);
            if (startMin === null || endMin === null) {
                preview.textContent = '';
                return;
            }
            if (startMin === endMin) {
                preview.textContent = 'Start and end times must differ.';
                return;
            }
            preview.textContent = endMin < startMin
                ? `Overnight window: ${formatMinutesToTime(startMin)} to ${formatMinutesToTime(endMin)} the next day.`
                : `Same-day window: ${formatMinutesToTime(startMin)} to ${formatMinutesToTime(endMin)}.`;
        }

        function renderIncognitoSchedules(schedules) {
            const container = document.getElementById('incognito-schedules-list');
            if (!container) return;
            container.replaceChildren();
            if (!schedules || schedules.length === 0) {
                appendEmptyListMessage(container, 'No recurring schedules configured.');
                return;
            }
            for (const sched of schedules) {
                const item = document.createElement('div');
                item.className = 'incognito-list-item';

                const header = document.createElement('div');
                header.className = 'incognito-list-item-header';

                const title = document.createElement('span');
                title.className = 'incognito-list-item-title';
                title.textContent = sched.name;
                header.appendChild(title);

                const badge = document.createElement('span');
                badge.className = 'incognito-list-item-meta';
                badge.textContent = sched.active ? 'enabled' : 'disabled';
                header.appendChild(badge);
                item.appendChild(header);

                const windowMeta = document.createElement('div');
                windowMeta.className = 'incognito-list-item-meta';
                const overnight = sched.end_minute < sched.start_minute ? ' (+1d)' : '';
                windowMeta.textContent = `${formatDaysMask(sched.days_mask)} · ${formatMinutesToTime(sched.start_minute)}–${formatMinutesToTime(sched.end_minute)}${overnight} · ${sched.timezone}`;
                item.appendChild(windowMeta);

                const actions = document.createElement('div');
                actions.className = 'incognito-list-actions';

                const toggleBtn = document.createElement('button');
                toggleBtn.type = 'button';
                toggleBtn.className = 'btn-sm';
                toggleBtn.textContent = sched.active ? 'Disable' : 'Enable';
                toggleBtn.addEventListener('click', () => {
                    void toggleIncognitoSchedule(sched.schedule_id, !sched.active);
                });
                actions.appendChild(toggleBtn);

                const deleteBtn = document.createElement('button');
                deleteBtn.type = 'button';
                deleteBtn.className = 'btn-sm';
                deleteBtn.textContent = 'Delete';
                deleteBtn.addEventListener('click', () => {
                    void deleteIncognitoSchedule(sched.schedule_id);
                });
                actions.appendChild(deleteBtn);

                item.appendChild(actions);
                container.appendChild(item);
            }
        }

        async function refreshIncognitoSchedules() {
            if (isDemoIncognito) {
                renderIncognitoSchedules(demoSchedules);
                return;
            }
            try {
                const data = await apiJson(incognitoPath('schedules'), {
                    cache: 'no-store',
                    cancelKey: 'incognito:schedules',
                    errorMessage: 'Could not load pause schedules.',
                });
                renderIncognitoSchedules(data?.schedules || []);
            } catch (error) {
                if (isAbortError(error)) return;
                setStatusText('incognito-message', error.message || 'Could not load pause schedules.');
            }
        }

        async function createIncognitoSchedule() {
            const name = (document.getElementById('incognito-sched-name')?.value || '').trim();
            const daysMask = selectedScheduleDaysMask();
            const startMinute = parseTimeToMinutes(document.getElementById('incognito-sched-start')?.value);
            const endMinute = parseTimeToMinutes(document.getElementById('incognito-sched-end')?.value);
            const timezone = (document.getElementById('incognito-sched-tz')?.value || '').trim();
            if (!name) {
                setStatusText('incognito-message', 'Enter a schedule name.');
                return;
            }
            if (daysMask < 1) {
                setStatusText('incognito-message', 'Select at least one day of the week.');
                return;
            }
            if (startMinute === null || endMinute === null || startMinute === endMinute) {
                setStatusText('incognito-message', 'Choose valid start and end times that differ.');
                return;
            }
            if (!timezone) {
                setStatusText('incognito-message', 'Enter a valid IANA timezone (e.g., UTC or America/New_York).');
                return;
            }
            const payload = {
                name,
                days_mask: daysMask,
                start_minute: startMinute,
                end_minute: endMinute,
                timezone,
                active: true,
            };
            if (isDemoIncognito) {
                demoSchedules.unshift({ schedule_id: `inc_sched_demo${Date.now()}`, scope: 'global', ...payload });
                const nameInput = document.getElementById('incognito-sched-name');
                if (nameInput) nameInput.value = '';
                await refreshIncognitoSchedules();
                setStatusText('incognito-message', 'Demo schedule added.');
                return;
            }
            try {
                const response = await apiFetch(incognitoPath('schedules'), { method: 'POST', json: payload });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not save schedule (HTTP ${response.status}).`);
                const nameInput = document.getElementById('incognito-sched-name');
                if (nameInput) nameInput.value = '';
                setStatusText('incognito-message', 'Schedule saved.');
                await refreshIncognitoStatus();
                await refreshIncognitoSchedules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not save schedule.');
            }
        }

        async function toggleIncognitoSchedule(scheduleId, active) {
            if (isDemoIncognito) {
                const target = demoSchedules.find(s => s.schedule_id === scheduleId);
                if (target) target.active = active;
                await refreshIncognitoSchedules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`schedules/${encodeURIComponent(scheduleId)}`), {
                    method: 'PATCH',
                    json: { active },
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not update schedule (HTTP ${response.status}).`);
                setStatusText('incognito-message', active ? 'Schedule enabled.' : 'Schedule disabled.');
                await refreshIncognitoStatus();
                await refreshIncognitoSchedules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not update schedule.');
            }
        }

        async function deleteIncognitoSchedule(scheduleId) {
            if (isDemoIncognito) {
                demoSchedules = demoSchedules.filter(s => s.schedule_id !== scheduleId);
                await refreshIncognitoSchedules();
                return;
            }
            try {
                const response = await apiFetch(incognitoPath(`schedules/${encodeURIComponent(scheduleId)}`), {
                    method: 'DELETE',
                });
                const data = await response.json().catch(() => null);
                if (!response.ok) throw new Error(data?.detail || `Could not delete schedule (HTTP ${response.status}).`);
                setStatusText('incognito-message', 'Schedule deleted.');
                await refreshIncognitoStatus();
                await refreshIncognitoSchedules();
            } catch (error) {
                setStatusText('incognito-message', error.message || 'Could not delete schedule.');
            }
        }

        if ((window.dashboardConfig?.isAdmin || window.dashboardConfig?.isMember) && !isDemoIncognito) {
            refreshIncognitoStatus();
            setInterval(async () => {
                if (isLiveStreamConnected()) return;
                await refreshIncognitoStatus();
                refreshIncognitoModalData();
            }, 30000);
            setInterval(renderIncognitoStatus, 1000);
        }

        export {
            closeIncognitoControls,
            createIncognitoRule,
            createIncognitoSchedule,
            deleteIncognitoRule,
            deleteIncognitoSchedule,
            enableIncognitoPause,
            onIncognitoDurationChange,
            openIncognitoControls,
            refreshIncognitoModalData,
            refreshIncognitoRules,
            refreshIncognitoSchedules,
            refreshIncognitoSessions,
            refreshIncognitoStatus,
            resumeIncognitoTracking,
            searchIncognitoMedia,
            skipIncognitoSession,
            switchIncognitoTab,
            toggleIncognitoRule,
            toggleIncognitoSchedule,
            toggleIncognitoScheduleDay,
            updateIncognitoSchedulePreview,
            updateIncognitoSkipButton,
        };
