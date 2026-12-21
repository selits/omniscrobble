        export const isAdmin = Boolean(window.dashboardConfig?.isAdmin);
        export const isDemo = Boolean(window.dashboardConfig?.isDemo);
        export const isMember = window.dashboardConfig?.isMember === true;
        const rawRootPath = (document.querySelector('meta[name="root-path"]')?.getAttribute('content') || '').trim();
        export const ROOT_PATH = rawRootPath === '/' ? '' : rawRootPath.replace(/\/+$/, '');

        export function appUrl(path) {
            const value = String(path ?? '');
            if (!ROOT_PATH || !value.startsWith('/') || value.startsWith('//')) {
                return value;
            }
            if (value === ROOT_PATH || value.startsWith(`${ROOT_PATH}/`) || value.startsWith(`${ROOT_PATH}?`)) {
                return value;
            }
            return `${ROOT_PATH}${value}`;
        }

        export function escapeHtml(str) {
            return String(str || '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#039;');
        }

        export function encodeURIComponentForInlineJs(value) {
            // encodeURIComponent leaves apostrophes unescaped, which can break out of
            // single-quoted inline handlers after HTML parsing.
            return encodeURIComponent(String(value ?? '')).replace(/'/g, '%27');
        }

        const API_MUTATING_METHODS = new Set(['POST', 'PUT', 'DELETE', 'PATCH']);
        const activeApiControllers = new Map();

        export class ApiError extends Error {
            constructor(message, { status = 0, data = null, code = null, response = null, isAborted = false } = {}) {
                super(message);
                this.name = isAborted ? 'AbortError' : 'ApiError';
                this.status = status;
                this.data = data;
                this.code = code;
                this.response = response;
                this.isAuthError = status === 401 || status === 403;
                this.isAborted = Boolean(isAborted);
            }
        }

        export function isAbortError(error) {
            return Boolean(error && (error.isAborted || error.name === 'AbortError'));
        }

        export function getCsrfToken() {
            const match = document.cookie.match(/(^|;\s*)csrf_token=([^;]+)/);
            return match ? decodeURIComponent(match[2]) : '';
        }

        export function extractApiErrorMessage(data, status, fallback = '') {
            if (data && typeof data === 'object') {
                if (typeof data.detail === 'string' && data.detail.trim()) return data.detail;
                if (Array.isArray(data.detail) && data.detail.length > 0) {
                    const formatted = data.detail
                        .map((item) => (item && typeof item.msg === 'string' ? item.msg : String(item)))
                        .filter(Boolean)
                        .join('; ');
                    if (formatted) return formatted;
                }
                if (typeof data.message === 'string' && data.message.trim()) return data.message;
                if (typeof data.error === 'string' && data.error.trim()) return data.error;
            }
            if (fallback) return fallback;
            return status ? `Request failed (HTTP ${status}).` : 'Network request failed.';
        }

        function hasHeaderCaseInsensitive(headers, targetName) {
            const lower = targetName.toLowerCase();
            if (headers instanceof Headers) return headers.has(lower);
            if (Array.isArray(headers)) {
                return headers.some((pair) => Array.isArray(pair) && String(pair[0] || '').toLowerCase() === lower);
            }
            if (headers && typeof headers === 'object') {
                return Object.keys(headers).some((key) => key.toLowerCase() === lower);
            }
            return false;
        }

        function buildApiHeaders(method, rawHeaders, hasJsonBody) {
            const normalizedMethod = String(method || 'GET').toUpperCase();
            const needsCsrf = API_MUTATING_METHODS.has(normalizedMethod);
            const csrfToken = needsCsrf ? getCsrfToken() : '';

            if (rawHeaders instanceof Headers) {
                const cloned = new Headers(rawHeaders);
                if (hasJsonBody && !cloned.has('content-type')) cloned.set('Content-Type', 'application/json');
                if (csrfToken && !cloned.has('x-csrf-token')) cloned.set('x-csrf-token', csrfToken);
                return cloned;
            }

            if (Array.isArray(rawHeaders)) {
                const pairs = rawHeaders.map((pair) => (Array.isArray(pair) ? [...pair] : pair));
                if (hasJsonBody && !hasHeaderCaseInsensitive(pairs, 'content-type')) {
                    pairs.push(['Content-Type', 'application/json']);
                }
                if (csrfToken && !hasHeaderCaseInsensitive(pairs, 'x-csrf-token')) {
                    pairs.push(['x-csrf-token', csrfToken]);
                }
                return pairs;
            }

            const headers = rawHeaders && typeof rawHeaders === 'object' ? { ...rawHeaders } : {};
            if (hasJsonBody && !hasHeaderCaseInsensitive(headers, 'content-type')) {
                headers['Content-Type'] = 'application/json';
            }
            if (csrfToken && !hasHeaderCaseInsensitive(headers, 'x-csrf-token')) {
                headers['x-csrf-token'] = csrfToken;
            }
            return Object.keys(headers).length > 0 ? headers : undefined;
        }

        export function cancelApiRequest(cancelKey) {
            if (!cancelKey) return;
            const existing = activeApiControllers.get(cancelKey);
            if (existing) {
                activeApiControllers.delete(cancelKey);
                existing.abort();
            }
        }

        function applyApiLoadingState(loading, isLoading) {
            if (!loading) return null;
            if (typeof loading === 'function') {
                loading(isLoading);
                return null;
            }
            const target = loading instanceof Element ? loading : loading.element;
            if (!(target instanceof Element)) return null;
            const disableable = 'disabled' in target;
            if (isLoading) {
                const snapshot = {
                    wasDisabled: disableable ? Boolean(target.disabled) : false,
                    prevText: loading.busyText !== undefined ? target.textContent : null,
                };
                target.setAttribute('aria-busy', 'true');
                if (disableable) target.disabled = true;
                if (loading.busyText !== undefined) target.textContent = loading.busyText;
                return snapshot;
            }
            target.removeAttribute('aria-busy');
            if (disableable) target.disabled = Boolean(loading.snapshot?.wasDisabled);
            if (loading.idleText !== undefined) {
                target.textContent = loading.idleText;
            } else if (loading.snapshot && loading.snapshot.prevText !== null) {
                target.textContent = loading.snapshot.prevText;
            }
            return null;
        }

        export async function apiFetch(url, options = {}) {
            const {
                json,
                cancelKey,
                loading,
                signal: externalSignal,
                errorMessage: _errorMessage,
                expectJson: _expectJson,
                onAuthError: _onAuthError,
                ...rest
            } = options || {};

            const method = (rest.method || 'GET').toUpperCase();
            const hasJsonBody = json !== undefined;
            const headers = buildApiHeaders(method, rest.headers, hasJsonBody);
            const fetchOptions = { ...rest, method };
            if (headers !== undefined) {
                fetchOptions.headers = headers;
            } else {
                delete fetchOptions.headers;
            }
            if (hasJsonBody) {
                fetchOptions.body = JSON.stringify(json);
            }

            let controller = null;
            let onExternalAbort = null;
            if (cancelKey && typeof AbortController === 'function') {
                cancelApiRequest(cancelKey);
                controller = new AbortController();
                activeApiControllers.set(cancelKey, controller);
                if (externalSignal) {
                    if (externalSignal.aborted) {
                        controller.abort(externalSignal.reason);
                    } else {
                        onExternalAbort = () => controller.abort(externalSignal.reason);
                        externalSignal.addEventListener('abort', onExternalAbort, { once: true });
                    }
                }
                fetchOptions.signal = controller.signal;
            } else if (externalSignal) {
                fetchOptions.signal = externalSignal;
            }

            const loadingSnapshot = applyApiLoadingState(loading, true);
            try {
                const resolvedUrl = typeof url === 'string' ? appUrl(url) : url;
                return await window.fetch(resolvedUrl, fetchOptions);
            } catch (error) {
                if (isAbortError(error)) {
                    throw new ApiError('Request cancelled.', { status: 0, isAborted: true });
                }
                throw error;
            } finally {
                if (externalSignal && onExternalAbort) {
                    externalSignal.removeEventListener('abort', onExternalAbort);
                }
                if (cancelKey && controller && activeApiControllers.get(cancelKey) === controller) {
                    activeApiControllers.delete(cancelKey);
                }
                if (loading) {
                    if (typeof loading === 'function') {
                        loading(false);
                    } else {
                        applyApiLoadingState(
                            loading instanceof Element ? { element: loading, snapshot: loadingSnapshot } : { ...loading, snapshot: loadingSnapshot },
                            false
                        );
                    }
                }
            }
        }

        export async function apiJson(url, options = {}) {
            const { errorMessage = '', expectJson = true, onAuthError = null } = options || {};
            const response = await apiFetch(url, options);
            const rawText = await response.text();
            let data;
            if (rawText) {
                try {
                    data = JSON.parse(rawText);
                } catch (_) {
                    if (response.ok && expectJson) {
                        throw new ApiError(`The server returned an unreadable response (${response.status}).`, {
                            status: response.status,
                            response,
                        });
                    }
                    data = null;
                }
            } else {
                data = {};
            }
            if (!response.ok) {
                const message = extractApiErrorMessage(data, response.status, errorMessage);
                const error = new ApiError(message, {
                    status: response.status,
                    data,
                    code: data && typeof data.code === 'string' ? data.code : null,
                    response,
                });
                if (error.isAuthError && typeof onAuthError === 'function') {
                    onAuthError(error);
                }
                throw error;
            }
            return data;
        }

        export function apiGet(url, options = {}) {
            return apiJson(url, { ...options, method: 'GET' });
        }

        export function apiPost(url, json, options = {}) {
            return apiJson(url, { ...options, method: 'POST', json });
        }

        export function apiPut(url, json, options = {}) {
            return apiJson(url, { ...options, method: 'PUT', json });
        }

        export function apiPatch(url, json, options = {}) {
            return apiJson(url, { ...options, method: 'PATCH', json });
        }

        export function apiDelete(url, options = {}) {
            return apiJson(url, { ...options, method: 'DELETE' });
        }

        window.OmniscrobbleApi = Object.freeze({
            ApiError,
            ROOT_PATH,
            appUrl,
            apiFetch,
            apiJson,
            apiGet,
            apiPost,
            apiPut,
            apiPatch,
            apiDelete,
            cancelRequest: cancelApiRequest,
            extractErrorMessage: extractApiErrorMessage,
            getCsrfToken,
            isAbortError,
        });
