"""Minimal Magic-only interface for Imprenta Soriano."""
from __future__ import annotations

import hashlib
import logging
import sys
from pathlib import Path
from uuid import uuid4

import streamlit as st
from PIL import Image, ImageDraw, ImageFont

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.app import (
    DEFAULT_OUTPUT_DIR, CUSTOM_IMAGE_TYPES, _Context, _art_dialog,
    _clean_deck_name, _get_exporter, _save_custom_image,
    _thumbnail_of, _close_art_dialog,
)
from src.exporter import estimate_print_dpi
from src.models import DeckCard
from src.moxfield import import_deck_url
from src.parser import parse_deck_text
from src.projects import Project, ProjectStore, combine_projects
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


def choose_back(folder: Path, project: Project) -> Path:
    default = default_back(folder)
    st.sidebar.header("Reverso del proyecto")
    paths = [default] + sorted(p for p in folder.iterdir()
                              if p.is_file() and p != default
                              and p.suffix.lower().lstrip(".") in CUSTOM_IMAGE_TYPES)
    current = st.session_state.project_back
    if current not in paths:
        paths.append(current)
    revision = st.session_state.get("back_revision", 0)
    path = st.sidebar.selectbox(
        "Reverso común", paths, index=paths.index(current),
        format_func=lambda p: "Proxy predeterminado" if p == default else p.name,
        key=f"back-{project.id}-{revision}",
    )
    uploaded = st.sidebar.file_uploader("Subir reverso personalizado", type=CUSTOM_IMAGE_TYPES,
                                        key=f"back-upload-{project.id}")
    if uploaded is not None and st.sidebar.button("Usar reverso subido", key=f"use-back-{project.id}"):
        try:
            path = folder / _save_custom_image(uploaded.getvalue(), "reverso", str(folder))
            st.session_state.project_back = path
            st.session_state.back_revision = revision + 1
            st.session_state.pop("print_pdf", None)
            st.rerun()
        except ValueError as exc:
            st.sidebar.error(str(exc))
    if path.is_file():
        st.sidebar.image(_thumbnail_of(path), width=110)
    else:
        st.sidebar.error("No se encuentra el reverso guardado. Elige otro.")
    st.sidebar.caption("Las cartas y fichas con reverso propio siempre lo conservan.")
    return path


def load_deck(ctx, url, text, name, include_tokens, common_back):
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
    project_id = uuid4().hex
    progress = st.progress(0.0, text="Buscando imágenes…")
    def update(index, total, card):
        progress.progress(min(1.0, (index + 1) / max(total, 1)), text=f"{index+1}/{total} · {card.name}")
    try:
        resolved = _get_exporter(ctx).resolve_images(project_id, cards, update)
    finally:
        progress.empty()
    return Project(id=project_id, name=name, source_url=url, deck_text=text,
                   resolved=resolved, token_start=deck_count, token_warnings=warnings,
                   common_back=common_back)


def activate(project, ctx):
    st.session_state.update(
        active_project=project.id, deck_name=project.id, project_title=project.name,
        project_url=project.source_url, project_back=project.common_back,
        deck_text=project.deck_text, resolved=project.resolved, context=ctx,
        token_start=project.token_start, token_warnings=project.token_warnings,
        excluded_tokens=set(project.excluded_tokens), load_number=project.id,
        pdfs=[],
    )
    _close_art_dialog()


def save_active(store):
    state = st.session_state
    if "active_project" not in state:
        return None
    project = Project(
        id=state.active_project, name=state.project_title,
        source_url=state.project_url, deck_text=state.deck_text,
        common_back=state.project_back, resolved=state.resolved,
        token_start=state.token_start, token_warnings=state.token_warnings,
        excluded_tokens=state.excluded_tokens,
    )
    store.save(project)
    return project


def render_entries(indices, token=False):
    resolved = st.session_state.resolved
    generation = st.session_state.load_number
    for start in range(0, len(indices), 4):
        for col, index in zip(st.columns(4), indices[start:start+4]):
            with col:
                item = resolved[index]
                card = item.card
                has_front = item.front_path is not None and item.front_path.is_file()
                has_back = item.back_path is not None and item.back_path.is_file()
                if has_front and has_back:
                    front, reverse = st.columns(2)
                    front.image(_thumbnail_of(item.front_path), caption="Anverso")
                    reverse.image(_thumbnail_of(item.back_path), caption="Reverso")
                elif has_front:
                    st.image(_thumbnail_of(item.front_path))
                else:
                    st.error("Imagen no encontrada")
                st.caption(card.name)
                if has_front:
                    dpi = estimate_print_dpi(item.front_path)
                    if dpi:
                        st.caption(f"{dpi} DPI")
                if card.back_name:
                    st.caption(f"Reverso: {card.back_name}")
                    if not has_back:
                        st.error("Falta reverso")
                if card.requires_back and not has_back:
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
                if card.requires_back:
                    st.caption("Dos caras oficiales · impresión vinculada")
                elif st.button("Elegir arte", key=f"art-{generation}-{index}", width="stretch"):
                    st.session_state.art_dialog = index


def render_order(ctx, projects, active):
    st.subheader("Pedido conjunto")
    by_id = {p.id: p for p in projects}
    selected = st.multiselect(
        "Mazos a incluir", list(by_id),
        default=None if "order_projects" in st.session_state else ([active.id] if active else []),
        format_func=lambda pid: f"{by_id[pid].name} · {by_id[pid].card_count()} cartas · {by_id[pid].token_count()} fichas · {pid[:6]}",
        key="order-projects",
    )
    chosen = [by_id[pid] for pid in selected if pid in by_id]
    cards = sum(p.card_count() for p in chosen)
    tokens = sum(p.token_count() for p in chosen)
    sheets = (cards + tokens + 8) // 9
    st.caption(f"{len(chosen)} mazos · {cards} cartas + {tokens} fichas · {sheets} hojas A4 · {sheets*2} páginas PDF")
    # Include the complete snapshots in the signature: edits and changed backs
    # invalidate a previous export rather than downloading a stale print job.
    signature = hashlib.sha256("\n".join(p.model_dump_json() for p in chosen).encode()).hexdigest()
    if st.button("Generar PDF del pedido", type="primary", disabled=not chosen):
        try:
            with st.spinner("Maquetando todas las cartas…"):
                entries = combine_projects(chosen)
                job_id = "pedido_" + signature[:16]
                paths = _get_exporter(ctx).render_pdfs(job_id, entries)
                st.session_state.print_pdf = (signature, paths[0])
        except Exception as exc:
            st.session_state.pop("print_pdf", None)
            st.error(str(exc))
    result = st.session_state.get("print_pdf")
    if result and result[0] == signature and result[1].is_file():
        st.download_button("Descargar PDF para Soriano", data=result[1].read_bytes,
                           file_name="pedido_soriano.pdf", mime="application/pdf")


def main():
    logging.basicConfig(level=logging.INFO)
    st.set_page_config(page_title="Magic · Soriano", page_icon="🃏", layout="wide")
    st.title("Magic · Soriano")
    st.caption("Importa, guarda y combina mazos en un pedido de impresión.")
    st.session_state["print-preset"] = "Soriano"
    ctx = _Context("mtg", LocalStrategy.DEFAULT_IMAGES_DIR, DEFAULT_OUTPUT_DIR, None)
    folder = Path(ctx.local_dir)
    store = ProjectStore(Path(ctx.output_dir) / "projects")
    default = default_back(folder)

    # Dialog-driven edits survive reruns and project switches.
    try:
        save_active(store)
        projects = store.list()
    except Exception as exc:
        st.error(f"No se pudieron leer o guardar los proyectos: {exc}")
        return
    by_id = {p.id: p for p in projects}

    st.sidebar.header("Mis proyectos")
    if projects:
        active_id = st.session_state.get("active_project", projects[0].id)
        ids = list(by_id)
        if active_id not in by_id:
            active_id = ids[0]
        revision = st.session_state.get("picker_revision", 0)
        selected_id = st.sidebar.selectbox(
            "Abrir mazo", ids, index=ids.index(active_id),
            format_func=lambda pid: f"{by_id[pid].name} · {pid[:6]}",
            key=f"project-picker-{revision}",
        )
        if st.session_state.get("active_project") != selected_id:
            activate(by_id[selected_id], ctx)
        back = choose_back(folder, by_id[selected_id])
        if back != st.session_state.project_back:
            st.session_state.project_back = back
            st.session_state.pop("print_pdf", None)
        save_active(store)
    else:
        st.sidebar.info("Todavía no hay proyectos.")
    st.sidebar.caption("A4 · 63 × 88 mm · 2 mm de sangrado · 5 mm de separación · doble cara · calidad original")
    st.sidebar.caption("Color de origen; confirma el perfil CMYK con Soriano antes de imprimir.")

    with st.expander("Importar nuevos mazos", expanded=not projects):
        urls = st.text_area("Enlaces de Archidekt o Moxfield (uno por línea)",
                            placeholder="https://archidekt.com/decks/…\nhttps://moxfield.com/decks/…")
        text, name = "", "mazo"
        with st.expander("O pegar una lista de texto"):
            text = st.text_area("Decklist", placeholder="1 Sol Ring (cmm) 396")
            name = st.text_input("Nombre del mazo", "mazo")
        include_tokens = st.checkbox("Añadir fichas automáticamente", value=True)
        if st.button("Importar y guardar proyectos", type="primary",
                     disabled=not (urls.strip() or text.strip())):
            sources = [(url.strip(), "", "mazo") for url in dict.fromkeys(urls.splitlines()) if url.strip()]
            if text.strip():
                sources.append(("", text, name))
            imported = []
            errors = []
            for url, deck_text, title in sources:
                try:
                    with st.spinner(f"Importando {url or title}…"):
                        project = load_deck(ctx, url, deck_text, title, include_tokens, default)
                        store.save(project)
                        imported.append(project)
                except Exception as exc:
                    errors.append(f"{url or title}: {exc}")
            if imported:
                activate(imported[-1], ctx)
                st.session_state.picker_revision = st.session_state.get("picker_revision", 0) + 1
                st.session_state.import_messages = (len(imported), errors)
                # Select all newly imported projects for the combined order.
                st.session_state.order_projects_pending = [p.id for p in imported]
                st.rerun()
            for error in errors:
                st.error(error)

    messages = st.session_state.pop("import_messages", None)
    if messages:
        st.success(f"{messages[0]} proyectos guardados.")
        for error in messages[1]:
            st.error(error)
    if "active_project" not in st.session_state:
        return
    resolved = st.session_state.resolved
    token_start = st.session_state.token_start
    active = save_active(store)
    st.subheader(active.name)
    title = st.text_input("Nombre del proyecto", active.name, key=f"title-{active.id}")
    if title.strip() and title != active.name:
        st.session_state.project_title = title.strip()
    for warning in st.session_state.token_warnings:
        st.warning(warning)
    cols = st.columns(3)
    cols[0].metric("Cartas", active.card_count())
    cols[1].metric("Fichas", active.token_count())
    cols[2].metric("Hojas A4", (active.card_count() + active.token_count() + 8) // 9)
    deck_tab, token_tab = st.tabs(["Mazo", "Fichas"])
    with deck_tab:
        render_entries(list(range(token_start)))
    with token_tab:
        st.caption("Cantidades estimadas, no límites de juego. Pon 0 para excluir una ficha.")
        render_entries(list(range(token_start, len(resolved))), token=True)
        with st.expander("Añadir una ficha manualmente"):
            with st.form(f"add-token-{active.id}"):
                token_name = st.text_input("Ficha (nombre, edición y número)")
                token_back = st.text_input("Ficha del reverso (vacío = misma ficha)")
                copies = st.number_input("Cantidad", min_value=1, max_value=999, value=1)
                if st.form_submit_button("Añadir ficha") and token_name.strip():
                    entry = DeckCard(name=token_name.strip(), quantity=int(copies),
                                     back_name=token_back.strip() or token_name.strip())
                    try:
                        resolved.extend(_get_exporter(ctx).resolve_images(active.id, [entry]))
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
    if st.button("Reintentar imágenes que faltan"):
        exporter = _get_exporter(ctx)
        for i, item in enumerate(resolved):
            if (not item.front_path or not item.front_path.is_file()
                or ((item.card.back_name or item.card.requires_back)
                    and (not item.back_path or not item.back_path.is_file()))):
                resolved[i] = exporter.resolve_images(active.id, [item.card])[0]
        st.rerun()
    if st.button("Guardar proyecto"):
        save_active(store)
        st.success("Proyecto guardado.")
    active = save_active(store)
    st.caption("Guardado automático: artes, fichas, cantidades y reverso.")
    pending = st.session_state.pop("order_projects_pending", None)
    if pending is not None:
        st.session_state.order_projects = list(dict.fromkeys(st.session_state.get("order_projects", []) + pending))
    render_order(ctx, store.list(), active)

    art_index = st.session_state.get("art_dialog")
    if art_index is not None and art_index < len(resolved) and not resolved[art_index].card.requires_back:
        _art_dialog(art_index)


if __name__ == "__main__":
    main()
