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

## Multi-user deployment (Portainer / Docker Standalone)

The original `docker-compose.yml` continues to run the local, unauthenticated single-user application on loopback. Use **`docker-compose.portainer.yml`** for the authenticated server. It is designed for one container replica, on a private server/VPN behind an HTTPS reverse proxy. Do not expose the built-in Python HTTP server directly to the Internet.

### Local Windows launcher

For local multi-user use on Windows 10/11 with Docker Desktop, double-click **`proxyforge.cmd`** in the repository or run it from PowerShell. It invokes `proxyforge.ps1` with the multi-user Compose file, binds to loopback and allows local HTTP cookies. It uses the repository's existing `input`, `output` and `data` directories.

```powershell
.\proxyforge.cmd
.\proxyforge.cmd AddUser -Username anotheruser
.\proxyforge.cmd Users
.\proxyforge.cmd Restart
.\proxyforge.cmd Reset
.\proxyforge.cmd Update
.\proxyforge.cmd Status
.\proxyforge.cmd Stop
.\proxyforge.cmd RecoverDocker
```

- **Start** (default): starts Docker Desktop if needed, checks engine readiness with a timeout, builds the cached image and opens the login page when the server is ready.
- **AddUser**: creates an account using an interactive password prompt (12 characters minimum). Existing accounts are not reset, and the new account starts with its own empty library and access to the shared art bank. Use `Users` to list accounts.
- **Restart**: recreates the web container; **Reset**: removes the stack containers/network and recreates them, never deleting persistent data or volumes. Neither shuts down unrelated WSL distributions.
- **Update**: fast-forward pulls the current `archidekt-soriano` branch, then builds and starts it; ordinary starts do not pull automatically.
- **RecoverDocker**: explicit, confirmed Docker Desktop/WSL restart for stuck container creation. This affects all Docker Desktop containers and WSL distributions; save unrelated work first. Older Docker Desktop versions may require quitting it manually.
- **Status** and **Stop** inspect or stop the service. Add `-NoBrowser` to suppress automatic browser opening.

On startup the launcher checks for an unmigrated legacy library. If present, it asks which existing or new account should own it, stops the service, backs up the data outside the repository, and runs an offline migration in a maintenance container. To specify that owner, use `.\proxyforge.cmd Start -LegacyOwner yeray`. If a completion marker exists for any user, migration is skipped, including when adding a new user. A partial or unmarked migration with overlapping project IDs stops with an error instead of duplicating or overwriting collections. Preserve the backup; inspect any incomplete migration before retrying. Do not run multiple launchers or maintenance commands concurrently.

The launcher works with Windows PowerShell 5.1 and does not change the system execution policy; the CMD wrapper sets policy only for its child PowerShell process. It is not intended for remote Portainer hosts. The HTTPS defaults of the standalone server stack remain unchanged.

### Deploy

1. On the Docker host, create persistent directories `/opt/proxyforge/input`, `/opt/proxyforge/output` and `/opt/proxyforge/data`. Use a different absolute location by setting `PROXYFORGE_DATA_DIR`.
2. In Portainer, go to **Stacks → Add stack → Git repository**. Use repository `https://github.com/yerayfenes/ProxyForge`, reference `refs/heads/archidekt-soriano`, compose path `docker-compose.portainer.yml`. If private, use your own Git credentials. Deploy on Docker Standalone (not Swarm). This stack builds the local image from the cloned repository; if your Portainer installation cannot build it, build the image from the branch on the Docker host first or deploy using Docker Compose from a checkout.
3. Default binding is `127.0.0.1:8501`. Configure an HTTPS reverse proxy on the host that preserves the public Host header and forwards to this port, or connect a reverse proxy container to the stack network and proxy to service `web:8501`. Set request body limit at least 40 MB and a long read timeout for PDF generation. The app expects the root URL, not a subpath. Cookies are Secure by default. For loopback-only HTTP via an SSH tunnel, explicitly set `PROXYFORGE_SECURE_COOKIE=0`; don't use plaintext credentials on a shared network.
4. Open the running web container's console in Portainer and create accounts (interactive password prompts, no public registration):
   ```sh
   python -m src.accounts add yeray
   python -m src.accounts add anotheruser
   ```
   Running `add` for an existing username resets the password and revokes sessions. To disable an account, run `python -m src.accounts remove anotheruser`. Its files remain; reusing that username restores access to the same library. Usernames are ASCII letters/numbers/underscore/hyphen, passwords at least 12 characters.
5. Sign in through the web UI. Passwords are salted PBKDF2 hashes; random session tokens expire after 12 hours. Accounts are local to ProxyForge, not Portainer accounts. Project, image, order and style routes require authentication. No default password is installed.

### Storage and art choices

- `output/accounts.sqlite3`: account hashes and sessions.
- `output/users/<username>/`: private projects, artwork selections, preferences, upload alias manifests, private custom-only project metadata and generated PDFs.
- `output/shared-art/images/` and `variants.json`: shared immutable artwork variants and private image blobs, stored by full SHA-256 content digest. Different card identities may reference exactly the same bytes. Only registered shared variants are visible to other users. Complete official DFC pairs are kept together; token identities include set/collector. A new version never overwrites an older one. Transient duplicate downloads are removed after the shared record and project are saved.
- Import checks the personal choice and shared bank before contacting remote providers. New users can select a different shared version through **Elegir arte → Artes del banco compartido** without a download.
- Artwork uploaded to normal deck cards or deck tokens is shared with all authenticated users. Custom-token-only projects and common reverses remain private. Shared variants are not automatically deleted, even if a project or account is removed.
- Set a personal style in **Configurar estilo preferido** (frame, contributor, optional tags) or select **Preferir este estilo** from an art option. Apply to one project or **Aplicar estilo a toda la colección**. In server mode only the selected projects belonging to that user are changed. Cached matching versions are preferred; failed or unavailable matches preserve existing artwork. Official pairs, tokens and manually uploaded cards are skipped by the bulk style operation.
- Styles depend on catalog labels/tags/artist metadata, not visual similarity. A saved art choice is not automatically replaced just by opening or importing a project. Heavy mutations are serialized to bound memory and external API pressure; other users can still browse and download their own PDFs.

### Storage efficiency and auditing

In multi-user mode, all accounts now reference the same immutable, content-addressed image files in `output/shared-art/images/`. New files are named by the full SHA-256 digest of their actual encoded bytes. PNG, JPEG and WebP originals keep their encoding and resolution. A distinct artwork version needs its own bytes; identical files do not. Existing named variants remain valid and matching older files are reused when their bytes match.

A user's `output/uploads.json` maps private file names to blobs; private custom-token projects and common backs do not become public bank entries. Uploaded artwork deliberately applied to ordinary deck cards or deck tokens is registered in the public shared bank. All users reuse one preview cache at `output/shared-art/.preview-cache` and one built-in default back. Old per-user image and preview directories are not automatically deleted.

With the server running, inspect storage without changing anything:

```sh
docker compose -f docker-compose.portainer.yml exec web python -m src.storage
```

The report separates shared images, user image files, original legacy images, previews and PDFs. Exact duplicates are measured by SHA-256 and already-linked files are counted once. The figures are logical file bytes, not a filesystem allocation measurement. Run the audit while no import or PDF job is in progress.

For existing multi-user copies, an optional offline compactor preserves every filename and JSON reference by replacing byte-identical copies with filesystem hard links. Back up first and stop the web container:

```sh
docker compose -f docker-compose.portainer.yml stop web
docker compose -f docker-compose.portainer.yml run --rm --no-deps web python -m src.storage --compact
docker compose -f docker-compose.portainer.yml up -d web
```

The compactor only operates on shared and per-user image directories, never on the original local library, backups, PDF orders or preview caches. It skips files that cannot be linked (for example unsupported Windows bind mounts) and reports the errors. Do not manually edit linked image files in place; use the application to upload a new version. Visually identical files with different encoding or metadata are not merged. Legacy files are retained for rollback; after verifying a migration and keeping a separate backup, they can be archived outside the active data directory. Do not remove the entire output directory: it contains the shared bank and private collections.

### Move an existing local library

For an already authenticated Windows installation, copy the complete data directories, including the existing accounts database, without creating accounts or rerunning the legacy migration. For a split TrueNAS image library, follow [the Portainer + TrueNAS migration guide](docs/portainer-truenas.md) and use `docker-compose.truenas.yml`. The legacy migration below is only for a pre-multi-user library.

Stop the old application and back up/copy its complete `input`, `output` and `data` directories into the host data directory, preserving the original folder structure. Do not copy only project JSON: original images and bank records are required. The old Docker paths under `/app/input` and `/app/output` remain valid.

Create the destination account as above. Stop the Portainer web container before migration (the shared JSON bank must not be open in another process). Run a one-off container on the Docker host:

```sh
docker run --rm -it \
  -v /opt/proxyforge/input:/app/input \
  -v /opt/proxyforge/output:/app/output \
  -v /opt/proxyforge/data:/app/data \
  proxyforge-server:local python -m src.accounts migrate yeray
```

Replace the host path or username if needed. This copies existing projects to that account, registers available artwork in the shared bank, preserves private custom-token projects and copies saved style preferences. Original local files are not deleted or overwritten. It does not recreate artwork already deleted by an older version of the app. A successful migration is marked to prevent accidental duplication; existing project IDs are never overwritten. Restart the web container afterward and verify the collections before archiving the old data.

Back up the entire persistent data directory with the server stopped. Do not run multiple server replicas against the same JSON bank. No external security audit or live Portainer deployment is implied by the offline automated tests.

## Preferred art style

New ordinary cards default to any readable frame, with no preferred contributor. Users can choose a frame, artist/contributor and optional metadata keywords in **Configurar estilo preferido**. The importer verifies physical faces first and then ranks community contributor/source and frame tags ahead of DPI, preferring English/readable metadata and avoiding placeholders. If no matching community frame is available, it considers official English printings and other community artwork. If no alternative is available, it falls back to the original verified card. This is metadata-based, not a visual guarantee; official double-faced pairs and rules-distinct tokens retain their special handling.

In **Elegir arte**, use **Preferir este estilo** on any ordinary-card option to remember its contributor and frame preference for future imports. This does not change the current image. **Usar arte** explicitly selects a new version. In local single-user mode it retains the legacy one-selection-per-name behavior. In multi-user mode, **Preferencias de usuario** controls whether an explicit art choice is applied to matching cards across your own decks (default on) or only within the current project. The shared bank retains both versions. Bulk style changes always respect the explicitly selected project scope. Existing downloaded artwork is never automatically replaced by imports, changing the preference, or bulk searches. The preference persists in `output/art_style.json` in local mode, or separately under each user's output directory in multi-user mode.

For existing cards, **Aplicar estilo preferido al mazo** explicitly replaces matching artwork in the current deck; **Aplicar estilo a toda la colección** applies it across active deck projects. Both require confirmation, deduplicate shared cards, and process batches in parallel. By default the preferred contributor and frame must match; optionally allow other contributors with the same frame. Already-matching artwork, unmatched or failed downloads, official double-faced cards, tokens and manually uploaded images are preserved. Changes propagate to other decks sharing the same named image. Stop takes effect between batches. Make a backup of `input/` and `output/` before replacing artwork if you want to restore the previous versions.

## Cache-first imports

Before requesting artwork, each import checks the canonical image bank for every required face. Existing cards reuse the selected art irrespective of edition, with complete official DFC pairs kept together and rules-distinct token printings kept separate. The import report counts cached references and unique missing face requests. After normal resolution, import automatically queries alternatives only for unresolved ordinary cards, trying up to four readable candidates per reference. Already resolved images are never automatically upgraded or downloaded again; open the art picker to browse more versions. Official double-faced pairs, tokens and manually selected images are not replaced with arbitrary alternatives. The import summary reports references still missing required faces. At startup, missing index records can be recovered from known project images; unindexed files without card metadata are not guessed to be single-faced cards.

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

### User preferences

Open **Mis proyectos → Preferencias de usuario** and save changes. Both options default to on for new and existing accounts. Preferences are stored atomically under the authenticated account's output directory in `preferences.json` (or locally under `output/` for the legacy local server).

- Use the same artwork across your projects (multi-user mode only): when enabled, reuse the saved art by card identity on import and synchronize explicit art choices across your own decks. When disabled, select new art according to the import mode and keep manual selections independent. Identical files still deduplicate in the immutable shared bank. Saving the setting does not rewrite existing decks; other users, private custom-token projects and bulk style scopes are unaffected.
- Automatically download generated PDFs (both server modes).

The existing **Importar mazos** controls determine preferred style versus original printing and whether to add tokens (checked by default). Missing-image recovery runs automatically. These are not duplicated in user preferences. The legacy local bank retains its existing shared-name artwork behavior to avoid changing or overwriting saved files.

### Project workspace and reusable custom tokens

**Mi estilo** and **Preferencias** are visible at the top of the main workspace with header shortcuts. The project overview shows counts, the active common back, a full-size preview, and a shortcut to change the back. Token discovery warnings are not displayed during normal project browsing; missing images still appear under Faltantes.

In multi-user mode, open **Fichas → Abrir banco de fichas** in any deck or custom-token project. Existing and newly uploaded custom-token project images are registered in a private reusable bank, including both faces where present. You can explicitly share a token with all authenticated accounts; the token image/name are shared, not the originating project's name, quantities, or private common back. Adding a private token to an ordinary deck requires confirmation because ordinary deck token artwork is shared. The destination project's common back is used for common-back tokens. Files remain content-addressed in the shared image directory, while the private and public indexes are in the corresponding output directories. Local legacy mode retains its original upload flow.

To replace the built-in default back in an existing Windows multi-user installation, stop ProxyForge and replace `output/shared-art/soriano-playtest-back.png` with the desired PNG (keep a backup). The default path is unchanged, so new projects and existing projects using that default receive the new image; individually selected backs are preserved. For a fresh install, place the PNG at that path before starting. Include it in the migration backup.

### Portable collection transfer

In **Mis proyectos**, export all active projects in the signed-in account as a ZIP. Default export embeds local uploads, custom tokens, common backs, unpinned images and manually supplied official pairs. Downloadable pinned images are restored from the exact server bank variant or existing provider. Choose **Incluir también todas las imágenes descargadas** for a larger, offline-capable copy. The archive includes style/preferences but excludes account credentials, sessions and PDF files. Import the ZIP while signed into the destination multi-user account; projects with existing or archived IDs are skipped, and unavailable remote art is reported as missing. No other user's projects are modified. ZIP size limit: 2 GiB compressed, 4 GiB expanded. Existing private token variants are imported privately.

The TrueNAS compose requires both `PROXYFORGE_NAS_IMAGES_DIR` and `PROXYFORGE_NAS_WORK_DIR`, each initialized with its `.proxyforge-nas` marker. New PDFs, previews, transient downloads and portable ZIP staging are written to the NAS work directory. Existing PDFs may be copied offline using the migration guide; old paths remain readable as a fallback. Local metadata and database remain on the host. A full data-directory backup is still needed for exact account/password and archived project preservation.

### Import deck lists and custom tokens directly

Paste a card list or upload one or more TXT files (one project per file) in **Importar mazos**. Common ManaBox, Archidekt, Moxfield, MTGA and MTGO text syntax is normalized, including quantities with `x`, set/collector references, headings, tags and exporter metadata. Bare names default to one copy. Commander/companion entries are included; maybeboard is excluded, and sideboard from text is optional (off by default). Explicit token sections are retained in the token tab and take priority over matching automatic token suggestions. URL imports retain their existing behavior. The strict CLI parser is unchanged.

New custom-only projects are no longer created from the UI. Open a deck and choose **Fichas → Subir ficha personalizada** or **Abrir banco de fichas**. New deck uploads are shared according to the existing shared-bank policy and can be reused without uploading again. Existing custom-only projects and private bank records remain available for backwards compatibility.
