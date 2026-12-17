<div align="center">

# 🃏 ProxyForge

**Stop paying $5 for a piece of cardboard. Print your own deck.**

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)
[![License](https://img.shields.io/badge/license-MIT-green)](#license)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)](#contributing)

</div>

---

> **⚠️ Disclaimer:** TCGs are stupidly expensive, and this project was born out of poverty, not spite toward publishers. Use it for playtest proxies, not for selling counterfeits. **Don't judge me.** 🥲

A containerized Python application that parses standard **Trading Card Game**
decklists, fetches high-resolution card images using a **Strategy Pattern**,
de-duplicates the collection, and emits assets into a dedicated deck subfolder
alongside a print-ready PDF configured to exact physical card dimensions
(**63 x 88 mm**) with gutter, bleed and crop marks.

---

## 📚 Table of Contents

- [Features](#-features)
- [Input Format](#-input-format)
- [Usage](#-usage)
- [Web UI (preview)](#-web-ui-preview)
- [CLI Arguments](#-cli-arguments)
- [Output](#-output)
- [LorcanaJSON Database](#-lorcanajson-database-lorcana)
- [PkmnCards Naming](#-pkmncards-naming-pokémon)
- [Villainous Homebrew Wiki](#-villainous-homebrew-wiki-villainous)
- [Local Images](#-local-images-local)
- [Print Dimensions](#-print-dimensions)
- [Running Tests](#-running-tests)
- [Contributing](#-contributing)
- [License](#-license)

---

## ✨ Features

| | |
|---|---|
| 📝 **Standard parsing** | Reads decklists in `<quantity> <full card name>` format with optional `[art]` and foil markers |
| 🔌 **Strategy Pattern** | Extensible architecture to support multiple TCGs |
| 🃏 **Lorcana** | Queries the **LorcanaJSON** API on every run, and falls back to scraping `lorcana.gg`; `[art]` decklist markers select the card art (default: most premium available) |
| ⚡ **Pokémon** | Scrapes [`pkmncards.com`](https://pkmncards.com) search to pick the right printing among many reprints |
| 🔮 **Magic: The Gathering** | Uses the [MPC Autofill](https://mpcfill.com) full-resolution community scan of exactly the decklist printing (`(SET) number` → `Name [SET] {number}`) or the `[mpc:<id>]` image picked in the web UI; otherwise queries the [Scryfall API](https://scryfall.com/docs/api) live (exact + fuzzy name lookup, collector-number lookup, variant/base art search, high-res `png` imagery) with a search fallback and a final [Moxfield](https://moxfield.com) fallback |
| 😈 **Disney Villainous (homebrew)** | One line per villain (`1 Dr. Doofenshmirtz`) downloads its whole box from the [homebrew fandom wiki](https://disney-villainous-homebrew.fandom.com): Villain / Fate decks with their backs and copies, realm, guide and extra images, the non-card ones as full-page PDFs |
| 💾 **Local** | Resolves cards from your own image files on disk; the card name is the local file name |
| ♻️ **De-duplication** | Each unique card is downloaded only once, regardless of `quantity` |
| 📁 **Auto-organization** | Output subfolder named after the deck file |
| 👀 **Web preview** | Streamlit UI to review, fix and re-fetch card images before building the PDFs |
| 🖨️ **Print-ready PDF** | Multi-page vector A4 grid that embeds every card at its **original resolution** (no resampling, no lossy re-encoding) with gutter, bleed and crop marks around every 63 x 88 mm card slot |

---

## 📋 Input Format

Each non-empty line of the deck file must follow:

```text
<quantity> <full card name> [art] [*F*] [/ <back card name> [art] [*F*]]
```

Append `/ <back card name>` on the same line to make a double-sided card.
The quantity applies to both faces (the back takes no quantity of its own)
and each side strips its own trailing `[art]` / `*F*` markers independently:

```text
2 Delver of Secrets / Insectile Aberration
2 Hades - King of Olympus [enchanted] / Hades - Lord of the Dead [base]
1 Lightning Bolt [m21] *F* / Mountain [fullart]
4 Knight
```

Lines without `/` stay single-sided — except MTG double-faced cards
(transform, modal DFC...), whose back face is downloaded automatically, so
`2 Jennifer Walters` alone prints both faces without naming the back.
A `-` back (`1 Delver of Secrets [mpc:...] / -`) prints the front only and
skips that automatic back — useful for MPC images that already show both
faces on one side. In the web UI, **📄 Solo anverso** (front/back tabs) and
**🔁 Pasar a Front / Back** (on those cards in the single-sided tabs) move a
card between both and update the decklist.

> 💡 `|` still works as a legacy alias for `/`. A double slash (`//`,
> e.g. MTG split cards like `Fire // Ice`) is never a separator.

**Example** (`input/my_awesome_deck.txt`):

```text
4 Daisy Duck - Donald's Date
2 Emerald Chromicon
2 Hades - King of Olympus [enchanted]
4 Lilo - Escape Artist
4 Tramp - Enterprising Dog
4 Tramp - Street-Smart Dog
4 Lady - Decisive Dog
4 Bobby Zimuruski - Spray Cheese Kid
2 Under the Sea
2 A Whole New World [base]
4 Mowgli - Man Cub
4 Grandmother Willow - Ancient Advisor
4 Mulan - Resourceful Recruit
2 Pluto - Friendly Pooch
4 Lilo - Snow Artist
4 Pudge - Controls the Weather
4 Stitch - Naughty Experiment
2 Lilo - Rock Star
4 Stitch - Rock Star
```

> 💡 The deck file's base name (without extension) automatically becomes the
> output subfolder name.
> E.g. `my_awesome_deck.txt` → `output/my_awesome_deck/`

**Optional per-card markers** (may appear in either order at the end of the line):

- `[art]` — requests a specific art variant for that card (Lorcana and MTG;
  see [Art Selection](#-art-selection-lorcana--mtg)): Lorcana accepts `best`,
  `enchanted`, `iconic`, `epic`, `special` or `base`; MTG accepts a set code
  (`[m21]`), a set + collector number (`[2x2:117]`), a variant (`[fullart]`,
  `[borderless]`, `[showcase]`, `[extended]`, `[retro]`, `[promo]`,
  `[base]`/`[best]`) or a set (+collector) + variant combo
  (`[m21 borderless]`, `[2x2:117 showcase]`). Cards without the marker use
  the strategy default (Lorcana: most premium art available; MTG: Scryfall's
  default printing), and only recognized art expressions are stripped, so
  bracketed text belonging to a card name is left untouched.
- `[file:<file name>]` — prints your own image instead of the source's art,
  for any game and on either face (`1 Lightning Bolt [file:my_bolt.png] /
  Mountain`). The file is read from the local images directory
  (`--local-dir`, default `input/images`). The web UI writes this marker
  when you upload an image or paste its URL.
- `*F*` / `*G*` — foil/premium marker (see [Output](#-output)).

### 🎲 Mixing games in one deck

A line with just `[mtg]`, `[lorcana]`, `[pokemon]`, `[villainous]` or `[local]` switches the
game for the lines below it. Lines before any section use `--tcg` (or the
game chosen in the web UI). Every card goes into the same PDFs, so you can
fill whole sheets with cards from several games:

```text
1 Lightning Bolt
[lorcana]
1 Hades - King of Olympus [enchanted]
[local]
3 my_token.png
```

The saved decklist (`output/<tcg>/<deck>/<deck>.txt`) only writes these
sections when the deck contains cards from a game other than the deck's own.

**MTG example** (`input/mtg/sneaky.txt` with art picks):

```text
4 Lightning Bolt [m21]
2 Counterspell [mh2] *F*
4 Llanowar Elves [dmu:169]
2 Sol Ring [borderless]
4 Ragavan, Nimble Pilferer [mh2 showcase]
```

---

## 🚀 Usage

### Option A — Docker Compose *(recommended)*

```bash
docker compose run --rm tcg-downloader
```

This runs the default command bundled in `docker-compose.yml`, which processes
`input/my_awesome_deck.txt` with the `lorcana` strategy.

To process a different deck, override the command:

```bash
docker compose run --rm tcg-downloader \
  src/main.py --input ./input/mtg/tmnt.txt --tcg mtg
```

### Option B — Local Python

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python src/main.py --input input/my_awesome_deck.txt --output output --tcg lorcana
```

---

## 👀 Web UI (preview)

A [Streamlit](https://streamlit.io) interface to check every card image
before printing:

1. Pick the game in the sidebar, then upload a `.txt` decklist or paste it.
2. **🔍 Buscar imágenes** downloads the images and shows the preview split
   into one tab per generated PDF: *Normales* (`<deck>.pdf`), *Foil*
   (`foil_<deck>.pdf`), *Front / Back* (`front_/back_<deck>.pdf`) and
   *Foil Front / Back*, plus a tab with the cards that were not found.
3. In the *Front / Back* tabs each front sits on top of its back with the
   same pair number; hovering brings the back forward.
4. **🎨 Arte** (MTG and Lorcana) opens an art picker with a preview of every
   available art — for MTG every MPC Autofill image first (source, DPI and
   file size in the label, highest DPI first) and then every Scryfall
   printing (~300 DPI, saved as `[set:collector]`), filterable by
   source, DPI, set or variant; Enchanted / Iconic / Epic / Special / base for Lorcana.
   The filter matches every word you type against source, DPI, set, name and
   hidden keywords (MPC tags such as *Full-Art*, Scryfall artist), e.g.
   `tmt` narrows 2,750 Island arts to the TMNT ones. The scrollable grid
   draws 48 arts at a time and **⬇️ Mostrar más** adds the next 48, so
   cards with thousands of arts (basic lands) stay responsive; each preview
   appears as soon as it arrives. The server downloads them (24 in
   parallel, with retries) because Google Drive throttles browsers that
   request hundreds of MPC thumbnails at once, and caches them in memory
   and in `data/thumbnails` (`PROXYFORGE_CACHE_DIR`), so reopening a card
   is instant even after a restart. Only
   the chosen art is downloaded. The picker also has **📤 Usar una imagen
   propia**, available for every game: upload an image or paste a URL for
   the front or the back. The image is saved, unchanged, in the local images
   folder and written to the decklist as `[file:…]`. **✏️ Editar** changes
   name, copies, foil or game, or removes the card.
   **➕ Añadir cartas** appends cards to the deck being previewed, either
   decklist lines of any game or a card made from your own image. **✨ Pasar a foil / 🃏 Pasar a normales** moves a
   card between the regular and foil PDFs in one click (or a whole tab at
   once with *Pasar todas a …*).
5. **🖨️ Generar PDFs** renders the same PDFs as the CLI. Each tab then offers
   its own PDF(s) for download, and **📦 Descargar todos** bundles them in a
   `.zip` (they are also saved under `output/<tcg>/<deck>/`).
6. **📝 Decklist · original ↔ con tus cambios** shows the decklist you
   loaded on the left and, on the right, the live decklist with every change
   (art markers, foil, copies, edits) in the input format, with a count of
   changed lines and a copy button on each side. The right side is saved to
   `output/<tcg>/<deck>/<deck>.txt` as soon as it changes (and included in
   the `.zip`), so the same deck can be rebuilt later from the web UI or the
   CLI.

```bash
# Docker Compose → http://localhost:8501
docker compose up web

# Local Python
pip install -r requirements-web.txt
streamlit run src/app.py
```

By default the PDF keeps the original image quality; the sidebar can
resample the cards to 800 / 600 / 300 DPI for lighter files (300 DPI for
quick test prints). Set `PROXYFORGE_OUTPUT_DIR` to change the default output folder.

---

## 🗂️ Saved projects and combined orders

The dedicated Magic/Soriano interface accepts multiple Archidekt or Moxfield links, one per line. Each successfully imported deck becomes an independent local project. Import failures are reported per deck; successful imports are kept.

- **Mis proyectos → Abrir mazo:** switch between saved decks without re-importing or downloading their artwork. Names, pinned art, token quantities/exclusions, source URL and per-deck common reverse are saved automatically. Identical deck names are safe because each project has a unique ID.
- **Pedido conjunto → Mazos a incluir:** choose any saved projects, including a single one. Newly imported projects are added to the selection. The exporter places all selected decks and their tokens into one continuous 3 × 3 duplex grid; it does not deduplicate physical copies across decks. Each deck keeps its chosen common reverse, and actual double-faced cards and paired tokens retain their own reverses. Edits invalidate previous exports.
- Project metadata is stored as JSON under `output/projects/`; downloaded artwork is cached under `output/mtg/<project-id>/images/` and custom backs under `input/images/`. These are mounted Docker directories and survive container restarts. Back up both `output/` and `input/` to move projects to another machine. Missing image files are reported and can be retried.
- The Soriano resolver checks Scryfall physical card metadata even when an MPC image is available. Transform/modal/reversible cards and true double-faced tokens use the two official faces of the same selected printing, not a generic reverse. It refuses to print if metadata or either required face cannot be verified/downloaded. Split/adventure cards with only one printed face are not treated as double-faced. Genuine DFCs use official Scryfall scans instead of arbitrary high-DPI MPC backs; their art picker is disabled in this dedicated interface to preserve the pair.

---

## 🃏 Magic · Soriano (default web interface)

This fork's default Docker web UI is dedicated to Magic playtest proxies and Imprenta Soriano. Run:

```bash
docker compose up --build web
# or locally:
streamlit run src/soriano_app.py
```

Open http://localhost:8501, paste one or more public **Archidekt or Moxfield** deck links (or a text list), and click **Importar y guardar proyectos**. The selected set and collector number are preserved. Moxfield uses its public v3/v2 API, which can reject automated access; text export remains available.

- **Mazo:** check original-printing MPC Autofill matches, with Scryfall fallback; change individual artwork if necessary.
- **Fichas:** automatically find related token printings using Scryfall, plus common named-token fallbacks. Recommend quantities based on number of producers, copies, repeated triggers, variable amounts and token doublers. The initial reserve is capped at 30 per token type; change quantities (0 excludes), or add missing tokens manually. Real two-faced tokens preserve both official faces; other tokens receive an alternate token reverse, or the same token when no alternative exists. The front-side reserve is not reduced by pairing. These are estimates, not a game simulation; token creation can be unlimited, and unusual copy effects and incomplete related-card metadata need manual review.
- **Reverso:** choose the built-in PLAYTEST PROXY back, upload a custom image or select a saved one. Real double-faced cards keep their own reverse.
- **PDF:** fixed A4 layout, 63 × 88 mm trim, 2 mm bleed, 5 mm gutter and consistent crop marks; 9 cards per sheet, odd fronts and mirrored even backs. Transparent rounded corners are extended to the nearby edge; small white cutouts against dark borders are also repaired conservatively. Ambiguous baked-in corners may need manual art replacement. Original source resolution is retained. The app does not apply a digital rounding mask. Soriano performs physical rounding (default diameter 4 mm). Color is retained in its source space: confirm CMYK/profile requirements with the printer before ordering.

The dedicated interface imports all cards onto one normal finish, including the tokens. No foil split or mixed-game controls. The original generic interface and CLI remain available for compatibility via `streamlit run src/app.py`.

---

## 🖨️ Archidekt + Imprenta Soriano

1. Open a public deck in Archidekt and select the specific printings you want.
2. In the ProxyForge web UI, paste the deck URL (or numeric ID) into **URL o ID de Archidekt** and click **Buscar imágenes**. No TXT export is needed. The importer keeps the card quantities, set codes and collector numbers, including commanders, and excludes sideboard/maybeboard and other non-deck categories.
3. Review the images: existing MTG exact-printing MPC Autofill matching picks the highest-DPI named match, with Scryfall fallback. A matching MPC filename is not a guarantee of official art, so review the previews.
4. Select **Formato de impresión → Soriano**, leave resolution at **Original**, and enable **Reverso común**. Upload your own proxy back image or choose an image previously saved in the local images directory. Cards with their own reverse keep it.
5. Click **Generar PDFs** and download `soriano_<deck>.pdf`. If foil markers are retained, foil cards get a separate duplex PDF. Foil markers are ignored by default on Archidekt imports so everything can use the same stock.

The Soriano preset uses A4, a 3 × 3 grid, 63 × 88 mm trim, 2 mm bleed, a 5 mm gutter (1 mm clear between opposing bleeds), fixed crop marks, odd front pages and even mirrored back pages for long-edge duplex printing. It refuses to generate an incomplete deck if a required image is missing. A partial last sheet keeps its empty slots. It does not convert the original image colors to CMYK or certify PDF/X compliance; confirm color requirements and duplex orientation with the printer before ordering.

The standard export mode remains unchanged. Soriano's [self-imposed card PDF instructions](https://imprentasoriano.com/producto/baraja-de-cartas) specify at least 2 mm bleed and crop marks; the wider gutter avoids overlapping bleed.

CLI example:

```bash
python src/main.py --archidekt https://archidekt.com/decks/29377381/manaburn \
  --tcg mtg --soriano --card-back input/images/proxy-back.png --output output
```

Add `--preserve-foil` if you want to split foil cards into their own PDF.

---

## ⚙️ CLI Arguments

| Flag | Short | Default | Description |
| --- | --- | --- | --- |
| `--input` | `-i` | _required_ | Path to the standard `.txt` deck file. |
| `--output` | `-o` | `/app/output` | Base output directory. |
| `--tcg` | `-t` | _required_ | TCG strategy to apply (`lorcana`, `pokemon`, `mtg`, `villainous`, `local`). Lines under a `[game]` section use that game instead ([mixing games](#-mixing-games-in-one-deck)). |
| `--local-dir` | | `input/images` | Directory with local card images (`local` cards and `[file:…]` images of any game). Card names in the decklist must match the local file names. |
| `--mpc-url` | | `https://mpcfill.com` | MPC Autofill backend URL (MTG `[mpc:<id>]` images and art picker). |
| `--dpi` | | original | Resample every card to this DPI (e.g. `800`, `300` for drafts, high-quality JPEG). By default the PDF embeds the downloaded images as-is: JPEGs byte for byte, PNGs losslessly. |
| `--foil-lighten` | | off | Lighten the images of the foil PDFs so the foil shows through ([foil lightening](#-lightening-foil-prints)). |
| `--foil-exposure` / `--foil-shadows` / `--foil-opacity` | | `15` / `10` / `93` | Tune the foil lightening, in % (any of them turns it on). |
| `--verbose` | `-v` | off | Enable verbose logging. |

---

## 📦 Output

For a deck file named `my_awesome_deck.txt`, the application produces:

```text
output/my_awesome_deck/
├── images/                              # uniquely downloaded card images
├── my_awesome_deck.pdf                  # single-sided regular cards
├── foil_my_awesome_deck.pdf             # single-sided foil entries (when present)
├── front_my_awesome_deck.pdf            # double-sided fronts (when any "/" present)
├── back_my_awesome_deck.pdf             # double-sided backs
├── foil_front_my_awesome_deck.pdf       # double-sided foil fronts (when present)
└── foil_back_my_awesome_deck.pdf        # double-sided foil backs
```

Decklist entries marked as foil/premium with a trailing `*F*` (Manabox) or
`*G*` (MTGO) are rendered into their own `foil_<deck>.pdf` so they can
be printed on separate (e.g. holographic) paper stock; the marker is
stripped from the card name before fetching. Decks without foil entries
only produce the regular PDF.

### ✨ Lightening foil prints

Ink printed on foil / holographic stock looks darker than on screen and
dark areas hide the foil. `--foil-lighten` (web: **✨ Aclarar foils** in the
sidebar) "burns" the images of every foil PDF on purpose — on screen they
look slightly washed out so they print right on foil. Regular PDFs are
never touched. Three steps, applied in order:

1. **Exposure / brightness** (`--foil-exposure`, default +15 %; 10–20 % recommended).
2. **Shadow lift** like Levels / Curves (`--foil-shadows`, default 10 %:
   black becomes a 10 % grey, fading out towards the midtones) so dark
   greys and browns don't turn into solid black.
3. **Opacity** over white (`--foil-opacity`, default 93 %; 90–95 % recommended).

Adjusted images are re-encoded losslessly (PNG), or as JPEG with `--dpi`.

```bash
python src/main.py -i input/mtg/deck.txt -t mtg --foil-lighten --foil-exposure 20
```

Double-sided entries (`/ Back Name`) are separated into their own pair of
PDFs — `front_<deck>.pdf` (fronts, deck order) plus
`back_<deck>.pdf` (backs, deck order) — so they print on their
own, apart from the single-sided cards. Both share the same page count
(page *N* of the back belongs behind page *N* of the front) with no blank
pages, and the back grid coincides exactly with the front grid — same
63 x 88 mm slots, same gutter, same margins, same upright orientation —
with columns mirrored, so each back lands exactly behind its front.
Grouping always follows the front-face foil flag: regular doubles pair
`front_<deck>` ↔ `back_<deck>`, foil doubles pair
`foil_front_<deck>` ↔ `foil_back_<deck>`.

The PDFs arrange cards into a multi-page grid on A4 paper. Each card slot is
exactly **63 x 88 mm**, separated by a 3 mm gutter with a fixed 1 mm
mirrored-edge bleed into it (a mirrored copy of each card's outer edge, so
cuts wandering up to ~1 mm still hit artwork instead of white paper while a
perfect cut still yields exactly 63 x 88 mm), plus crop marks in the outer
margins for clean physical trimming after printing.

### 🖨️ Printing single-sided cards

Print `<deck>.pdf` single-sided at **100 % / actual size** (no
fit-to-page), and separately `foil_<deck>.pdf` on holographic stock.

### 🖨️ Printing double-sided cards

1. Print `front_<deck>.pdf` single-sided at **100 % / actual size**.
2. Flip the whole stack **like a book (long edge, top stays on top)** and
   reinsert it.
3. Print `back_<deck>.pdf` single-sided at 100 % on the reverse.
   Both files have the same pages in the same upright orientation: page *N*
   of the back lands behind page *N* of the front. Do the same pairing for
   the `foil_front_<deck>.pdf` / `foil_back_<deck>.pdf` files on holographic stock.

---

### 🎨 Art Selection (`[art]` decklist marker, Lorcana + MTG)

Most Lorcana cards exist in several art variants that share the same name:
the standard printing plus alternate-art premium versions (Enchanted, Iconic,
Epic, and Special/promo). LorcanaJSON lists each variant as its own entry,
ranked here from most to least premium:

```text
Enchanted > Iconic > Epic > Special (promo) > Legendary > Super Rare > Rare > Uncommon > Common
```

A trailing `[art]` marker on a decklist line requests a specific variant for
that card. **Lorcana cards without a marker always download the most premium art
available** (usually Enchanted — the most expensive and typically the
prettiest):

```text
4 Hades - King of Olympus [enchanted]   <- always the Enchanted art
2 A Whole New World [base]              <- always the standard art
4 Lilo - Escape Artist                  <- best available art (default)
```

| Value | Behaviour (Lorcana) |
| --- | --- |
| *(no marker)* — default | Picks the most premium art available for the card. |
| `best` | Same as no marker. |
| `enchanted` / `iconic` / `epic` / `special` | Requests that specific art; if the card has no such version, falls back to the default and logs it. |
| `base` | Picks the standard (non-premium) printing. |

MTG cards work the same way: a trailing `[art]` marker picks the printing.
The marker may be a set code, a set + collector number, a frame variant, or
a set (+collector) + variant combo (the `[art]` set always wins over a
`(SET)` annotation in the card name):

```text
4 Lightning Bolt [m21]                 <- that set's default printing
4 Lightning Bolt [2x2:117]             <- exact printing (collector endpoint)
2 Sol Ring [borderless]                <- newest borderless printing
4 Ragavan, Nimble Pilferer [mh2 showcase]  <- showcase within MH2
2 Counterspell [base]                  <- newest standard printing
4 Llanowar Elves                       <- Scryfall default (no marker / [best])
```

| Value | Behaviour (MTG) |
| --- | --- |
| *(no marker)* / `best` — default | Scryfall's default printing (`/cards/named`). |
| `<set>` (e.g. `m21`, `2x2`) | That set's default printing (`/cards/named?set=...`). |
| `<set>:<collector>` (e.g. `2x2:117`, `2x2-117`, `pltr 253s`) | Exact printing (`/cards/<set>/<collector>`). |
| `fullart` / `borderless` / `showcase` / `extended` / `retro` / `promo` | Newest printing matching that treatment (`/cards/search` `unique:prints`, filtered by `full_art` / `border_color` / `frame_effects` / `frame` / `promo`). Falls back to default with a log when nothing matches. |
| `base` (`normal` / `standard` aliases) | Newest standard printing (no promo, no full-art/borderless/showcase/extended). |
| `<set> <variant>` / `<set>:<collector> <variant>` (e.g. `m21 borderless`, `2x2:117 showcase`) | Variant filtered within that set/printing. |

> ⚠️ Lorcana-only markers (`[enchanted]`, `[iconic]`, `[epic]`, `[special]`)
> are ignored with a warning when used with `--tcg mtg` (and vice versa:
> MTG set/variant markers are ignored with a warning under `--tcg lorcana`).
> Pokémon and Local ignore `[art]` markers entirely with a warning.

---

## 🔮 MTG Lookup (Magic: The Gathering)

The MTG strategy prefers **[MPC Autofill](https://mpcfill.com)**
community print-ready scans (often 1200 DPI) **of exactly the printing the
decklist asks for**, and otherwise resolves cards live through the
**Scryfall API** (`https://api.scryfall.com`) — nothing is cached on disk:

1. `[mpc:<identifier>]` — that exact MPC image (chosen in the web art picker,
   which lists every MPC image of the card with its source, DPI and size, or
   pinned by a previous run).
2. **Same printing on MPC** — when the line names a set, via the `(SET) number`
   annotation or a `[set:number]` / `[set]` marker, MPC is searched for an
   image of the same card named `Card Name [SET] {number}`. That is the naming
   convention of sources such as PsilosX, WarpDandy or Polymath; notes like
   `(Normal)` or the artist are ignored. Set **and** number must match (a
   line without a number only needs the set). The highest-DPI match is used
   and pinned as `[mpc:<identifier>]` in the saved decklist, so later runs
   get the same image.
3. Everything else — no set on the line, no exact match on MPC, or
   `[scryfall:<art>]` (forces the official image even when MPC has that
   printing) — goes to Scryfall.

> ```text
> 1 Arid Mesa (SPG) 109            <- MPC 'Arid Mesa [SPG] {109}' (1200 DPI), saved as [mpc:…]
> 1 Forest (TMT) 314               <- Scryfall (MPC has TMT Forests, but not #314)
> 1 Ororo Borealis (SLD) 1746      <- Scryfall
> 1 Demonic Tutor [mpc:1tJPmf…]    <- MPC, that exact image
> 1 Arid Mesa (SPG) 109 [scryfall:spg:109]   <- Scryfall, official image
> ```
>
> Tokens are a separate card type on MPC, so every name is searched both as
> a card and as a token (one request). Token lines use Scryfall's token set
> codes (`Eldrazi Spawn (tmh3)`, `Squirrel (tblb) 23`), which match MPC token
> scans named `Eldrazi Spawn [TMH3]{38}` or `Squirrel [TBLB 23]`. Names are
> compared ignoring punctuation and a trailing "token" word
> (`Chatterfang Squirrel General`, `Bird token [old]`).
>
> In the author's 112-card Commander deck 41 lines had their exact printing
> on MPC. An MPC image that was removed falls back to Scryfall. The
> automatic back of an MPC double-faced front comes from MPC too
> (`GET /2/DFCPairs/`, same printing when available, otherwise the highest
> DPI) and is written into the saved decklist as `/ Back [mpc:<identifier>]`.
>
> mpcfill.com sits behind Cloudflare, which answers bursts (~10 calls in a
> few seconds) with HTTP 429. Before downloading, the strategy looks the
> whole deck up in batches (one `editorSearch` call per 100 names,
> `/2/cards/` 1000 images at a time — ~40 s for a 100-card deck), spaces MPC
> calls 1.5 s apart, waits for `Retry-After` on a 429 and never caches a
> failed lookup. Each downloaded card is logged with its source and quality
> (`Card 'X' -> MPC Autofill 'X [SET] {n}' (1200 DPI · 9.4 MB · PsilosX)` or
> `-> Scryfall (png, ~300 DPI)`), and the web UI shows the print DPI of
> every card (⚠️ below 600 DPI).

Lines that end up on Scryfall follow its chain:

1. `GET /cards/<set>/<collector>` — exact printing when the decklist pins
   one (`Lightning Bolt (2x2) 117`) or the `[art]` marker does (`[2x2:117]`).
2. `GET /cards/search` with `unique:prints` — variant / base art selection
   (`[borderless]`, `[showcase]`, `[fullart]`, `[extended]`, `[retro]`,
   `[promo]`, `[base]`), optionally narrowed to a set (`[m21 borderless]`,
   `[2x2:117 showcase]`). Prints are filtered client-side by Scryfall card
   fields and the newest match wins; with no match the default art is used.
3. `GET /cards/named` — exact match first, fuzzy match second, so typos and
   accent variations still resolve. Decklist annotations and `[art]` sets are
   understood and forwarded: set code, collector number and foil/premium markers
   (`Lightning Bolt (2x2) 117`, `Barad-dûr (PLTR) 253s *F*`,
   `Lightning Bolt [m21]` → `exact=Lightning Bolt` + `set=m21`; the `[art]`
   set wins over a `(SET)` annotation).
4. `GET /cards/search` — last-resort search for names the named lookup
   cannot resolve.
5. [Moxfield](https://moxfield.com) — final fallback when Scryfall cannot
   resolve the card at all. The card is looked up via Moxfield's search API
   (the JSON backend of `moxfield.com/cards/search`) and the image is taken
   from their assets CDN (`assets.moxfield.net/cards/card-<id>-normal.jpg`),
   the same URL served by the "Download Image" button on
   `moxfield.com/cards/<id>-<name>` pages.

MPC images are downloaded at full resolution (the chosen image's Google
Drive `downloadLink`, often 1200 DPI scans that the PDF embeds untouched).
Scryfall images use its image CDN in the highest-quality
`png` version (744 x 1040, transparent rounded corners); the remaining
versions (`large`, `normal`, `border_crop`, `small`) act as fallbacks.
Double-faced cards (transform, modal DFC...) resolve both faces from a
single decklist line: the front face (`card_faces[0].image_uris`) prints in
`front_<deck>.pdf` and the back face (`card_faces[1].image_uris`) in
`back_<deck>.pdf` — no `/ Back` needed (an explicit `/ Back` still wins).
E.g. `2 Jennifer Walters` yields both `Jennifer Walters` and
`The Sensational She-Hulk`. Split / flip / adventure cards expose a single
image and have no automatic back.

Every card is resolved live on each run. Scryfall's
rate limits are honored: a 500 ms minimum interval between API requests and
`Retry-After` handling on HTTP 429 (see
[Rate Limits](https://scryfall.com/docs/api/rate-limits)).

---

## ⚡ PkmnCards Naming (Pokémon)

The Pokémon strategy fetches images from **[pkmncards.com](https://pkmncards.com)**,
so card names in the decklist should match the ones used on that site.

Pokémon reprints the same character in many different sets (there are dozens
of Pikachus), so the strategy always queries the **site search**
(`https://pkmncards.com/?s=<card name>`) instead of guessing a card URL. Each
search result carries its full title — `Name · Set (CODE) #number`, e.g.
`Pikachu ex · Ascended Heroes (ASC) #276` — and the strategy picks the best
match:

1. Exact title match (punctuation like `·`, `#` or parentheses is ignored).
2. Title starting with the given name (e.g. `Pikachu ex Ascended Heroes`).
3. Otherwise, the **first search hit** is used and a warning is logged.

> ⚠️ To get the exact printing you want, include the set name (and ideally
> the set code and collector number) as written on pkmncards.com:
>
> ```text
> 4 Pikachu ex · Ascended Heroes (ASC) #276
> 4 Boss's Orders · Paldea Evolved (PAL) #172
> ```
>
> A bare `4 Pikachu` will resolve to an arbitrary printing.

---

## 😈 Villainous Homebrew Wiki (Villainous)

The `villainous` strategy reads the
**[Disney Villainous homebrew wiki](https://disney-villainous-homebrew.fandom.com)**
through its MediaWiki API (the HTML pages are behind a Cloudflare check).
Write one line per villain, with the title of its wiki page:

```text
1 Dr. Doofenshmirtz
```

The line is expanded into every image of the page, classified by section:

| Section | Printed as |
| --- | --- |
| Villain deck / Fate deck (and any other `… deck`, e.g. Anomaly) | Cards with the deck's card back (`front_` / `back_<deck>.pdf`); copies from the `N Copies:` markers of the *Card Gallery* |
| Realm (or Domain) | `realm_<deck>.pdf`: one board per landscape A4 page, its back on the next page |
| Villain Guide | `guide_<deck>.pdf`: one page per A4 page |
| Anything else (selector, movers, tokens, special cards…) | Card-shaped portrait images as cards; the rest in `other_<deck>.pdf` |

A quantity greater than 1 multiplies every entry (two copies of the box). The
pinned decklist in `output/villainous/<deck>/<deck>.txt` lists every image
file explicitly, so you can remove or repeat entries and run it again:

```text
[villainous]
4 Trap (Dr Doofenshmirtz).png / DoofVillainBack.png
2 A Platypus.png / DoofFateBack.png
[villainous:realm]
1 Doofenshmirtz Realm Front.png / Doofenshmirtz Realm Back.png
[villainous:guide]
1 Doof Villain Guide-1.png
[villainous:other]
1 Doof selector.png
```

A `[<game>:<sheet>]` section (any game) prints its lines as full pages in
`<sheet>_<deck>.pdf` instead of the card grid.

---

## 💾 Local Images (Local)

The `local` strategy skips every remote source and resolves cards from a
directory on disk (`--local-dir`, default `input/images`). **The card name in
the decklist is the local file name** (extension optional):

```text
4 Mickey_Mouse_-_Steamboat_Pilot
2 Brawl.png
```

```text
input/images/
├── Mickey_Mouse_-_Steamboat_Pilot.png   # matches "Mickey_Mouse_-_Steamboat_Pilot"
└── Brawl.png                            # matches "Brawl" or "Brawl.png"
```

Resolution order:

1. Exact file name match (`.png`, `.jpg`, `.jpeg` and `.webp` supported).
2. Case-insensitive match by file name or stem.

```bash
python src/main.py --input input/my_deck.txt --output output --tcg local \
  --local-dir input/images
```

> 💡 This is the fastest way to re-print a previously downloaded deck: point
> `--local-dir` at an existing `output/<tcg>/<deck>/images` folder.

---

## 🖨️ Print Dimensions

| Property | Value |
| --- | --- |
| Card size | 63 x 88 mm |
| Print resolution | Source image resolution (default) or `--dpi N` |
| Card pixels | As downloaded (e.g. MPC 1200 DPI scans); `--dpi 800` → ~1984 x 2772 px |
| Page size | A4 (210 x 297 mm) |
| Grid | 3 x 3 (9 cards per page) |
| Gutter | 3 mm |
| Bleed | 1 mm fixed: the image's own bleed when it has one (MPC Autofill print files, ~3 mm, trimmed so the card area is exactly 63 x 88 mm), otherwise a mirrored edge |

---

## 🧪 Running Tests

The test suite uses **pytest** and runs fully offline: every HTTP request is
replaced by a fake session that serves static fixtures from
`tests/fixtures/`, so no network access (and nothing in `input/`) is needed.

### Option A — Docker Compose

```bash
docker compose run --rm tests
```

The `tests` service (defined in `docker-compose.yml` under the `test`
profile, so `docker compose up` never starts it) reuses the app image, mounts
`src/`, `tests/`, `pytest.ini` and `requirements-dev.txt`, installs pytest and
runs the suite. Any extra arguments are forwarded to pytest:

```bash
docker compose run --rm tests -v
docker compose run --rm tests -k lorcana
```

> ⚠️ If the build or the pytest install fails with
> `SSL: CERTIFICATE_VERIFY_FAILED`, an antivirus or proxy doing HTTPS
> inspection (e.g. Norton Web/Mail Shield) is intercepting PyPI traffic.
> Disable its SSL scanning for Docker, or pass its root certificate to pip:
> `docker compose run --rm -v /path/to/root.pem:/ca.pem:ro -e PIP_CERT=/ca.pem tests`.

### Option B — Local Python

From the project root:

```bash
python -m venv .venv
source .venv/bin/activate          # Windows (Git Bash): source .venv/Scripts/activate
                                   # Windows (PowerShell): .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

python -m pytest
```

`requirements-dev.txt` installs the runtime dependencies plus pytest, and
`pytest.ini` already sets the test paths, so no extra flags are required.
Useful variations:

```bash
python -m pytest -v                       # one line per test
python -m pytest tests/test_mtg.py        # a single module
python -m pytest -k lorcana               # tests matching a keyword
```

| Module | Covers |
| --- | --- |
| `tests/test_exporter.py` | PDF generation: pagination, de-duplication, foil / double-sided split, automatic backs, skipped failures, image reuse |
| `tests/test_pdf.py` | Vector PDF writer: JPEG / PNG pass-through, lossless conversion, resampling, xref table |
| `tests/test_lorcana.py` | LorcanaJSON lookup, default / `[base]` art selection and `lorcana.gg` fallback |
| `tests/test_mtg.py` | MPC Autofill `[mpc:<id>]` images and rate limits, Scryfall collector-number and named lookups, double-faced backs and Moxfield fallback |
| `tests/test_pokemon.py` | pkmncards.com search, best-match selection and card-page fallback |
| `tests/test_villainous.py` | Villain page classification (decks, backs, copies, realm, guide, extras), expansion, batched image lookups, full export |
| `tests/test_local.py` | Local image resolution (exact, case-insensitive, with extension, missing files) |
| `tests/test_parser.py` | Decklist text parsing and formatting: markers, `[game]` sections, `[file:…]` images |
| `tests/test_main.py` | CLI: mixed-game decks and unknown sections |
| `tests/test_app.py` | Web UI (AppTest): preview tabs, art picker, own images, adding cards, mixed games |

---

## 🤝 Contributing

PRs are welcome. If you want to add support for a new TCG, implement a new
strategy following the existing interface in `src/strategies/` and open a
pull request.

---

## 📄 License

This project is distributed under the MIT License. Use it, modify it, and
share it freely — but remember to respect each publisher's image rights.
