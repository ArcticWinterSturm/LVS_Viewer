# LVS Viewer — Generator Fix + GUI Rework + Burst Labels

## 1. Generator fixes (the "1 button generate always hangs" problem)

The walkthrough fixes are now integrated into the codebase itself, not just the
local environment:

- **`viewer_generation.py`** — added the missing
  `from viewer_hed import decode_edge_map` import. Without it the
  single-threaded queue worker died with `NameError` on its first job, which
  presented in the GUI as Generate hanging forever.
- **`LVS_viewer_install.py`** — `peft` added to the package manifest
  (required by diffusers to load the Hyper-SD 4-step LoRA; previously caused
  `ValueError: PEFT backend is required`). It installs **post-torch** like
  accelerate, so pip can never pull the 2.6 GB torch wheel as a side effect.
  The hard-coded `/9 packages` venv-adoption log now derives from the
  manifest length (10).
- `text_encoder/model.safetensors` was already in the manifest's resumable
  download list — re-running the installer (or `--models`) plants it via the
  aria2c→curl→urllib chain, no pipe deadlock.

## 2. Circular 7z behavior maintained

- Transfer **packaging** now includes `viewer_*.py`, `burst_labels.py`,
  `hesitancy_parser.py` and hesitancy rule files, so an archive made on PC #1
  is complete.
- Transfer **adoption** (`_adopt_transfer`) now restores app files from the
  archive next to the HF cache merge — never clobbering newer existing files —
  so extract → install → re-package round-trips losslessly
  (7z → un7z → re-7z circle preserved, still `-v4000m` volumes,
  still delete-nothing).

## 3. GUI rework (`viewer_app.py`)

**Top toolbar removed — everything lives on an expanded bottom bar (38 px):**

```
[ 15 / 12291 ] [ HED.png ]  ······ Sort: <order> ······  [Description] [🔄 View]
   left, next to counter         till the middle              right side
```

- **HED.png** — renamed from "🗺 HED", placed next to the nav counter.
  Visible only when the file has edge data. Clicking shows the edge map *and*
  writes `hed/<stem>_hed.png` (so the button name is literal).
- **Sort order combo** moved out of the left dock to the middle of the bar.
- **View** stays on the right.

**Trapezoidal generate control** (`TrapezoidGenButton`), overlaid on the
canvas top edge with a slight protrusion lip and soft glow:

- *HED-only state* (no local generation yet): **one** trapezoid,
  **yellow-orange** (`#f9b44d → #e08f2c`) — not green — labelled
  `⚡ Generate`. It intrudes over the HED display and works directly from the
  HED edge map + caption (B/W edge input).
- *Post-local state* (generation exists, actual image shown): **two**
  segments — `⚡ Generate` yellow-orange on the **left**, `↻ Regen` green on
  the **right**. When the mouse is not over it, it **folds** to a slim glowing
  strip (animated, eased); hover unfolds it. Generate keeps producing local
  SD 1.5 versions; Regen sends the latest local gen to Runware.

**Description toggle** (new button next to View):

- **Default ON** → a keyword bar (`KeywordBar`) across the freed-up top area
  shows the burst-weighted labels; the right side panel is hidden.
  - Not selected → words are **static** (elided if long).
  - Click to select; while selected **and** moused-over → **infinite scroll**
    across all words.
- **Toggled OFF** → classic side panel displayed exactly as before.

## 4. Burst-weighted labeling (`burst_labels.py`, new)

Implements the design doc end-to-end (~400 lines, zero ML/network):

1. Hesitancy pre-filter (uses the v4 `HesitancyParser` output when available,
   plus an idempotent fallback regex pass).
2. Tokenization with compounding (`red and white`→`red/white`,
   `low angle`→`low-angle`, `looking at the camera`→`looking-at-camera`,
   `arms outstretched`→`arms-outstretched`, …) and verb normalization
   (`drumming`→`drum`, `standing`/`sitting`/`performing`/`wearing` stripped).
3. Burst frequency table + burst-TF-IDF weight
   `selected_freq × log(burst_size/(1+burst_count))`, floored at 0
   (rarity floored at 0.1 for bursts > 20).
4. Boosts ×2 verbs/proper nouns/negation, ×1.5 colors/directionals/tech-photo;
   suppressors ×0.3 burst-default nouns/numbers/skin, ×0.5 generic adj,
   ×0.2 age, ×0.1 hedge residue.
5. Top-3 guaranteed → fill non-defaults → relax <30 % burst-common → pad,
   capped at 16. Edge cases (burst of 1, identical captions, no verbs)
   fall back to verb→adjective→noun priority.

Wiring: `ViewerDB.get_burst_captions(burst_id)` (new, single query) feeds
the labeler on a worker thread per selected file; results are cached per
`file_id` and pushed to the keyword bar via a Qt signal.

Validation on the design-doc Korean-dance burst — all frames produce distinct,
discriminative sets, e.g. frame 1 (drums, serious):
`looking-at-camera purple play dim serious spotlight center drums …`

## 5. Smoke-tested headless

Offscreen Qt run against a synthetic ingest.db (3-frame burst, hex edge maps):
nav counter, HED.png visibility + file write, trapezoid single→dual
transition, fold-at-rest in dual mode, Description toggle ↔ side panel
restore, keyword scroll gating (only selected + hover) — all pass.
All modules byte-compile clean.

---

## Revision 2 — GUI corrections

1. **Sort combo returned** to the top of the left panel, exactly where it was
   ("Edited First" default untouched).
2. **Bottom toolbar removed.** The `15 / 1555` counter, **HED.png**,
   **Description** and **🔄 View** now nest in one row at the bottom of the
   left panel (where the counter always lived). Nothing intrudes against the
   centre frame.
3. **Description semantics fixed** — it does **not** hide the right panel.
   ON (default): the left tree's NEF names are replaced with burst-keyword
   wordbags (batch-computed in the background, one DB query, chunked updates).
   Words are static; when a row is **selected and moused over** it becomes an
   infinite text marquee. Tooltip always shows the real filename.
   OFF: plain NEF names. The top-of-centre wordbag bar stays as-is.
4. **AI Scores** — channels with no score, or negative after hesitancy
   weighting, are now removed from the layout entirely: the section shrinks
   to 6, 5, … bars instead of showing empty rows.
5. **Caption selectable** by mouse/keyboard for Ctrl+C (selection colors
   styled to the dark theme).
6. **HED.png kept** — shows the edge map *and* saves `hed/<stem>_hed.png`.
7. **"No image DSC_xxxx" bug fixed** two ways:
   - `_resolve_path()`: stale/relative `preview_path` values from ingest.db
     are re-resolved against the working dir (and `previews/`, `jpg/`,
     `thumbs/` subfolders) by basename.
   - `_show_image()` now falls back across *all* modes before giving up, and
     re-asserts the trapezoid overlay after every canvas update — the
     generator buttons can no longer disappear when the canvas switches to
     text/`No image` mode.
8. **Folded glow** — the dual Generate/Regen trapezoid breathes a subtle
   warm halo (34→64 alpha sine pulse) while folded in generation view;
   timer stops when expanded or in single mode.
9. **Preset buttons removed** from the right-panel Generation section
   (keyboard 1–5 still applies CCS/CFG presets).

---

## Revision 3 — Description polish, thumbnail bug, Runware fix, prompt unit

### Description view
- Top-of-centre wordbag bar **removed** (not needed in this mode).
- ⚡/☁ lightning column **stays pinned on the right** in Description view.
- Wordbag column spans the **entire width** of the left tab; marquee starts
  immediately and scrolls faster (70 ms ticks, first step instant).
- **No effective tabs in Description mode**: header row, Score and ✓ headers
  are hidden — just wordbags + the lightning marks.
- Non-Description mode: tabs as before, but the first column header reads
  **"Photo"** instead of "File".

### Generation / thumbnails
- **Thumbnail-refresh bug fixed**: `_on_gen_done` now re-runs
  `discover_related()` immediately, so the new generation appears in the strip
  without clicking off/on the file.

### Runware (regeneration) — was failing, now matches the working mask module
- `model` field (was wrongly `modelId`), `outputType: dataURI`
  (was invalid `DATA_URL`), proper UUID4 `taskUUID`.
- Guide image now sent as **`inputs.referenceImages` data URI** (JPEG q95) —
  the FLUX.2 [klein] 4B schema — instead of nonexistent
  `controlImage`/`controlModel` keys. Still targets `runware:400@4` for
  testing; overridable via `RUNWARE_MODEL` / `RUNWARE_API_URL` env like the
  mask module.
- Dimensions clamp to multiples of 16 in [128, 1280] per the proven
  `runware_dimensions_for_source` logic.
- `read_runware_key` lookup order now mirrors mask_common: env →
  working-dir runware.key → module-dir runware.key.
- API error bodies are parsed and surfaced (`errors[0].message`), cost logged.

### Terminology / right panel
- "Queue worker started" / "Queue idle" launch chatter removed;
  "Loading generator…" → "Loading models…", "Pipeline unloaded" →
  "Models unloaded".
- **"Regenerate via Runware" section removed entirely** from the right panel,
  including the key-status line and separate prompt box.

### Caption → Prompt Unit
- New `PromptUnit` in the Caption section. Pre-generation: just the Florence
  caption (1st generation always uses it exactly as-is).
- After the 1st generation: a smaller-font instruction appears above —
  *"Using the caption made of the original photograph and edge maps of the
  attached image, maintaining its aspect ratio; regenerate image to the
  highest quality."* — then a subtle divider line, then the prompt.
- Generations 2+: the API call sends `prepend + blank line + caption` as the
  positive prompt; the local generator uses the (possibly edited) caption.
- Click either part to edit; **click-off commits**. Non-persistent, kept as
  per-stem overrides. Both parts are mouse/keyboard selectable, and Ctrl+C on
  the unit copies `prepend\n\ncaption` as one block for use elsewhere.

---

## Revision 4 — generation order, search, polish

### Generation thumbnails
- The related-strip now orders generation thumbnails **strictly by file
  timestamp** (the order they were actually generated), so the strip can read
  `v4 gen, v1 gen, v5 gen, v2 regen` — version numbers no longer force the
  order. Non-generation items (masks, edits, sidecars, HED) keep category
  order. `RelatedImage` gained an `mtime` field.

### Seed
- **Random is the default** for both local Generate and Runware Regen. The
  fixed-seed counter path only engages when Random is unticked.

### Prompt Unit
- Rebuilt as **one read-only rich-text block** (prepend, subtle divider,
  caption) — the mouse can now select straight across the divider, so
  prepend + blank line + caption is genuinely selectable/copyable as a unit.
  Ctrl+C with no selection still copies the whole unit.
- Editing is now **double-click** on the part you want, click-off to set
  (unchanged commit semantics, still non-persistent per-stem overrides).

### Search (left panel, under the sort row)
- Search field with two toggleable side-arrows: **green ◀ on the left =
  wordbag/label search**, **blue ▶ on the right = caption search** — exactly
  one active at a time.
- Live filtering starts at **2+ characters**; the tree reduces to matches
  only, and the sort dropdown automatically reads **"Search Label"** or
  **"Search Caption"** respectively.
- Clearing the text restores the previous sort; manually picking a different
  sort in the dropdown clears the search and keeps the newly chosen sort.
- Label search re-evaluates as background wordbag batches land; caption
  search uses a one-query lowercased caption map.

### Fixes
- **"Edited only"** checkbox now appears **only when Sort = Edited First**
  (auto-unchecks when leaving that sort).
- **Lightning column startup bug fixed**: Description mode now uses header
  Stretch/Fixed resize modes instead of manual pixel widths, so the ⚡ column
  renders correctly on first launch without toggling Description off/on.

---

## Revision 5 — search highlighting + subtle GUI fixes

### Terminology
- "wordbag" was coder slang — all user-facing text now reads **Search Label**
  / **Search Caption** (placeholder, tooltips, dropdown pseudo-entries).

### Column widths fixed
- The ⚡ lightning column had ballooned in Description mode: hiding the Score
  column dumped its width onto the last section via `stretchLastSection`.
  Now: stretch-last OFF in Description mode, label column stretches, ⚡ fixed
  at the original slim 25px (min section size clamped). Non-Description mode
  restores the exact previous widths/behaviour.

### Search-hit highlighting
- **Label search (green ◀)**: matching substrings in the left tree's labels
  are tinted **green** (custom `HighlightDelegate` painting rich text in
  column 0). Cleared automatically when the search is removed or the side
  switches.
- **Caption search (blue ▶)**: matching substrings in the right-panel
  caption are tinted **blue** (layered on top of the redline hesitancy
  highlights, never inside HTML tags).
- **Marquee meets search**: with an active label search, a row's
  merry-go-round starts spun to the searched word's position, so the hit is
  visible immediately on hover.

### Marquee hover rule
- In Description mode, hovering **any** row now scrolls that row — including
  moving from the selected row onto a different one (it no longer stays
  still unless it's the selected row).

---

## Revision 6 — icon persistence across restarts + completion flashes

### ⚡/☁ icon survives restart correctly
- Bug: the tree-populate check tested "has local generation?" before "has
  regen?", so any stem with both reverted from ☁ back to ⚡ on relaunch.
- Fix: new `_gen_mark_for(stem)` compares the **newest artifact by file
  timestamp** — latest regen beats older local gen (☁), latest local gen
  beats older regen (⚡). Restart now reflects what actually happened last.

### Completion flash (left tree)
- When a **Generate** job finishes: the file's row — wordbag label in
  Description mode or `something.NEF` name otherwise — **flashes orange**
  (`#e08f2c`, the trapezoid Generate colour), even if that row is not
  currently selected.
- When a **Regen** finishes: same flash in **green** (`#5fae5b`, the
  trapezoid Regen colour).
- 3 on/off pulses at 170 ms, then the row's original alternating background
  is restored. The pulse re-locates the row each tick so a mid-flash re-sort
  can't paint the wrong file. Emitted via a queue-thread-safe signal
  (`gen_flash`) alongside the existing `gen_done`.

---

## Revision 7 — database dropdown, source jump icons, stability mitigations

### Default database dropdown behaviour
- Sort/filter dropdown order is now **All Database** first and **Selected Only** second.
- Startup default is **Selected Only** every launch.
- **Selected Only** means database rows whose stem has a matching top-level JPEG in `working_dir/select/`.
- `select/backup/` is ignored for filtering because it is the safeguard archive.
- `Edited only` remains valid/correct: it only appears under **Edited First** and can show no rows when nothing is edited.

### `/select` and `/raws` source jump icons
- Originally added as compact buttons; Revision 8 moved `RAW` and `JPEG` into File Info near the Burst line.
- JPEG lookup: `select/<stem>.jpg|jpeg`.
- RAW lookup: `raws/<stem>.(nef,nrw,cr2,cr3,arw,dng,raf,rw2,orf,pef,srw,raw,rwl,x3f)`.
- Button click opens the source file through the OS default handler (`QDesktopServices.openUrl`).

### Multi-selection and Safeguard entry guard
- Tree stays in Qt `ExtendedSelection` so **Ctrl** non-contiguous and **Shift** range selection work.
- Unmodified left-drag selection is consumed by the viewport event filter, so a plain drag cannot accidentally select many rows and enter Safeguard mode.
- During multi-select, current-row detail loading no longer calls the path that repopulates/reset-selects the tree.

### BAD_POOL / generator stability mitigation
- `viewer_generation.py` no longer enables `xformers` memory-efficient attention.
- Safe `enable_attention_slicing()` is used instead; this avoids custom CUDA kernels that can blue-screen on CUDA/driver mismatches.
- CUDA cache is cleared before local inference to reduce allocator fragmentation.
- This cannot mask a broken Windows GPU driver, but it removes the app-side high-risk call path.

### Launcher behaviour
- New `Viewer.bat` performs no admin elevation.
- It uses `.venv`, `venv`, or `python`, launches `viewer_gui.py`, and **always pauses** after app exit so traceback/log text is visible instead of auto-closing.

---

## Revision 8 — generation completion crash, multi-select hardening, source buttons

### Generation completion crash fixed
- `_run_flash_animation()` now repaints via `tree.viewport().update(rect)` instead of `tree.update(QRect)`.
- This fixes the PyQt6 overload crash: `TypeError: update(self): too many arguments`.

### Ctrl multi-select hardened
- The tree remains `ExtendedSelection` + `SelectRows`.
- Ctrl-left-click is now handled directly in the viewport event filter using `setCurrentItem(..., NoUpdate)` plus explicit `item.setSelected()` toggle.
- This avoids the Qt current-item path clearing non-contiguous selections.

### RAW/JPEG source buttons moved to File Info
- RAW/JPEG source openers are no longer in the crowded left nav row.
- They now live in the right **File Info** section under/near the Burst line.
- Icons are generated from embedded SVG strings; no external icon assets.

### View cycle narrowed
- The View button cycles only: **HED edge → local generated → regenerated**.
- Preview remains available as fallback display but is no longer part of the cycle.
- Local generated and Runware regenerated are separate view modes.

### Safeguard selection semantics fixed
- Multi-select only enables Safeguard when selected stems have matching top-level JPEG originals in `select/`.
- The purple whole-bar action reads `☣ Safeguard matched X`.
- Selected rows without `select/<stem>.jpg|jpeg` are swallowed/skipped; there is no VAE perturbation without the original JPEG.
- If multiple selected rows match no JPEGs, the trapezoid shows disabled Generate/Regen instead of enabling Safeguard.

### Startup warning reduction
- `viewer_gui.py` no longer sets deprecated `TRANSFORMERS_CACHE`; `HF_HOME` is used instead.

---

## Revision 9 — Safeguard VRAM/cost fix, neon-blue Edited source button

### Safeguard VRAM/cost fix
- Safeguard is still single-threaded/sequential; it does not batch selected images.
- The OOM came from full-resolution VAE backprop while the whole SD pipeline was resident.
- VAE parameters are now frozen with `vae.requires_grad_(False)` so gradients are computed only for the image delta, not model weights.
- Replaced the 1024px upscaled-delta method with **Safeguard v2 tiled stochastic perturbation**.
- Uses 480-512px VAE-native tiles, rigid+random tile schedule, cosine feather masks, CPU accumulation, and per-tile epsilon/steps.
- CUDA cache is cleared between tiles/iterations and on failure.
- `PYTORCH_CUDA_ALLOC_CONF` now includes `expandable_segments:True` for fragmentation resistance.

### Source buttons
- RAW and JPEG buttons are icon-only; the text labels after the SVGs are removed.
- Added neon-blue **Edited** source button in File Info.
- Edited lookup opens `edits/output/<stem>_edited.jpg` or matching jpg/jpeg/png/tif/tiff variants.
