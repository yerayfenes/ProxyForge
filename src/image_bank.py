"""Name-based image bank helpers. The bank never downsamples source images."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

from PIL import Image

from .strategies.mtg import _parse_card_reference


def card_name(reference: str) -> str:
    name = _parse_card_reference(reference)[0]
    return " ".join(unicodedata.normalize("NFC", name).split())


def name_key(reference: str, token: bool = False) -> str:
    name = card_name(reference).casefold()
    if token:
        # Printed tokens with identical names may have different power,
        # toughness, colors or abilities. Keep their reference unless a
        # future rules-identity resolver can prove they are interchangeable.
        _, edition, number = _parse_card_reference(reference)
        return "token:" + "|".join((name, edition or "", number or ""))
    return name


def safe_stem(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " - ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name or name.upper().split(".")[0] in {
        "CON", "PRN", "AUX", "NUL", *("COM" + str(i) for i in range(1, 10)),
        *("LPT" + str(i) for i in range(1, 10)),
    }:
        name = "_" + (name or "card")
    # Keep room for suffixes even on filesystems with byte-based limits.
    while len(name.encode("utf-8")) > 160:
        name = name[:-1]
    return name


def filename(directory: Path, key: str, reference: str, records: dict, back: bool = False) -> Path:
    name = card_name(reference)
    if key.startswith("token:"):
        _, edition, number = _parse_card_reference(reference)
        name += " [token" + (" " + " ".join(x for x in (edition, number) if x) if edition else "") + "]"
    stem = safe_stem(name) + (" - back" if back else "")
    target = directory / (stem + ".png")
    used = {Path(p).name.casefold() for k, entry in records.items() for field in ("path", "back_path")
            if (p := entry.get(field)) and (k != key or field != ("back_path" if back else "path"))}
    if target.name.casefold() in used:
        digest = hashlib.sha256((key + ("|back" if back else "")).encode()).hexdigest()[:10]
        target = directory / (stem + " [" + digest + "].png")
    return target


def write_png(source: Path, target: Path) -> None:
    if source.resolve() == target.resolve():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    try:
        with Image.open(source) as image:
            image.load()
            if image.format == "PNG":
                # Preserve the source byte-for-byte, including any ICC data.
                tmp.write_bytes(source.read_bytes())
            else:
                mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
                kwargs = {"icc_profile": image.info["icc_profile"]} if image.info.get("icc_profile") else {}
                image.convert(mode).save(tmp, "PNG", **kwargs)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
