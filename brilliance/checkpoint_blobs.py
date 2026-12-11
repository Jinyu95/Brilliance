"""Immutable checkpoint bytes shared by all conversations in one project."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import zlib
from contextlib import closing, contextmanager
from pathlib import Path

_CHUNK = 1024 * 1024
CHECKPOINT_SCHEMA = "brilliance-conversation-checkpoint/v2"
CHECKPOINT_SCHEMAS = {"brilliance-conversation-checkpoint/v1", CHECKPOINT_SCHEMA}


@contextmanager
def open_blobs(storage: Path, *, writable: bool):
    path = storage / "blobs.sqlite3"
    if not writable and not path.is_file():
        yield None  # Original checkpoints have only blobs/<sha256>.
        return
    uri = path.as_uri() + ("?mode=rwc" if writable else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=60)) as db, db:
        if writable:
            db.execute("CREATE TABLE IF NOT EXISTS chunks "
                       "(digest TEXT, part INTEGER, data BLOB NOT NULL, "
                       "PRIMARY KEY (digest, part)) WITHOUT ROWID")
        yield db


def existing_blobs(storage, db):
    loose = storage / "blobs"
    hashes = set()
    if loose.is_dir():
        with os.scandir(loose) as entries:
            hashes.update(entry.name for entry in entries if entry.is_file(follow_symlinks=False))
    hashes.update(row[0] for row in db.execute("SELECT digest FROM chunks WHERE part=0"))
    return hashes


def save_blob(source, db, known):
    with source.open("rb") as stream:
        first = stream.read(_CHUNK)
        hasher = hashlib.sha256(first)
        large = len(first) == _CHUNK
        if large:
            for block in iter(lambda: stream.read(_CHUNK), b""):
                hasher.update(block)
        digest = hasher.hexdigest()
        if digest in known:
            return digest
        # Small files need a single read. Large arrays are streamed on both
        # passes to bound RAM, including files exceeding SQLite's BLOB limit.
        if large:
            stream.seek(0)
        blocks = iter(lambda: stream.read(_CHUNK), b"") if large else (first,)
        written = hashlib.sha256()
        for part, block in enumerate(blocks):
            written.update(block)
            db.execute("INSERT OR IGNORE INTO chunks VALUES (?, ?, ?)",
                       (digest, part, zlib.compress(block, level=1)))
        if written.hexdigest() != digest:
            raise RuntimeError(f"File changed while saving checkpoint: {source}")
        known.add(digest)
        return digest


def restore_blob(storage, db, digest, target):
    actual = hashlib.sha256()
    with target.open("xb") as output:
        rows = db.execute("SELECT data FROM chunks WHERE digest=? ORDER BY part", (digest,)) if db else ()
        packed = False
        for (data,) in rows:
            packed = True
            decoder = zlib.decompressobj()
            try:
                block = decoder.decompress(data, _CHUNK + 1)
            except zlib.error as exc:
                raise ValueError(f"Invalid compressed checkpoint data: {target.name}") from exc
            if len(block) > _CHUNK or not decoder.eof or decoder.unused_data:
                raise ValueError(f"Invalid compressed checkpoint chunk: {target.name}")
            actual.update(block)
            output.write(block)
        if not packed:
            with (storage / "blobs" / digest).open("rb") as incoming:
                for block in iter(lambda: incoming.read(_CHUNK), b""):
                    actual.update(block)
                    output.write(block)
    if actual.hexdigest() != digest:
        raise ValueError(f"Checkpoint checksum mismatch: {target.name}")
