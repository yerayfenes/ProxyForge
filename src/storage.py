"""Offline storage inventory and optional exact-byte hard-link compaction.

Stop all application instances before using --compact. Never modify linked
image contents in place; ProxyForge uses immutable blobs or atomic replacement.
Legacy local files are counted but deliberately excluded from compaction.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path
from uuid import uuid4

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def image_files(directory):
    if directory.is_dir():
        yield from (p for p in directory.rglob("*")
                    if p.is_file() and not p.is_symlink() and p.suffix.lower() in IMAGE_EXTENSIONS)


def file_digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def identity(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino) if stat.st_ino else ("path", str(path))


def inventory(root, compact=False):
    root = Path(root).resolve()
    output = root / "output"
    shared = list(image_files(output / "shared-art" / "images"))
    users = []
    user_root = output / "users"
    for user in sorted(user_root.iterdir()) if user_root.is_dir() else []:
        if user.is_dir() and not user.is_symlink():
            users.extend(image_files(user / "input" / "images"))
            users.extend(image_files(user / "output" / "images"))
    legacy = list(image_files(root / "input" / "images"))
    legacy.extend(image_files(output / "images"))
    # Old exporter caches under output/mtg/<job>/images are legacy, too.
    if (output / "mtg").is_dir():
        for directory in (output / "mtg").glob("*/images"):
            legacy.extend(image_files(directory))
    sizes = {p: p.stat().st_size for p in shared+users+legacy}
    groups = defaultdict(list)
    for p in sizes:
        groups[sizes[p]].append(p)
    same_content = []
    hashes = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        by_hash = defaultdict(list)
        for p in group:
            key = identity(p)
            if key not in hashes:
                hashes[key] = file_digest(p)
            by_hash[hashes[key]].append(p)
        same_content.extend(group for group in by_hash.values() if len(group) > 1)
    def duplicate_bytes(group):
        return sizes[group[0]] * (len({identity(p) for p in group}) - 1)

    eligible = set(shared+users)
    before = sum(duplicate_bytes(g) for g in same_content)
    eligible_groups = [[p for p in g if p in eligible] for g in same_content]
    eligible_bytes = sum(duplicate_bytes(g) for g in eligible_groups if len(g) > 1)
    linked, skipped, errors = 0, 0, []
    if compact:
        for group in eligible_groups:
            if len(group) < 2:
                continue
            # Keep the canonical shared path when one exists. Replacing with
            # a hardlink preserves every old path and every JSON reference.
            canonical = min(group, key=lambda p: (p not in shared, str(p)))
            for path in group:
                if path == canonical or identity(path) == identity(canonical):
                    continue
                temp = path.with_name("." + uuid4().hex + ".link")
                try:
                    if file_digest(path) != file_digest(canonical):
                        raise ValueError("File changed during compaction.")
                    os.link(canonical, temp)
                    os.replace(temp, path)
                    linked += 1
                except (OSError, ValueError) as exc:
                    skipped += 1
                    errors.append(f"{path}: {exc}")
                finally:
                    temp.unlink(missing_ok=True)
    after = sum(duplicate_bytes(g) for g in same_content)
    # Separate legacy copies are intentionally retained. PDF files and preview
    # caches are reported separately and never linked or removed by this tool.
    pdfs = [p for p in output.rglob("*.pdf") if p.is_file()] if output.is_dir() else []
    previews = [p for p in output.rglob("*") if p.is_file() and (".preview-cache" in p.parts or
                (output / "nas-work" / "previews") in p.parents)] if output.is_dir() else []
    def stats(paths):
        distinct = {}
        for p in paths:
            distinct[identity(p)] = p.stat().st_size
        return {"files": len(paths), "unique_file_bytes": sum(distinct.values())}
    return {
        "mode": "compact" if compact else "audit",
        "shared_images": stats(shared),
        "user_image_files": stats(users),
        "legacy_images": stats(legacy),
        "all_images": stats(list(sizes)),
        "pdfs": stats(pdfs),
        "previews": stats(previews),
        "exact_duplicate_bytes_before": before,
        "eligible_duplicate_bytes": eligible_bytes,
        "exact_duplicate_bytes_remaining": after,
        "linked_paths": linked,
        "skipped_paths": skipped,
        "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--compact", action="store_true", help="Hardlink exact copies in multi-user storage only; stop the server first.")
    args = parser.parse_args()
    print(json.dumps(inventory(args.root, args.compact), indent=2))


if __name__ == "__main__":
    main()
