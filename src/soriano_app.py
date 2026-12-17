"""Minimal Magic-only interface for Imprenta Soriano."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import streamlit as st
from PIL import Image, ImageDraw, ImageFont

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.app import (
    DEFAULT_OUTPUT_DIR, CUSTOM_IMAGE_TYPES, _Context, _art_dialog,
    _clean_deck_name, _get_exporter, _render_pdf_actions, _save_custom_image,
    _thumbnail_of, _close_art_dialog,
)
from src.exporter import estimate_print_dpi
from src.models import DeckCard
from src.moxfield import import_deck_url
from src.parser import parse_deck_text
from src.strategies.local import LocalStrategy
from src.tokens import discover_tokens


def default_back(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "soriano-playtest-back.png"
    if not path.exists():
        img = Image.new("RGB", (1488, 2079), "#18252c")
        draw = ImageDraw.Draw(img)
        draw.rectangle((65, 65, 1422, 2013), outline="#c8a86c", width=14)
        try:
            font = ImageFont.truetype("DejaVuSans-Bold.ttf", 120)
        except OSError:
            font = ImageFont.load_default(size=120)
        draw.text((744, 960), "PLAYTEST", font=font, anchor="mm", fill="#e5d5b5")
        draw.text((744, 1120), "PROXY", font=font, anchor="mm", fill="#e5d5b5")
        img.save(path)
    return path


def choose_back(folder: Path) -> Path:
    default = default_back(folder)
    st.sidebar.header("Reverso de las cartas")
    source = st.sidebar.radio("Imagen", ["Proxy predeterminado", "Subir imagen", "Imagen guardada"])
    path = default
    if source == "Subir imagen":
        uploaded = st.sidebar.file_uploader("Reverso personalizado", type=CUSTOM_IMAGE_TYPES)
        if uploaded:
            try:
                path = folder / _save_custom_image(uploaded.getvalue(), "reverso", str(folder))
            except ValueError as exc:
                st.sidebar.error(str(exc))
                st.stop()
        else:
            st.sidebar.info("Se usará el reverso proxy hasta que subas una imagen.")
    elif source == "Imagen guardada":
        options = sorted(p.name for p in folder.iterdir()
                         if p.is_file() and p.suffix.lower().lstrip(".") in CUSTOM_IMAGE_TYPES)
        path = folder / st.sidebar.selectbox("Reverso guardado", options)
    st.sidebar.image(_thumbnail_of(path), width=110)
    st.sidebar.caption("A4 · 63 × 88 mm · 2 mm de sangrado · 5 mm de separación · doble cara · calidad original")
    st.sidebar.caption("Las cartas y fichas con reverso propio lo conservan. Esquinas cuadradas en el PDF.")
    st.sidebar.caption("Color de origen; confirma el perfil CMYK con Soriano antes de imprimir.")
    return path


def load_deck(ctx, url, text, name, include_tokens):
    if url.strip():
        name, text = import_deck_url(url)
    cards = parse_deck_text(text)
    if not cards:
        raise ValueError("El mazo está vacío.")
    if any(c.tcg not in (None, "mtg") or c.sheet for c in cards):
        raise ValueError("Esta interfaz solo admite cartas de Magic.")
    cards = [c.model_copy(update={"foil": False, "back_foil": False}) for c in cards]
    name = _clean_deck_name(name)
    if name in (".", ".."):
        name = "mazo"
    deck_count = len(cards)
    warnings = []
    if include_tokens:
        try:
            tokens, warnings = discover_tokens(cards)
            cards.extend(tokens)
        except Exception as exc:
            raise ValueError(f"No se pudo analizar las fichas: {exc}. Reintenta o desactiva la opción.") from exc
    progress = st.progress(0.0, text="Buscando imágenes…")
    def update(index, total, card):
        progress.progress(min(1.0, (index + 1) / max(total, 1)), text=f"{index+1}/{total} · {card.name}")
    try:
        resolved = _get_exporter(ctx).resolve_images(name, cards, update)
    finally:
        progress.empty()
    st.session_state.update(resolved=resolved, deck_name=name, context=ctx, pdfs=[],
                            deck_text=text, token_start=deck_count, token_warnings=warnings,
                            load_number=st.session_state.get("load_number", 0) + 1)
    _close_art_dialog()


def render_entries(indices, token=False):
    resolved = st.session_state.resolved
    generation = st.session_state.load_number
    for start in range(0, len(indices), 4):
        for col, index in zip(st.columns(4), indices[start:start+4]):
            with col:
                item = resolved[index]
                card = item.card
                if item.front_path and item.back_path:
                    front, reverse = st.columns(2)
                    front.image(_thumbnail_of(item.front_path), caption="Anverso")
                    reverse.image(_thumbnail_of(item.back_path), caption="Reverso")
                elif item.front_path:
                    st.image(_thumbnail_of(item.front_path))
                else:
                    st.error("Imagen no encontrada")
                st.caption(card.name)
                if item.front_path:
                    dpi = estimate_print_dpi(item.front_path)
                    if dpi:
                        st.caption(f"{dpi} DPI")
                if card.back_name:
                    st.caption(f"Reverso: {card.back_name}")
                    if not item.back_path:
                        st.error("Falta reverso")
                if card.requires_back and not item.back_path:
                    st.error("Falta la segunda cara oficial")
                if token:
                    qty = st.number_input("Copias", min_value=0, max_value=999,
                                          value=card.quantity, step=1,
                                          key=f"qty-{generation}-{index}")
                    # Zero is handled as an exclusion at export rather than violating DeckCard's validation.
                    excluded = st.session_state.setdefault("excluded_tokens", set())
                    if qty == 0:
                        if index not in excluded:
                            excluded.add(index)
                            st.session_state.pdfs = []
                    else:
                        if index in excluded:
                            excluded.remove(index)
                            st.session_state.pdfs = []
                        if qty != card.quantity:
                            resolved[index] = item.model_copy(update={"card": card.model_copy(update={"quantity": int(qty)})})
                            st.session_state.pdfs = []
                else:
                    st.caption(f"{card.quantity} copias")
                if st.button("Elegir arte", key=f"art-{index}", width="stretch"):
                    st.session_state.art_dialog = index


def main():
    logging.basicConfig(level=logging.INFO)
    st.set_page_config(page_title="Magic · Soriano", page_icon="🃏", layout="wide")
    st.title("Magic · Soriano")
    st.caption("Importa, revisa las cartas y las fichas, descarga el PDF listo para maquetación.")
    st.session_state["print-preset"] = "Soriano"
    ctx = _Context("mtg", LocalStrategy.DEFAULT_IMAGES_DIR, DEFAULT_OUTPUT_DIR, None)
    back = choose_back(Path(ctx.local_dir))
    url = st.text_input("Enlace de Archidekt o Moxfield", placeholder="https://archidekt.com/decks/…")
    text, name = "", "mazo"
    with st.expander("O pegar una lista de texto"):
        text = st.text_area("Decklist", placeholder="1 Sol Ring (cmm) 396")
        name = st.text_input("Nombre del mazo", "mazo")
    include_tokens = st.checkbox("Añadir fichas automáticamente", value=True)
    if st.button("Importar y buscar imágenes", type="primary", disabled=not (url.strip() or text.strip())):
        try:
            with st.spinner("Importando y calculando fichas…"):
                load_deck(ctx, url, text, name, include_tokens)
            st.session_state.excluded_tokens = set()
        except Exception as exc:
            st.error(str(exc))
            return
    if "resolved" not in st.session_state:
        return
    resolved = st.session_state.resolved
    token_start = st.session_state.token_start
    excluded = st.session_state.get("excluded_tokens", set())
    st.subheader(st.session_state.deck_name)
    for warning in st.session_state.token_warnings:
        st.warning(warning)
    cards = sum(r.card.quantity for r in resolved[:token_start])
    tokens = sum(r.card.quantity for i, r in enumerate(resolved) if i >= token_start and i not in excluded)
    cols = st.columns(3)
    cols[0].metric("Cartas", cards)
    cols[1].metric("Fichas recomendadas", tokens)
    cols[2].metric("Hojas A4", (cards + tokens + 8) // 9)
    deck_tab, token_tab = st.tabs(["Mazo", "Fichas"])
    with deck_tab:
        render_entries(list(range(token_start)))
    with token_tab:
        st.caption("Cantidades estimadas, no límites de juego. Cada copia estimada ocupa una carta física; "
                   "el reverso es otra ficha o su cara oficial. Pon 0 para excluir una ficha.")
        render_entries(list(range(token_start, len(resolved))), token=True)
        with st.expander("Añadir una ficha manualmente"):
            with st.form("add-token"):
                token_name = st.text_input("Ficha (nombre y, si quieres, edición y número)")
                token_back = st.text_input("Ficha del reverso (vacío = misma ficha)")
                copies = st.number_input("Cantidad", min_value=1, max_value=999, value=1)
                if st.form_submit_button("Añadir ficha") and token_name.strip():
                    entry = DeckCard(name=token_name.strip(), quantity=int(copies),
                                     back_name=token_back.strip() or token_name.strip())
                    try:
                        resolved.extend(_get_exporter(ctx).resolve_images(st.session_state.deck_name, [entry]))
                        st.session_state.pdfs = []
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
    if st.button("Reintentar imágenes que faltan"):
        exporter = _get_exporter(ctx)
        for i, item in enumerate(resolved):
            if item.front_path is None or ((item.card.back_name or item.card.requires_back) and item.back_path is None):
                resolved[i] = exporter.resolve_images(st.session_state.deck_name, [item.card])[0]
        st.session_state.pdfs = []
        st.rerun()
    # Export an exact filtered snapshot. Restore the full preview afterwards.
    active = [r for i, r in enumerate(resolved) if i not in st.session_state.get("excluded_tokens", set())]
    st.session_state.resolved = active
    try:
        _render_pdf_actions(None, None, back, has_cards=bool(active))
    finally:
        st.session_state.resolved = resolved
    art_index = st.session_state.get("art_dialog")
    if art_index is not None and art_index < len(resolved):
        _art_dialog(art_index)


if __name__ == "__main__":
    main()
