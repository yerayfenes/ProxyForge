"""Normalize common MTG exports without changing the strict CLI parser."""
import re
from .parser import parse_deck_text, format_deck, _parse_art_content
from .models import DeckCard

HEADINGS = dict.fromkeys(("deck","main","mainboard","main board","commander","commanders",
    "companion","companions","mazo","comandante","creatures","lands","artifacts",
    "enchantments","instants","sorceries","planeswalkers","battles","ramp","draw",
    "removal","other","spells","signature spell"), "deck")
HEADINGS.update(dict.fromkeys(("sideboard","side board"), "side"))
HEADINGS.update(dict.fromkeys(("maybeboard","maybe board","considering","wishlist"), "skip"))
HEADINGS.update(dict.fromkeys(("tokens","token","tokens & extras","fichas"), "token"))
METADATA = re.compile(r"\{(?:noDeck|noPrice|top)\}", re.I)
MARKER = re.compile(r"\s*\*(?:CMDR|COMMANDER|COMPANION|E|F|G|FOIL)\*\s*", re.I)


def parse_import_text(text, include_sideboard=False):
    """Return main cards and explicit tokens; retain set/collector and art."""
    if not isinstance(text, str) or len(text) > 2_000_000:
        raise ValueError("Lista demasiado grande o no válida.")
    cards, tokens = [], []
    zone = "deck"
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        heading = re.sub(r"^(?://|#+)\s*", "", line)
        heading = re.sub(r"\s*[:\-]?\s*\(\d+\)\s*$", "", heading).strip(" :[]").casefold()
        if heading in HEADINGS:
            zone = HEADINGS[heading]
            continue
        if line.startswith(("//", "#", ";")) or re.fullmatch(r"\[mtg\]", line, re.I):
            continue
        if re.match(r"^(?:name|deck name|nombre)\s*:", line, re.I):
            continue
        local_zone = zone
        if re.match(r"^SB:\s*", line, re.I):
            local_zone = "side"
            line = re.sub(r"^SB:\s*", "", line, flags=re.I)
        metadata = []
        match = re.search(r"\s+#([^\s#]+)", line)
        if match:
            metadata.extend(re.findall(r"#([^\s#]+)", line[match.start():]))
            line = line[:match.start()].rstrip()
        # Strip only exporter markers at the end; leave custom rules intact.
        line = MARKER.sub(" ", line).strip()
        match = re.search(r"\s+\[([^\[\]]+)\]\s*$", line)
        if match:
            category = match[1]
            role = any(METADATA.sub("", x).strip().casefold() in HEADINGS for x in category.split(","))
            archidekt = bool(re.match(r"^\d+\s*x\s+", line, re.I))
            has_printing = bool(re.search(r"\([a-z0-9]{2,6}\)\s+[a-z0-9★*._-]+\s*$", line[:match.start()], re.I))
            if role or METADATA.search(category) or "," in category or (
                    archidekt and (_parse_art_content(category) is None or
                                   (has_printing and not category.lower().startswith(("mpc:", "scryfall:", "file:"))))):
                metadata.extend(category.split(","))
                line = line[:match.start()].rstrip()
        roles = [METADATA.sub("", tag).strip().casefold() for tag in metadata]
        if any(HEADINGS.get(role) == "token" for role in roles):
            local_zone = "token"
        elif any(HEADINGS.get(role) == "skip" for role in roles):
            local_zone = "skip"
        elif any(HEADINGS.get(role) == "side" for role in roles):
            local_zone = "side"
        elif any(role in ("commander","commanders","companion","companions") for role in roles):
            local_zone = "deck"
        elif any(re.search(r"\{noDeck\}", tag, re.I) for tag in metadata):
            local_zone = "skip"
        if local_zone == "skip" or (local_zone == "side" and not include_sideboard):
            continue
        line = re.sub(r"^(\d+)\s*[xX]\s+", r"\1 ", line)
        line = re.sub(r"^[xX]\s*(\d+)\s+", r"\1 ", line)
        if not re.match(r"^\d+\s+", line):
            if re.match(r"^\d+\s*$", line) or not re.search(r"[^\W\d_]", line) or line.startswith("["):
                raise ValueError(f"Línea {number}: referencia no válida.")
            line = "1 " + line
        if local_zone == "token" and re.match(r"^\d+\s+custom:", line, re.I):
            qty, name = line.split(maxsplit=1)
            entries = [DeckCard(name=name, quantity=int(qty))]
        else:
            try:
                entries = parse_deck_text(line)
            except ValueError as exc:
                raise ValueError(f"Línea {number}: {exc}") from exc
        for card in entries:
            if card.quantity > 999 or len(card.name) > 250 or card.tcg not in (None,"mtg") or card.sheet:
                raise ValueError(f"Línea {number}: carta o cantidad no válida.")
            (tokens if local_zone == "token" else cards).append(card)
    return cards, tokens


def canonical_deck_text(cards):
    return format_deck(cards)
