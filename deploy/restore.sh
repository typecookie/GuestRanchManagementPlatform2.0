#!/bin/bash

# Guest Ranch Management Platform - Database Restore Script
# Run with sudo: sudo ./deploy/restore.sh [options]

set -e

APP_DIR="/opt/guestranch"

if [ -d "$APP_DIR" ]; then
    cd "$APP_DIR"
    if [ -f "venv/bin/activate" ]; then
        source venv/bin/activate
    fi
fi

python3 manage.py restore_db "$@"

# Ensure correct permissions for the www-data user AFTER restore
if [ -d "$APP_DIR" ]; then
    chown -R www-data:www-data "$APP_DIR" || true
    find "$APP_DIR" -type d -exec chmod 775 {} + 2>/dev/null || true
    find "$APP_DIR" -type f -exec chmod 664 {} + 2>/dev/null || true
    chmod +x "$APP_DIR/manage.py" || true
    chmod +x "$APP_DIR/deploy/"*.sh || true
    if [ -d "$APP_DIR/venv/bin" ]; then
        chmod -R +x "$APP_DIR/venv/bin/" || true
    fi
    echo "Restarting services..."
    systemctl restart guestranch || true
fi
