        import { apiFetch, apiJson, cancelApiRequest, escapeHtml, extractApiErrorMessage, isAbortError, isAdmin, isDemo } from './api.js';
        import { openUnlockModal } from './core.js';
        import { closeModal, openModal, registerModal } from './ui.js';
        import { loadDebugWebhooks } from './webhook_inspector.js';

        let allRawLogs = [];
        let allLogEntries = [];
        let visibleRawLogs = [];
        let logRefreshTimer = null;

        function parseLogEntry(line) {
            const levelMatch = line.match(/\[([A-Z]+)\]/);
            const timestampMatch = line.match(/\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))/);
            return { line, level: levelMatch ? levelMatch[1] : 'UNKNOWN', timestamp: timestampMatch ? timestampMatch[1] : '' };
        }

        function setLogAutoRefresh() {
            if (logRefreshTimer) clearInterval(logRefreshTimer);
            logRefreshTimer = null;
            const seconds = Number(document.getElementById('logs-refresh-interval')?.value || 0);
            if (!seconds || document.getElementById('diagnostics-pane-logs')?.hidden) return;
            logRefreshTimer = setInterval(fetchLogs, seconds * 1000);
        }

        function updateLogArchiveEstimate() {
            const size = Number(document.getElementById('logs-archive-size')?.value || 10);
            const countInput = document.getElementById('logs-archive-count');
            const maxCount = Math.max(1, Math.min(50, Math.floor(128 / size) - 1));
            if (countInput) {
                countInput.max = String(maxCount);
                if (Number(countInput.value) > maxCount) countInput.value = String(maxCount);
            }
            const count = Number(countInput?.value || 5);
            const estimate = document.getElementById('logs-archive-cap');
            if (estimate) estimate.textContent = `Maximum storage: about ${size * (count + 1)} MiB`;
        }

        async function saveLogArchiveSettings() {
            if (!isAdmin || isDemo) return;
            const sizeInput = document.getElementById('logs-archive-size');
            const countInput = document.getElementById('logs-archive-count');
            const status = document.getElementById('logs-archive-status');
            const maxMiB = Number(sizeInput?.value);
            const backupCount = Number(countInput?.value);
            const maxCount = Number.isFinite(maxMiB) && maxMiB > 0
                ? Math.max(1, Math.min(50, Math.floor(128 / maxMiB) - 1))
                : 1;
            if (!Number.isInteger(maxMiB) || maxMiB < 1 || maxMiB > 64 || !Number.isInteger(backupCount) || backupCount < 1 || backupCount > maxCount) {
                if (status) status.textContent = `Choose a file size from 1–64 MiB and no more than ${maxCount} archives at that size.`;
                return;
            }
            if (status) status.textContent = 'Saving…';
            try {
                const data = await apiJson('/api/settings', {
                    method: 'POST',
                    json: { logs: { max_bytes: maxMiB * 1024 * 1024, backup_count: backupCount } },
                    errorMessage: 'Unable to save log archive settings.',
                });
                const saved = data.settings?.logs || { max_bytes: maxMiB * 1024 * 1024, backup_count: backupCount };
                if (sizeInput) sizeInput.value = String(Math.round(saved.max_bytes / (1024 * 1024)));
                if (countInput) countInput.value = String(saved.backup_count);
                updateLogArchiveEstimate();
                if (status) status.textContent = 'Saved and applied.';
                fetchLogs();
            } catch (error) {
                if (status) status.textContent = `Save failed: ${error.message}`;
            }
        }

        function formatLogTimestamp(line) {
            const match = line.match(/\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2}))/);
            if (!match) return escapeHtml(line);
            const date = new Date(match[1]);
            if (Number.isNaN(date.getTime())) return escapeHtml(line);
            const local = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' }).format(date);
            return `${escapeHtml(line.slice(0, match.index))}<time datetime="${escapeHtml(match[1])}" title="UTC: ${escapeHtml(date.toISOString())}">${escapeHtml(local)}</time>${escapeHtml(line.slice(match.index + match[1].length))}`;
        }

        function openLogsModal() {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            openDiagnosticsDrawer('logs');
            fetchLogs();
        }

        function closeLogsModal() {
            closeDiagnosticsDrawer();
        }

        registerModal('diagnostics-modal', {
            onClose: () => {
                if (logRefreshTimer) clearInterval(logRefreshTimer);
                logRefreshTimer = null;
                cancelApiRequest('logs:poll');
                cancelApiRequest('webhook_inspector:load');
            },
        });

        function openDiagnosticsDrawer(tab = 'logs') {
            openModal('diagnostics-modal');
            switchDiagnosticsTab(tab);
        }

        function switchDiagnosticsTab(tab) {
            ['logs', 'inspector', 'selftest'].forEach((name) => {
                const pane = document.getElementById(`diagnostics-pane-${name}`);
                const button = document.getElementById(`diagnostics-tab-${name}`);
                if (pane) pane.hidden = name !== tab;
                if (button) button.setAttribute('aria-selected', String(name === tab));
            });
            if (tab === 'inspector') loadDebugWebhooks();
            setLogAutoRefresh();
        }

        function closeDiagnosticsDrawer() {
            closeModal('diagnostics-modal');
        }

        async function fetchLogs() {
            const terminal = document.getElementById('logs-terminal');
            const badge = document.getElementById('logs-source-badge');
            if (!terminal) return;
            try {
                const url = isDemo ? '/api/logs?demo=true' : '/api/logs';
                const res = await apiFetch(url, { cancelKey: 'logs:poll' });
                if (res.ok) {
                    const data = await res.json();
                    if (badge) {
                        badge.textContent = data.source === 'journalctl' ? 'journalctl --user' : (data.source.includes('demo') ? 'simulated journal' : 'app buffer');
                    }
                    allRawLogs = data.lines || [];
                    allLogEntries = data.entries || allRawLogs.map(parseLogEntry);
                    const archivePanel = document.getElementById('logs-archive-settings');
                    if (archivePanel) archivePanel.hidden = !isAdmin || isDemo;
                    if (data.archive_settings) {
                        const sizeInput = document.getElementById('logs-archive-size');
                        const countInput = document.getElementById('logs-archive-count');
                        if (sizeInput) sizeInput.value = String(Math.round(data.archive_settings.max_bytes / (1024 * 1024)));
                        if (countInput) countInput.value = String(data.archive_settings.backup_count);
                        updateLogArchiveEstimate();
                    }
                    filterLogs();
                } else if (res.status === 401) {
                    closeLogsModal();
                    openUnlockModal();
                } else {
                    terminal.innerHTML = '<span class="u-color-ef4444">Failed to load logs from server.</span>';
                }
            } catch (e) {
                if (isAbortError(e)) return;
                terminal.innerHTML = '<span class="u-color-ef4444">Network error fetching logs: ' + escapeHtml(e.message) + '</span>';
            }
        }

        function filterLogs() {
            const searchInput = document.getElementById('logs-search-input');
            const levelSelect = document.getElementById('logs-level-select');
            const terminal = document.getElementById('logs-terminal');
            const countLabel = document.getElementById('logs-count-label');
            const autoScroll = document.getElementById('logs-tail-checkbox');
            if (!terminal) return;

            const query = (searchInput ? searchInput.value : '').toLowerCase().trim();
            const level = levelSelect ? levelSelect.value : 'ALL';

            const filteredEntries = allLogEntries.filter(entry => {
                const line = entry.line || `${entry.timestamp || ''} [${entry.level || 'UNKNOWN'}] ${entry.name || ''}: ${entry.message || ''}`;
                const lower = line.toLowerCase();
                const severity = String(entry.level || 'UNKNOWN').toUpperCase();
                if (query && !lower.includes(query)) return false;
                if (level === 'ERROR') return ['ERROR', 'CRITICAL', 'FATAL'].includes(severity);
                if (level === 'WARNING') return ['WARNING', 'ERROR', 'CRITICAL', 'FATAL'].includes(severity);
                if (level === 'INFO') return ['INFO', 'WARNING', 'ERROR', 'CRITICAL', 'FATAL'].includes(severity);
                return true;
            });
            const filtered = filteredEntries.map(entry => entry.line || `${entry.timestamp || ''} [${entry.level || 'UNKNOWN'}] ${entry.name || ''}: ${entry.message || ''}`);
            visibleRawLogs = filtered;

            if (countLabel) countLabel.textContent = `${filtered.length} lines`;

            if (filtered.length === 0) {
                terminal.innerHTML = '<span class="u-color-text-muted u-font-style-italic">No log lines matched filter criteria.</span>';
                return;
            }

            terminal.innerHTML = filteredEntries.map((entry, index) => {
                const line = filtered[index];
                const safe = formatLogTimestamp(line);
                const severity = String(entry.level || 'UNKNOWN').toUpperCase();
                if (['ERROR', 'CRITICAL', 'FATAL'].includes(severity)) {
                    return `<div class="u-color-f87171">${safe}</div>`;
                }
                if (severity === 'WARNING') {
                    return `<div class="u-color-fbbf24">${safe}</div>`;
                }
                if (severity === 'INFO') {
                    return `<div class="u-color-text-heading"><span class="u-color-accent-color">[INFO]</span>${safe.replace('[INFO]', '')}</div>`;
                }
                return `<div>${safe}</div>`;
            }).join('');

            if (autoScroll && autoScroll.checked) {
                terminal.scrollTop = terminal.scrollHeight;
            }
        }

        function copyLogsToClipboard() {
            const btn = document.getElementById('copy-logs-btn');
            const text = visibleRawLogs.join('\n');
            const legacyCopy = () => {
                const textarea = document.createElement('textarea');
                textarea.value = text;
                textarea.setAttribute('readonly', '');
                textarea.style.position = 'fixed';
                textarea.style.opacity = '0';
                document.body.appendChild(textarea);
                textarea.select();
                const copied = document.execCommand('copy');
                textarea.remove();
                return copied;
            };
            const showCopied = () => {
                if (!btn) return;
                const orig = btn.innerHTML;
                btn.innerHTML = '✓ Copied!';
                btn.style.background = 'var(--status-playing)';
                setTimeout(() => {
                    btn.innerHTML = orig;
                    btn.style.background = 'var(--accent-color)';
                }, 2000);
            };
            const fallbackOrFail = () => {
                if (legacyCopy()) showCopied();
                else alert('Unable to copy logs. Select and copy them manually.');
            };
            if (!navigator.clipboard || !navigator.clipboard.writeText) {
                fallbackOrFail();
                return;
            }
            navigator.clipboard.writeText(text).then(showCopied).catch(fallbackOrFail);
        }

        function parseBundleFilename(disposition) {
            const fallback = 'omniscrobble-diagnostics.json';
            if (!disposition) return fallback;
            let raw;
            const starMatch = disposition.match(/(?:^|;\s*)filename\*\s*=\s*(?:[^']*'(?:[^']*)?')?([^;\r\n]+)/i);
            if (starMatch && starMatch[1]) {
                const candidate = starMatch[1].trim().replace(/^"(.*)"$/, '$1');
                try {
                    raw = decodeURIComponent(candidate);
                } catch (_err) {
                    raw = candidate;
                }
            } else {
                const plainMatch = disposition.match(/(?:^|;\s*)filename\s*=\s*(?:"([^"\r\n]+)"|([^;\r\n]+))/i);
                raw = (plainMatch && (plainMatch[1] || plainMatch[2]) || '').trim();
            }
            const sanitized = raw
                .replace(/[\r\n\t/\\]/g, '')
                .replace(/[^\x20-\x7E]/g, '')
                .trim();
            return sanitized || fallback;
        }

        async function downloadDiagnosticsBundle(button) {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const targetBtn = button || document.getElementById('download-diagnostics-bundle-btn');
            const status = document.getElementById('diagnostics-bundle-status');
            if (targetBtn) {
                targetBtn.disabled = true;
                targetBtn.setAttribute('aria-busy', 'true');
            }
            if (status) status.textContent = 'Building redacted support bundle…';
            try {
                const url = isDemo ? '/api/diagnostics/bundle?demo=true' : '/api/diagnostics/bundle';
                const res = await apiFetch(url, { cache: 'no-store' });
                if (res.status === 401) {
                    if (status) status.textContent = 'Admin access is required to download a diagnostic bundle.';
                    openUnlockModal();
                    return;
                }
                if (!res.ok) {
                    const errData = await res.json().catch(() => null);
                    throw new Error(extractApiErrorMessage(errData, res.status, 'Could not generate diagnostic bundle.'));
                }
                const filename = parseBundleFilename(res.headers.get('Content-Disposition') || '');
                const bytes = await res.arrayBuffer();
                const blob = new Blob([bytes], { type: 'application/octet-stream' });
                const objectUrl = URL.createObjectURL(blob);
                try {
                    const link = document.createElement('a');
                    link.href = objectUrl;
                    link.download = filename;
                    document.body.appendChild(link);
                    link.click();
                    link.remove();
                } finally {
                    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
                }
                if (status) status.textContent = `Downloaded ${filename} (redacted, secret-free).`;
            } catch (error) {
                if (status) status.textContent = `Download failed: ${error.message || 'Unknown error'}`;
            } finally {
                if (targetBtn) {
                    targetBtn.disabled = false;
                    targetBtn.removeAttribute('aria-busy');
                }
            }
        }

        async function runBetaSelfTest(integration = 'all') {
            if (!isAdmin && !isDemo) {
                openUnlockModal();
                return;
            }
            const status = document.getElementById('beta-selftest-status');
            const resultsEl = document.getElementById('beta-selftest-results');
            if (status) status.textContent = 'Running non-destructive self-tests…';
            if (resultsEl) resultsEl.textContent = '';
            try {
                const url = isDemo ? '/api/diagnostics/self-test?demo=true' : '/api/diagnostics/self-test';
                const res = await apiFetch(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ integration }),
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    if (status) status.textContent = data.detail || 'Self-test failed.';
                    return;
                }
                const sum = data.summary || {};
                if (status) {
                    status.textContent = `Verified ready: ${sum.verified_ready || 0} • Partial: ${sum.partial || 0} • Not configured: ${sum.not_configured || 0} • Failed: ${sum.failed || 0}`;
                }
                const rows = Array.isArray(data.results) ? data.results : [];
                if (resultsEl) {
                    resultsEl.innerHTML = rows.map((row) => {
                        const checks = Array.isArray(row.checks)
                            ? row.checks.map((c) => `<li><strong>${escapeHtml(c.name)}</strong> [${escapeHtml(c.status)}]: ${escapeHtml(c.detail || '')}</li>`).join('')
                            : '';
                        return `<div class="u-background-bg-page u-border-1px-solid-334155 u-border-radius-8px u-padding-10px-12px u-font-size-12px">
                            <div class="u-display-flex u-justify-content-space-between u-flex-wrap-wrap u-gap-6px">
                                <strong>${escapeHtml(String(row.integration || '').toUpperCase())}</strong>
                                <span>${escapeHtml(String(row.verdict || '').replaceAll('_', ' '))}</span>
                            </div>
                            <ul>${checks}</ul>
                        </div>`;
                    }).join('');
                }
            } catch (_error) {
                if (status) status.textContent = 'Self-test request failed.';
            }
        }

        export {
            closeDiagnosticsDrawer,
            closeLogsModal,
            copyLogsToClipboard,
            downloadDiagnosticsBundle,
            fetchLogs,
            filterLogs,
            openDiagnosticsDrawer,
            openLogsModal,
            runBetaSelfTest,
            saveLogArchiveSettings,
            setLogAutoRefresh,
            switchDiagnosticsTab,
            updateLogArchiveEstimate,
        };
