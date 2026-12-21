        import { apiJson, appUrl } from './api.js';
        import { openPartnerTrackerAuth } from './tracker_auth.js';
        import { closeModal, confirmAction, openModal, registerModal } from './ui.js';

        registerModal('account-modal');

        function closeAccountModal() {
            closeModal('account-modal');
        }

        async function accountRequest(url, method = 'GET', payload) {
            return apiJson(url, {
                method,
                json: payload,
                errorMessage: 'Account operation failed.',
            });
        }

        async function logoutDashboardAccount() {
            try {
                await accountRequest('/api/account/logout', 'POST');
                window.location.href = appUrl('/login');
            } catch (error) { alert(error.message); }
        }

        function accountInput(type, labelText, value = '') {
            const label = document.createElement('label');
            label.textContent = labelText;
            const input = document.createElement('input');
            input.type = type; input.value = value;
            input.style.cssText = 'display:block;max-width:100%;box-sizing:border-box;';
            if (type === 'password') { input.minLength = 8; input.autocomplete = 'new-password'; }
            label.appendChild(input);
            return {label, input};
        }

        function accountRole(value) {
            const label = document.createElement('label'); label.textContent = 'Role';
            label.className = 'account-field account-role-field';
            const select = document.createElement('select');
            ['member', 'admin'].forEach(role => {
                const option = document.createElement('option'); option.value = role; option.textContent = role;
                select.appendChild(option);
            });
            select.value = value; label.appendChild(select);
            select.className = 'account-role-select';
            return {label, input: select};
        }

        function accountButton(text, action, className = '') {
            const button = document.createElement('button');
            button.type = 'button'; button.className = `btn-sm ${className}`.trim(); button.textContent = text;
            button.addEventListener('click', async () => {
                if (button.disabled) return;
                button.disabled = true;
                const status = document.getElementById('account-modal-status');
                try { status.textContent = `${button.textContent}…`; await action(); }
                catch (error) { status.textContent = error.message; }
                finally { button.disabled = false; }
            });
            return button;
        }

        async function openAccountModal() {
            const modal = openModal('account-modal');
            const content = document.getElementById('account-modal-content');
            const status = document.getElementById('account-modal-status');
            if (!modal) return;
            content.replaceChildren(); status.textContent = 'Loading account settings…';
            try {
                const me = await accountRequest('/api/account/me');
                document.getElementById('account-modal-title').textContent = me.role === 'admin' ? 'Household accounts' : 'My account';
                status.textContent = `Signed in as ${me.username} (${me.role}).`;
                if (me.source === 'local_account') {
                    const media = document.createElement('section');
                    const mediaHeading = document.createElement('h3'); mediaHeading.textContent = 'Media-server identity'; media.appendChild(mediaHeading);
                    const mediaHint = document.createElement('p'); mediaHint.textContent = 'Link your Jellyfin or Emby profile by signing in to the server configured by your administrator. Your password is used only to verify the link and is not saved.'; media.appendChild(mediaHint);
                    const bindings = await accountRequest('/api/account/media-bindings');
                    const boundServers = new Set(bindings.bindings.map(binding => binding.server));
                    for (const server of ['jellyfin', 'emby', 'plex']) {
                        const row = document.createElement('div'); row.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:10px 0;';
                        const serverName = server === 'jellyfin' ? 'Jellyfin' : server === 'emby' ? 'Emby' : 'Plex';
                        const label = document.createElement('strong'); label.textContent = `${serverName}: ${boundServers.has(server) ? 'Linked' : 'Not linked'}`; row.appendChild(label);
                        if (boundServers.has(server)) {
                            row.appendChild(accountButton('Unlink', async () => {
                                await accountRequest(`/api/account/media-bindings/${server}`, 'DELETE');
                                await openAccountModal();
                            }));
                        } else if (server === 'plex') {
                            const link = document.createElement('a');
                            link.target = '_blank';
                            link.rel = 'noopener noreferrer';
                            link.textContent = 'Authorize with Plex';
                            const finish = accountButton('I authorized Plex', async () => {
                                start.disabled = true;
                                try {
                                    const completed = await accountRequest('/api/account/media-bindings/plex/complete', 'POST', {});
                                    if (completed.status === 'pending') { status.textContent = 'Plex has not finished authorization yet. Try again in a moment.'; return; }
                                    await openAccountModal();
                                } finally { start.disabled = false; }
                            });
                            const start = accountButton('Start Plex authorization', async () => {
                                finish.disabled = true;
                                try {
                                    const result = await accountRequest('/api/account/media-bindings/plex/pin', 'POST', {});
                                    link.href = result.authorization_url;
                                    row.append(link, finish);
                                } finally { finish.disabled = false; }
                            });
                            row.appendChild(start);
                        } else {
                            const user = accountInput('text', 'Server username'); user.input.autocomplete = 'username'; user.input.required = true; user.input.minLength = 1;
                            const pass = accountInput('password', 'Server password'); pass.input.autocomplete = 'current-password'; pass.input.required = true; pass.input.minLength = 1;
                            const link = accountButton('Verify and link', async () => {
                                if (!user.input.value || !pass.input.value) { status.textContent = 'Enter your media-server username and password.'; return; }
                                await accountRequest('/api/account/media-bindings', 'POST', {server, username: user.input.value, password: pass.input.value});
                                pass.input.value = '';
                                await openAccountModal();
                            });
                            row.append(user.label, pass.label, link);
                        }
                        media.appendChild(row);
                    }
                    const plexHint = document.createElement('p'); plexHint.textContent = 'Plex opens its own authorization page. Linking succeeds only if that Plex account can access the server configured by your administrator.'; media.appendChild(plexHint);
                    content.appendChild(media);
                    const trackers = document.createElement('section');
                    const heading = document.createElement('h3'); heading.textContent = 'My tracker connections'; trackers.appendChild(heading);
                    for (const tracker of ['trakt', 'simkl', 'anilist', 'mal']) {
                        const row = document.createElement('div'); row.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:10px 0;';
                        const name = document.createElement('span'); name.textContent = `${tracker.toUpperCase()}: loading…`;
                        row.append(name,
                            accountButton('Connect / reconnect', () => openPartnerTrackerAuth(tracker, me.username)),
                            accountButton('Disconnect', async () => {
                                if (!confirmAction(`Disconnect ${tracker.toUpperCase()} for your profile?`)) return;
                                await accountRequest(`/api/${tracker}/disconnect?user=${encodeURIComponent(me.username)}`, 'POST');
                                await openAccountModal();
                            }));
                        trackers.appendChild(row);
                        accountRequest(`/api/${tracker}/status?user=${encodeURIComponent(me.username)}`)
                            .then(data => { name.textContent = `${tracker.toUpperCase()}: ${data.authenticated ? 'Connected' : 'Not connected'}`; })
                            .catch(error => { name.textContent = `${tracker.toUpperCase()}: ${error.message}`; });
                    }
                    content.appendChild(trackers);
                }
                if (me.role !== 'admin') return;
                const accounts = await accountRequest('/api/admin/accounts');
                const hint = document.createElement('p');
                hint.textContent = 'Use the media-server profile username for each member. Passwords must contain at least 8 characters. Changing a password, role, or account access revokes that account’s sessions.';
                content.appendChild(hint);
                for (const account of accounts.accounts) {
                    const form = document.createElement('form');
                    form.className = 'account-form account-edit-form';
                    const title = document.createElement('strong'); title.textContent = account.username;
                    const role = accountRole(account.role);
                    const password = accountInput('password', 'New password (optional)');
                    const enabledLabel = document.createElement('label'); enabledLabel.textContent = 'Enabled'; enabledLabel.className = 'account-field account-enabled-field';
                    const enabled = document.createElement('input'); enabled.type = 'checkbox'; enabled.checked = account.enabled; enabledLabel.appendChild(enabled);
                    form.append(title, role.label, password.label, enabledLabel);
                    let renameField = null;
                    if (account.requires_rename) {
                        const warn = document.createElement('small');
                        warn.style.cssText = 'display:block;color:#fbbf24;margin:4px 0;';
                        warn.textContent = 'Reserved username — rename this account so it can use personal trackers.';
                        renameField = accountInput('text', 'New username');
                        renameField.input.pattern = '[A-Za-z0-9][A-Za-z0-9._-]{2,31}';
                        renameField.input.placeholder = 'e.g. alex';
                        form.append(warn, renameField.label);
                    }
                    const save = accountButton('Save', async () => {
                        if (!form.reportValidity()) return;
                        const payload = {role: role.input.value, enabled: enabled.checked};
                        if (password.input.value) payload.password = password.input.value;
                        if (renameField && renameField.input.value.trim()) payload.new_username = renameField.input.value.trim();
                        await accountRequest(`/api/admin/accounts/${encodeURIComponent(account.username)}`, 'PATCH', payload);
                        password.input.value = '';
                        if (me.source === 'local_account' && me.username === account.username) { window.location.href = appUrl('/login'); return; }
                        await openAccountModal();
                    });
                    const actions = document.createElement('div');
                    actions.className = 'account-form-actions';
                    save.classList.add('account-save-button');
                    actions.append(save, accountButton('Delete', async () => {
                        if (!confirmAction(`Delete household account ${account.username}?`)) return;
                        await accountRequest(`/api/admin/accounts/${encodeURIComponent(account.username)}`, 'DELETE');
                        if (me.source === 'local_account' && me.username === account.username) { window.location.href = appUrl('/login'); return; }
                        await openAccountModal();
                    }, 'account-delete-button'));
                    form.append(actions);
                    form.addEventListener('submit', event => { event.preventDefault(); save.click(); });
                    content.appendChild(form);
                }
                const create = document.createElement('form');
                create.className = 'account-form account-create-form';
                const username = accountInput('text', 'New username'); username.input.required = true; username.input.pattern = '[A-Za-z0-9][A-Za-z0-9._-]{2,31}';
                const password = accountInput('password', 'Password'); password.input.required = true;
                const role = accountRole('member');
                const add = accountButton('Create account', async () => {
                    if (!username.input.checkValidity()) {
                        status.textContent = 'Enter a username of 3–32 characters, starting with a letter or number. Use only letters, numbers, dots, underscores, or hyphens.';
                        username.input.reportValidity();
                        username.input.focus();
                        return;
                    }
                    if (!password.input.value || password.input.value.length < 8) {
                        status.textContent = 'Password must contain at least 8 characters.';
                        password.input.reportValidity();
                        password.input.focus();
                        return;
                    }
                    await accountRequest('/api/admin/accounts', 'POST', {username: username.input.value, password: password.input.value, role: role.input.value});
                    password.input.value = '';
                    await openAccountModal();
                });
                create.append(username.label, password.label, role.label, add);
                create.addEventListener('submit', event => { event.preventDefault(); add.click(); });
                content.appendChild(create);
            } catch (error) { status.textContent = error.message; }
        }

        export { closeAccountModal, logoutDashboardAccount, openAccountModal };
