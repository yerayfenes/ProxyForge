"""Metadata-based preferred art ranking for the Soriano library."""
import re

DEFAULT_STYLE = {"source": "", "frame": "any"}
FULL_ART = re.compile(r"\b(?:full[ -]?art|borderless|extended[ -]?art|showcase|textless[ -]?frame)\b", re.I)
FOREIGN = re.compile(r"\b(?:japanese|chinese|korean|french|german|italian|spanish|portuguese|russian|arabic|hebrew|thai|vietnamese|indonesian|polish|turkish|dutch|czech|ukrainian|greek|non[ -]?english)\b", re.I)
# Japanese-inspired artwork or frame is not itself a language.
STYLE_LANGUAGE = re.compile(r"\b(?:japanese|chinese|korean|phyrexian)\s+(?:mystical archive|art(?:work)?|frame|style|inspired|theme)\b", re.I)
TEXTLESS = re.compile(r"\btext[ -]?less\b", re.I)
FOREIGN_CODES = "ja|jp|ko|kr|zh|zhs|zht|cn|tw|fr|de|ger|es|sp|it|pt|br|ru|pl|th|vi|id|tr|nl|cs|uk|he|ar|el|la|ph|grc|sa|qya"
CODE_MARKER = re.compile(r"(?:\{|\[|\()\s*(?:" + FOREIGN_CODES + r")\s*(?:\}|\]|\))|\b(?:lang(?:uage)?|locale)\s*[:=]\s*(?:" + FOREIGN_CODES + r")\b", re.I)
# Do not match collector numbers or ordinary words such as 'it', 'de'.
NON_LATIN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0400-\u052f\u0590-\u08ff]")


def language_status(language="", text=""):
    """Provider metadata plus conservative language clues; no OCR claim."""
    code = str(language or "").strip().casefold().replace("_", "-")
    english = code in ("en", "eng", "english", "en-us", "en-gb")
    if code and not english and code not in ("unknown", "und", "none", "n/a"):
        return "foreign"
    cleaned = STYLE_LANGUAGE.sub("", text)
    if TEXTLESS.search(cleaned):
        return "textless"
    if FOREIGN.search(cleaned) or CODE_MARKER.search(cleaned) or re.search(r"\b(?:phyrexian|latin)\s+(?:language|text)\b|[\[({]\s*(?:phyrexian|latin)\s*[\])}]", cleaned, re.I) or NON_LATIN.search(cleaned):
        return "foreign"
    if english or re.search(r"\benglish\b|\{en\}|\[en\]|\(en\)", cleaned, re.I):
        return "english"
    return "unknown"


def option_language(option):
    text = " ".join((option.label, option.keywords))
    if option.source:
        text = re.sub(re.escape(option.source), "", text, flags=re.I)
    return language_status(option.language, text)


def readable_option(option):
    return option_language(option) in ("english", "unknown")
PLACEHOLDER = re.compile(r"\b(?:checklist|placeholder|stand[ -]?in)\b", re.I)


def style_rank(option, preference):
    """Style first, contributor second, resolution third; never infer pixels."""
    text = " ".join((option.label, option.keywords, option.source))
    source = preference.get("source", "").casefold().strip()
    same_source = bool(source and source in (option.source + " " + option.label + " " + option.keywords).casefold())
    full = bool(FULL_ART.search(text))
    match_frame = (preference.get("frame") == "any" or
                   (full if preference.get("frame") == "full-art" else not full))
    keywords = preference.get("keywords", "").casefold().split()
    match_frame = match_frame and all(word in text.casefold() for word in keywords)
    dpi = re.search(r"(\d+)\s*DPI", option.label, re.I)
    return (not bool(PLACEHOLDER.search(text)), readable_option(option),
            match_frame, same_source, option_language(option) == "english", int(dpi[1]) if dpi else 0)


def style_from_option(option):
    text = " ".join((option.label, option.keywords, option.source))
    full = bool(FULL_ART.search(text))
    source = option.source
    # Older saved galleries predate the dedicated contributor field. Their
    # MPC label already included source after DPI/file size, before card name.
    if not source and option.value.startswith("mpc:"):
        parts = option.label.split(" · ")
        if len(parts) >= 4 and not re.search(r"\b(?:DPI|MB)\b", parts[-2]):
            source = parts[-2].strip()
    return {"source": source, "frame": "full-art" if full else "standard"}

def validate_style(data):
    source = data.get("source", "")
    frame = data.get("frame", "any")
    if not isinstance(source, str) or len(source) > 120 or any(ord(c) < 32 for c in source):
        raise ValueError("Autor no válido.")
    if frame not in ("any", "full-art", "standard"):
        raise ValueError("Marco no válido.")
    keywords = data.get("keywords", "")
    if not isinstance(keywords, str) or len(keywords) > 160 or any(ord(c) < 32 for c in keywords):
        raise ValueError("Etiquetas no válidas.")
    result = {"source": source.strip(), "frame": frame}
    if keywords.strip():
        result["keywords"] = keywords.strip()
    return result
