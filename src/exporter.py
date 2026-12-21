"""Output generation: image download, de-duplication and print-ready PDF."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from pathlib import Path
from typing import NamedTuple

from PIL import Image

from .models import DeckCard, ResolvedCard
from .parser import FILE_ART_PREFIX, format_deck, is_file_art
from .pdf import PdfWriter, ToneAdjustment, draw_image_ops, line_ops, _image_object_from_source
from .padding import analyze_padding, measure_padding
from .strategies.base import TCGStrategy

logger = logging.getLogger(__name__)

# Physical card dimensions in millimetres (target print size).
# Standard TCG card size (63x88 mm); must never change so cards fit sleeves.
CARD_WIDTH_MM = 63.0
CARD_HEIGHT_MM = 88.0

# Print resolution. By default the PDF embeds every card at its source
# resolution (``target_dpi=None``); a DPI resamples the cards to that
# resolution instead (smaller files, e.g. PRINT_DPI or 300 for drafts).
PRINT_DPI = 800
MM_PER_INCH = 25.4
POINTS_PER_INCH = 72.0
# How far bleed strips reach under the card so no hairline shows between them.
_BLEED_OVERLAP_PT = 0.5
# Bleed per side (mm) accepted as part of a downloaded image (MPC Autofill
# print files carry ~3 mm); anything else is treated as a plain card scan.
SOURCE_BLEED_RANGE_MM = (1.0, 6.0)
# Longest image file stem: long names plus '[file:...]' arts overflow the
# 260-character path limit of Windows. Longer keys keep a prefix and a hash.
MAX_IMAGE_KEY_LENGTH = 100

# Professional cut geometry: gutter between cards, mirrored-edge bleed and
# trim (crop) marks placed in the outer margins of the sheet.
# Bleed is 1.0 mm: each card is still rendered at exactly 63x88 mm, plus a
# 1 mm mirrored copy of its outer edge extending into the gutter. The trim
# line (where the crop marks point) stays exactly on the visible card edge,
# so a perfect cut yields 63x88 mm and a ~1 mm off cut still hits artwork
# instead of leaving a white sliver. With a 3 mm gutter, 1 mm of clean
# white remains between adjacent bleeds so the cut line stays visible.
BLEED_MM = 1.0  # mirrored-edge overrun past the card edge
CROP_MARK_LENGTH_MM = 3.0  # tick length, pointing outward from the block
CROP_MARK_THICKNESS_MM = 0.12  # thin line so any kerf drift leaves no visible sliver
CROP_MARK_COLOR = (0, 0, 0)

# Page geometry (A4 portrait by default).
PAGE_WIDTH_MM = 210.0
PAGE_HEIGHT_MM = 297.0
PAGE_MARGIN_MM = 5.0
# Gutter (separation) between adjacent cards: 3 mm of clean white paper.
CARD_GAP_MM = 3.0
# Soriano: two independent 2 mm bleeds plus 1 mm clearance.
SORIANO_BLEED_MM = 2.0
SORIANO_GAP_MM = 5.0


class Exporter:
    """Download unique card images and assemble a print-ready PDF grid.

    The PDF is vector: pages measure the true physical size (A4 = 595x842
    pt) and each card image is placed at exactly 63x88 mm. By default
    (``target_dpi=None``) the downloaded file is embedded without resampling
    or lossy re-encoding (see :mod:`src.pdf`), so the print gets every pixel
    of the source (e.g. 1200 DPI MPC Autofill scans). An explicit
    ``target_dpi`` resamples each card to that resolution for smaller files.

    Professional sheet layout: cards are separated by a ``card_gap_mm``
    gutter and rendered at exactly 63x88 mm (never rescaled beyond that
    size). Crop marks in the outer page margins point exactly at the visible
    card edges, so a cut aligned with a mark trims the card to precisely
    63x88 mm. A mirrored-edge bleed (``BLEED_MM`` = 1.0 mm) extends a
    mirrored copy of the artwork into the gutter; the trim line stays on
    the visible card edge, so mis-cuts up to ~1 mm still hit artwork
    instead of white paper.
    """

    def __init__(
        self,
        strategy: TCGStrategy,
        output_base_dir: str = "/app/output",
        page_width_mm: float = PAGE_WIDTH_MM,
        page_height_mm: float = PAGE_HEIGHT_MM,
        page_margin_mm: float = PAGE_MARGIN_MM,
        card_gap_mm: float = CARD_GAP_MM,
        target_dpi: int | None = None,
        strategy_factory: Callable[[str], TCGStrategy] | None = None,
        foil_tone: ToneAdjustment | None = None,
        default_back: Path | None = None,
        merge_faces: bool = False,
        soriano: bool = False,
        shared_images_dir: Path | None = None,
    ) -> None:
        """Configure the exporter.

        Args:
            strategy: Strategy of the deck: fetches the cards without
                ``DeckCard.tcg`` (and those of its own game).
            strategy_factory: Builds the strategy of any other game a card
                asks for (``[mtg]`` / ``[lorcana]`` ... decklist sections, and
                ``local`` for ``[file:...]`` arts); each is built once. May
                raise ``ValueError`` for unknown games: those cards then fail.
            foil_tone: Tone curve applied to every image of the foil PDFs
                (lighter so the foil shows through); ``None`` keeps them as
                downloaded. Regular PDFs are never adjusted.
            default_back: Common back image (e.g. the game's card back) printed
                behind every card without a back of its own, so the whole deck
                goes into the front/back PDFs. Cards with their own back keep
                it and front-only cards (``/ -``) stay single-sided. ``None``
                prints those cards single-sided.
            merge_faces: Put the fronts of double-sided cards in the same
                PDF as the single-sided ones (``<deck>.pdf``, ``foil_`` for
                foils) instead of a separate ``front_`` PDF, so a few
                double-sided cards do not waste a whole sheet. Their backs go
                to ``back_<deck>.pdf``, mirrored, with blank slots where a card
                has no back: print the fronts, flip the sheet, print the backs.
        """
        self.strategy = strategy
        self.strategy_factory = strategy_factory
        self._strategies: dict[str, TCGStrategy] = {strategy.name: strategy}
        self.output_base = Path(output_base_dir)
        self.page_width_mm = page_width_mm
        self.page_height_mm = page_height_mm
        self.page_margin_mm = page_margin_mm
        self.card_gap_mm = SORIANO_GAP_MM if soriano else card_gap_mm
        self.soriano = soriano
        try:
            self.pdf_workers = max(1, min(8, int(os.environ.get("PROXYFORGE_PDF_WORKERS", "4"))))
        except ValueError:
            self.pdf_workers = 4
        self.shared_images_dir = shared_images_dir
        # Striped locks keep two workers from writing the same cached face.
        self._image_locks = [Lock() for _ in range(128)]
        self.bleed_mm = SORIANO_BLEED_MM if soriano else BLEED_MM
        self.target_dpi = target_dpi
        self.foil_tone = foil_tone
        self.default_back = default_back
        self.merge_faces = merge_faces

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def export_deck(self, deck_name: str, cards: list[DeckCard]) -> Path:
        """Download images and build the PDFs in one go (CLI entry point).

        Equivalent to :meth:`resolve_images` followed by :meth:`save_decklist`
        and :meth:`render_pdfs`.

        Returns:
            The first PDF written (see :meth:`render_pdfs` for the order).
        """
        resolved = self.resolve_images(deck_name, cards)
        self.save_decklist(deck_name, resolved)
        return self.render_pdfs(deck_name, resolved)[0]

    def save_decklist(self, deck_name: str, resolved: list[ResolvedCard]) -> Path:
        """Write ``<output>/<deck_name>/<deck_name>.txt`` with the pinned arts.

        The entries carry the ``[art]`` markers chosen by
        :meth:`TCGStrategy.pin_art` (e.g. ``[mpc:<identifier>]``), so
        feeding this file back as ``--input`` downloads the same images.
        """
        deck_dir = self.output_base / deck_name
        deck_dir.mkdir(parents=True, exist_ok=True)
        path = deck_dir / f"{deck_name}.txt"
        path.write_text(
            format_deck((item.card for item in resolved), default_tcg=self.strategy.name),
            encoding="utf-8",
        )
        logger.info("Pinned decklist written to %s", path)
        return path

    def resolve_images(
        self,
        deck_name: str,
        cards: list[DeckCard],
        on_progress: Callable[[int, int, DeckCard], None] | None = None,
        *, workers: int = 1, on_completed: Callable[[int, int, DeckCard], None] | None = None,
    ) -> list[ResolvedCard]:
        """Download phase: fetch every unique face image once.

        Images land in ``<output>/<deck_name>/images`` and are reused across
        calls (an existing ``.png`` is never fetched again), so resolving a
        single edited entry later only downloads what changed. The same
        image file is shared by entries that only differ in finish (foil vs
        regular) or by a front and a back requesting the same name +
        ``[art]``; entries with a different ``[art]`` marker get their own
        image file. Entries without an explicit ``/ Back`` ask the strategy
        for an automatic back face (e.g. MTG double-faced cards).

        Entries a strategy expands (:meth:`TCGStrategy.expand_card`, e.g. a
        Villainous villain line) are first replaced by the entries they
        stand for.

        Args:
            deck_name: Deck name; selects the output subfolder.
            cards: Decklist entries in deck order.
            on_progress: Optional callback ``(index, total, card)`` invoked
                before each entry is resolved.

        Returns:
            One :class:`ResolvedCard` per (expanded) entry in deck order,
            including failed ones (``front_path is None``).
        """
        images_dir = self.shared_images_dir or (self.output_base / deck_name / "images")
        images_dir.mkdir(parents=True, exist_ok=True)
        cards = self._expand_cards(cards)
        # Let each strategy batch its lookups (e.g. one MPC search per deck).
        self._prefetch(cards)
        if workers > 1 and len(cards) > 1:
            # All metadata prefetch happens above; results retain deck order.
            # The caller opts in only for thread-safe strategies.
            with ThreadPoolExecutor(max_workers=min(workers, len(cards))) as pool:
                if on_completed is not None:
                    indexed = {pool.submit(self._resolve_card, card, images_dir, {}): i for i, card in enumerate(cards)}
                    ordered = {}
                    for done, future in enumerate(as_completed(indexed), 1):
                        i = indexed[future]
                        ordered[i] = future.result()
                        on_completed(done, len(cards), cards[i])
                    return [ordered[i] for i in range(len(cards))]
                results = pool.map(lambda card: self._resolve_card(card, images_dir, {}), cards)
                resolved = []
                for index, result in enumerate(results):
                    resolved.append(result)
                    if on_progress is not None:
                        on_progress(index, len(cards), cards[index])
                return resolved
        unique: dict[str, Path] = {}
        resolved: list[ResolvedCard] = []
        for index, card in enumerate(cards):
            if on_progress is not None:
                on_progress(index, len(cards), card)
            resolved.append(self._resolve_card(card, images_dir, unique))
            if on_completed is not None:
                on_completed(index + 1, len(cards), card)
        return resolved

    def render_pdfs(self, deck_name: str, resolved: list[ResolvedCard], progress=None) -> list[Path]:
        """Render phase: emit one PDF per finish (regular / foil).

        Foil entries (``DeckCard.foil``) are rendered into
        ``foil_<deck_name>.pdf`` so they can be printed on
        separate (e.g. holographic) stock; the remaining cards go into
        ``<deck_name>.pdf``. A PDF is only built for a finish
        that has at least one card.

        Single-sided cards go into ``<deck_name>.pdf`` (or
        ``foil_<deck_name>.pdf`` for foil fronts). Double-sided
        entries (``DeckCard.back_name``) are separated into their own
        ``front_<deck_name>.pdf`` (fronts, deck order) plus
        ``back_<deck_name>.pdf`` (backs, deck order;
        ``foil_front_<deck_name>.pdf`` / ``foil_back_<deck_name>.pdf``
        for foil fronts) so they print on
        their own: same page count front/back (page *N* of the back
        belongs behind page *N* of the front), no blank pages except
        failed back downloads. The back grid coincides exactly with the
        front grid — same 63x88 mm slots, same gutter, same margins, same
        upright orientation — with columns mirrored so manual duplex
        ("flip on long edge", print at 100 %) aligns each back with its
        front. Grouping always follows the front-face foil flag. Every
        foil PDF (backs included, they share the stock) gets ``foil_tone``.
        With ``default_back`` every card without a back of its own (except
        front-only ones) is double-sided with that common back.

        Entries with a ``DeckCard.sheet`` are not cards: each sheet becomes
        ``<sheet>_<deck_name>.pdf`` with one image per page (see
        :meth:`_build_sheet_pdf`).

        Args:
            deck_name: Deck name; selects the output subfolder and PDF names.
            resolved: Output of :meth:`resolve_images` (possibly edited).
                Entries without a front image are skipped.

        Returns:
            Every PDF written, regular before foil and, within a finish,
            single-sided before the front/back pair; sheets last.

        Raises:
            RuntimeError: If no entry has a front image to render.
        """
        deck_dir = self.output_base / deck_name
        deck_dir.mkdir(parents=True, exist_ok=True)

        if self.soriano:
            return self._render_soriano(deck_dir, deck_name, resolved, progress=progress)

        pdf_paths: list[Path] = []
        for foil, prefix, tag in ((False, "", "PDF"), (True, "foil_", "Foil PDF")):
            group = [
                (r.front_path, self._back_of(r), r.card.quantity)
                for r in resolved
                if r.front_path is not None and r.card.foil == foil and r.card.sheet is None
            ]
            if not group:
                logger.debug("Deck '%s' has no %s cards.", deck_name, tag)
                continue
            singles = [(f, q) for f, b, q in group if b is None]
            duals = [(f, b, q) for f, b, q in group if b is not None]
            tone = self.foil_tone if foil else None
            if self.merge_faces and duals:
                # One front PDF with every card; the back PDF only has the
                # backs of the double-sided ones (blank slots elsewhere).
                merged = duals + [(f, None, q) for f, q in singles]
                pdf_paths.extend(
                    self._emit_dual_pdfs(deck_dir, deck_name, merged, foil=foil, merged=True)
                )
                continue
            if singles:
                pdf_path = deck_dir / f"{prefix}{deck_name}.pdf"
                self._build_pdf(singles, pdf_path, tone)
                logger.info("%s written to %s", tag, pdf_path)
                pdf_paths.append(pdf_path)
            pdf_paths.extend(self._emit_dual_pdfs(deck_dir, deck_name, duals, foil=foil))
        sheets: dict[str, list[ResolvedCard]] = {}
        for item in resolved:
            if item.card.sheet and item.front_path is not None:
                sheets.setdefault(item.card.sheet, []).append(item)
        for sheet, items in sheets.items():
            pdf_path = deck_dir / sheet_pdf_name(sheet, deck_name)
            self._build_sheet_pdf(items, pdf_path)
            logger.info("Sheet '%s' PDF written to %s", sheet, pdf_path)
            pdf_paths.append(pdf_path)
        if not pdf_paths:
            raise RuntimeError("No images available to build the PDF.")
        return pdf_paths

    def _render_soriano(
        self, deck_dir: Path, deck_name: str, resolved: list[ResolvedCard], progress=None
    ) -> list[Path]:
        """One interleaved duplex PDF per finish, with identical A4 cut grids."""
        if any(r.card.sheet is not None for r in resolved):
            raise ValueError("Soriano mode only supports card-sized entries.")
        for item in resolved:
            if item.front_path is None or not item.front_path.is_file():
                raise ValueError(f"Missing front image for {item.card.name}; resolve it first.")
            if item.card.requires_back and (item.back_path is None or not item.back_path.is_file()):
                raise ValueError(f"Missing required reverse for {item.card.name}.")
            back = self._back_of(item)
            if not item.card.front_only and (back is None or not back.is_file()):
                raise ValueError(
                    f"Missing back for {item.card.name}. Upload a common back or resolve its own back."
                )

        notify = progress or (lambda *args: None)
        geo = self._page_geometry()
        self._validate_soriano_geometry(geo)
        per_page = geo.cols * geo.rows
        # The same trim grid on every page, even when the last sheet is partial.
        cells = [(c, r) for r in range(geo.rows) for c in range(geo.cols)]
        crop_marks = self._crop_mark_ops(geo, cells)
        paths = []
        for foil, prefix in ((False, ""), (True, "foil_")):
            pairs = [
                (item.front_path, self._back_of(item), item.card.quantity)
                for item in resolved if item.card.foil == foil
            ]
            if not pairs:
                continue
            fronts, backs = self._expand_paired_slots(pairs)
            tone = self.foil_tone if foil else None
            path = deck_dir / f"{prefix}soriano_{deck_name}.pdf"
            started = time.monotonic()
            unique = list(dict.fromkeys(p for p in fronts + backs if p is not None))
            logger.info("Preparing %d unique print images with %d workers", len(unique), self.pdf_workers)
            with PdfWriter(square_corners=True, stream_path=path) as writer:
                geometry = self._prepare_print_images(writer, unique, tone, progress=progress)
                total_sheets = (len(fronts) + per_page - 1) // per_page
                notify("Maquetando hojas a doble cara", 0, total_sheets)
                for start in range(0, len(fronts), per_page):
                    for is_back, slots in ((False, fronts), (True, backs)):
                        ops = []
                        for index, image in enumerate(slots[start:start + per_page]):
                            if image is None:
                                continue
                            col, row = index % geo.cols, index // geo.cols
                            if is_back:
                                col = geo.cols - 1 - col
                            ops.append(self._card_ops(writer, geo, image, col, row, tone, geometry))
                        ops.append(crop_marks)
                        writer.add_page(geo.page_w, geo.page_h, "\n".join(ops))
                    notify("Maquetando hojas a doble cara", start // per_page + 1, total_sheets)
                notify("Finalizando archivo PDF")
                writer.save(path)
            logger.info("PDF ready: %.1f MiB in %.2fs", path.stat().st_size/1048576, time.monotonic()-started)
            paths.append(path)
        if not paths:
            raise RuntimeError("No images available to build the PDF.")
        return paths

    def _back_of(self, item: ResolvedCard) -> Path | None:
        """Back image printed behind ``item``: its own, else ``default_back``.

        The common back never replaces a back the card asks for (even a
        failed one) nor goes behind a front-only card.
        """
        if item.back_path is not None:
            return item.back_path
        card = item.card
        if self.default_back is None or card.front_only or card.back_name or card.requires_back:
            return None
        return self.default_back

    def _emit_dual_pdfs(
        self,
        deck_dir: Path,
        deck_name: str,
        duals: list[tuple[Path, Path | None, int]],
        foil: bool,
        merged: bool = False,
    ) -> list[Path]:
        """Emit the separated double-sided PDFs for one finish.

        With ``merged`` the front PDF is the regular one (``<deck>.pdf``) and
        ``duals`` also holds single-sided cards (back ``None``, blank slot in
        the back PDF); double-sided ones come first so the back PDF is short.

        Returns the PDFs written (front, then back when any back image
        exists); empty when there is nothing to render. ``duals`` holds
        ``(front, back_or_None, qty)`` pairs in deck order; fronts keep that
        order and backs mirror it, so both PDFs share pagination 1:1 with no
        blank pages (a failed back download degrades to a blank slot).
        """
        if not duals:
            return []
        tag = "Foil dual-sided" if foil else "Dual-sided"
        prefix = "foil_front_" if foil else "front_"
        if merged:
            prefix = "foil_" if foil else ""
        back_prefix = "foil_back_" if foil else "back_"
        front_flat, back_flat = self._expand_paired_slots(duals)
        front_flat, back_flat = self._drop_missing_fronts(front_flat, back_flat)
        if not front_flat:
            logger.warning(
                "%s entries for deck '%s' have no downloadable images; skipping dual PDFs.",
                tag,
                deck_name,
            )
            return []
        tone = self.foil_tone if foil else None
        dual_front_pdf = deck_dir / f"{prefix}{deck_name}.pdf"
        self._build_front_pages(front_flat, dual_front_pdf, tone)
        logger.info("%s front PDF written to %s", tag, dual_front_pdf)
        written = [dual_front_pdf]
        if any(b is not None for b in back_flat):
            dual_back_pdf = deck_dir / f"{back_prefix}{deck_name}.pdf"
            self._build_back_pages(back_flat, dual_back_pdf, tone)
            logger.info("%s back PDF written to %s", tag, dual_back_pdf)
            written.append(dual_back_pdf)
        return written

    # ------------------------------------------------------------------
    # Strategy selection (decks mixing games)
    # ------------------------------------------------------------------
    def _game_of(self, card: DeckCard) -> str | None:
        """The card's own game, or ``None`` when the deck's strategy fetches it."""
        if card.tcg is None or card.tcg == self.strategy.name:
            return None
        return card.tcg

    def _strategy_for(self, tcg: str | None) -> TCGStrategy | None:
        """Strategy of a game (``None`` = the deck's); ``None`` if unavailable."""
        if tcg is None or tcg == self.strategy.name:
            return self.strategy
        if tcg not in self._strategies:
            if self.strategy_factory is None:
                logger.warning("No strategy available for game '%s'.", tcg)
                return None
            try:
                self._strategies[tcg] = self.strategy_factory(tcg)
            except ValueError as exc:
                logger.warning("No strategy available for game '%s': %s", tcg, exc)
                return None
        return self._strategies[tcg]

    def _expand_cards(self, cards: list[DeckCard]) -> list[DeckCard]:
        """Replace the entries a strategy expands (see :meth:`TCGStrategy.expand_card`)."""
        expanded: list[DeckCard] = []
        for card in cards:
            strategy = self._strategy_for(self._game_of(card))
            entries = strategy.expand_card(card) if strategy is not None else None
            expanded.extend(entries or [card])
        return expanded

    def _prefetch(self, cards: list[DeckCard]) -> None:
        """Let each strategy batch the lookups of its own cards.

        ``[file:...]`` faces are hidden from the strategies (they never
        fetch them).
        """
        by_game: dict[str | None, list[DeckCard]] = {}
        for card in cards:
            update = {}
            if is_file_art(card.art):
                update["art"] = None
            if is_file_art(card.back_art):
                update["back_art"] = None
            by_game.setdefault(self._game_of(card), []).append(
                card.model_copy(update=update) if update else card
            )
        for tcg, group in by_game.items():
            strategy = self._strategy_for(tcg)
            if strategy is not None:
                strategy.prefetch(group)

    # ------------------------------------------------------------------
    # De-duplicated downloads
    # ------------------------------------------------------------------
    def cache_key(self, tcg: str | None, name: str, art: str | None, automatic_back: bool = False) -> str:
        """Stable key for one printing and face, independent of project."""
        own = is_file_art(art) and not automatic_back
        if self.shared_images_dir is not None:
            game = "local" if own else (tcg or self.strategy.name)
            # Pinned source identifiers are stronger than display names.
            identity = art if own or (art or "").startswith(("mpc:", "scryfall:")) else repr((name.casefold(), art))
            tag = "" if own else getattr(self._strategy_for(tcg), "image_tag", "")
            digest = hashlib.sha256(repr((game, identity, tag, automatic_back)).encode()).hexdigest()[:32]
            return f"{game}_{digest}"
        key = _image_key(name, art) if own else _game_key(tcg, name, art)
        if automatic_back:
            key += "_back"
        tag = "" if own else getattr(self._strategy_for(tcg), "image_tag", "")
        return f"{key}_{tag}" if tag else key

    def _fetch_single_image(
        self,
        tcg: str | None,
        name: str,
        art: str | None,
        images_dir: Path,
        unique: dict[str, Path],
    ) -> Path | None:
        """Fetch one face image (de-duplicated); ``None`` on failure.

        A ``[file:<name>]`` art is copied from the local images directory
        (``local`` strategy), whatever the card's game.
        """
        own_file = is_file_art(art)
        if self.soriano and not own_file:
            strategy = self._strategy_for(tcg)
            verify_language = getattr(strategy, "allow_english_art", None)
            if verify_language and not verify_language(name, art):
                logger.warning("Rejected cached or requested non-English artwork for '%s'", name)
                return None
        key = self.cache_key(tcg, name, art)
        if key in unique:
            return unique[key]
        image_path = images_dir / f"{key}.png"
        with self._image_locks[hash(key) % len(self._image_locks)]:
            if not image_path.exists():
                logger.info("Fetching image for '%s'...", name)
                if own_file:
                    strategy = self._strategy_for("local")
                    source_name, source_art = art[len(FILE_ART_PREFIX):], None
                else:
                    strategy = self._strategy_for(tcg)
                    source_name, source_art = name, art
                ok = strategy is not None and strategy.fetch_card_image(
                    source_name, str(image_path), art=source_art
                )
                if not ok:
                    logger.warning("Failed to fetch image for '%s'", name)
                    if image_path.exists():
                        image_path.unlink(missing_ok=True)
                    return None
        unique[key] = image_path
        return image_path

    def _resolve_card(
        self,
        card: DeckCard,
        images_dir: Path,
        unique: dict[str, Path],
    ) -> ResolvedCard:
        """Fetch the front and back images of one decklist entry.

        A failed front download leaves the entry without images (its back
        has no slot to align to); a failed back download degrades to a
        blank back slot. The returned card carries the pinned ``[art]``
        markers (see :meth:`_pin_card`). Both faces come from the card's
        own strategy (``DeckCard.tcg``).
        """
        tcg = self._game_of(card)
        strategy = self._strategy_for(tcg)
        if strategy is None:
            return ResolvedCard(card=card)
        verify_faces = getattr(strategy, "soriano_faces", None) if self.soriano else None
        if verify_faces is not None:
            checked = verify_faces(card)
            if checked is None:
                logger.warning("Cannot verify physical faces for '%s'; blocking Soriano export.", card.name)
                return ResolvedCard(card=card)
            card = checked
            # Single-faced cards may have an explicit paired token back.
            # Do not let an MPC name-only DFC match override Scryfall.
            if not card.requires_back:
                art = card.art if is_file_art(card.art) else strategy.pin_art(card.name, card.art)
                back_art = card.back_art
                if card.back_name and not is_file_art(back_art):
                    back_art = strategy.pin_art(card.back_name, back_art)
                card = card.model_copy(update={"art": art, "back_art": back_art})
        else:
            card = self._pin_card(card, strategy)
        front_path = self._fetch_single_image(tcg, card.name, card.art, images_dir, unique)
        if front_path is None:
            return ResolvedCard(card=card)
        if card.front_only:
            return ResolvedCard(card=card, front_path=front_path)
        if not card.back_name:
            if verify_faces is not None and not card.requires_back:
                return ResolvedCard(card=card, front_path=front_path)
            back_path = self._fetch_automatic_back(
                strategy, tcg, card.name, _strategy_art(card.art), images_dir, unique
            )
            return ResolvedCard(card=card, front_path=front_path, back_path=back_path)
        back_path = self._fetch_single_image(
            tcg, card.back_name, card.back_art, images_dir, unique
        )
        if back_path is None:
            logger.warning(
                "Failed to fetch back image for '%s' (front '%s'); "
                "leaving its back slot blank.",
                card.back_name,
                card.name,
            )
        return ResolvedCard(card=card, front_path=front_path, back_path=back_path)

    @staticmethod
    def _pin_card(card: DeckCard, strategy: TCGStrategy) -> DeckCard:
        """Replace each face's ``[art]`` with the one pinned by the strategy.

        An automatic back the strategy can pin becomes an explicit
        ``/ Back [art]`` so the saved decklist reproduces it as well.
        ``[file:...]`` arts are already exact and are kept as written.
        """
        update: dict[str, str | None] = {}
        art = card.art
        if not is_file_art(card.art):
            art = strategy.pin_art(card.name, card.art)
            if art != card.art:
                update["art"] = art
        if card.back_name:
            if not is_file_art(card.back_art):
                back_art = strategy.pin_art(card.back_name, card.back_art)
                if back_art != card.back_art:
                    update["back_art"] = back_art
        elif not card.front_only:
            back = strategy.pin_back(card.name, _strategy_art(art))
            if back is not None:
                update["back_name"], update["back_art"] = back
        return card.model_copy(update=update) if update else card

    def _fetch_automatic_back(
        self,
        strategy: TCGStrategy,
        tcg: str | None,
        name: str,
        art: str | None,
        images_dir: Path,
        unique: dict[str, Path],
    ) -> Path | None:
        """Fetch a strategy-provided back face (de-duplicated); ``None`` if none.

        Used only when the decklist line names no explicit back. The file
        is stored next to the front image under ``<front key>_back.png``.
        """
        key = self.cache_key(tcg, name, art, automatic_back=True)
        if key in unique:
            return unique[key]
        image_path = images_dir / f"{key}.png"
        with self._image_locks[hash(key) % len(self._image_locks)]:
            if not image_path.exists():
                if not strategy.fetch_card_back_image(
                    name, str(image_path), art=art
                ):
                    if image_path.exists():
                        image_path.unlink(missing_ok=True)
                    return None
                if not image_path.exists():
                    return None
        unique[key] = image_path
        return image_path

    def _expand_paired_slots(
        self,
        paired: list[tuple[Path, Path | None, int]],
    ) -> tuple[list[Path], list[Path | None]]:
        """Expand ``(front, back_or_None, qty)`` into parallel flat slot lists.

        Both lists share the same order and length so index ``i`` of the
        back list is the reverse face of index ``i`` of the front list
        (``None`` = single-sided, prints blank).
        """
        front_slots: list[Path] = []
        back_slots: list[Path | None] = []
        for front_path, back_path, quantity in paired:
            front_slots.extend([front_path] * quantity)
            back_slots.extend([back_path] * quantity)
        return front_slots, back_slots

    def _drop_missing_fronts(
        self,
        front_slots: list[Path],
        back_slots: list[Path | None],
    ) -> tuple[list[Path], list[Path | None]]:
        """Drop indices whose front image is missing, keeping pairs aligned.

        Missing/failed back images become ``None`` (blank) instead of
        shifting pagination.
        """
        kept_front: list[Path] = []
        kept_back: list[Path | None] = []
        for front_path, back_path in zip(front_slots, back_slots):
            if not front_path.exists():
                continue
            kept_front.append(front_path)
            if back_path is None or not back_path.exists():
                kept_back.append(None)
            else:
                kept_back.append(back_path)
        return kept_front, kept_back

    # ------------------------------------------------------------------
    # PDF assembly
    # ------------------------------------------------------------------
    def _page_geometry(self) -> _Geometry:
        """Compute shared page geometry so front/back PDFs coincide exactly.

        Every value is in PDF points (1/72 inch) measured from the top-left
        corner of the page. Both front and back builders must use this
        single source so every 63x88 mm slot, gutter, margin and crop mark
        lands on the same physical coordinates.
        """
        cols, rows = self._compute_grid()
        card_w = _mm_to_pt(CARD_WIDTH_MM)
        card_h = _mm_to_pt(CARD_HEIGHT_MM)
        gap = _mm_to_pt(self.card_gap_mm)
        page_w = _mm_to_pt(self.page_width_mm)
        page_h = _mm_to_pt(self.page_height_mm)
        # Bleed must never overrun the gutter (a white strip has to remain
        # between adjacent cards) nor the page margin (outer bleed stays on
        # the sheet).
        bleed = _mm_to_pt(min(self.bleed_mm, self.card_gap_mm / 2.0, self.page_margin_mm))
        # Center the grid block on the page so outer crop marks always sit
        # inside the sheet (never clipped at the page edge).
        block_w = cols * card_w + (cols - 1) * gap
        block_h = rows * card_h + (rows - 1) * gap
        return _Geometry(
            cols=cols,
            rows=rows,
            page_w=page_w,
            page_h=page_h,
            card_w=card_w,
            card_h=card_h,
            gap=gap,
            bleed=bleed,
            start_x=(page_w - block_w) / 2,
            start_y=(page_h - block_h) / 2,
        )

    @staticmethod
    def _validate_soriano_geometry(geo: _Geometry) -> None:
        """Reject layouts that silently shrink bleed or clip guillotine marks."""
        tolerance = 1e-6
        if geo.bleed + tolerance < _mm_to_pt(SORIANO_BLEED_MM):
            raise ValueError("Soriano requires at least 2 mm of bleed on each side.")
        if geo.gap + tolerance < 2 * geo.bleed:
            raise ValueError("Soriano requires independent, non-overlapping bleed areas.")
        required_margin = geo.bleed + _mm_to_pt(CROP_MARK_LENGTH_MM + CROP_MARK_THICKNESS_MM / 2)
        if min(geo.start_x, geo.start_y) + tolerance < required_margin:
            raise ValueError("Soriano crop marks must fit inside the paper margins.")

    def _image_size(self, source_bleed_mm: float) -> tuple[int, int] | None:
        """Pixel size cards are resampled to (``None`` = source pixels).

        Covers the whole image, source bleed included, so resampling keeps
        the aspect ratio.
        """
        if self.target_dpi is None:
            return None
        return (
            round((CARD_WIDTH_MM + 2 * source_bleed_mm) * self.target_dpi / MM_PER_INCH),
            round((CARD_HEIGHT_MM + 2 * source_bleed_mm) * self.target_dpi / MM_PER_INCH),
        )

    def _build_pdf(
        self,
        expanded: list[tuple[Path, int]],
        pdf_path: Path,
        tone: ToneAdjustment | None = None,
    ) -> None:
        """Legacy front-only builder (kept for backwards compatibility)."""
        slots = self._flatten_slots(expanded)
        if not slots:
            raise RuntimeError("No images available to build the PDF.")
        valid_slots = [s for s in slots if s.exists()]
        if not valid_slots:
            raise RuntimeError("No downloaded images exist on disk.")
        self._build_front_pages(valid_slots, pdf_path, tone)

    def _build_front_pages(
        self,
        front_slots: list[Path],
        pdf_path: Path,
        tone: ToneAdjustment | None = None,
    ) -> None:
        """Render front pages in natural order (no mirroring)."""
        if not front_slots:
            raise RuntimeError("No images available to build the PDF.")
        geo = self._page_geometry()
        per_page = geo.cols * geo.rows
        writer = PdfWriter()
        for page_start in range(0, len(front_slots), per_page):
            page_slots = front_slots[page_start : page_start + per_page]
            ops: list[str] = []
            cells: list[tuple[int, int]] = []
            for idx, slot_path in enumerate(page_slots):
                col = idx % geo.cols
                row = idx // geo.cols
                ops.append(self._card_ops(writer, geo, slot_path, col, row, tone))
                cells.append((col, row))
            # Trim (crop) marks in the outer margins, one tick per card edge.
            ops.append(self._crop_mark_ops(geo, cells))
            writer.add_page(geo.page_w, geo.page_h, "\n".join(ops))
        writer.save(pdf_path)

    def _build_back_pages(
        self,
        back_slots: list[Path | None],
        pdf_path: Path,
        tone: ToneAdjustment | None = None,
    ) -> None:
        """Render back pages mirrored for manual duplex (flip on long edge).

        ``back_slots`` is in front order (index ``i`` is the back of front
        ``i``; ``None`` = single-sided blank). Each page keeps the exact
        same slot size, gutter, margins and upright orientation as the
        front PDF; only columns are mirrored
        (``mirror_col = cols - 1 - col``) so that after printing the fronts,
        flipping the stack like a book (long edge) and printing the backs
        at 100 % puts every back exactly behind its front. Crop marks are
        identical to the front pages. Trailing fully-blank pages are
        dropped (never rendered); middle pages keep their blanks to
        preserve page-to-page alignment.
        """
        if not back_slots or not any(b is not None for b in back_slots):
            raise RuntimeError("No back images available to build the back PDF.")
        geo = self._page_geometry()
        per_page = geo.cols * geo.rows

        # Split into pages and drop trailing fully-blank ones so the back
        # PDF never ends with (nor, combined with backs-first ordering,
        # contains) empty pages. Middle pages keep their blanks so page N
        # of the back still belongs behind page N of the front.
        pages = [
            back_slots[page_start : page_start + per_page]
            for page_start in range(0, len(back_slots), per_page)
        ]
        while pages and all(s is None or not s.exists() for s in pages[-1]):
            pages.pop()
        if not pages:
            raise RuntimeError("No back images available to build the back PDF.")

        writer = PdfWriter()
        for page_slots in pages:
            ops: list[str] = []
            cells: list[tuple[int, int]] = []
            for idx, slot_path in enumerate(page_slots):
                if slot_path is None or not slot_path.exists():
                    continue  # single-sided front -> blank back keeps alignment
                col = idx % geo.cols
                row = idx // geo.cols
                mirror_col = (geo.cols - 1) - col
                ops.append(self._card_ops(writer, geo, slot_path, mirror_col, row, tone))
                cells.append((mirror_col, row))
            ops.append(self._crop_mark_ops(geo, cells))
            writer.add_page(geo.page_w, geo.page_h, "\n".join(ops))
        writer.save(pdf_path)

    def _build_sheet_pdf(self, items: list[ResolvedCard], pdf_path: Path) -> None:
        """Render full-page entries: one image per page, scaled to fit.

        Each copy of an entry prints its front, then its back on the next
        page, so duplex printing puts the back behind the front. When some
        entry of the sheet has a back, the others get a blank back page to
        keep that pairing. Landscape images (e.g. a Villainous realm) use a
        landscape page. Foil and ``default_back`` do not apply to sheets.
        """
        duplex = any(item.back_path is not None for item in items)
        writer = PdfWriter()
        for item in items:
            for _ in range(item.card.quantity):
                page_w, page_h = self._sheet_page(writer, item.front_path)
                if not duplex:
                    continue
                if item.back_path is not None and item.back_path.exists():
                    self._sheet_page(writer, item.back_path)
                else:
                    writer.add_page(page_w, page_h, "")
        writer.save(pdf_path)

    def _sheet_page(self, writer: PdfWriter, image_path: Path) -> tuple[float, float]:
        """Add a page showing ``image_path`` centered within the margins.

        Returns:
            The page size in points.
        """
        with Image.open(image_path) as img:
            width_px, height_px = img.size
        portrait = (self.page_width_mm, self.page_height_mm)
        page_w_mm, page_h_mm = portrait[::-1] if width_px > height_px else portrait
        mm_per_px = min(
            (page_w_mm - 2 * self.page_margin_mm) / width_px,
            (page_h_mm - 2 * self.page_margin_mm) / height_px,
        )
        w_mm, h_mm = width_px * mm_per_px, height_px * mm_per_px
        size = None
        if self.target_dpi:
            target = (
                round(w_mm * self.target_dpi / MM_PER_INCH),
                round(h_mm * self.target_dpi / MM_PER_INCH),
            )
            if target[0] < width_px:  # only ever downscale
                size = target
        name = writer.add_image(image_path, size)
        x, y = (page_w_mm - w_mm) / 2, (page_h_mm - h_mm) / 2
        page_w, page_h = _mm_to_pt(page_w_mm), _mm_to_pt(page_h_mm)
        matrix = (_mm_to_pt(w_mm), 0, 0, _mm_to_pt(h_mm), _mm_to_pt(x), _mm_to_pt(y))
        writer.add_page(page_w, page_h, draw_image_ops(name, matrix))
        return page_w, page_h

    def _flatten_slots(self, expanded: Iterable[tuple[Path, int]]) -> list[Path]:
        """Expand ``(image_path, quantity)`` into a flat list of per-card slots."""
        slots: list[Path] = []
        for image_path, quantity in expanded:
            if not image_path.exists():
                continue
            slots.extend([image_path] * quantity)
        return slots

    def _compute_grid(self) -> tuple[int, int]:
        # Each row needs cols*card + (cols-1)*gap. Rearranged so the trailing
        # gap is NOT counted (it doesn't exist after the last card), which is
        # what makes a 3x3 grid fit on A4 with the configured gap.
        usable_w = self.page_width_mm - 2 * self.page_margin_mm
        usable_h = self.page_height_mm - 2 * self.page_margin_mm
        cell_w = CARD_WIDTH_MM + self.card_gap_mm
        cell_h = CARD_HEIGHT_MM + self.card_gap_mm
        cols = max(1, int((usable_w + self.card_gap_mm) // cell_w))
        rows = max(1, int((usable_h + self.card_gap_mm) // cell_h))
        return cols, rows

    def _prepare_print_images(self, writer, paths, tone, progress=None):
        """Decode each source once, register images in deterministic order.

        Small batches bound memory even for 1200 DPI cards. Only the main
        thread writes PDF objects; compressed images are streamed to disk.
        """
        def prepare(path):
            with Image.open(path) as source:
                bleed = _bleed_from_dimensions(*source.size)
                zoom = measure_padding(source, bleed).zoom
                size = self._image_size(bleed)
                body = _image_object_from_source(path, source, size, tone, True)
                return bleed, zoom, size, body

        notify = progress or (lambda *args: None)
        notify("Preparando imágenes de impresión", 0, len(paths))
        geometry = {}
        with ThreadPoolExecutor(max_workers=self.pdf_workers) as pool:
            for start in range(0, len(paths), self.pdf_workers):
                batch = paths[start:start+self.pdf_workers]
                for path, (bleed, zoom, size, body) in zip(batch, pool.map(prepare, batch)):
                    writer.add_prepared_image(path, body, size, tone)
                    geometry[path] = (bleed, zoom)
                    notify("Preparando imágenes de impresión", len(geometry), len(paths))
                if start + len(batch) == len(paths) or (start+len(batch)) % 32 == 0:
                    logger.info("Print images prepared: %d/%d", start+len(batch), len(paths))
        return geometry

    def _card_ops(
        self,
        writer: PdfWriter,
        geo: _Geometry,
        slot_path: Path,
        col: int,
        row: int,
        tone: ToneAdjustment | None = None,
        image_geometry=None,
    ) -> str:
        """Operators placing one card in grid slot ``(col, row)`` with bleed.

        The card area of the image fills exactly 63x88 mm at its source
        resolution (the printer does the only resampling). Images that
        already carry a print bleed (e.g. MPC Autofill scans, ~3 mm per
        side, see :func:`_source_bleed_mm`) are placed so that bleed falls
        outside the trim line and clipped to ``bleed`` into the gutter, so
        the real artwork fills it. Otherwise the bleed strip redraws the
        image mirrored around each card edge. Either way the trim line
        (where the crop marks point) coincides exactly with the visible
        card edge.
        """
        if image_geometry is not None:
            source_bleed_mm, zoom = image_geometry[slot_path]
        else:
            source_bleed_mm = _source_bleed_mm(slot_path)
            zoom = analyze_padding(slot_path, source_bleed_mm).zoom if self.soriano else 1.0
        name = writer.add_image(slot_path, self._image_size(source_bleed_mm), tone)
        w, h, b = geo.card_w, geo.card_h, geo.bleed
        s = _mm_to_pt(source_bleed_mm)
        x = geo.start_x + col * (w + geo.gap)
        # PDF user space starts at the bottom-left corner of the page.
        y = geo.page_h - (geo.start_y + row * (h + geo.gap)) - h
        # The whole image (card + source bleed) spans iw x ih points.
        iw, ih = (w + 2 * s) * zoom, (h + 2 * s) * zoom
        # Uniform zoom uses only PDF transforms: source pixels stay untouched.
        # The trim and outer bleed remain fixed, irrespective of the artwork.
        sx, sy = (iw - w) / 2, (ih - h) / 2
        if sx + 1e-8 >= b and sy + 1e-8 >= b:
            return draw_image_ops(name, (iw, 0, 0, ih, x - sx, y - sy), (x - b, y - b, w + 2 * b, h + 2 * b))
        ops: list[str] = []
        if b > 0:
            # Strips reach _BLEED_OVERLAP_PT under the card so no hairline
            # gap shows between them; the card itself is drawn on top.
            # Mirroring around an edge at c maps the image origin to 2c - origin.
            o = _BLEED_OVERLAP_PT
            left, right = x + sx, x + 2 * w + sx
            bottom, top = y + sy, y + 2 * h + sy
            strips = (
                # (clip x, clip y, clip w, clip h), (a, d, e, f) of [a 0 0 d e f]
                ((x - b, y, b + o, h), (-iw, ih, left, y - sy)),  # left, mirrored X
                ((x + w - o, y, b + o, h), (-iw, ih, right, y - sy)),  # right
                ((x, y - b, w, b + o), (iw, -ih, x - sx, bottom)),  # bottom, mirrored Y
                ((x, y + h - o, w, b + o), (iw, -ih, x - sx, top)),  # top
                ((x - b, y - b, b + o, b + o), (-iw, -ih, left, bottom)),  # corners: both
                ((x + w - o, y - b, b + o, b + o), (-iw, -ih, right, bottom)),
                ((x - b, y + h - o, b + o, b + o), (-iw, -ih, left, top)),
                ((x + w - o, y + h - o, b + o, b + o), (-iw, -ih, right, top)),
            )
            for clip, (a, d, e, f) in strips:
                ops.append(draw_image_ops(name, (a, 0, 0, d, e, f), clip))
        card_clip = (x, y, w, h) if s > 0 or zoom > 1 else None
        ops.append(draw_image_ops(name, (iw, 0, 0, ih, x - sx, y - sy), card_clip))
        return "\n".join(ops)

    def _crop_mark_ops(self, geo: _Geometry, cells: Iterable[tuple[int, int]]) -> str:
        """Operators drawing trim (crop) marks in the outer margins.

        Every card edge is projected into the top/bottom (vertical cuts) and
        left/right (horizontal cuts) margins as a short vector tick pointing
        exactly at the card edge, so a guillotine cut aligned with a tick
        trims the card to precisely 63x88 mm. At the block corners the
        perpendicular ticks form a cut cross for the corner card.

        Only rows and columns holding a card get marks, and the ticks sit
        around those cards: a page whose bottom rows are empty has no marks
        for them and its bottom ticks sit right under the last card row.

        Args:
            geo: Shared page geometry.
            cells: ``(col, row)`` grid slots drawn on this page.

        Returns:
            The PDF operators (empty string if ``cells`` is empty).
        """
        cells = list(cells)
        if not cells:
            return ""
        used_cols = sorted({c for c, _ in cells})
        used_rows = sorted({r for _, r in cells})
        mark_len = _mm_to_pt(CROP_MARK_LENGTH_MM)
        off = geo.bleed  # keep the clean margin free of artwork and marks overlap
        pitch_x = geo.card_w + geo.gap
        pitch_y = geo.card_h + geo.gap

        # Nominal trim positions (PDF coordinates): left/right edge of every
        # used column, top/bottom edge of every used row (with a gutter each
        # card owns its own trim line).
        xs: list[float] = []
        for c in used_cols:
            left = geo.start_x + c * pitch_x
            xs.extend((left, left + geo.card_w))
        ys: list[float] = []
        for r in used_rows:
            top = geo.page_h - (geo.start_y + r * pitch_y)
            ys.extend((top, top - geo.card_h))

        block_left = min(xs)
        block_right = max(xs)
        block_top = max(ys)
        block_bottom = min(ys)

        r, g, b = (c / 255 for c in CROP_MARK_COLOR)
        ops = [f"{r:g} {g:g} {b:g} RG {_mm_to_pt(CROP_MARK_THICKNESS_MM):.4f} w 0 J"]
        # Vertical cut ticks in the top and bottom margins.
        for x in xs:
            ops.append(line_ops(x, block_top + off, x, block_top + off + mark_len))
            ops.append(line_ops(x, block_bottom - off, x, block_bottom - off - mark_len))
        # Horizontal cut ticks in the left and right margins.
        for y in ys:
            ops.append(line_ops(block_left - off - mark_len, y, block_left - off, y))
            ops.append(line_ops(block_right + off, y, block_right + off + mark_len, y))
        return "\n".join(ops)


class _Geometry(NamedTuple):
    """Page layout in PDF points, measured from the page's top-left corner."""

    cols: int
    rows: int
    page_w: float
    page_h: float
    card_w: float
    card_h: float
    gap: float
    bleed: float
    start_x: float
    start_y: float


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def _mm_to_pt(value_mm: float) -> float:
    return value_mm * POINTS_PER_INCH / MM_PER_INCH


def estimate_print_dpi(image_path: Path) -> int | None:
    """Resolution a card image prints at on a 63x88 mm card (``None`` if unreadable).

    Accounts for a source bleed (see :func:`_source_bleed_mm`), so an MPC
    Autofill file reports its real scan DPI.
    """
    try:
        with Image.open(image_path) as image:
            width = image.width
    except OSError:
        return None
    width_mm = CARD_WIDTH_MM + 2 * _source_bleed_mm(image_path)
    return round(width * MM_PER_INCH / width_mm)


def _source_bleed_mm(image_path: Path) -> float:
    """Print bleed (mm per side) already included in a card image.

    Models the image as ``(63 + 2b) x (88 + 2b)`` mm at an unknown DPI: the
    height minus the width is always 25 mm, which gives the DPI and then
    ``b``. Plain card scans (Scryfall, Lorcana...) yield ``b`` of about 0;
    MPC Autofill print files carry ~3 mm. Values outside
    ``SOURCE_BLEED_RANGE_MM`` are treated as no bleed (the image is then
    stretched to the card size as-is). Only the header is read.
    """
    try:
        with Image.open(image_path) as image:
            width, height = image.size
    except OSError:
        return 0.0
    return _bleed_from_dimensions(width, height)


def _bleed_from_dimensions(width, height):
    px_per_mm = (height - width) / (CARD_HEIGHT_MM - CARD_WIDTH_MM)
    if px_per_mm <= 0:
        return 0.0
    bleed = (width / px_per_mm - CARD_WIDTH_MM) / 2
    low, high = SOURCE_BLEED_RANGE_MM
    return bleed if low <= bleed <= high else 0.0


def sheet_pdf_name(sheet: str, deck_name: str) -> str:
    """File name of the full-page PDF of ``sheet`` (``realm_<deck>.pdf``)."""
    return f"{_sanitize_filename(sheet)}_{deck_name}.pdf"


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w\s()-]", "", name)
    cleaned = re.sub(r"\s+", "_", cleaned.strip())
    return cleaned or "card"


def _image_key(name: str, art: str | None) -> str:
    """De-duplication key (and file stem) for one card face image."""
    key = _sanitize_filename(name)
    if art:
        # Art values like '2x2:117' or 'm21 borderless' must not leak ':' or
        # spaces into the file name (':' is invalid on Windows).
        # '★' marks a distinct MTG printing (sld:1512★ vs sld:1512).
        art_slug = re.sub(r"[^\w]+", "-", art.replace("★", "star")).strip("-")
        key = f"{key}_{art_slug}"
    if len(key) > MAX_IMAGE_KEY_LENGTH:
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
        key = f"{key[:MAX_IMAGE_KEY_LENGTH - len(digest) - 1]}_{digest}"
    return key


def _game_key(tcg: str | None, name: str, art: str | None) -> str:
    """:func:`_image_key` of a face fetched by a game other than the deck's
    (``tcg``), so e.g. a local 'Island' never reuses the MTG 'Island'."""
    key = _image_key(name, art)
    return f"{_sanitize_filename(tcg)}_{key}" if tcg else key


def _strategy_art(art: str | None) -> str | None:
    """``art`` as a strategy understands it (``[file:...]`` means its default)."""
    return None if is_file_art(art) else art
