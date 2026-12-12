import datetime
import gzip
import os
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections


def format_size(num_bytes: int) -> str:
    """Format bytes into a human-readable string."""
    for unit in ['B', 'KB', 'MB', 'GB']:
        if abs(num_bytes) < 1024.0:
            return f"{num_bytes:3.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} TB"


class Command(BaseCommand):
    help = 'Restores the database (and optionally media files) from a backup.'

    def add_arguments(self, parser):
        parser.add_argument(
            '-f', '--file',
            type=str,
            default=None,
            help='Path to the backup file to restore.'
        )
        parser.add_argument(
            '--latest',
            action='store_true',
            help='Restore the most recent backup found in the backup directory.'
        )
        parser.add_argument(
            '-l', '--list',
            action='store_true',
            help='List all available backup files in the backup directory and exit.'
        )
        parser.add_argument(
            '-d', '--dir',
            type=str,
            default=None,
            help='Directory to search for backups (default: <BASE_DIR>/backups).'
        )
        parser.add_argument(
            '--no-input',
            action='store_true',
            help='Do not prompt for confirmation before restoring.'
        )
        parser.add_argument(
            '--no-safety-backup',
            action='store_true',
            help='Skip creating a safety pre-restore backup of the current database.'
        )
        parser.add_argument(
            '--database',
            type=str,
            default='default',
            help='Database alias to restore (default: "default").'
        )

    def handle(self, *args, **options):
        file_arg = options.get('file')
        latest_arg = options.get('latest')
        list_arg = options.get('list')
        dir_arg = options.get('dir')
        no_input = options.get('no_input')
        no_safety = options.get('no_safety_backup')
        database = options.get('database')

        base_dir = Path(settings.BASE_DIR)
        backup_dir = Path(dir_arg).resolve() if dir_arg else base_dir / 'backups'

        db_conf = settings.DATABASES.get(database)
        if not db_conf:
            raise CommandError(f'Database alias "{database}" not found in settings.')

        # 1. Handle --list
        if list_arg:
            self._list_backups(backup_dir)
            return

        # 2. Determine which backup file to restore
        backup_file = self._select_backup_file(
            file_arg=file_arg,
            latest_arg=latest_arg,
            backup_dir=backup_dir,
            no_input=no_input,
        )

        if not backup_file or not backup_file.exists():
            raise CommandError(f'Backup file not found: "{backup_file}"')

        # 3. Confirmation prompt
        if not no_input:
            self.stdout.write(
                self.style.WARNING(
                    f'\nWARNING: Restoring will overwrite the current database data with:\n'
                    f'  Backup file: {backup_file}\n'
                    f'  Size       : {format_size(backup_file.stat().st_size)}\n'
                )
            )
            confirm = input('Are you sure you want to proceed with restore? [yes/N]: ').strip().lower()
            if confirm not in ['yes', 'y']:
                self.stdout.write(self.style.NOTICE('Database restore cancelled.'))
                return

        # 4. Optional Pre-restore safety backup
        dest_db_path = Path(db_conf.get('NAME')).resolve()
        if not no_safety:
            self._create_safety_backup(db_conf, backup_dir, database)

        # 5. Execute Restore
        self.stdout.write('Restoring database...')
        self._perform_restore(backup_file, dest_db_path, database)

        self.stdout.write(
            self.style.SUCCESS(
                f'\nDatabase restore completed successfully!\n'
                f'  Source backup : {backup_file}\n'
                f'  Database file : {dest_db_path}\n'
                f'  Database size : {format_size(dest_db_path.stat().st_size) if dest_db_path.exists() else "N/A"}'
            )
        )

    def _get_backup_files(self, backup_dir: Path) -> list:
        if not backup_dir.exists():
            return []

        extensions = ('.sqlite3', '.sqlite3.gz', '.zip', '.json', '.json.gz')
        files = [
            f for f in backup_dir.iterdir()
            if f.is_file() and any(f.name.endswith(ext) for ext in extensions)
        ]
        # Sort by modification time, newest first
        files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        return files

    def _list_backups(self, backup_dir: Path):
        files = self._get_backup_files(backup_dir)
        if not files:
            self.stdout.write(self.style.WARNING(f'No backup files found in "{backup_dir}".'))
            return

        self.stdout.write(self.style.SUCCESS(f'Available backups in {backup_dir}:'))
        self.stdout.write('-' * 80)
        self.stdout.write(f'{"#":<4} {"Filename":<45} {"Date Modified":<20} {"Size":<10}')
        self.stdout.write('-' * 80)

        for idx, file in enumerate(files, start=1):
            stat = file.stat()
            mtime = datetime.datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S')
            size_str = format_size(stat.st_size)
            self.stdout.write(f'{idx:<4} {file.name:<45} {mtime:<20} {size_str:<10}')
        self.stdout.write('-' * 80)

    def _select_backup_file(self, file_arg: str, latest_arg: bool, backup_dir: Path, no_input: bool) -> Path:
        if file_arg:
            return Path(file_arg).resolve()

        files = self._get_backup_files(backup_dir)
        if not files:
            raise CommandError(f'No backup files found in "{backup_dir}".')

        if latest_arg or no_input or not sys.stdin.isatty():
            return files[0]

        # Interactive selection
        self._list_backups(backup_dir)
        self.stdout.write('\nEnter backup number to restore, or press Enter for latest [#1]: ', ending='')
        choice = input().strip()

        if not choice:
            return files[0]

        try:
            idx = int(choice) - 1
            if 0 <= idx < len(files):
                return files[idx]
            else:
                raise CommandError(f'Invalid selection: {choice}. Expected number between 1 and {len(files)}.')
        except ValueError:
            # Maybe user entered a filename or path directly
            potential_file = Path(choice).resolve()
            if potential_file.exists():
                return potential_file
            potential_in_dir = backup_dir / choice
            if potential_in_dir.exists():
                return potential_in_dir
            raise CommandError(f'Invalid selection or file not found: "{choice}"')

    def _create_safety_backup(self, db_conf: dict, backup_dir: Path, database: str):
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        safety_path = backup_dir / f'pre_restore_safety_backup_{timestamp}.sqlite3'

        try:
            dst_conn = sqlite3.connect(str(safety_path))
            try:
                if database in connections:
                    connections[database].ensure_connection()
                    src_conn = connections[database].connection
                    with dst_conn:
                        src_conn.backup(dst_conn)
                else:
                    db_name = db_conf.get('NAME')
                    if db_name and Path(db_name).exists():
                        src_conn = sqlite3.connect(str(Path(db_name).resolve()))
                        try:
                            with dst_conn:
                                src_conn.backup(dst_conn)
                        finally:
                            src_conn.close()
            finally:
                dst_conn.close()
            self.stdout.write(
                self.style.NOTICE(f'Created pre-restore safety backup: {safety_path.name}')
            )
        except Exception as e:
            self.stdout.write(
                self.style.WARNING(f'Could not create safety backup: {e}. Continuing with restore...')
            )

    def _verify_sqlite_integrity(self, db_path: Path):
        """Check if SQLite database file is valid and readable."""
        try:
            conn = sqlite3.connect(str(db_path))
            cursor = conn.cursor()
            cursor.execute("PRAGMA integrity_check;")
            result = cursor.fetchone()
            conn.close()
            if not result or result[0] != 'ok':
                raise CommandError(f'Database integrity check failed: {result}')
        except Exception as e:
            raise CommandError(f'Invalid or corrupted SQLite database "{db_path}": {e}')

    def _apply_sqlite_restore(self, src_sqlite_path: Path, dest_db_path: Path, database: str):
        self._verify_sqlite_integrity(src_sqlite_path)
        dest_db_str = str(dest_db_path)
        if not dest_db_str.startswith('file:') and dest_db_str != ':memory:':
            if database in connections:
                connections[database].close()
            dest_db_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_sqlite_path, dest_db_path)
        else:
            connections[database].ensure_connection()
            src_conn = sqlite3.connect(str(src_sqlite_path))
            dst_conn = connections[database].connection
            try:
                with dst_conn:
                    src_conn.backup(dst_conn)
            finally:
                src_conn.close()

    def _perform_restore(self, backup_file: Path, dest_db_path: Path, database: str):
        filename = backup_file.name.lower()

        if filename.endswith('.sqlite3'):
            self._apply_sqlite_restore(backup_file, dest_db_path, database)

        elif filename.endswith('.sqlite3.gz'):
            with tempfile.NamedTemporaryFile(suffix='.sqlite3', delete=False) as tmp_file:
                tmp_path = Path(tmp_file.name)

            try:
                with gzip.open(backup_file, 'rb') as f_in, open(tmp_path, 'wb') as f_out:
                    shutil.copyfileobj(f_in, f_out)
                self._apply_sqlite_restore(tmp_path, dest_db_path, database)
            finally:
                if tmp_path.exists():
                    tmp_path.unlink()

        elif filename.endswith('.zip'):
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_dir_path = Path(tmp_dir)
                with zipfile.ZipFile(backup_file, 'r') as zip_ref:
                    zip_ref.extractall(tmp_dir_path)

                # Look for sqlite file first
                sqlite_candidates = list(tmp_dir_path.glob('*.sqlite3'))
                json_candidates = list(tmp_dir_path.glob('*.json'))

                if sqlite_candidates:
                    extracted_db = sqlite_candidates[0]
                    self._apply_sqlite_restore(extracted_db, dest_db_path, database)
                elif json_candidates:
                    extracted_json = json_candidates[0]
                    call_command('loaddata', str(extracted_json), database=database)
                else:
                    raise CommandError(f'No database file found inside zip archive "{backup_file}".')

                # Restore media directory if present
                extracted_media = tmp_dir_path / 'media'
                if extracted_media.exists() and extracted_media.is_dir():
                    media_root = Path(settings.MEDIA_ROOT)
                    media_root.mkdir(parents=True, exist_ok=True)
                    for root, _, files in os.walk(extracted_media):
                        for file in files:
                            src_file = Path(root) / file
                            rel_path = src_file.relative_to(extracted_media)
                            dest_file = media_root / rel_path
                            dest_file.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(src_file, dest_file)
                    self.stdout.write(self.style.SUCCESS('Media files restored successfully.'))

        elif filename.endswith('.json') or filename.endswith('.json.gz'):
            if filename.endswith('.json.gz'):
                with tempfile.NamedTemporaryFile(suffix='.json', delete=False) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                try:
                    with gzip.open(backup_file, 'rb') as f_in, open(tmp_path, 'wb') as f_out:
                        shutil.copyfileobj(f_in, f_out)
                    call_command('loaddata', str(tmp_path), database=database)
                finally:
                    if tmp_path.exists():
                        tmp_path.unlink()
            else:
                call_command('loaddata', str(backup_file), database=database)

        else:
            raise CommandError(
                f'Unsupported backup file format "{backup_file.suffix}". '
                f'Supported formats: .sqlite3, .sqlite3.gz, .zip, .json, .json.gz'
            )
