        import { apiFetch, apiJson, cancelApiRequest, isAbortError } from './api.js';
        import { fetchPlayback, renderPlayback } from './playback.js';

        let incognitoPauseState = null;
        let incognitoSubmitting = false;
        let incognitoSessionsRequest = 0;
        const personalIncognito = Boolean(window.dashboardConfig?.isMember) && !window.dashboardConfig?.isAdmin;
        const incognitoPath = path => personalIncognito ? `/api/incognito/personal/${path}` : `/api/incognito/${path}`;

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

        function renderIncognitoStatus() {
            const button = document.getElementById('incognito-status-button');
            const status = document.getElementById('incognito-current-status');
            const coverage = incognitoPauseState?.protection_coverage;
            const active = incognitoPauseState?.active;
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
            const enable = document.getElementById('incognito-enable-button');
            const disable = document.getElementById('incognito-disable-button');
            if (enable) {
                enable.disabled = incognitoSubmitting || !ready || bindingRequired || active
                    || (personalIncognito && incognitoPauseState?.global_active);
            }
            if (disable) disable.disabled = incognitoSubmitting || !ready || !active;
            updateIncognitoSkipButton();
            if (!canListIncognitoSessions()) {
                const controls = document.getElementById('incognito-session-controls');
                if (controls) controls.hidden = true;
            }
        }

        async function refreshIncognitoStatus() {
            if ((!window.dashboardConfig?.isAdmin && !window.dashboardConfig?.isMember) || window.dashboardConfig?.isDemo) return;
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
                const message = document.getElementById('incognito-message');
                if (message) message.textContent = error.message || 'Incognito status is unavailable.';
            }
        }

        async function openIncognitoControls() {
            const modal = document.getElementById('incognito-modal');
            if (!modal) return;
            modal.style.display = 'flex';
            const title = document.getElementById('incognito-title');
            if (title) title.textContent = personalIncognito ? 'Personal Incognito' : 'Incognito';
            const explanation = modal.querySelector('.incognito-explanation');
            if (explanation) explanation.textContent = personalIncognito
                ? 'Pause tracking for your linked media-server profiles. Activity excluded during a pause stays private after resume.'
                : 'Global pause applies to all viewing accounts. Activity excluded during a pause will stay private after resume. Already delivered tracker history cannot be withdrawn automatically.';
            const message = document.getElementById('incognito-message');
            if (message) message.textContent = '';
            await refreshIncognitoStatus();
            await refreshIncognitoSessions();
        }

        function closeIncognitoControls() {
            const modal = document.getElementById('incognito-modal');
            if (modal) modal.style.display = 'none';
            incognitoSessionsRequest++;
            cancelApiRequest('incognito:sessions');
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
            const duration = select.value === 'indefinite' ? null : Number(select.value);
            submitIncognitoRequest(incognitoPath('enable'), { duration_minutes: duration });
        }

        function resumeIncognitoTracking() {
            submitIncognitoRequest(incognitoPath('disable'), null);
        }

        async function refreshIncognitoSessions() {
            const request = ++incognitoSessionsRequest;
            const controls = document.getElementById('incognito-session-controls');
            const select = document.getElementById('incognito-session');
            const possibleNote = document.getElementById('incognito-possible-match-note');
            if (!canListIncognitoSessions()) {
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

        if ((window.dashboardConfig?.isAdmin || window.dashboardConfig?.isMember) && !window.dashboardConfig?.isDemo) {
            refreshIncognitoStatus();
            setInterval(async () => {
                await refreshIncognitoStatus();
                if (document.getElementById('incognito-modal')?.style.display === 'flex') {
                    await refreshIncognitoSessions();
                }
            }, 30000);
            setInterval(renderIncognitoStatus, 1000);
            document.getElementById('incognito-modal')?.addEventListener('keydown', event => {
                if (event.key === 'Escape') closeIncognitoControls();
            });
        }

        export {
            closeIncognitoControls,
            enableIncognitoPause,
            openIncognitoControls,
            resumeIncognitoTracking,
            skipIncognitoSession,
            updateIncognitoSkipButton,
        };
