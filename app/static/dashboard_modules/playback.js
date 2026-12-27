        import { apiJson, isAbortError, isAdmin, isDemo } from './api.js';

        let playbackRequest = 0;
        let currentMovieSession = null;
        let currentManualSession = null;
        const playbackStateLabels = new Map([
            ['playing', 'Currently Streaming'],
            ['buffering', 'Buffering'],
            ['ending', 'Waiting for Plex']
        ]);
        const manualActiveLabels = new Map([
            ['paused', 'Manual Playback — Paused'],
            ['completion_due', 'Manual Playback — Completion Due'],
            ['confirmation_required', 'Manual Playback — Confirmation Required'],
            ['legacy_stuck', 'Manual Playback — Legacy Session'],
            ['superseded_by_native', 'Manual Playback — Superseded by Player'],
            ['completing', 'Manual Playback — Completing']
        ]);
        const manualFinishedLabels = new Map([
            ['delivered', 'Manual Playback — Delivered'],
            ['partial', 'Manual Playback — Partial Delivery'],
            ['completed_pending_delivery', 'Manual Playback — Delivery Queued'],
            ['uncertain', 'Manual Playback — Uncertain Delivery'],
            ['failed', 'Manual Playback — Delivery Failed'],
            ['skipped', 'Manual Playback — Skipped'],
            ['cancelled', 'Manual Playback — Cancelled'],
            ['superseded_by_native', 'Manual Playback — Superseded by Player']
        ]);

        function formatMinutes(ms) {
            return `${Math.max(0, Math.round((Number(ms) || 0) / 60000))}m`;
        }

        async function runManualControl(endpoint, body, btn) {
            if (btn) btn.disabled = true;
            try {
                const url = isDemo ? `${endpoint}?demo=true` : endpoint;
                const data = await apiJson(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body),
                });
                if (data && data.message && (data.status === 'completion_in_flight' || data.status === 'confirmation_required')) {
                    window.alert(data.message);
                }
                await fetchPlayback();
                if (typeof window.fetchEvents === 'function') {
                    window.fetchEvents();
                }
                return data;
            } catch (e) {
                console.error(`Manual playback control failed (${endpoint}):`, e);
                window.alert('Manual playback action failed: ' + (e.message || 'Unknown error'));
                void fetchPlayback();
                return null;
            } finally {
                if (btn) btn.disabled = false;
            }
        }

        async function pauseManualPlayback() {
            if (!currentManualSession || !currentManualSession.key) return null;
            return runManualControl(
                '/api/scrobble/manual/pause',
                { session_key: currentManualSession.key, generation: currentManualSession.generation || null },
                document.getElementById('stream-manual-pause-btn')
            );
        }

        async function resumeManualPlayback() {
            if (!currentManualSession || !currentManualSession.key) return null;
            return runManualControl(
                '/api/scrobble/manual/resume',
                { session_key: currentManualSession.key, generation: currentManualSession.generation || null },
                document.getElementById('stream-manual-resume-btn')
            );
        }

        async function finishManualPlayback() {
            if (!currentManualSession || !currentManualSession.key) return null;
            const needsConfirm = currentManualSession.manual_status === 'confirmation_required'
                || currentManualSession.manual_status === 'legacy_stuck';
            if (needsConfirm && !window.confirm('Confirm finishing this stale or legacy manual session and sending watched history to its targets?')) {
                return null;
            }
            return runManualControl(
                '/api/scrobble/manual/finish',
                {
                    session_key: currentManualSession.key,
                    generation: currentManualSession.generation || null,
                    confirm_stale: needsConfirm,
                },
                document.getElementById('stream-manual-finish-btn')
            );
        }

        async function cancelManualPlayback() {
            if (!currentManualSession || !currentManualSession.key) return null;
            if (!window.confirm('Cancel this manual playback session without recording watched history?')) {
                return null;
            }
            return runManualControl(
                '/api/scrobble/manual/cancel',
                { session_key: currentManualSession.key, generation: currentManualSession.generation || null },
                document.getElementById('stream-manual-cancel-btn')
            );
        }

        function updateManualControlButtons(session) {
            const pauseBtn = document.getElementById('stream-manual-pause-btn');
            const resumeBtn = document.getElementById('stream-manual-resume-btn');
            const finishBtn = document.getElementById('stream-manual-finish-btn');
            const cancelBtn = document.getElementById('stream-manual-cancel-btn');
            if (pauseBtn && !pauseBtn.dataset.boundManual) {
                pauseBtn.dataset.boundManual = '1';
                pauseBtn.addEventListener('click', pauseManualPlayback);
            }
            if (resumeBtn && !resumeBtn.dataset.boundManual) {
                resumeBtn.dataset.boundManual = '1';
                resumeBtn.addEventListener('click', resumeManualPlayback);
            }
            if (finishBtn && !finishBtn.dataset.boundManual) {
                finishBtn.dataset.boundManual = '1';
                finishBtn.addEventListener('click', finishManualPlayback);
            }
            if (cancelBtn && !cancelBtn.dataset.boundManual) {
                cancelBtn.dataset.boundManual = '1';
                cancelBtn.addEventListener('click', cancelManualPlayback);
            }
            const show = Boolean(session && session.is_manual && (isAdmin || isDemo) && session.key);
            if (!show) {
                currentManualSession = null;
                if (pauseBtn) pauseBtn.hidden = true;
                if (resumeBtn) resumeBtn.hidden = true;
                if (finishBtn) finishBtn.hidden = true;
                if (cancelBtn) cancelBtn.hidden = true;
                return;
            }
            currentManualSession = session;
            const isTimed = session.manual_mode === 'timed';
            const mStatus = session.manual_status || '';
            const completing = mStatus === 'completing';
            if (pauseBtn) pauseBtn.hidden = !(isTimed && !completing && session.state === 'playing' && mStatus !== 'superseded_by_native');
            if (resumeBtn) resumeBtn.hidden = !(isTimed && !completing && (mStatus === 'paused' || mStatus === 'confirmation_required'));
            if (finishBtn) finishBtn.hidden = completing;
            if (cancelBtn) cancelBtn.hidden = completing;
        }

        async function toggleMovieSessionCowatch() {
            const btn = document.getElementById('stream-cowatch-btn');
            if (!currentMovieSession || !currentMovieSession.key || !btn) return;
            const sessionKey = currentMovieSession.key;
            const nextMode = currentMovieSession.cowatch_effective ? 'exclude' : 'include';
            btn.disabled = true;
            try {
                const url = isDemo ? '/api/cowatch/session-override?demo=true' : '/api/cowatch/session-override';
                const data = await apiJson(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ session_key: sessionKey, mode: nextMode }),
                });
                if (data && data.status === 'ok' && currentMovieSession && currentMovieSession.key === sessionKey) {
                    currentMovieSession.cowatch_override = data.cowatch_override;
                    currentMovieSession.cowatch_effective = Boolean(data.cowatch_effective);
                    currentMovieSession.cowatch_reason = data.cowatch_reason || '';
                    updateMovieCowatchButton(currentMovieSession);
                }
            } catch (e) {
                console.error('Error updating movie Co-Watch override:', e);
                void fetchPlayback();
            } finally {
                btn.disabled = false;
            }
        }

        function updateMovieCowatchButton(session) {
            const btn = document.getElementById('stream-cowatch-btn');
            if (!btn) return;
            if (!btn.dataset.boundCowatch) {
                btn.dataset.boundCowatch = '1';
                btn.addEventListener('click', toggleMovieSessionCowatch);
            }
            if (!session || session.is_manual || !(isAdmin || isDemo) || session.media_type !== 'movie' || !session.cowatch_available || !session.key) {
                currentMovieSession = null;
                btn.hidden = true;
                btn.classList.remove('is-active');
                return;
            }
            currentMovieSession = session;
            const active = Boolean(session.cowatch_effective);
            btn.hidden = false;
            btn.classList.toggle('is-active', active);
            btn.textContent = active ? '👥 Co-Watching Movie' : '👤 Solo • Co-Watch Movie';
            btn.title = active
                ? 'Active movie will Co-Watch on completion. Click to switch this session to Solo Only.'
                : 'Active movie is Solo Only. Click to enable Watch Together for this session.';
        }

        async function fetchPlayback() {
            const request = ++playbackRequest;
            try {
                const url = isDemo ? '/api/playback?demo=true' : '/api/playback';
                const data = await apiJson(url, { cancelKey: 'playback:poll' });
                if (request === playbackRequest && data && ('active_sessions' in data || 'recently_finished' in data)) {
                    renderPlayback(data);
                }
            } catch (e) {
                if (isAbortError(e)) return;
                console.error('Error fetching playback:', e);
            }
        }

        function renderPlayback(data) {
            const card = document.getElementById('active-playback-card');
            if (!card) return;
            const sessions = data.active_sessions || [];
            const posterImg = document.getElementById('stream-poster-img');
            const posterFallback = document.getElementById('stream-poster-fallback');
            const backdropEl = document.getElementById('stream-ambient-backdrop');
            const progressLabel = document.getElementById('stream-progress-label');
            const progressText = document.getElementById('stream-progress-text');
            const progressTrack = document.getElementById('stream-progress-track');
            const progressBar = document.getElementById('stream-progress-bar');
            const thresholdStatus = document.getElementById('stream-threshold-status');
            const deliveryStatus = document.getElementById('stream-delivery-status');
            if (progressLabel) progressLabel.textContent = 'Playback Progress';
            if (thresholdStatus) thresholdStatus.textContent = '';
            if (deliveryStatus) {
                deliveryStatus.textContent = '';
                deliveryStatus.hidden = true;
            }
            const session = sessions[0] || data.recently_finished;
            const progressAvailable = session && session.progress_available !== false && Number.isFinite(session.progress);
            if (session && session.is_manual) {
                const isTimed = session.manual_mode === 'timed' && session.runtime_ms > 0;
                if (progressLabel) {
                    progressLabel.textContent = isTimed ? 'Manual playback — estimated progress' : 'Manual playback — no timer';
                }
                if (progressTrack) progressTrack.hidden = !isTimed;
                if (isTimed) {
                    const rem = sessions.length && session.remaining_str ? ` • ${session.remaining_str}` : '';
                    if (progressText) progressText.textContent = `Estimated ${session.progress.toFixed(1)}%${rem}`;
                    if (progressBar) progressBar.style.width = `${session.progress}%`;
                } else {
                    if (progressText) progressText.textContent = session.remaining_str || 'Progress unavailable';
                    if (progressBar) progressBar.style.width = '0%';
                }
            } else if (session) {
                if (progressTrack) progressTrack.hidden = !progressAvailable;
                const remainingTime = sessions.length && session.remaining_str ? ` • ${session.remaining_str}` : '';
                let label = '';
                if (session.progress_estimated) {
                    label = session.progress_stale ? 'Stale estimate ' : 'Estimated ';
                } else if (session.progress_stale) {
                    label = 'Last measured ';
                }
                if (progressText) {
                    progressText.textContent = progressAvailable
                        ? `${label}${session.progress.toFixed(1)}%${remainingTime}`
                        : 'Progress unavailable';
                }
                if (progressBar) progressBar.style.width = progressAvailable ? `${session.progress}%` : '0%';
            }

            if (sessions.length > 0) {
                const s = sessions[0];
                card.hidden = false;
                card.classList.remove('playback-state-playing', 'playback-state-paused', 'playback-state-finished');
                card.classList.add(s.state === 'playing' ? 'playback-state-playing' : 'playback-state-paused');
                let badgeLabel;
                if (s.is_manual) {
                    badgeLabel = manualActiveLabels.get(s.manual_status)
                        ?? (s.manual_mode === 'start_only' ? 'Manual Playback — Start-Only' : 'Manual Playback — Timed');
                } else {
                    badgeLabel = playbackStateLabels.get(s.state) ?? 'Paused';
                }
                document.getElementById('stream-state-badge').textContent = badgeLabel;
                const devStr = (isAdmin && s.player) ? (` on ${s.player}${s.device ? ' (' + s.device + ')' : ''}`) : '';
                document.getElementById('stream-user-device').textContent = `• ${s.username}${devStr}`;
                document.getElementById('stream-title').textContent = s.title;
                document.getElementById('stream-trakt-link').href = s.trakt_url || 'https://trakt.tv';
                updateMovieCowatchButton(s);
                updateManualControlButtons(s);
                const threshold = Number(s.media_type === 'movie' ? card.dataset.movieThreshold : card.dataset.episodeThreshold);
                if (s.is_manual && thresholdStatus) {
                    const parts = [];
                    if (s.manual_mode === 'timed' && s.runtime_ms > 0) {
                        const effThresh = Number(s.threshold_percent) || threshold;
                        parts.push(`Runtime: ${formatMinutes(s.runtime_ms)}`);
                        parts.push(`Elapsed: ${formatMinutes(s.elapsed_ms)}`);
                        parts.push(`Threshold: ${effThresh}%`);
                    } else if (s.manual_status === 'legacy_stuck') {
                        parts.push('Legacy manual session — no auto-completion scheduled');
                    } else {
                        parts.push('Start-only mode — use Finish Now or Mark Watched to record history');
                    }
                    if (isAdmin || isDemo) {
                        if (Array.isArray(s.selected_trackers)) {
                            parts.push(`Targets: ${s.selected_trackers.length ? s.selected_trackers.join(', ') : 'none'}`);
                        } else {
                            parts.push('Targets: all enabled');
                        }
                        parts.push(s.cowatch_intended ? 'Co-Watch' : 'Solo');
                    }
                    thresholdStatus.textContent = parts.join(' · ');
                } else if (progressAvailable && thresholdStatus && Number.isFinite(threshold)) {
                    const remaining = Math.round(Math.max(0, threshold - s.progress) * 10) / 10;
                    const measurementBelowThreshold = s.observed_offset_ms * 100 < threshold * s.duration_ms;
                    let detail;
                    if (s.progress_stale) {
                        detail = 'awaiting a fresh measurement';
                    } else if (s.progress_estimated && remaining === 0 && measurementBelowThreshold) {
                        detail = 'reached by estimate';
                    } else {
                        detail = `${remaining} percentage points remaining`;
                        if (s.state === 'playing' && s.duration_ms > 0 && remaining > 0) {
                            const minutes = Math.floor(Math.round(s.duration_ms / 1000 * remaining / 100) / 60);
                            detail += ` · about ${minutes}m to threshold`;
                        }
                    }
                    thresholdStatus.textContent = `Threshold: ${threshold}% · ${detail}`;
                }
                if (deliveryStatus) {
                    let deliveryNote = '';
                    if (s.is_manual) {
                        if (s.manual_status === 'confirmation_required') {
                            deliveryNote = 'Confirmation required before finishing or resuming';
                        } else if (s.manual_status === 'legacy_stuck') {
                            deliveryNote = 'Legacy session detected · confirm Finish Now or Cancel';
                        } else if (s.manual_status === 'superseded_by_native') {
                            deliveryNote = 'Held because native playback started for this item';
                        } else if (s.manual_status === 'completion_due') {
                            deliveryNote = 'Completion threshold reached · awaiting worker delivery';
                        }
                    } else if (s.state === 'ending') {
                        deliveryNote = 'Completion deferred · waiting for Plex verification';
                    } else if (!progressAvailable && s.progress_state === 'unknown') {
                        deliveryNote = 'Playback detected · awaiting Plex progress measurement';
                    }
                    deliveryStatus.textContent = deliveryNote;
                    deliveryStatus.hidden = !deliveryNote;
                }

                // Poster & Ambient Backdrop Update
                const pUrl = s.poster_url || (s.ids && s.ids.imdb ? `https://images.metahub.space/poster/medium/${s.ids.imdb}/img` : null);
                const bUrl = s.backdrop_url || (s.ids && s.ids.imdb ? `https://images.metahub.space/background/medium/${s.ids.imdb}/img` : pUrl);
                if (posterImg && posterFallback) {
                    if (pUrl) {
                        posterImg.src = pUrl;
                        posterImg.hidden = false;
                        posterFallback.hidden = true;
                    } else {
                        posterImg.hidden = true;
                        posterFallback.hidden = false;
                    }
                }
                if (backdropEl) {
                    if (bUrl) {
                        backdropEl.style.backgroundImage = `url('${bUrl}')`;
                    } else {
                        backdropEl.style.backgroundImage = 'none';
                        backdropEl.style.backgroundImage = 'radial-gradient(circle at top right, var(--accent-glow, rgba(56, 189, 248, 0.3)), transparent 60%)';
                    }
                }
            } else if (data.recently_finished) {
                const f = data.recently_finished;
                card.hidden = false;
                card.classList.remove('playback-state-playing', 'playback-state-paused', 'playback-state-finished');
                card.classList.add('playback-state-finished');
                document.getElementById('stream-state-badge').textContent = f.is_manual
                    ? (manualFinishedLabels.get(f.manual_status) ?? 'Manual Playback — Ended')
                    : 'Playback Ended';
                const fDevStr = (isAdmin && f.player) ? (` on ${f.player}`) : '';
                document.getElementById('stream-user-device').textContent = `• ${f.username}${fDevStr}`;
                document.getElementById('stream-title').textContent = f.title;
                document.getElementById('stream-trakt-link').href = f.trakt_url || 'https://trakt.tv';
                if (deliveryStatus && f.is_manual && f.remaining_str) {
                    deliveryStatus.textContent = f.remaining_str;
                    deliveryStatus.hidden = false;
                }
                updateMovieCowatchButton(null);
                updateManualControlButtons(null);

                // Poster & Ambient Backdrop Update
                const pUrl = f.poster_url;
                const bUrl = f.backdrop_url || pUrl;
                if (posterImg && posterFallback) {
                    if (pUrl) {
                        posterImg.src = pUrl;
                        posterImg.hidden = false;
                        posterFallback.hidden = true;
                    } else {
                        posterImg.hidden = true;
                        posterFallback.hidden = false;
                    }
                }
                if (backdropEl) {
                    if (bUrl) {
                        backdropEl.style.backgroundImage = `url('${bUrl}')`;
                    } else {
                        backdropEl.style.backgroundImage = 'none';
                        backdropEl.style.backgroundImage = 'radial-gradient(circle at top right, var(--accent-glow, rgba(56, 189, 248, 0.3)), transparent 60%)';
                    }
                }
            } else {
                updateMovieCowatchButton(null);
                updateManualControlButtons(null);
                card.hidden = true;
            }
        }

        export {
            cancelManualPlayback,
            fetchPlayback,
            finishManualPlayback,
            pauseManualPlayback,
            renderPlayback,
            resumeManualPlayback,
            toggleMovieSessionCowatch,
        };
