"""Metadata-based preferred art ranking for the Soriano library."""
import re

DEFAULT_STYLE = {"source": "Silvan", "frame": "full-art"}
FULL_ART = re.compile(r"\b(?:full[ -]?art|borderless|extended[ -]?art|showcase|textless[ -]?frame)\b", re.I)
FOREIGN = re.compile(r"\b(?:japanese|chinese|korean|french|german|italian|spanish|portuguese|russian|non[ -]?english|textless)\b", re.I)
PLACEHOLDER = re.compile(r"\b(?:checklist|placeholder|stand[ -]?in)\b", re.I)


def style_rank(option, preference):
    """Style first, contributor second, resolution third; never infer pixels."""
    text = " ".join((option.label, option.keywords, option.source))
    source = preference.get("source", "").casefold().strip()
    same_source = bool(source and source in (option.source + " " + option.label + " " + option.keywords).casefold())
    full = bool(FULL_ART.search(text) or re.search(r"\bsilvan(?:mtg)?\b", text, re.I))
    match_frame = full if preference.get("frame") == "full-art" else not full
    dpi = re.search(r"(\d+)\s*DPI", option.label, re.I)
    return (not bool(PLACEHOLDER.search(text)), not bool(FOREIGN.search(text)),
            match_frame, same_source, int(dpi[1]) if dpi else 0)


def style_from_option(option):
    text = " ".join((option.label, option.keywords, option.source))
    full = bool(FULL_ART.search(text) or re.search(r"\bsilvan(?:mtg)?\b", text, re.I))
    return {"source": option.source, "frame": "full-art" if full else "standard"}
