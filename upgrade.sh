#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

echo "==> Fetching latest changes from GitHub..."
git fetch origin
# Only fast-forward. If this checkout has local commits or edits, stop without
# discarding them so the operator can preserve or resolve that work first.
git merge --ff-only origin/main
chmod +x start.sh upgrade.sh

echo "==> Updating Python dependencies..."
if [ -f "$DIR/.venv/bin/python" ]; then
    "$DIR/.venv/bin/python" -m pip install --quiet --upgrade pip
    "$DIR/.venv/bin/python" -m pip install --quiet --require-hashes -r requirements.txt
elif [ -f "$DIR/venv/bin/python" ]; then
    "$DIR/venv/bin/python" -m pip install --quiet --upgrade pip
    "$DIR/venv/bin/python" -m pip install --quiet --require-hashes -r requirements.txt
elif command -v python3 >/dev/null 2>&1; then
    python3 -m pip install --quiet --require-hashes -r requirements.txt
fi

echo "==> Updating systemd service definition..."
mkdir -p "$HOME/.config/systemd/user"
SERVICE_SOURCE=""
if [ -f "omniscrobble.service" ]; then
    SERVICE_SOURCE="omniscrobble.service"
elif [ -f "plex-trakt.service" ]; then
    SERVICE_SOURCE="plex-trakt.service"
fi
if [ -n "$SERVICE_SOURCE" ]; then
    # Dynamically inject the actual installation directory into the canonical unit file
    sed -e "s|%h/plex-trakt-webhook|$DIR|g" -e "s|%h/omniscrobble|$DIR|g" "$SERVICE_SOURCE" > "$HOME/.config/systemd/user/omniscrobble.service"
    LEGACY_INSTALL=0
    if [ ! -L "$HOME/.config/systemd/user/plex-trakt.service" ]; then
        if [ -f "$HOME/.config/systemd/user/plex-trakt.service" ] \
            || systemctl --user is-enabled --quiet plex-trakt 2>/dev/null \
            || systemctl --user is-active --quiet plex-trakt 2>/dev/null; then
            LEGACY_INSTALL=1
        fi
    fi
    if [ "$LEGACY_INSTALL" -eq 1 ]; then
        echo "==> Migrating legacy plex-trakt.service to omniscrobble.service..."
        systemctl --user stop plex-trakt 2>/dev/null || true
        systemctl --user disable plex-trakt 2>/dev/null || true
        rm -f "$HOME/.config/systemd/user/plex-trakt.service"
        ln -sf "$HOME/.config/systemd/user/omniscrobble.service" "$HOME/.config/systemd/user/plex-trakt.service"
    fi
    systemctl --user daemon-reload 2>/dev/null || true
    systemctl --user enable omniscrobble.service 2>/dev/null || systemctl --user enable omniscrobble 2>/dev/null || true
fi

# Ensure user service keeps running after SSH logout
loginctl enable-linger "$USER" 2>/dev/null || true

echo "==> Starting/Restarting service..."
systemctl --user restart omniscrobble.service 2>/dev/null || systemctl --user restart omniscrobble 2>/dev/null || true

echo "==> Checking service status..."
sleep 1
if systemctl --user is-active --quiet omniscrobble 2>/dev/null; then
    echo "✓ omniscrobble service is active and running!"
    systemctl --user status omniscrobble --no-pager -n 5 2>/dev/null || true
elif systemctl --user is-active --quiet plex-trakt 2>/dev/null; then
    echo "✓ plex-trakt service is active and running!"
    systemctl --user status plex-trakt --no-pager -n 5 2>/dev/null || true
else
    echo "Service restart command issued."
fi

echo "==> Upgrade complete!"
