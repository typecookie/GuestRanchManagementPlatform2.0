#!/bin/bash

# Guest Ranch Management Platform - Database Backup Script
# Run with sudo: sudo ./deploy/backup.sh [options]

set -e

APP_DIR="/opt/guestranch"

if [ -d "$APP_DIR" ]; then
    cd "$APP_DIR"
    if [ -f "venv/bin/activate" ]; then
        source venv/bin/activate
    fi
fi

echo "Creating database backup..."
python3 manage.py backup_db "$@"

# Ensure correct permissions for www-data if running on server
if [ -d "$APP_DIR/backups" ]; then
    chown -R www-data:www-data "$APP_DIR/backups" || true
    chmod -R 770 "$APP_DIR/backups" || true
fi
