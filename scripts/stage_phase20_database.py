"""Stage a running Academy SQLite DB for Phase 20 without overwriting files.

Usage (Windows PowerShell):
  & $python scripts\stage_phase20_database.py $sourceDB $newDB $backupDB

No deletion, no migration, no changing the running source. The SQLite backup
API is safe even when the source is being read by the existing dev server.
"""

import sqlite3
import sys
from pathlib import Path


def copy_database(source, destination):
    source_uri = source.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(source_uri, uri=True, timeout=15) as src:
        with sqlite3.connect(destination, timeout=15) as out:
            src.backup(out)
    with sqlite3.connect(destination) as connection:
        result = connection.execute("PRAGMA quick_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"Staged database failed integrity check: {destination}")
        print("Verified database:", destination)


def main():
    if len(sys.argv) != 4:
        raise SystemExit("Usage: stage_phase20_database.py SOURCE_DB NEW_DB BACKUP_DB")
    source, staged, backup = (Path(value).expanduser() for value in sys.argv[1:])
    if not source.is_file():
        raise RuntimeError(f"Source DB does not exist: {source}")
    if staged.resolve() == backup.resolve() or staged.resolve() == source.resolve() or backup.resolve() == source.resolve():
        raise RuntimeError("Source, staged and backup paths must all be different.")
    for target in (staged, backup):
        if target.exists():
            raise RuntimeError(f"Will not overwrite an existing file: {target}")
        if not target.parent.is_dir():
            raise RuntimeError(f"Destination directory does not exist: {target.parent}")
    copy_database(source, backup)
    copy_database(source, staged)
    print("Source preserved:", source)


if __name__ == "__main__":
    main()
