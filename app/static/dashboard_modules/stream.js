        import { fetchEvents, loadQueueInspector } from './activity.js';
        import { appUrl, isDemo } from './api.js';
        import { refreshIncognitoSessions, refreshIncognitoStatus } from './incognito.js';
        import { fetchPlayback } from './playback.js';
        import { isModalOpen } from './ui.js';

        let streamEnabled = false;
        let eventSource = null;
        let streamConnected = false;
        let fallbackTimer = null;
        let reconnectTimer = null;
        let consecutiveErrors = 0;
        const debounceTimers = new Map();

        function clearDebounceTimers() {
            for (const timer of debounceTimers.values()) {
                clearTimeout(timer);
            }
            debounceTimers.clear();
        }

        function scheduleChannel(key, fn, delayMs = 150) {
            const existing = debounceTimers.get(key);
            if (existing) clearTimeout(existing);
            const timer = setTimeout(() => {
                debounceTimers.delete(key);
                void fn();
            }, delayMs);
            debounceTimers.set(key, timer);
        }

        function updateLiveStreamBadge(mode) {
            const badge = document.getElementById('live-stream-badge');
            if (!badge) return;
            badge.classList.remove('is-live', 'is-polling');
            if (mode === 'live') {
                badge.hidden = false;
                badge.textContent = '● Live';
                badge.classList.add('is-live');
                badge.title = 'Real-time Server-Sent Events connected';
            } else if (mode === 'polling') {
                badge.hidden = false;
                badge.textContent = 'Polling (30s)';
                badge.classList.add('is-polling');
                badge.title = 'Using 30-second polling fallback';
            } else {
                badge.hidden = true;
                badge.textContent = '';
                badge.removeAttribute('title');
            }
        }

        function startFallbackPolling() {
            if (fallbackTimer) return;
            fallbackTimer = setInterval(() => {
                void fetchEvents();
                void fetchPlayback();
            }, 30000);
        }

        function stopFallbackPolling() {
            if (!fallbackTimer) return;
            clearInterval(fallbackTimer);
            fallbackTimer = null;
        }

        function closeEventSource() {
            if (eventSource) {
                eventSource.close();
                eventSource = null;
            }
            streamConnected = false;
        }

        function parseEventData(event) {
            if (!event || typeof event.data !== 'string' || !event.data) return {};
            try {
                const parsed = JSON.parse(event.data);
                return parsed && typeof parsed === 'object' ? parsed : {};
            } catch (_e) {
                return {};
            }
        }

        function scheduleReconnect() {
            if (!streamEnabled || isDemo || document.visibilityState === 'hidden' || reconnectTimer) {
                return;
            }
            const delayMs = Math.min(60000, 1000 * (2 ** Math.min(Math.max(0, consecutiveErrors - 1), 6)));
            reconnectTimer = setTimeout(() => {
                reconnectTimer = null;
                connectStream();
            }, delayMs);
        }

        function connectStream() {
            if (!streamEnabled || isDemo || typeof EventSource !== 'function') {
                return;
            }
            if (reconnectTimer) {
                clearTimeout(reconnectTimer);
                reconnectTimer = null;
            }
            closeEventSource();
            const source = new EventSource(appUrl('/api/stream'));
            eventSource = source;

            const markConnected = () => {
                if (eventSource !== source || !streamEnabled) return;
                streamConnected = true;
                consecutiveErrors = 0;
                stopFallbackPolling();
                updateLiveStreamBadge('live');
            };

            source.onopen = markConnected;
            source.addEventListener('connected', markConnected);
            source.addEventListener('playback', () => {
                scheduleChannel('playback', () => fetchPlayback());
            });
            source.addEventListener('activity', () => {
                scheduleChannel('activity', () => fetchEvents());
            });
            source.addEventListener('incognito', () => {
                scheduleChannel('incognito', async () => {
                    await refreshIncognitoStatus();
                    if (isModalOpen('incognito-modal')) {
                        await refreshIncognitoSessions();
                    }
                });
            });
            source.addEventListener('queue', () => {
                scheduleChannel('queue', () => {
                    if (document.getElementById('queue-inspector')?.open) {
                        return loadQueueInspector();
                    }
                    return Promise.resolve();
                });
            });
            source.addEventListener('webhook_listen', (event) => {
                window.dispatchEvent(new CustomEvent('omniscrobble:webhook-listen', {
                    detail: parseEventData(event),
                }));
            });
            source.addEventListener('reconciliation', (event) => {
                window.dispatchEvent(new CustomEvent('omniscrobble:reconciliation-progress', {
                    detail: parseEventData(event),
                }));
            });
            source.onerror = () => {
                if (eventSource !== source) return;
                closeEventSource();
                if (!streamEnabled) {
                    updateLiveStreamBadge('off');
                    return;
                }
                consecutiveErrors += 1;
                startFallbackPolling();
                updateLiveStreamBadge('polling');
                scheduleReconnect();
            };
        }

        export function setLiveStreamEnabled(enabled) {
            streamEnabled = Boolean(enabled);
            if (reconnectTimer) {
                clearTimeout(reconnectTimer);
                reconnectTimer = null;
            }
            clearDebounceTimers();
            if (!streamEnabled) {
                closeEventSource();
                stopFallbackPolling();
                updateLiveStreamBadge('off');
                return;
            }
            if (isDemo || typeof EventSource !== 'function') {
                closeEventSource();
                startFallbackPolling();
                updateLiveStreamBadge(isDemo ? 'off' : 'polling');
                return;
            }
            connectStream();
        }

        export function isLiveStreamConnected() {
            return Boolean(streamEnabled && streamConnected);
        }

        export function getLiveStreamState() {
            return {
                enabled: streamEnabled,
                connected: streamConnected,
                polling: Boolean(fallbackTimer),
                consecutiveErrors,
            };
        }

        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible' && streamEnabled && !isDemo && !eventSource) {
                consecutiveErrors = 0;
                connectStream();
            }
        });

        window.addEventListener('pagehide', () => {
            if (reconnectTimer) {
                clearTimeout(reconnectTimer);
                reconnectTimer = null;
            }
            clearDebounceTimers();
            closeEventSource();
            stopFallbackPolling();
        });
