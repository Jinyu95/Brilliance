"""Create and verify a portable tar.gz copy of an idle Brilliance project."""
from __future__ import annotations

import argparse
import gzip
import os
import stat
import tarfile
import tempfile
from decimal import Decimal
from pathlib import Path


def inventory(project):
    entries = {}
    pending = [project]
    while pending:
        path = pending.pop()
        info = path.lstat()
        if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                and not stat.S_ISLNK(info.st_mode)):
            raise ValueError(f"Archiving this reparse point requires a filesystem backup: {path}")
        if stat.S_ISDIR(info.st_mode):
            pending.extend(sorted(path.iterdir(), reverse=True))
        elif not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            raise ValueError(f"Unsupported project entry: {path}")
        entries[path.relative_to(project.parent).as_posix()] = (
            info.st_mode, info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino)
    return entries


def verify(archive_path, project, entries):
    seen = set()
    with gzip.open(archive_path, "rb") as contents, tarfile.open(fileobj=contents, mode="r|") as archive:
        for item in archive:
            if item.name not in entries or item.name in seen:
                raise ValueError(f"Unexpected archive member: {item.name}")
            path = project.parent / item.name
            mode, size, _, device, inode = entries[item.name]
            if stat.S_ISDIR(mode):
                matches = item.isdir()
            elif stat.S_ISLNK(mode):
                matches = item.issym() and item.linkname == os.readlink(path)
            elif item.islnk():
                matches = item.linkname in seen and entries[item.linkname][3:] == (device, inode)
            else:
                matches = item.isfile() and item.size == size
                if matches:
                    with archive.extractfile(item) as packed, path.open("rb") as source:
                        for block in iter(lambda: packed.read(1024 * 1024), b""):
                            if source.read(len(block)) != block:
                                raise ValueError(f"File contents differ: {item.name}")
                        matches = not source.read(1)
            if not matches:
                raise ValueError(f"Archive verification failed: {item.name}")
            seen.add(item.name)
        # Read through the gzip trailer so its stream checksum is checked too.
        while contents.read(1024 * 1024):
            pass
    if seen != entries.keys() or inventory(project) != entries:
        raise ValueError("Project changed during archiving or some entries are missing")


def archive_project(project, destination):
    project = Path(project).resolve(strict=True)
    destination = Path(destination).resolve()
    if not project.is_dir() or not (project / "revisions").is_dir():
        raise ValueError(f"Expected a Brilliance project directory: {project}")
    if destination.is_relative_to(project):
        raise ValueError("Choose an archive destination outside the source project")
    if destination.exists():
        raise FileExistsError(destination)
    entries = inventory(project)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        partial = Path(scratch) / "archive.tar.gz"
        def preserve_mtime(info):
            info.pax_headers["mtime"] = str(Decimal(entries[info.name][2]).scaleb(-9))
            return info

        with tarfile.open(partial, "w:gz", compresslevel=3) as archive:
            for name in entries:
                archive.add(project.parent / name, arcname=name, recursive=False, filter=preserve_mtime)
        verify(partial, project, entries)
        # Publish the verified file without overwriting a racing backup.
        if os.name == "nt":
            partial.rename(destination)
        else:
            os.link(partial, destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    path = archive_project(args.project, args.destination)
    print(f"Verified {path} ({path.stat().st_size:,} bytes)")
