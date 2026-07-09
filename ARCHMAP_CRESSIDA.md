
# LVS Viewer — Architecture Map
> **Codename:** Dark-Glass Viewer
> **Version:** rev 6 (post generation-flash / icon-persistence sweep)
> **License:** AGPL-3.0-or-later · ArcticWinter
> **Pipeline position:** Read-only **viewer + generation cockpit** over the LVS
> photo databases. Upstream Batchline ingest produces `ingest.db` (scores,
> captions, hex HED edge maps); Batonpass/Rifinire produce `edit.db`, masks,
> recipes. LVS Viewer READS both, never writes either — its only disk writes are
> its own generation caches (`diffusion/`, `regens/`), saved HED maps
> (`hed/`), and the offline HF model cache (`.hf-cache/`).
# Every class/function/constant with line numbers — grep fuel AND narrative.
# ============================================================================


## 0. Architecture at a glance

LVS Viewer is a **Qt6 desktop viewer with a two-backend image generator bolted
on**. One window (`ViewerWindow`), no plugins, three docked surfaces plus a
single-threaded generation queue. It does four jobs:

| Job | Surface | Entry |
|-----|---------|-------|
| **Browse** — tree of every ingested file: names or burst-keyword labels, sort, live 2-char search (Label/Caption), ⚡/☁ marks | left dock (`QTreeWidget` + `HighlightDelegate`) | `ViewerWindow._build_left_dock` |
| **Inspect** — file info, shrinking AI score bars, Caption/Prompt unit, edit info, masks, XMP/PP3, recognition, gen controls | right dock (`CollapsibleSection` stack) | `ViewerWindow._build_right_dock` |
| **View** — preview / generated / edge canvas with trapezoid Generate/Regen overlay + related-image strip in true generation order | central widget | `ViewerWindow._build_central` |
| **Generate** — local SD 1.5 + ControlNet softedge + Hyper-SD 4-step LoRA → `diffusion/`; Runware FLUX.2 [klein] 4B → `regens/` | `GenerationQueue` (one daemon worker) | `TrapezoidGenButton` → `_do_generate` / `_do_regenerate` |

Data (relative to `working_dir` = CLI arg or script dir):

```
working_dir/
├── ingest.db            # READ-ONLY input (files, previews, bursts, sessions)
│                        #   previews: score_*, caption, edge_map_data(hex), edge_mapped
├── edit.db              # READ-ONLY input (edits, mask_prompts, recognise, edit_job)
├── previews/ …          # preview JPEGs (stale paths re-resolved, see §4.3)
├── masks/  masks/prompts/  edits/output/  edits/recipes/  editing/raws/
├── diffusion/           # OUTPUT {stem}_gen{NNN}.jpg     — local SD 1.5 results
├── regens/              # OUTPUT {stem}_regen{NNN}.png   — Runware results
├── hed/                 # OUTPUT {stem}_hed.png          — saved by HED.png button
├── hesitancy.txt        # optional caption-cleaning rules (v4 format)
├── runware.key          # optional API key (bare key or KEY=value lines)
└── .hf-cache/           # offline HF model cache (HF_HUB_OFFLINE=1, never phones home)
```

```
                    ┌─────────────── entry points ───────────────┐
                    │  viewer_gui.py (GUI entry, QApplication)   │
                    │  viewer_cli.py (CLI entry, headless)       │
                    └─────────────┬──────────────────────────────┘
                                  │
                    ┌─────────────▼──────────────────────────────┐
                    │  viewer_app.py (ALL Qt widgets/signals)    │
                    └─────────────┬──────────────────────────────┘
                                  │ imports
                                  ▼
                    ┌──────────────── pure-logic, no Qt ────────────────────┐
                    │ viewer_db.py         ViewerDB: ingest.db+edit.db      │
                    │ viewer_generation.py ImageGenerator/RunwareClient/    │
                    │                      GenerationQueue/caches/safeguard │
                    │ viewer_hed.py        decode_edge_map/save_hed         │
                    │ viewer_masks.py      discover_related (mtime sort)    │
                    │ viewer_xmp.py        parse_xmp/parse_pp3/sidecars     │
                    │ burst_labels.py      burst_keywords (TF-IDF labels)   │
                    │ hesitancy_parser.py  clean_caption/score modifiers    │
                    └───────────────────────────────────────────────────────┘
LVS_viewer_install.py / Viewer.bat — bootstrap / 7z transfer / launcher
```

No cycles. `viewer_app.py` is the only Qt importer and the only module that
imports everything else. `burst_labels`, `viewer_hed`, `viewer_xmp` are
leaves. `viewer_generation` imports `viewer_hed` (the rev-1 NameError fix).


## FILE LIST  (name → role)

  viewer_app.py        3760L  GUI BRAIN: window+widgets+search+marquee+queue glue
  viewer_db.py          706L  DB READER: schema-tolerant ingest.db+edit.db reads
  viewer_generation.py  1334L  GEN ENGINE: SD1.5 local + Runware API + queue + caches
  LVS_viewer_install.py  2179L  Windows bootstrapper: venv+wheels+models+7z transfer
  burst_labels.py         442L  LABELER: burst-TF-IDF keyword extraction, pure CPU
  viewer_xmp.py         321L  Sidecar parsers: XMP + PP3/BAK
  viewer_masks.py       217L  Related-file discovery for the thumbnail strip
  hesitancy_parser.py     208L  Caption cleaner + score modifiers (hesitancy.txt)
  viewer_hed.py          80L  HED hex/base64 → PIL decode + hed/ PNG save
  viewer_gui.py              38L  Entry point: venv detect, HF offline env, launch
  Viewer.bat             31L  Double-click wrapper (pause-on-error)


## 1. GUI BRAIN  ·  viewer_app.py  (3760L)

### palette + constants (module level)

  L90-108  BG #000000 · BG2 #121212 · BG3 #1a1a1a · BG4 #2d2d2d
           FG #cdd6f4 · FG_DIM #6c7086 · GREEN #a6e3a1 · RED #f38ba8
           YELLOW #f9e2af · BLUE #89b4fa · ORANGE #fab387 · PURPLE #cba6f7
           CYAN #94e2d5 · BG_OK/BG_WARN/BG_BAD · CANVAS #0a0a0a · SCORE_BG
  L176 BAR_CHANNELS = SCORE_CHANNELS minus score_overall (6 bars max)
  L179 SCORE_MAX = 5.0   (aesthetic scorer range)
  L206 _master_sheet() → str   one dark-glass stylesheet for the whole app
  L440-444 TRAP_W_SINGLE=220 TRAP_W_DUAL=300 TRAP_H=42 TRAP_FOLD_H=14 TRAP_SLANT=26
  L446-449 T_YELLOW_1 #f9b44d / T_YELLOW_2 #e08f2c   (Generate gradient + flash)
           T_GREEN_1  #9fe39a / T_GREEN_2  #5fae5b   (Regen gradient + flash)
  L967 DEFAULT_PREPEND  "Using the caption made of the original photograph…"

### _Signals(QObject)  L339  — the ONLY thread→GUI bridge

  L340 status(str)              transient statusbar text
  L341 files_ready(list)        sorted/filtered FileRow list from worker
  L342 details_ready(object)    full FileRow for selection
  L343 related_ready(list)      RelatedImage list for the strip
  L344 gen_done(str,str)        path, backend — refresh canvas+strip+caption
  L345 gen_flash(str,str)       stem, backend — orange/green row pulse (§4.6)
  L346 gen_error(str)
  L347 keywords_ready(int,str)  single file_id label
  L348 keywords_batch(dict)     {file_id: keywords} 200-row chunks

### helpers

  L356 _pil_to_qpixmap(img)→QPixmap   RGBA/RGB raw-bytes → QImage.copy()
  L369 _fit_pixmap(pm,w,h)            KeepAspectRatio + SmoothTransformation

### ScoreBar(QWidget)  L380

  L389 set_value(val, arrow)   None → caller hides the whole bar (shrinking panel)
  L394 paintEvent              72px label + red→green ramp fill + ▲/▼ hesitancy
                               arrow + right-aligned value; norm = val/SCORE_MAX

### TrapezoidGenButton(QWidget)  L458  — the generate cockpit

  States: mode="single" (HED only)  → one yellow-orange "⚡ Generate", expanded
          mode="dual"  (post-local) → split Generate(left,orange)/Regen(right,green),
                                      folds to 14px glowing strip when unhovered
  L474 __init__       QPropertyAnimation(b"fold") 220ms InOutCubic
                      + _pulse_timer 50ms (breathing glow, dual+folded only)
  L497 _pulse_tick    phase += 0.045 rad → repaint
  L506 _set_fold      animated property; starts/stops pulse at fold>0.55
  L518 set_state(mode,gen_enabled,regen_enabled)   resizes 220↔300, folds at rest
  L565 mousePressEvent   folded>0.6 → first click only unfolds (no misfire)
  L580 _segment_at(x)    dual: x<w/2 → "gen" else "regen"
  L586 paintEvent        3-ring halo (alpha 34..64 sine when folded), gradients,
                         disabled-state desaturation, seam line, hover wash,
                         protrusion lip at bottom edge
  L722 _trap_poly(x0,w,h)   slant=26px both sides

### HighlightDelegate(QStyledItemDelegate)  L835  — green label-search hits

  L841 set_terms(terms,color)   active terms (label side only) — [] disables
  L845 _highlighted_html        escape + per-term <span bold {color}> (re.IGNORECASE)
  L856 paint                    blank option.text → CE_ItemViewItem → QTextDocument
                                drawContents clipped to cell rect (column 0 only)

### ImageStrip(QListWidget)  L878

  L916 load_related([RelatedImage])   horizontal 70px thumbs; 📝 prompt and
       📄 XMP/BAK/PP3 as text items; clicked_path(path,category) signal

### Prompt Unit family  L727-925  — prepend + caption as ONE C+V unit

  L976 _CommitTextEdit(QTextEdit)   committed on focusOutEvent (click-off = set)
  L983 _UnitView(QTextEdit)         read-only combined view; height auto-tracks
       document; mouseDoubleClickEvent → block.userState() (1=prepend 2=caption)
       → edit_requested; Ctrl+C with no selection → copy_unit (whole block)
  L1014 PromptUnit(QWidget)
       L1074 _render    post_gen: <p 9px FG_DIM>prepend</p><hr BG4>
                       <p 11px ORANGE>caption(+RED hesitancy spans
                       +BLUE search spans)</p>; tags blocks via userState
       L1108 set_caption(plain, html=None)   plain feeds engines, html displays
       L1118 set_post_gen(post)   pre-gen: caption only; post-gen: full unit
       L1137 unit_text() → "prepend\n\ncaption" (post-gen) | caption (pre-gen)
       L1144 _on_edit_requested   gated: NO edits pre-gen (1st gen = caption verbatim)
       L1158 _commit    empty prepend → DEFAULT_PREPEND; caption edit drops html;
                       emits changed → window stores per-stem overrides

### CollapsibleSection(QWidget)  L1175

  L1212 _toggle (▶/▼)   L1212 set_has_data(bool) → show()/hide() — data-less
  sections vanish entirely (no empty headers)

### ViewerWindow(QMainWindow)  L1233

  L1234 __init__(working_dir)
      state: _view_mode="preview"  _desc_mode=True  _marquee_row=-1
             _search_query=""  _search_side="label"  _sort_before_search="Edited First"
             _caption_map=None  _keyword_cache{}  _caption_overrides{}  _prepend_overrides{}
             _edited_stems/_masked_stems  _burst_parent_stem/_burst_items
             _load_gen (generation counter that invalidates stale workers)
      caches: gen_cache=GenerationCache  regens_cache=RegensCache
      lazy:   generator=None  gen_queue=None  _gen_initialized=False
      build order: _build_central → _build_left_dock → _build_right_dock
                   → _build_statusbar → _bind_keys → _on_desc_toggled(default ON)
      timers: _status_timer 50ms _poll_log

--- central widget ---
  L1341 _build_central     edge-status label + _canvas(QLabel, min 400×300)
                           + TrapezoidGenButton(child of canvas) + ImageStrip
  L1384 eventFilter        canvas Resize/Show → _position_trap;
                           tree-viewport MouseMove → ANY hovered row marquees
                           (Leave → stop)
  L1434 _position_trap     centred, y=0, raise_() — re-asserted after every
                           canvas repaint so the overlay can never vanish

--- description toggle ---
  L1441 _on_desc_toggled(checked)
      ON : header hidden, Score col hidden, ⚡ col Fixed 25px (min-section
           clamped), col-0 Stretch, stretchLastSection OFF (else hidden Score
           width dumps onto ⚡ — the rev-5 width bug), _start_keyword_batch()
      OFF: header "Photo|Score|✓", Interactive 150/55/25, stretch-last ON
      Right dock untouched in BOTH states.

--- left dock ---
  L1484 _build_left_dock   fixed 290px:
      sort combo (6 modes) → _on_sort_changed
      "Edited only" QCheckBox — visible ONLY when sort = Edited First
      search row: [◀ green toggle]  [QLineEdit live]  [▶ blue toggle]
      QTreeWidget: mouse tracking + viewport eventFilter + HighlightDelegate(col 0)
      nav row: [15/1555] [HED.png] [Description☑] [🔄 View]

--- right dock ---
  L1689 _build_right_dock  scroll → CollapsibleSection stack:
      File Info / AI Scores(ScoreBar×6) / Caption(PromptUnit) / Edit Info /
      Mask Prompts / XMP Sidecar / Edit Recipe / Vision Recognition / Generation
  L1835 _build_gen_controls   CCS 0.50-1.50 · CFG 1.00-2.50 · Steps 4-20 ·
      Seed + Random(default ✓) · Neg prompt · version label
      (presets removed rev-2; keys 1-5 still _apply_preset; NO Runware section)

--- keys ---
  L1916 _bind_keys   ←/→ nav · Home/End · G generate · R/Enter regenerate ·
      Space cycle view · Ctrl+U unload · Ctrl+Q quit · 1-5 presets

--- sort / filter / search ---
  L1964 _apply_sort      6 modes; "Search Label/Caption" pseudo-entries fall
                         through to _sort_before_search ordering
  L1999 _apply_filter    edited-only → _apply_search
  L2018 _apply_search    <2 chars → all; AND-match terms;
                         label → _keyword_cache[file_id]; caption → _caption_search_map
  L2044 _caption_search_map   lazy {file_id: caption.lower()} from ONE
                         get_caption_rows() query
  L2057 _refresh_files   worker thread → files_ready (guarded by _load_gen)
  L2077 _on_sort_changed pseudo-entries ignored; user sort change clears
                         search but KEEPS the new sort; Edited-only visibility
  L2109 _set_search_side exactly one arrow checked; placeholder swaps;
                         re-filters + re-highlights
  L2121 _on_search_changed   ≥2 chars → dropdown becomes "Search Label"/
                         "Search Caption" + reduce to matches; <2 → restore
                         prior sort; always _update_search_highlights
  L2136 _update_search_highlights   label side → delegate GREEN terms;
                         caption side → _show_caption re-render (BLUE spans)
  L2152 _show_search_dropdown_label / L2152 _restore_sort_dropdown
                         add/remove pseudo-entries with blocked signals

--- tree population ---
  L2189 _on_files        keeps _base_list; desc mode kicks keyword batch
  L2204 _rebuild_display burst-sibling insertion (edited-only mode)
  L2311 _gen_mark_for(stem)→"⚡"|"☁"|""   NEWEST artifact by mtime wins —
                         restart-persistence fix (rev 6): regen newer than
                         local gen keeps ☁ across relaunch
  L2341 _populate_tree   label = _tree_label_for (wordbag in desc mode),
                         tooltip = real filename, alternating bg, gen mark
  L2403 _on_tree_select  burst expansion in edited-only mode
  L2455 _nav_goto        counter "i / N", details worker → details_ready

--- selection display ---
  L2482 _on_details      info+scores+caption+edit+sidecars+recognition;
                         HED.png visibility; edge-status banner; trap state;
                         related worker; _show_image; _load_keywords
  L2758 _show_scores     None OR negative-after-modifier → bar.hide() —
                         section shrinks to 6,5,…; set_has_data(shown>0)
  L2779 _caption_search_html   BLUE spans, "(?![^<]*>)" guard keeps regex
                         out of existing HTML tags
  L2791 _show_caption    post_gen=_has_local_gen(); gens 2+ honour
                         _caption_overrides; 1st gen ALWAYS verbatim caption;
                         red hesitancy spans → blue search spans → PromptUnit
  L2824 _on_prompt_unit_changed   store per-stem prepend/caption overrides

--- burst keywords ---
  L2526 _load_keywords       single-file path: burst captions → hesitancy →
                             burst_keywords → keywords_ready
  L2563 _start_keyword_batch ONE-shot daemon: get_caption_rows → group by
                             burst_id → clean → burst_keywords per frame →
                             keywords_batch chunks of 200
  L2619 _on_keywords_batch   merge cache; refresh labels; re-run live label search

--- marquee (Description mode) ---
  L2658 _start_tree_marquee  70ms ticks + immediate first tick; with active
                             label search, _marquee_offset pre-spun to
                             words.find(term) so the hit is visible instantly
  L2693 _tick_tree_marquee   ring = words+"  ·  "; rotate by 1 char/tick

--- image display ---
  L3046 _show_image      mode-priority chains (generated/edge/preview each
                         fall back to the other two); last-ditch any-mode
                         loop before "No image"; ALWAYS _position_trap +
                         _update_gen_button after (overlay survival)
  L2491