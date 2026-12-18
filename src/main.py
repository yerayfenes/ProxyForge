"""Command-line entry point for the TCG Card Image Downloader.

Supports both invocation styles:
    python src/main.py --input ... --tcg lorcana   # script mode (spec/Dockerfile)
    python -m src.main --input ... --tcg lorcana   # module mode
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Bootstrap the project root onto sys.path so the ``src`` package is importable
# when this file is launched directly as a script (`python src/main.py`).
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.archidekt import import_archidekt
from src.exporter import Exporter
from src.parser import parse_deck_file, parse_deck_text
from src.pdf import ToneAdjustment
from src.strategies.base import TCGStrategy
from src.strategies.local import LocalStrategy
from src.strategies.lorcana import LorcanaStrategy
from src.strategies.mtg import MTGStrategy
from src.strategies.pokemon import PokemonStrategy
from src.strategies.villainous import VillainousStrategy

logger = logging.getLogger("tcg-downloader")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tcg-card-image-downloader",
        description=(
            "Parse a TCG decklist, fetch high-resolution card images, "
            "de-duplicate the collection, and emit a print-ready PDF "
            "(63x88 mm cards with gutter, bleed and crop marks)."
        ),
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--input",
        "-i",
        help="Path to the standard .txt deck file. The base file name dictates the output subfolder.",
    )
    source.add_argument("--archidekt", help="Public Archidekt deck URL or numeric ID.")
    parser.add_argument("--preserve-foil", action="store_true", help="Keep Archidekt foil markers.")
    parser.add_argument("--soriano", action="store_true", help="A4 duplex PDF for Soriano, 2 mm bleed and 5 mm gutter.")
    parser.add_argument(
        "--output",
        "-o",
        default="/app/output",
        help="Base output directory (default: /app/output).",
    )
    parser.add_argument(
        "--tcg",
        "-t",
        required=True,
        choices=["local", "lorcana", "mtg", "pokemon", "villainous"],
        help=(
            "TCG strategy to apply for image fetching. Decklist lines under a "
            "'[mtg]' / '[lorcana]' / '[local]' / '[pokemon]' / '[villainous]' "
            "section use that game instead, so one deck can mix games. With "
            "'villainous' a line naming a villain's wiki page (e.g. "
            "'1 Dr. Doofenshmirtz') downloads its whole box: decks, realm, guide."
        ),
    )
    parser.add_argument(
        "--local-dir",
        default=LocalStrategy.DEFAULT_IMAGES_DIR,
        help=(
            "Directory with local card images ('local' cards and '[file:<name>]' "
            "arts of any game). Card names in the decklist must match the local "
            "file names."
        ),
    )
    parser.add_argument(
        "--mpc-url",
        default=MTGStrategy.MPC_DEFAULT_URL,
        help=(
            "MPC Autofill backend URL (mtg strategy only, primary source). "
            f"Default: {MTGStrategy.MPC_DEFAULT_URL}."
        ),
    )
    parser.add_argument(
        "--lang",
        default=None,
        metavar="CODE",
        help=(
            "Preferred card language for MTG (Scryfall code: es, fr, de, it, pt, ja...). "
            "Uses the Scryfall scan in that language (same printing when it exists, "
            "else the newest one) and the English card when there is none. "
            "MPC Autofill images (English) are only used for explicit [mpc:<id>] arts."
        ),
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=None,
        help=(
            "Resample every card to this resolution (e.g. 800, 300 for drafts). "
            "Default: embed the downloaded images at their original quality."
        ),
    )
    parser.add_argument(
        "--merge-faces",
        action="store_true",
        help=(
            "Put the fronts of double-sided cards in the regular PDF, next to the "
            "single-sided ones, and write back_<deck>.pdf with the backs only in "
            "their slots (blank elsewhere): print the PDF, flip the sheet and "
            "print the back. Saves sheets when few cards are double-sided."
        ),
    )
    parser.add_argument(
        "--card-back",
        default=None,
        metavar="IMAGE",
        help=(
            "Common back image printed behind every card without a back of its "
            "own, so the whole deck goes into the front_/back_ PDFs for duplex "
            "printing. Front-only lines ('/ -') stay single-sided."
        ),
    )
    parser.add_argument(
        "--foil-lighten",
        action="store_true",
        help=(
            "Lighten the images of the foil PDFs so the foil shows through: "
            "more exposure, lifted shadows and lower opacity over white. "
            "Tune it with --foil-exposure / --foil-shadows / --foil-opacity."
        ),
    )
    defaults = ToneAdjustment()
    parser.add_argument(
        "--foil-exposure",
        type=float,
        default=None,
        metavar="PCT",
        help=f"Foil exposure / brightness boost in %% (default {defaults.exposure:.0%}; implies --foil-lighten).",
    )
    parser.add_argument(
        "--foil-shadows",
        type=float,
        default=None,
        metavar="PCT",
        help=(
            f"Foil shadow lift in %%: black becomes this grey (default {defaults.shadows:.0%}, "
            "max 24; implies --foil-lighten)."
        ),
    )
    parser.add_argument(
        "--foil-opacity",
        type=float,
        default=None,
        metavar="PCT",
        help=f"Foil image opacity over white in %% (default {defaults.opacity:.0%}; implies --foil-lighten).",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable verbose logging.",
    )
    return parser


def _foil_tone(args: argparse.Namespace) -> ToneAdjustment | None:
    """Tone curve for the foil PDFs from the ``--foil-*`` options (``None`` = off)."""
    values = {
        "exposure": args.foil_exposure,
        "shadows": args.foil_shadows,
        "opacity": args.foil_opacity,
    }
    if not args.foil_lighten and all(v is None for v in values.values()):
        return None
    return ToneAdjustment(**{key: v / 100 for key, v in values.items() if v is not None})


_STRATEGY_REGISTRY: dict[str, type[TCGStrategy]] = {
    "local": LocalStrategy,
    "lorcana": LorcanaStrategy,
    "mtg": MTGStrategy,
    "pokemon": PokemonStrategy,
    "villainous": VillainousStrategy,
}


def _make_strategy(
    name: str,
    local_dir: str | None,
    mpc_url: str | None = None,
    language: str | None = None,
) -> TCGStrategy:
    cls = _STRATEGY_REGISTRY.get(name)
    if cls is None:
        raise ValueError(f"Unknown TCG strategy: {name}")
    if cls is LorcanaStrategy:
        return LorcanaStrategy()
    if cls is MTGStrategy:
        return MTGStrategy(mpc_url=mpc_url, language=language)
    if cls is LocalStrategy:
        return LocalStrategy(images_dir=local_dir)
    return cls()


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    try:
        if args.archidekt:
            if args.tcg != "mtg":
                raise ValueError("Archidekt import requires --tcg mtg.")
            deck_name, text = import_archidekt(args.archidekt, args.preserve_foil)
            # Do not let a remote deck name escape the output directory.
            deck_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in deck_name).strip("_") or "archidekt"
            cards = parse_deck_text(text)
        else:
            deck_name, cards = parse_deck_file(args.input)
    except (OSError, ValueError) as exc:
        logger.error("Failed to parse deck file '%s': %s", args.input, exc)
        return 2

    if not cards:
        logger.error("Deck file '%s' contains no cards.", args.input)
        return 2

    logger.info("Parsed deck '%s' with %d unique card entries.", deck_name, len(cards))

    unknown = sorted({card.tcg for card in cards if card.tcg} - set(_STRATEGY_REGISTRY))
    if unknown:
        logger.error(
            "Unknown game section(s) in '%s': %s (valid: %s).",
            args.input,
            ", ".join(f"[{tcg}]" for tcg in unknown),
            ", ".join(_STRATEGY_REGISTRY),
        )
        return 2

    try:
        strategy = _make_strategy(args.tcg, args.local_dir, args.mpc_url, args.lang)
    except ValueError as exc:
        logger.error("%s", exc)
        return 2

    card_back = Path(args.card_back) if args.card_back else None
    if card_back is not None and not card_back.is_file():
        logger.error("Card back image not found: %s", card_back)
        return 2

    exporter = Exporter(
        strategy=strategy,
        output_base_dir=args.output + f"/{args.tcg}",
        target_dpi=args.dpi,
        foil_tone=_foil_tone(args),
        default_back=card_back,
        merge_faces=args.merge_faces,
        soriano=args.soriano,
        # Cards under a '[lorcana]' / '[local]' ... section use that game.
        strategy_factory=lambda tcg: _make_strategy(
            tcg, args.local_dir, args.mpc_url, args.lang
        ),
    )
    try:
        pdf_path = exporter.export_deck(deck_name, cards)
    except Exception as exc:  # noqa: BLE001 - top-level CLI guard
        logger.error("Export failed: %s", exc)
        return 1

    logger.info("Done. Printable PDF: %s", pdf_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())