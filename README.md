# Magic · Soriano

Local tool to prepare Magic playtest proxies for Imprenta Soriano. Import public Archidekt or Moxfield decks, review exact-printing MPC Autofill/Scryfall artwork, estimate and edit tokens, save each deck, and generate a single duplex PDF for a selection of projects.

No Streamlit, Node.js, frontend build, database or extra web framework.

## Start

Requires Python 3.11+.

```bash
python -m pip install -r requirements.txt
python -m src.server
```

Open http://localhost:8501. Stop with Ctrl+C.

Or use Docker:

```bash
docker compose up --build
```

Docker exposes the local web app only on 127.0.0.1:8501. This is a trusted local-user application, not a public hosted service.

## PDF generation and download

The Soriano order button starts the download automatically after the PDF is ready. If the browser blocks it, use the displayed download link. The server streams the PDF; it does not create a browser-side copy in memory.

Print images are prepared in bounded parallel batches, then written into an atomic PDF file without reducing the original resolution. The complete file is reused when the selected projects and all source image bytes are unchanged. The cache uses actual content hashes, so replacing an image with another under the same name invalidates the order. The first export with a new rendering version is regenerated.

`PROXYFORGE_PDF_WORKERS` controls image preparation (default 4, range 1–8). Set it in the Compose environment or `.env` file before recreating the web container. Use fewer workers on low-memory Docker installations; with ample RAM, try 6 or 8. This does not change PDF resolution, crop marks, bleed or duplex alignment. Follow generation progress with `docker compose logs -f web`.

## Edit a deck's token list

Open **Fichas → Editar lista y combinar fichas** in an existing deck. The editor starts with the active token reserves (including any back-only types). Delete unwanted lines, paste new names, or specify quantities, one per line. A missing quantity defaults to one. **Quitar de la lista** on a token card opens the editor with that token removed. Save to rebuild the token section only; an empty list removes all tokens.

For example:

```text
3 Food
2 Treasure
1 custom: Rat 1/1 — can't block
1 custom: Rat 1/1 — no abilities
```

Use exact `Name (set) collector` references to distinguish official variants. A bare name can reuse an existing unique bank reference; ambiguous names are rejected with available choices. For own artwork, use distinct `custom:` names, then upload through the missing-face controls. These names do not trigger external image searches. Cached images are reused, removed images remain in the bank, and only missing official images are downloaded. The requested quantities are guaranteed on the fronts; the next distinct requested token appears on the reverse (one type alone repeats on both sides). Official double-faced tokens retain their own reverse. Missing images block export until supplied. The operation never changes normal deck cards or deletes images.

## Automatic token quantities

The automatic reserve is intentionally small: 1–2 generator copies → 1 token, 3–4 → 3, 5–7 → 4, and 8 or more → 5. Repeated triggers, variable amounts and doublers do not multiply this stock. Equivalent token printings share a reserve; emblems and reference aids default to one. Quantities remain manually editable. In an existing deck's Fichas tab, **Reducir fichas a cantidades recomendadas** reduces matching references only, preserving art, backs and exclusions; unmatched tokens are not changed. Custom token projects are unaffected.

## Preferred art style

New ordinary cards default to Silvan-style full-art proxies instead of the imported edition. The importer verifies physical faces first and then ranks community contributor/source and frame tags ahead of DPI, preferring English/readable metadata and avoiding placeholders. If no matching community frame is available, it considers official English printings and other community artwork. If no alternative is available, it falls back to the original verified card. This is metadata-based, not a visual guarantee; official double-faced pairs and rules-distinct tokens retain their special handling.

In **Elegir arte**, use **Preferir este estilo** on any ordinary-card option to remember its contributor and frame preference for future imports. This does not change the current image. **Usar arte** explicitly replaces the selected image in the shared bank. Existing downloaded artwork is never automatically replaced by imports, changing the preference, or bulk searches. The preference persists in `output/art_style.json`.

For existing cards, **Aplicar estilo preferido al mazo** explicitly replaces matching artwork in the current deck; **Aplicar estilo a toda la colección** applies it across active deck projects. Both require confirmation, deduplicate shared cards, and process batches in parallel. By default the preferred contributor and frame must match; optionally allow other contributors with the same frame. Already-matching artwork, unmatched or failed downloads, official double-faced cards, tokens and manually uploaded images are preserved. Changes propagate to other decks sharing the same named image. Stop takes effect between batches. Make a backup of `input/` and `output/` before replacing artwork if you want to restore the previous versions.

## Cache-first imports

Before requesting artwork, each import checks the canonical image bank for every required face. Existing cards reuse the selected art irrespective of edition, with complete official DFC pairs kept together and rules-distinct token printings kept separate. The import report counts cached references and unique missing face requests. The optional gallery scan during import is limited to references that needed images at preflight. Existing images are never automatically upgraded or downloaded again; select a specific replacement in the art picker. The automatic recovery scan only downloads missing faces. At startup, missing index records can be recovered from known project images; unindexed files without card metadata are not guessed to be single-faced cards.

## Import performance

The local app resolves unique missing faces with up to 12 concurrent I/O workers (set `PROXYFORGE_WORKERS` to 1–32 in your shell or Docker Compose `.env`). Existing named artwork is reused across decks. Scryfall collection metadata is batched in groups of up to 75; MPC metadata uses its existing batch endpoints. Scryfall's request starts are paced at 0.2 s, MPC retains its existing pacing and backoff. Workers use separate HTTP sessions; project and image-bank writes remain sequential.

The artwork gallery scan requests 24 references per batch, fetches galleries concurrently, reuses cached galleries across printings, and downloads candidates only for missing images, while preserving all existing selections and official DFC pairs. Stop takes effect between batches. Console logs report reference counts, unique cache misses, worker count and elapsed time. Real performance depends on network bandwidth, source availability and API throttling; increasing workers does not override rate limits.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

Or:

```bash
docker compose run --build --rm tests
```

The test image installs dependencies at build time, not each execution. The tests use fixtures and fake strategies instead of public APIs. The web tests use Python's HTTP client and a temporary local server, not a browser driver. Run a specific test with `python -m pytest tests/test_web.py -q`.

## Workflow

1. Paste Archidekt/Moxfield URLs, one per line, or an exported text list. Set and collector number preserve the chosen printing where possible.
2. Review the project cards and tokens. Edit quantities, choose other arts, upload a custom image, or add tokens manually.
3. Choose a common proxy back per project. Real double-faced cards keep the verified official two faces of their printing. Ordinary tokens use a paired token reverse. Missing required images prevent export.
4. Select one or more projects in **Pedido conjunto**, then generate and download the PDF.

Token counts are heuristic estimates based on Scryfall related parts and the card rules, not a game simulation. Review variable copy effects and warnings. Moxfield may reject automated access; pasted text remains an alternative. The artwork picker uses remote preview URLs and some sources may throttle thumbnails.

## Artwork editor

- The browser follows the system light/dark preference automatically.
- New imports search artwork variants by default; the import checkbox can disable this or turn off automatic highest-DPI selection. The latter may choose another printing of an ordinary card.
- **Buscar todos desde cero** refreshes the current project's MPC Autofill and Scryfall catalogs without discarding existing images or manual selections. **Aplicar mayor DPI** upgrades ordinary cards where a downloaded image actually improves their measured resolution. Official double-faced pairs and tokens are not automatically switched to a potentially incompatible printing; choose their artwork explicitly.
- **Faltantes** lists entries with missing required faces. Each face can be searched or supplied directly as PNG/JPEG/WebP. For physical double-faced cards, manual uploads require confirmation that the selected face belongs to the official printing. Choosing another official DFC printing changes both faces together.
- Manual single-faced artwork changes are shared across projects with the same original card name, set and collector number (including paired token faces). Manual selections are not overwritten by automatic DPI optimization. Different original printings and genuine double-faced cards remain independent.
- Existing projects are backed up and their shared single-face selections migrated at startup. When conflicting images already exist, the highest locally measured DPI wins on the initial migration; no remote image download is required for this step.

### Recover a card with no matching artwork

Open **Faltantes**, choose **Editar nombre de búsqueda**, and enter the actual card name (for example its English name, or a token name without its set annotation). **Usar nombre sin edición** strips the edition and collector number; **Restaurar original** clears the override. **Guardar y buscar** refreshes the available versions without replacing an already selected image. Select the correct artwork from the results, or upload it manually. **Reintentar faltantes** also uses saved search names.

The original deck reference and quantity are preserved. Successful artwork selections synchronize across projects using the original reference, not the search alias. Paired tokens support independent lookup names; real double-faced cards still require both official faces. Existing projects default to the original name without a migration step.

## Custom token projects

In **Mis proyectos**, select **Proyecto de tokens custom**, give it a name, and upload an image for each token. Choose its quantity and whether the reverse uses the same image, another uploaded token image, or the project's common back. Preview both faces before saving. Change quantities or replace either face later; zero copies excludes an entry from printing. Custom projects are local-only and never search remote art or overwrite ordinary deck artwork selections. Select them alongside decks in **Pedido conjunto**, or print them independently.

## Removing projects

Open a project and choose **Eliminar proyecto**, then confirm. It is removed from the library and combined-order selection. Its JSON is archived under `output/deleted-projects/`; shared artwork, uploaded images and previously generated PDFs remain. Both deck and custom-token projects support removal.

## Storage

```text
input/images/           custom images and card backs
output/projects/       persistent JSON per project
output/images/         shared card-face cache
output/art_catalog.json    cached discovered variants
output/art_selection.json  global single-face artwork selections
output/project-backups-v2/ original project metadata before migration
output/mtg/pedido_*/   generated print orders
```

Images are keyed by artwork identity and face, not project. The same pinned MPC image or exact Scryfall image can be shared by multiple projects, while different artwork/printings and front/back faces remain separate. Counts are stored in projects and are never merged when printing.

On launch, existing per-project image files are copied into the shared cache and project references updated without downloading them again. Old files are retained as a safety backup; conflicting image bytes are kept separately. Back up `input/` and `output/` together. Keep the same data directory when restarting Docker. Moving older projects between host and container environments with different absolute paths may require relocating missing image files or using Retry.

## Print settings

A4, 63 × 88 mm trim, 3 × 3 grid, at least 2 mm bleed per side, 5 mm trim-to-trim gutter (2 + 1 + 2 mm), outer guillotine crop marks, square corners, original image resolution. Soriano recommends around 3 mm separation; 3 mm trim-to-trim would overlap two independent 2 mm bleeds, so this preset uses 5 mm. Export preflight rejects reduced bleed or clipped crop marks. Physical rounding is done by the printer at its default 4 mm diameter, not drawn into the PDF. Transparent corners and small white cutouts against dark borders are repaired conservatively; ambiguous opaque artwork should be reviewed. Odd pages are fronts, even pages are mirrored backs for long-edge duplex. Color profiles are preserved as supported by the image writer; no automatic printer-specific CMYK conversion or PDF/X certification. Confirm requirements with Soriano before ordering.

The previous multi-TCG CLI and core strategy tests remain for compatibility, but the web workflow is exclusively Magic/Soriano. The old Streamlit application and its framework-specific tests have been removed.

## License

MIT. Use for playtest proxies, not for selling counterfeits. Respect the artwork publishers' rights.
