"""Preview and remove index entries for files confirmed missing."""

import ctypes
from functools import lru_cache
from itertools import groupby
import json
import os
from pathlib import Path
import stat
from time import monotonic

from .catalog import Track, has_silence_table, lookup, open_catalog, path_key


TRACK_ROWS = """
    SELECT path_key, path, mtime_ns, size, id, CASE WHEN error IS NULL THEN 'indexed' ELSE 'error' END
    FROM tracks
"""
SILENT_ROWS = "SELECT path_key, path, mtime_ns, size, NULL, 'silent' FROM silent_tracks"


def local_drive(anchor: str) -> bool:
    if os.name == "nt":
        # Windows can expose cached listings for disconnected network shares.
        return ctypes.windll.kernel32.GetDriveTypeW(anchor) in (2, 3)  # Removable, fixed.
    return bool(anchor)


def directory_identity(folder: Path) -> tuple[int, int]:
    resolved = folder.resolve(strict=True)
    if not local_drive(resolved.anchor):
        raise OSError("The directory is not on a local drive.")
    current = resolved.stat()
    if not stat.S_ISDIR(current.st_mode):
        raise NotADirectoryError(folder)
    return current.st_dev, current.st_ino


def indexed_witness(conn, folder: Path, names: list[str], device: int) -> Track | None:
    # A track already in this index confirms that this is the expected directory.
    for name in names:
        path = folder / name
        key = path_key(path)
        row = lookup(conn, key)
        if not row or row[2] is None:
            continue
        try:
            current = path.lstat()
        except OSError:
            continue
        if current.st_dev != device or not stat.S_ISREG(current.st_mode):
            continue
        if row[:2] == (current.st_mtime_ns, current.st_size):
            return Track(path, key, current.st_mtime_ns, current.st_size)
    return None


def missing_file(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


def preview_cleanup(database: Path, output: Path, plan: Path) -> None:
    drive_available = lru_cache(maxsize=64)(local_drive)
    examined = missing = protected = 0
    last_progress = monotonic()
    with open_catalog(database) as conn, plan.open("x", encoding="utf-8", newline="\n") as candidates:
        conn.execute("BEGIN")
        query = TRACK_ROWS
        if has_silence_table(conn):
            query += " UNION ALL " + SILENT_ROWS
        total, = conn.execute(f"SELECT count(*) FROM ({query})").fetchone()
        print("Cleanup progress", 0, total, flush=True)
        # Sorting by normalized directory keeps the directory reads bounded on large catalogues.
        conn.create_function("parent_path", 1, lambda path: os.path.dirname(path), deterministic=True)
        rows = conn.execute(f"SELECT * FROM ({query}) ORDER BY parent_path(path_key), path_key")
        for folder_key, group in groupby(rows, key=lambda row: os.path.dirname(row[0])):
            records = list(group)
            examined += len(records)
            now = monotonic()
            if now - last_progress >= 1:
                print("Cleanup progress", examined - len(records), total, flush=True)
                last_progress = now
            folder = Path(records[0][1]).parent
            if (not folder.is_absolute() or os.path.normcase(str(folder)) != folder_key
                    or not drive_available(folder.anchor)):
                protected += len(records)
                continue
            try:
                with os.scandir(folder) as listing:
                    names = [entry.name for entry in listing]
            except OSError:
                protected += len(records)
                continue
            existing = {os.path.normcase(name) for name in names}
            absent = [row for row in records if os.path.normcase(os.path.basename(row[1])) not in existing]
            if not absent:
                continue
            try:
                identity = directory_identity(folder)
            except OSError:
                protected += len(absent)
                continue
            witness = indexed_witness(conn, folder, names, identity[0])
            if witness is None:
                protected += len(absent)
                continue
            for key, path, mtime, size, row_id, kind in absent:
                if any(character in path for character in "\r\n\t") or not missing_file(Path(path)):
                    protected += 1
                    continue
                details = (key, mtime, size, row_id, kind, *identity,
                           str(witness.path), witness.mtime_ns, witness.size)
                print(path, json.dumps(details, separators=(",", ":")), sep="\t", file=candidates)
                missing += 1
    with output.open("x", encoding="ascii") as summary:
        print(examined, missing, protected, file=summary)


def still_missing(path: Path, identity: tuple[int, int], witness: Path, mtime: int, size: int) -> bool:
    if (not path.is_absolute() or path.parent != witness.parent or not local_drive(path.anchor)
            or not missing_file(path)):
        return False
    try:
        current = witness.lstat()
        return (stat.S_ISREG(current.st_mode) and current.st_dev == identity[0]
                and (current.st_mtime_ns, current.st_size) == (mtime, size)
                and directory_identity(path.parent) == identity)
    except OSError:
        return False


def apply_cleanup(database: Path, output: Path, plan: Path) -> None:
    removed = retained = 0
    with plan.open(encoding="utf-8") as candidates, open_catalog(database, write=True, create=False) as conn, conn:
        total = sum(1 for _ in candidates)
        candidates.seek(0)
        conn.execute("BEGIN IMMEDIATE")
        print("Cleanup progress", 0, total, flush=True)
        last_progress = monotonic()
        for line in candidates:
            path, details = line.rstrip("\n").split("\t", 1)
            key, mtime, size, row_id, kind, device, inode, witness, witness_mtime, witness_size = json.loads(details)
            if kind not in ("indexed", "error", "silent"):
                raise ValueError("Invalid catalogue cleanup plan.")
            if still_missing(Path(path), (device, inode), Path(witness), witness_mtime, witness_size):
                if kind == "silent":
                    cursor = conn.execute("""
                        DELETE FROM silent_tracks WHERE path_key = ? AND path = ? AND mtime_ns = ? AND size = ?
                    """, (key, path, mtime, size))
                else:
                    cursor = conn.execute("""
                        DELETE FROM tracks WHERE path_key = ? AND path = ? AND mtime_ns = ? AND size = ?
                            AND id = ? AND (error IS NOT NULL) = ?
                    """, (key, path, mtime, size, row_id, kind == "error"))
                removed += cursor.rowcount
                retained += 1 - cursor.rowcount
                if cursor.rowcount:
                    conn.execute("DELETE FROM track_tags WHERE path_key = ?", (key,))
            else:
                retained += 1
            now = monotonic()
            if now - last_progress >= 1:
                print("Cleanup progress", removed + retained, total, flush=True)
                last_progress = now
    with output.open("x", encoding="ascii") as summary:
        print(removed, retained, file=summary)
