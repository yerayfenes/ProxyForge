"""Read-only validation of a copied multi-user library.

Run from the destination container, where the original /app paths resolve.
Missing paths are reported separately from images already unresolved in a deck.
The command does not create accounts, mutate projects or contact art providers.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


def audit(root):
    root = Path(root).resolve()
    output = root / "output"
    report = {"accounts": [], "projects": 0, "archived_projects": 0,
              "variants": 0, "unresolved_faces": 0,
              "missing_references": [], "errors": []}

    def read(path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report["errors"].append(f"{path}: {exc}")
            return default

    def check(value, context):
        if not isinstance(value, str) or not value:
            report["errors"].append(f"{context}: invalid path")
            return
        path = Path(value)
        if not path.is_absolute():
            path = root / path
        if not path.is_file():
            report["missing_references"].append(f"{context}: {path}")

    def check_records(records, context):
        if not isinstance(records, dict):
            report["errors"].append(f"{context}: expected an object")
            return
        for key, record in records.items():
            if not isinstance(record, dict):
                report["errors"].append(f"{context}/{key}: invalid record")
                continue
            check(record.get("path"), f"{context}/{key}/path")
            if record.get("back_path"):
                check(record["back_path"], f"{context}/{key}/back_path")

    db_path = output / "accounts.sqlite3"
    try:
        # mode=ro never creates an empty database if the copy is incomplete.
        with sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True) as db:
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                report["errors"].append("Account database failed SQLite quick_check")
            report["accounts"] = [row[0] for row in db.execute(
                "SELECT name FROM users ORDER BY name")]
    except sqlite3.Error as exc:
        report["errors"].append(f"Account database: {exc}")

    variants = read(output / "shared-art" / "variants.json", {})
    if isinstance(variants, dict):
        report["variants"] = len(variants)
    check_records(variants, "shared-art")
    shared_custom = output / "shared-art" / "custom_tokens.json"
    if shared_custom.is_file():
        data = read(shared_custom, {})
        if isinstance(data, dict):
            for key, record in data.items():
                check(record.get("front_path"), f"shared custom/{key}/front")
                if record.get("back_path"):
                    check(record["back_path"], f"shared custom/{key}/back")
    users_dir = output / "users"
    # Include retained data of disabled users as well as current accounts.
    for folder in sorted(users_dir.iterdir()) if users_dir.is_dir() else []:
        if not folder.is_dir():
            continue
        user = folder / "output"
        for name in ("art_bank.json", "uploads.json", "preferences.json",
                     "art_style.json", "art_catalog.json", "art_languages.json", "custom_tokens.json"):
            path = user / name
            if not path.is_file():
                continue
            data = read(path, {})
            if name == "art_bank.json":
                check_records(data, folder.name + "/art_bank")
            elif name == "custom_tokens.json":
                if isinstance(data, dict):
                    for key, record in data.items():
                        check(record.get("front_path"), f"{folder.name}/custom/{key}/front")
                        if record.get("back_path"):
                            check(record["back_path"], f"{folder.name}/custom/{key}/back")
            elif name == "uploads.json":
                if not isinstance(data, dict):
                    report["errors"].append(f"{path}: expected an object")
                    continue
                for alias, value in data.items():
                    check(value, f"{folder.name}/uploads/{alias}")
        for kind, count in (("projects", "projects"), ("deleted-projects", "archived_projects")):
            for path in sorted((user / kind).glob("*.json")):
                report[count] += 1
                project = read(path, {})
                if not isinstance(project, dict):
                    report["errors"].append(f"{path}: expected an object")
                    continue
                check(project.get("common_back"), f"{path}/common_back")
                for i, item in enumerate(project.get("resolved", [])):
                    if not isinstance(item, dict) or not isinstance(item.get("card"), dict):
                        report["errors"].append(f"{path}/{i}: invalid card")
                        continue
                    card = item["card"]
                    for field, required in (("front_path", True), ("back_path", bool(
                            card.get("requires_back") or card.get("back_name")))):
                        value = item.get(field)
                        if value:
                            check(value, f"{path}/{i}/{field}")
                        elif required:
                            report["unresolved_faces"] += 1
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args()
    report = audit(args.root)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if report["errors"] or report["missing_references"] else 0)


if __name__ == "__main__":
    main()
