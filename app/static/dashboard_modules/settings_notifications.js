        import { apiFetch, isDemo } from './api.js';

        const FAILURE_ALERT_CATEGORIES = [
            'watch_history',
            'collection_quota',
            'collection_failure',
            'realtime_playback',
            'reconciliation',
            'cowatch',
        ];
        const FAILURE_ALERT_DEFAULTS = {
            watch_history: 'terminal_only',
            collection_quota: 'first_incident',
            collection_failure: 'terminal_only',
            realtime_playback: 'off',
            reconciliation: 'terminal_only',
            cowatch: 'terminal_only',
        };
        const FAILURE_TRACKERS = ['trakt', 'simkl', 'anilist', 'mal', 'tmdb', 'letterboxd'];

        function updateFailureTrackerEffectiveLabels() {
            const masterEnabled = Boolean(document.getElementById('settings-notif-failure-check')?.checked ?? true);
            const watchMode = document.getElementById('settings-fa-cat-watch_history')?.value || 'terminal_only';
            for (const tracker of FAILURE_TRACKERS) {
                const select = document.getElementById(`settings-fa-trk-${tracker}`);
                const label = document.getElementById(`settings-fa-trk-${tracker}-effective`);
                if (!select || !label) continue;
                const val = select.value || 'inherit';
                if (!masterEnabled) {
                    label.textContent = '(effective: off — master disabled)';
                } else if (val === 'inherit') {
                    label.textContent = `(inherits category, e.g. ${watchMode.replaceAll('_', ' ')})`;
                } else {
                    label.textContent = `(narrowed to ${val.replaceAll('_', ' ')})`;
                }
            }
        }

        function resetFailureTrackerOverrides() {
            for (const tracker of FAILURE_TRACKERS) {
                const select = document.getElementById(`settings-fa-trk-${tracker}`);
                if (select) select.value = 'inherit';
            }
            updateFailureTrackerEffectiveLabels();
        }

        async function previewFailureAlertPolicy(dryRun = true) {
            const category = document.getElementById('settings-fa-preview-category')?.value || 'watch_history';
            const tracker = document.getElementById('settings-fa-preview-tracker')?.value || 'trakt';
            const output = document.getElementById('settings-fa-preview-output');
            const demo = isDemo ? '?demo=true' : '';
            if (output) output.textContent = dryRun ? 'Evaluating saved failure policy...' : 'Sending sample failure alert...';
            try {
                const response = await apiFetch(`/api/notifications/preview-route${demo}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ event: 'failure', category, tracker, dry_run: dryRun })
                });
                const result = await response.json();
                if (!response.ok) throw new Error(result.detail || result.message || 'Preview failed');
                const preview = result.preview || {};
                const channels = Array.isArray(preview.destinations) && preview.destinations.length
                    ? preview.destinations.join(', ')
                    : 'none configured';
                if (output) {
                    const verb = preview.would_send ? 'Would send' : 'Suppressed';
                    output.textContent = `${verb} (${preview.effective_mode || 'unknown'}) · channels: ${channels} · ${preview.reason || result.message || ''} ${preview.cooldown_summary || ''}`.trim();
                }
            } catch (error) {
                if (output) output.textContent = `Preview failed: ${error.message}`;
            }
        }

        async function refreshNotificationIncidents() {
            const summaryEl = document.getElementById('notification-incidents-summary');
            const listEl = document.getElementById('notification-incidents-list');
            if (!summaryEl || !listEl) return;
            const demo = isDemo ? '?demo=true' : '';
            try {
                const response = await apiFetch(`/api/notifications/incidents${demo}`);
                if (!response.ok) {
                    summaryEl.textContent = response.status === 401
                        ? 'Admin access is required to view alert incidents.'
                        : 'Could not load alert incidents.';
                    listEl.replaceChildren();
                    return;
                }
                const data = await response.json();
                const lastAlert = data.last_notified_at ? new Date(data.last_notified_at).toLocaleString() : 'None yet';
                summaryEl.textContent = `Open incidents: ${data.open_count ?? 0} · Suppressed notifications: ${data.total_suppressed ?? 0} · Last alert: ${lastAlert}`;
                listEl.replaceChildren();
                const incidents = Array.isArray(data.incidents) ? data.incidents : [];
                if (!incidents.length) {
                    const empty = document.createElement('p');
                    empty.className = 'u-font-size-12px u-color-text-muted';
                    empty.textContent = 'No active or recent deduplicated failure incidents.';
                    listEl.append(empty);
                    return;
                }
                for (const inc of incidents) {
                    const card = document.createElement('article');
                    card.className = `recovery-check recovery-check-${inc.status === 'open' ? 'warn' : 'pass'}`;
                    const heading = document.createElement('div');
                    heading.className = 'recovery-check-heading';
                    const title = document.createElement('strong');
                    title.textContent = `${inc.tracker} · ${String(inc.category || '').replaceAll('_', ' ')} (${inc.reason_code})`;
                    const badge = document.createElement('span');
                    badge.className = 'recovery-check-status';
                    badge.textContent = inc.status;
                    heading.append(title, badge);
                    const meta = document.createElement('p');
                    meta.textContent = `Scope: ${inc.account_scope} · Operation: ${inc.operation_kind} · Suppressed: ${inc.suppressed_count ?? 0} · Sent: ${inc.delivery_count ?? 0}`;
                    card.append(heading, meta);
                    if (inc.status === 'open') {
                        const actions = document.createElement('div');
                        actions.style.display = 'flex';
                        actions.style.flexWrap = 'wrap';
                        actions.style.gap = '6px';
                        const resetBtn = document.createElement('button');
                        resetBtn.type = 'button';
                        resetBtn.className = 'btn-sm';
                        resetBtn.textContent = 'Reset incident';
                        resetBtn.addEventListener('click', () => resetNotificationIncident(inc.incident_key));
                        actions.append(resetBtn);
                        card.append(actions);
                    }
                    listEl.append(card);
                }
            } catch (_error) {
                summaryEl.textContent = 'Could not load alert incidents.';
            }
        }

        async function resetNotificationIncident(incidentKey) {
            const summaryEl = document.getElementById('notification-incidents-summary');
            const demo = isDemo ? '?demo=true' : '';
            try {
                const response = await apiFetch(`/api/notifications/incidents/${encodeURIComponent(incidentKey)}/reset${demo}`, {
                    method: 'POST',
                });
                if (!response.ok) {
                    if (summaryEl) {
                        summaryEl.textContent = response.status === 401
                            ? 'Admin access is required to reset alert incidents.'
                            : 'Could not reset alert incident.';
                    }
                    return;
                }
                await refreshNotificationIncidents();
            } catch (_error) {
                if (summaryEl) {
                    summaryEl.textContent = 'Could not reset alert incident.';
                }
            }
        }

        function previewNotificationRoute(event) {
            const destinations = Array.from(document.getElementById(`settings-notif-route-${event}-destinations`)?.selectedOptions || []).map(option => option.textContent.trim());
            const severity = document.getElementById(`settings-notif-route-${event}-severity`)?.value || 'normal';
            const profiles = Array.from(document.getElementById(`settings-notif-route-${event}-profiles`)?.selectedOptions || []).map(option => option.textContent.trim());
            const output = document.getElementById(`settings-notif-route-${event}-preview`);
            if (!output) return;
            const destinationText = destinations.length ? destinations.join(', ') : 'No channels selected';
            const profileText = profiles.length ? ` · profiles: ${profiles.join(', ')}` : ' · all profiles';
            const throttleText = event === 'failure'
                ? ' Failure alerts follow category/tracker policies and incident-aware deduplication.'
                : event === 'token_expiry'
                    ? ' Token expiry alerts are limited to once per service per 24 hours.'
                    : '';
            output.textContent = `${destinationText}${profileText} · ${severity} severity.${throttleText}`;
        }

        async function sendNotificationRoutePreview(event) {
            const status = document.getElementById(`settings-notif-route-${event}-delivery`);
            const demo = isDemo ? '?demo=true' : '';
            if (status) status.textContent = 'Sending sample...';
            try {
                const response = await apiFetch(`/api/notifications/preview-route${demo}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ event })
                });
                const result = await response.json();
                if (!response.ok || !result.success) throw new Error(result.message || 'No selected configured channel delivered the sample.');
                if (status) status.textContent = result.message || 'Sample delivered.';
            } catch (error) {
                if (status) status.textContent = `Preview failed: ${error.message}`;
            }
        }

        async function testNotificationChannel(channel) {
            const ch = (channel || 'discord').toLowerCase();
            const btn = document.getElementById(`settings-notif-${ch}-test-btn`);
            const statusEl = document.getElementById(`settings-notif-${ch}-status`);

            if (btn) {
                btn.disabled = true;
                btn.innerText = 'Testing...';
            }
            if (statusEl) {
                statusEl.innerText = 'Dispatching test alert...';
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const body = { channel: ch };
                if (ch === 'discord') {
                    body.discord_webhook_url = document.getElementById('settings-notif-discord-url')?.value.trim() || '';
                } else if (ch === 'telegram') {
                    body.telegram_bot_token = document.getElementById('settings-notif-telegram-token')?.value.trim() || '';
                    body.telegram_chat_id = document.getElementById('settings-notif-telegram-chat')?.value.trim() || '';
                } else if (ch === 'ntfy') {
                    body.ntfy_url = document.getElementById('settings-notif-ntfy-url')?.value.trim() || '';
                    body.ntfy_auth_token = document.getElementById('settings-notif-ntfy-auth')?.value.trim() || '';
                } else if (ch === 'pushover') {
                    body.pushover_user_key = document.getElementById('settings-notif-pushover-user')?.value.trim() || '';
                    body.pushover_api_token = document.getElementById('settings-notif-pushover-token')?.value.trim() || '';
                } else if (ch === 'gotify') {
                    body.gotify_url = document.getElementById('settings-notif-gotify-url')?.value.trim() || '';
                    body.gotify_token = document.getElementById('settings-notif-gotify-token')?.value.trim() || '';
                } else if (ch === 'matrix') {
                    body.matrix_homeserver_url = document.getElementById('settings-notif-matrix-url')?.value.trim() || '';
                    body.matrix_room_id = document.getElementById('settings-notif-matrix-room')?.value.trim() || '';
                    body.matrix_access_token = document.getElementById('settings-notif-matrix-token')?.value.trim() || '';
                }

                const url = isDemo ? '/api/notifications/test?demo=true' : '/api/notifications/test';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body)
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    if (statusEl) {
                        statusEl.innerText = '✓ Alert delivered!';
                        statusEl.style.color = 'var(--status-playing)';
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = '✗ ' + (data.message || 'Delivery failed');
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = '✗ ' + err.message;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = `🔔 Test ${ch.charAt(0).toUpperCase() + ch.slice(1)}`;
                }
            }
        }

        async function triggerWeeklyDigestNow() {
            const btn = document.getElementById('settings-digest-now-btn');
            const statusEl = document.getElementById('settings-digest-status');

            if (btn) {
                btn.disabled = true;
                btn.innerText = 'Dispatching...';
            }
            if (statusEl) {
                statusEl.innerText = 'Compiling 7-day watch telemetry...';
                statusEl.style.color = 'var(--status-finished)';
            }

            try {
                const url = isDemo ? '/api/notifications/digest?demo=true' : '/api/notifications/digest';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' }
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    if (statusEl) {
                        statusEl.innerText = `✓ ${data.message || 'Weekly digest dispatched successfully!'}`;
                        statusEl.style.color = 'var(--status-playing)';
                    }
                } else {
                    if (statusEl) {
                        statusEl.innerText = `✗ ${data.message || 'Failed to send weekly digest'}`;
                        statusEl.style.color = 'var(--status-error)';
                    }
                }
            } catch (err) {
                if (statusEl) {
                    statusEl.innerText = `✗ Error: ${err.message}`;
                    statusEl.style.color = 'var(--status-error)';
                }
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.innerText = '⚡ Send Digest Now';
                }
            }
        }

        async function triggerUpcomingDropCheck(btn) {
            const statusEl = document.getElementById('settings-notif-check-drops-status');
            if (btn) btn.disabled = true;
            if (statusEl) statusEl.textContent = 'Checking upcoming drops...';
            try {
                const url = isDemo ? '/api/up-next/check-alerts?demo=true' : '/api/up-next/check-alerts';
                const res = await apiFetch(url, { method: 'POST' });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (statusEl) statusEl.textContent = data.detail || 'Drop check failed.';
                    return;
                }
                if (data.status === 'disabled') {
                    if (statusEl) statusEl.textContent = 'Disabled — enable and save first.';
                } else {
                    const checked = Number(data.checked || 0);
                    const sent = Number(data.sent || 0);
                    const skipped = Number(data.skipped_duplicate || 0);
                    if (statusEl) statusEl.textContent = `Checked ${checked}, sent ${sent}, skipped ${skipped} duplicate(s).`;
                }
            } catch (_err) {
                if (statusEl) statusEl.textContent = 'Could not run drop check right now.';
            } finally {
                if (btn) btn.disabled = false;
            }
        }

        export {
            FAILURE_ALERT_CATEGORIES,
            FAILURE_ALERT_DEFAULTS,
            FAILURE_TRACKERS,
            previewFailureAlertPolicy,
            previewNotificationRoute,
            refreshNotificationIncidents,
            resetFailureTrackerOverrides,
            resetNotificationIncident,
            sendNotificationRoutePreview,
            testNotificationChannel,
            triggerUpcomingDropCheck,
            triggerWeeklyDigestNow,
            updateFailureTrackerEffectiveLabels,
        };
