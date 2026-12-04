import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


def snapshot(source, directory, keep_days=14):
    directory.mkdir(mode=0o700, exist_ok=True, parents=True)
    stamp = datetime.now(UTC)
    target = directory / f'workspace-{stamp:%Y%m%dT%H%M%S%fZ}.sqlite3'
    descriptor, name = tempfile.mkstemp(dir=directory)
    os.close(descriptor)
    temporary = Path(name)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)) as source_db:
            with closing(sqlite3.connect(temporary)) as dest_db:
                source_db.backup(dest_db)
                if dest_db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise RuntimeError('Backup failed integrity verification')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    if keep_days > 0:
        cutoff = stamp.timestamp() - keep_days * 86400
        for previous in directory.glob('workspace-*.sqlite3'):
            if previous.is_file() and previous.stat().st_mtime < cutoff:
                previous.unlink()
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--instance', type=Path, default=Path(os.getenv('OPENDCAI_INSTANCE', 'instance')))
    parser.add_argument('--destination', type=Path)
    parser.add_argument('--keep-days', type=int, default=14)
    args = parser.parse_args()
    print(snapshot(args.instance / 'workspace.sqlite3', args.destination or args.instance / 'funding-backups', args.keep_days))
