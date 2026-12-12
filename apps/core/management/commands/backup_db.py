import datetime
import gzip
import os
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


def format_size(num_bytes: int) -> str:
    """Format bytes into a human-readable string."""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if abs(num_bytes) < 1024.0:
            return f"{num_bytes:3.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


class Command(BaseCommand):
    help = 'Creates a backup of the database (and optionally media files).'

    def add_arguments(self, parser):
        parser.add_argument(
            '-d', '--dest-dir',
            type=str,
            default=None,
            help='Directory where the backup will be saved (default: <BASE_DIR>/backups).'
        )
        parser.add_argument(
            '-o', '--output',
            type=str,
            default=None,
            help='Custom output filename or full path for the backup.'
        )
        parser.add_argument(
            '-z', '--compress',
            action='store_true',
            help='Compress the backup file using gzip or zip.'
        )
        parser.add_argument(
            '--include-media',
            action='store_true',
            help='Include uploaded media files in a compressed zip backup.'
        )
        parser.add_argument(
            '--format',
            type=str,
            choices=['sqlite', 'json'],
            default='sqlite',
            help='Backup format: "sqlite" (binary database copy) or "json" (Django dumpdata).'
        )
        parser.add_argument(
            '--database',
            type=str,
            default='default',
            help='Database alias to back up (default: "default").'
        )

    def handle(self, *args, **options):
        dest_dir = options.get('dest_dir')
        output_file = options.get('output')
        compress = options.get('compress')
        include_media = options.get('include_media')
        backup_format = options.get('format')
        database = options.get('database')

        base_dir = Path(settings.BASE_DIR)
        if dest_dir:
            backup_dir = Path(dest_dir).resolve()
        else:
            backup_dir = base_dir / 'backups'

        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        db_conf = settings.DATABASES.get(database)
        if not db_conf:
            raise CommandError(f'Database alias "{database}" not found in settings.')

        engine = db_conf.get('ENGINE', '')
        is_sqlite = 'sqlite' in engine.lower()

        if backup_format == 'sqlite' and not is_sqlite:
            self.stdout.write(
                self.style.WARNING(
                    f'Database engine is {engine}, which is not SQLite. Switching format to "json".'
                )
            )
            backup_format = 'json'

        if include_media:
            # Media backup is always packaged as a zip file containing the DB and media/
            final_backup_path = self._backup_with_media(
                backup_dir=backup_dir,
                output_file=output_file,
                timestamp=timestamp,
                db_conf=db_conf,
                backup_format=backup_format,
                database=database,
            )
        elif backup_format == 'sqlite':
            final_backup_path = self._backup_sqlite(
                backup_dir=backup_dir,
                output_file=output_file,
                timestamp=timestamp,
                db_conf=db_conf,
                compress=compress,
                database=database,
            )
        else:  # json
            final_backup_path = self._backup_json(
                backup_dir=backup_dir,
                output_file=output_file,
                timestamp=timestamp,
                compress=compress,
                database=database,
            )

        file_size = final_backup_path.stat().st_size
        self.stdout.write(
            self.style.SUCCESS(
                f'Database backup completed successfully!\n'
                f'  Location : {final_backup_path}\n'
                f'  Size     : {format_size(file_size)}\n'
                f'  Timestamp: {timestamp}'
            )
        )
        return str(final_backup_path)

    def _backup_sqlite(self, backup_dir: Path, output_file: str, timestamp: str, db_conf: dict, compress: bool, database: str = 'default') -> Path:
        if output_file:
            target_path = Path(output_file).resolve()
            if target_path.is_dir():
                target_path = target_path / f'db_backup_{timestamp}.sqlite3'
        else:
            ext = '.sqlite3.gz' if compress else '.sqlite3'
            target_path = backup_dir / f'db_backup_{timestamp}{ext}'

        target_path.parent.mkdir(parents=True, exist_ok=True)

        # Use SQLite backup API for a safe, atomic, live backup
        if compress or str(target_path).endswith('.gz'):
            with tempfile.NamedTemporaryFile(suffix='.sqlite3', delete=False) as tmp_file:
                tmp_path = Path(tmp_file.name)

            try:
                self._safe_sqlite_copy(db_conf, tmp_path, database=database)
                with open(tmp_path, 'rb') as f_in, gzip.open(target_path, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)
            finally:
                if tmp_path.exists():
                    tmp_path.unlink()
        else:
            self._safe_sqlite_copy(db_conf, target_path, database=database)

        return target_path

    def _safe_sqlite_copy(self, db_conf: dict, dst: Path, database: str = 'default'):
        from django.db import connections
        dst_conn = sqlite3.connect(str(dst))
        try:
            if database in connections:
                connections[database].ensure_connection()
                src_conn = connections[database].connection
                with dst_conn:
                    src_conn.backup(dst_conn)
            else:
                source_db_path = Path(db_conf.get('NAME')).resolve()
                if not source_db_path.exists():
                    raise CommandError(f'Source SQLite database not found at "{source_db_path}".')
                src_conn = sqlite3.connect(str(source_db_path))
                try:
                    with dst_conn:
                        src_conn.backup(dst_conn)
                finally:
                    src_conn.close()
        finally:
            dst_conn.close()

    def _backup_json(self, backup_dir: Path, output_file: str, timestamp: str, compress: bool, database: str) -> Path:
        if output_file:
            target_path = Path(output_file).resolve()
            if target_path.is_dir():
                target_path = target_path / f'db_backup_{timestamp}.json'
        else:
            ext = '.json.gz' if compress else '.json'
            target_path = backup_dir / f'db_backup_{timestamp}{ext}'

        target_path.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.NamedTemporaryFile(suffix='.json', delete=False) as tmp_file:
            tmp_path = Path(tmp_file.name)

        try:
            call_command(
                'dumpdata',
                '--database', database,
                '--natural-foreign',
                '--natural-primary',
                '--indent', '2',
                '--exclude', 'contenttypes',
                '--exclude', 'auth.Permission',
                '--output', str(tmp_path),
            )

            if compress or str(target_path).endswith('.gz'):
                with open(tmp_path, 'rb') as f_in, gzip.open(target_path, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)
            else:
                shutil.copyfile(tmp_path, target_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink()

        return target_path

    def _backup_with_media(self, backup_dir: Path, output_file: str, timestamp: str, db_conf: dict, backup_format: str, database: str) -> Path:
        if output_file:
            target_path = Path(output_file).resolve()
            if target_path.is_dir():
                target_path = target_path / f'db_backup_{timestamp}_with_media.zip'
        else:
            target_path = backup_dir / f'db_backup_{timestamp}_with_media.zip'

        target_path.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_dir_path = Path(tmp_dir)

            if backup_format == 'sqlite':
                db_backup_name = 'db.sqlite3'
                temp_db_path = tmp_dir_path / db_backup_name
                self._safe_sqlite_copy(db_conf, temp_db_path, database=database)
            else:
                db_backup_name = 'db_dump.json'
                temp_db_path = tmp_dir_path / db_backup_name
                call_command(
                    'dumpdata',
                    '--database', database,
                    '--natural-foreign',
                    '--natural-primary',
                    '--indent', '2',
                    '--exclude', 'contenttypes',
                    '--exclude', 'auth.Permission',
                    '--output', str(temp_db_path),
                )

            with zipfile.ZipFile(target_path, 'w', zipfile.ZIP_DEFLATED) as zip_file:
                # Add database
                zip_file.write(temp_db_path, arcname=db_backup_name)

                # Add media directory if it exists
                media_root = Path(settings.MEDIA_ROOT)
                if media_root.exists() and media_root.is_dir():
                    for root, _, files in os.walk(media_root):
                        for file in files:
                            file_path = Path(root) / file
                            arcname = Path('media') / file_path.relative_to(media_root)
                            zip_file.write(file_path, arcname=str(arcname))

        return target_path
