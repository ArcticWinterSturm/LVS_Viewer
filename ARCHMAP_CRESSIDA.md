# Cressida — Architecture Map
> **Codename:** Dark-Glass Viewer
> **Version:** rev 6 (post generation-flash / icon-persistence sweep)
> **License:** AGPL-3.0-or-later · ArcticWinter
> **Pipeline position:** Read-only **viewer + generation cockpit** over the LVS
> photo databases. Upstream Batchline ingest produces `ingest.db` (scores,
> captions, hex HED edge maps); Batonpass/Rifinire produce `edit.db`, masks,
> recipes. Cressida READS both, never writes either — its only disk writes are
> its own generation caches (`diffusion/`, `regens/`), saved HED maps
> (`hed/`), and the offline HF model cache (`.hf-cache/`).
# Every class/function/constant with line numbers — grep fuel AND narrative.
# ============================================================================


## 0. Architecture at a glance

Cressida is a **Qt6 desktop viewer with a two-backend image generator bolted
on**. One window (`CressidaWindow`), no plugins, three docked surfaces plus a
single-threaded generation queue. It does four jobs:

| Job | Surface | Entry |
|-----|---------|-------|
| **Browse** — tree of every ingested file: names or burst-keyword labels, sort, live 2-char search (Label/Caption), ⚡/☁ marks | left dock (`QTreeWidget` + `HighlightDelegate`) | `CressidaWindow._build_left_dock` |
| **Inspect** — file info, shrinking AI score bars, Caption/Prompt unit, edit info, masks, XMP/PP3, recognition, gen controls | right dock (`CollapsibleSection` stack) | `CressidaWindow._build_right_dock` |
| **View** — preview / generated / edge canvas with trapezoid Generate/Regen overlay + related-image strip in true generation order | central widget | `CressidaWindow._build_central` |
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
                    ┌──────────────── pure-logic, no Qt ────────────────────┐
cressida.py ──────► │ cressida_db.py        CressidaDB: ingest.db+edit.db   │
 (venv detect,      │ cressida_generation.py ImageGenerator/RunwareClient/  │
  HF offline env,   │                        GenerationQueue/caches         │
  QApplication)     │ cressida_hed.py        decode_edge_map/save_hed       │
        │           │ cressida_masks.py      discover_related (mtime sort)  │
        ▼           │ cressida_xmp.py        parse_xmp/parse_pp3/sidecars   │
cressida_app.py ──► │ burst_labels.py        burst_keywords (TF-IDF labels) │
 (ALL Qt: window,   │ hesitancy_parser.py    clean_caption/score modifiers  │
  widgets, signals) └────────────────────────────────────────────────────────┘
cressida_installer.py / Cressida.bat — bootstrap + 7z transfer (out-of-process)
```

No cycles. `cressida_app.py` is the only Qt importer and the only module that
imports everything else. `burst_labels`, `cressida_hed`, `cressida_xmp` are
leaves. `cressida_generation` imports `cressida_hed` (the rev-1 NameError fix).


## FILE LIST  (name → role)

  cressida_app.py        2996L  GUI BRAIN: window+widgets+search+marquee+queue glue
  cressida_db.py          706L  DB READER: schema-tolerant ingest.db+edit.db reads
  cressida_generation.py  855L  GEN ENGINE: SD1.5 local + Runware API + queue + caches
  cressida_installer.py  1812L  Windows bootstrapper: venv+wheels+models+7z transfer
  burst_labels.py         442L  LABELER: burst-TF-IDF keyword extraction, pure CPU
  cressida_xmp.py         321L  Sidecar parsers: XMP + PP3/BAK
  cressida_masks.py       233L  Related-file discovery for the thumbnail strip
  hesitancy_parser.py     208L  Caption cleaner + score modifiers (hesitancy.txt)
  cressida_hed.py          80L  HED hex/base64 → PIL decode + hed/ PNG save
  cressida.py              79L  Entry point: venv detect, HF offline env, launch
  Cressida.bat             30L  Double-click wrapper (pause-on-error)


## 1. GUI BRAIN  ·  cressida_app.py  (2996L)

### palette + constants (module level)

  L83-101  BG #000000 · BG2 #121212 · BG3 #1a1a1a · BG4 #2d2d2d
           FG #cdd6f4 · FG_DIM #6c7086 · GREEN #a6e3a1 · RED #f38ba8
           YELLOW #f9e2af · BLUE #89b4fa · ORANGE #fab387 · PURPLE #cba6f7
           CYAN #94e2d5 · BG_OK/BG_WARN/BG_BAD · CANVAS #0a0a0a · SCORE_BG
  L105 BAR_CHANNELS = SCORE_CHANNELS minus score_overall (6 bars max)
  L108 SCORE_MAX = 5.0   (aesthetic scorer range)
  L111 _master_sheet() → str   one dark-glass stylesheet for the whole app
  L344-348 TRAP_W_SINGLE=220 TRAP_W_DUAL=300 TRAP_H=42 TRAP_FOLD_H=14 TRAP_SLANT=26
  L350-353 T_YELLOW_1 #f9b44d / T_YELLOW_2 #e08f2c   (Generate gradient + flash)
           T_GREEN_1  #9fe39a / T_GREEN_2  #5fae5b   (Regen gradient + flash)
  L720 DEFAULT_PREPEND  "Using the caption made of the original photograph…"

### _Signals(QObject)  L244  — the ONLY thread→GUI bridge

  L245 status(str)              transient statusbar text
  L246 files_ready(list)        sorted/filtered FileRow list from worker
  L247 details_ready(object)    full FileRow for selection
  L248 related_ready(list)      RelatedImage list for the strip
  L249 gen_done(str,str)        path, backend — refresh canvas+strip+caption
  L250 gen_flash(str,str)       stem, backend — orange/green row pulse (§4.6)
  L251 gen_error(str)
  L252 keywords_ready(int,str)  single file_id label
  L253 keywords_batch(dict)     {file_id: keywords} 200-row chunks

### helpers

  L260 _pil_to_qpixmap(img)→QPixmap   RGBA/RGB raw-bytes → QImage.copy()
  L273 _fit_pixmap(pm,w,h)            KeepAspectRatio + SmoothTransformation

### ScoreBar(QWidget)  L284

  L293 set_value(val, arrow)   None → caller hides the whole bar (shrinking panel)
  L298 paintEvent              72px label + red→green ramp fill + ▲/▼ hesitancy
                               arrow + right-aligned value; norm = val/SCORE_MAX

### TrapezoidGenButton(QWidget)  L356  — the generate cockpit

  States: mode="single" (HED only)  → one yellow-orange "⚡ Generate", expanded
          mode="dual"  (post-local) → split Generate(left,orange)/Regen(right,green),
                                      folds to 14px glowing strip when unhovered
  L371 __init__       QPropertyAnimation(b"fold") 220ms InOutCubic
                      + _pulse_timer 50ms (breathing glow, dual+folded only)
  L392 _pulse_tick    phase += 0.045 rad → repaint
  L401 _set_fold      animated property; starts/stops pulse at fold>0.55
  L413 set_state(mode,gen_enabled,regen_enabled)   resizes 220↔300, folds at rest
  L451 mousePressEvent   folded>0.6 → first click only unfolds (no misfire)
  L461 _segment_at(x)    dual: x<w/2 → "gen" else "regen"
  L467 paintEvent        3-ring halo (alpha 34..64 sine when folded), gradients,
                         disabled-state desaturation, seam line, hover wash,
                         protrusion lip at bottom edge
  L572 _trap_poly(x0,w,h)   slant=26px both sides

### HighlightDelegate(QStyledItemDelegate)  L588  — green label-search hits

  L594 set_terms(terms,color)   active terms (label side only) — [] disables
  L598 _highlighted_html        escape + per-term <span bold {color}> (re.IGNORECASE)
  L609 paint                    blank option.text → CE_ItemViewItem → QTextDocument
                                drawContents clipped to cell rect (column 0 only)

### ImageStrip(QListWidget)  L631

  L669 load_related([RelatedImage])   horizontal 70px thumbs; 📝 prompt and
       📄 XMP/BAK/PP3 as text items; clicked_path(path,category) signal

### Prompt Unit family  L727-925  — prepend + caption as ONE C+V unit

  L727 _CommitTextEdit(QTextEdit)   committed on focusOutEvent (click-off = set)
  L736 _UnitView(QTextEdit)         read-only combined view; height auto-tracks
       document; mouseDoubleClickEvent → block.userState() (1=prepend 2=caption)
       → edit_requested; Ctrl+C with no selection → copy_unit (whole block)
  L767 PromptUnit(QWidget)
       L827 _render    post_gen: <p 9px FG_DIM>prepend</p><hr BG4>
                       <p 11px ORANGE>caption(+RED hesitancy spans
                       +BLUE search spans)</p>; tags blocks via userState
       L861 set_caption(plain, html=None)   plain feeds engines, html displays
       L871 set_post_gen(post)   pre-gen: caption only; post-gen: full unit
       L890 unit_text() → "prepend\n\ncaption" (post-gen) | caption (pre-gen)
       L897 _on_edit_requested   gated: NO edits pre-gen (1st gen = caption verbatim)
       L911 _commit    empty prepend → DEFAULT_PREPEND; caption edit drops html;
                       emits changed → window stores per-stem overrides

### CollapsibleSection(QWidget)  L928

  L965 _toggle (▶/▼)   L975 set_has_data(bool) → show()/hide() — data-less
  sections vanish entirely (no empty headers)

### CressidaWindow(QMainWindow)  L986

  L987 __init__(working_dir)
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
  L1088 _build_central     edge-status label + _canvas(QLabel, min 400×300)
                           + TrapezoidGenButton(child of canvas) + ImageStrip
  L1130 eventFilter        canvas Resize/Show → _position_trap;
                           tree-viewport MouseMove → ANY hovered row marquees
                           (Leave → stop)
  L1150 _position_trap     centred, y=0, raise_() — re-asserted after every
                           canvas repaint so the overlay can never vanish

--- description toggle ---
  L1157 _on_desc_toggled(checked)
      ON : header hidden, Score col hidden, ⚡ col Fixed 25px (min-section
           clamped), col-0 Stretch, stretchLastSection OFF (else hidden Score
           width dumps onto ⚡ — the rev-5 width bug), _start_keyword_batch()
      OFF: header "Photo|Score|✓", Interactive 150/55/25, stretch-last ON
      Right dock untouched in BOTH states.

--- left dock ---
  L1200 _build_left_dock   fixed 290px:
      sort combo (6 modes) → _on_sort_changed
      "Edited only" QCheckBox — visible ONLY when sort = Edited First
      search row: [◀ green toggle]  [QLineEdit live]  [▶ blue toggle]
      QTreeWidget: mouse tracking + viewport eventFilter + HighlightDelegate(col 0)
      nav row: [15/1555] [HED.png] [Description☑] [🔄 View]

--- right dock ---
  L1398 _build_right_dock  scroll → CollapsibleSection stack:
      File Info / AI Scores(ScoreBar×6) / Caption(PromptUnit) / Edit Info /
      Mask Prompts / XMP Sidecar / Edit Recipe / Vision Recognition / Generation
  L1505 _build_gen_controls   CCS 0.50-1.50 · CFG 1.00-2.50 · Steps 4-20 ·
      Seed + Random(default ✓) · Neg prompt · version label
      (presets removed rev-2; keys 1-5 still _apply_preset; NO Runware section)

--- keys ---
  L1586 _bind_keys   ←/→ nav · Home/End · G generate · R/Enter regenerate ·
      Space cycle view · Ctrl+U unload · Ctrl+Q quit · 1-5 presets

--- sort / filter / search ---
  L1632 _apply_sort      6 modes; "Search Label/Caption" pseudo-entries fall
                         through to _sort_before_search ordering
  L1661 _apply_filter    edited-only → _apply_search
  L1669 _apply_search    <2 chars → all; AND-match terms;
                         label → _keyword_cache[file_id]; caption → _caption_search_map
  L1695 _caption_search_map   lazy {file_id: caption.lower()} from ONE
                         get_caption_rows() query
  L1708 _refresh_files   worker thread → files_ready (guarded by _load_gen)
  L1728 _on_sort_changed pseudo-entries ignored; user sort change clears
                         search but KEEPS the new sort; Edited-only visibility
  L1760 _set_search_side exactly one arrow checked; placeholder swaps;
                         re-filters + re-highlights
  L1772 _on_search_changed   ≥2 chars → dropdown becomes "Search Label"/
                         "Search Caption" + reduce to matches; <2 → restore
                         prior sort; always _update_search_highlights
  L1787 _update_search_highlights   label side → delegate GREEN terms;
                         caption side → _show_caption re-render (BLUE spans)
  L1803 _show_search_dropdown_label / L1823 _restore_sort_dropdown
                         add/remove pseudo-entries with blocked signals

--- tree population ---
  L1840 _on_files        keeps _base_list; desc mode kicks keyword batch
  L1847 _rebuild_display burst-sibling insertion (edited-only mode)
  L1860 _gen_mark_for(stem)→"⚡"|"☁"|""   NEWEST artifact by mtime wins —
                         restart-persistence fix (rev 6): regen newer than
                         local gen keeps ☁ across relaunch
  L1884 _populate_tree   label = _tree_label_for (wordbag in desc mode),
                         tooltip = real filename, alternating bg, gen mark
  L1922 _on_tree_select  burst expansion in edited-only mode
  L1967 _nav_goto        counter "i / N", details worker → details_ready

--- selection display ---
  L1994 _on_details      info+scores+caption+edit+sidecars+recognition;
                         HED.png visibility; edge-status banner; trap state;
                         related worker; _show_image; _load_keywords
  L2263 _show_scores     None OR negative-after-modifier → bar.hide() —
                         section shrinks to 6,5,…; set_has_data(shown>0)
  L2284 _caption_search_html   BLUE spans, "(?![^<]*>)" guard keeps regex
                         out of existing HTML tags
  L2296 _show_caption    post_gen=_has_local_gen(); gens 2+ honour
                         _caption_overrides; 1st gen ALWAYS verbatim caption;
                         red hesitancy spans → blue search spans → PromptUnit
  L2329 _on_prompt_unit_changed   store per-stem prepend/caption overrides

--- burst keywords ---
  L2034 _load_keywords       single-file path: burst captions → hesitancy →
                             burst_keywords → keywords_ready
  L2071 _start_keyword_batch ONE-shot daemon: get_caption_rows → group by
                             burst_id → clean → burst_keywords per frame →
                             keywords_batch chunks of 200
  L2127 _on_keywords_batch   merge cache; refresh labels; re-run live label search

--- marquee (Description mode) ---
  L2166 _start_tree_marquee  70ms ticks + immediate first tick; with active
                             label search, _marquee_offset pre-spun to
                             words.find(term) so the hit is visible instantly
  L2201 _tick_tree_marquee   ring = words+"  ·  "; rotate by 1 char/tick

--- image display ---
  L2448 _show_image      mode-priority chains (generated/edge/preview each
                         fall back to the other two); last-ditch any-mode
                         loop before "No image"; ALWAYS _position_trap +
                         _update_gen_button after (overlay survival)
  L2491 _resolve_path    stale DB paths → working_dir, then basename probe in
                         previews/ preview/ jpg/ thumbs/  (DSC_9836 fix)
  L2523 _try_generated   gen_cache latest → "⚡ name"; regens → "☁ name"
  L2542 _try_edge        decode_edge_map(hex|base64) → "Edge W×H"
  L2616 _cycle_view      preview→generated→edge skipping unavailable modes

--- HED ---
  L2648 _on_hed_click    view_mode="edge" + save_hed_to_file → hed/{stem}_hed.png
                         (button label "HED.png" is literal)

--- generation glue ---
  L2661 _ensure_gen      lazy: check_generation_available → ImageGenerator +
                         GenerationQueue(callbacks) + try_load_runware_key
  L2692 _update_gen_button   no fd → hide; has local gen → dual (regen always
                         clickable, key prompted on demand); edge+caption →
                         single; else hide. + _position_trap + _update_queue_ui
  L2734 _do_generate     seed: Random(default) else counter++; caption:
                         1st gen verbatim, 2+ override-aware; enqueue local
  L2774 _do_regenerate   needs latest local gen as control image; prompt =
                         "prepend\n\ncaption" (the API instruction ride-along);
                         runware_dimensions; cfg=3.5 steps=4; enqueue runware
  L2840 _prompt_runware_key   modal, memory-only, Enter=OK
  L2883 _queue_job_done  emits gen_done + gen_flash; sets ⚡/☁ cell directly
  L2899 _on_gen_flash    6 pulses × 170ms; orange T_YELLOW_2 (local) / green
                         T_GREEN_2 (runware); re-locates row by stem EVERY
                         pulse (sort-safe); restores alternating bg
  L2933 _on_gen_done     view→generated, re-show image, re-discover related
                         (thumbnail-refresh fix), _show_caption (unit effect)
  L2951 _update_queue_ui "Diffusion: N | Queue: M | Regens: K" single line
  L2991 closeEvent       unload generator + close db


## 2. DB READER  ·  cressida_db.py  (706L)

  L151 SCORE_CHANNELS = [overall, quality, composition, lighting, color, dof, content]

### dataclasses
  L25 FileRow (40+ fields: exif, burst, preview, caption, edge_map_data/encoding,
      scores dict)  ·  L66 .stem property = file_name minus extension
  L73 SessionRow  L86 EditRow  L102 EditJobRow  L122 MaskPromptRow  L136 RecogniseRow

### _DB  L157  (thread-safe read-only handle, one per sqlite file)
  L167 open    PRAGMA query_only=ON, check_same_thread=False, row_factory=Row
  L191 tables / L202 cols     cached introspection — schema tolerance backbone
  L219 safe_query(sql,params) Lock-guarded fetchall

### CressidaDB  L224  (ingest.db + edit.db façade)
  Column-tolerant SELECT builder: `_ing_col(alias,col,available,default)` L704
  emits `alias.col` or `DEFAULT as col` — old DBs without burst/caption/edge
  columns still load.
  L267 get_file_list      lightweight rows (LEFT JOIN previews+bursts)
  L363 get_file_details   full row incl. edge_map_data + 7 score channels
  L482 get_edit  L513 get_edit_jobs  L545 get_mask_prompts  L569 get_recognise
  L594 get_burst_captions(burst_id)  → [{file_id,caption}] capture order (labeler)
  L620 get_caption_rows()            → all captioned files in ONE query
                                       (batch labeler + caption search map)
  L645 get_edited_stems  L655 get_masked_stems  L667 get_stats


## 3. GEN ENGINE  ·  cressida_generation.py  (855L)

  Header env (BEFORE any HF import): HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
  TQDM_DISABLE=1. torch/diffusers are NEVER imported at module level.

--- constants ---
  L49 CLIP_MAX_WORDS=77   L50 DIFFUSION_DIR="diffusion"  L51 REGENS_DIR="regens"
  L52 MAX_PER_STEM=10     L54-57 DEFAULT_CCS=1.0 CFG=1.5 STEPS=4 SEED=42
  L59 DEFAULT_NEGATIVE_PROMPT   L67 CCS_PRESETS×5   L75 BUCKET_CANDIDATES×8
  L64 DEFAULT_RUNWARE_MODEL = env RUNWARE_MODEL | "runware:400@4"  (klein 4B)
  L65 DEFAULT_RUNWARE_API   = env RUNWARE_API_URL | api.runware.ai/v1

--- helpers ---
  L86  check_generation_available   lazy probe, cached in GENERATION_AVAILABLE
  L109 compute_bucket               nearest aspect bucket
  L116 filter_prompt                hesitancy phrases out + 77-word CLIP cap
  L130 runware_dimensions(w,h)      ×16 multiples in [128,1280], AR preserved,
                                    only upscales below API minimum (mirrors
                                    mask_common.runware_dimensions_for_source)
  L152 read_runware_key(app_dir)    env RUNWARE_API_KEY/TOKEN → working-dir
                                    runware.key → module-dir runware.key;
                                    bare key or KEY=value lines

### GenerationCache  L189 (diffusion/)  ·  RegensCache  L238 (regens/)
  get_versions glob `{stem}_gen*.jpg` / `{stem}_regen*.png` sorted;
  save_new → next NNN zero-padded; count_versions feeds MAX_PER_STEM gate.

### ImageGenerator  L277  (local SD 1.5)
  L298 load    ControlNet softedge + SD1.5 (no safety checker/feature
       extractor) + Hyper-SD15-4steps LoRA (fuse) + Euler trailing scheduler;
       cuda→fp16+cpu_offload, else fp32; vae_slicing; xformers→attention
       slicing fallback; ALL local_files_only=True
  L381 generate(prompt,neg,edge_image,ccs,cfg,steps,seed)→PIL
  L421 unload  .cpu()+del+gc (+torch.cuda.empty_cache)

### RunwareClient  L435  (REST, schema-verified rev 3)
  L446 _image_to_data_uri    JPEG q95 RGB data URI (mask_common pattern)
  L454 generate    payload: taskType=imageInference, taskUUID=uuid4(),
       outputType="dataURI", outputFormat=PNG, **model** (NOT modelId),
       positivePrompt/negativePrompt, width/height, steps, CFGScale, seed,
       numberResults=1, includeCost, control image as
       **inputs.referenceImages=[dataURI]** (klein has NO ControlNet keys).
       Response: errors[] surfaced → imageDataURI/base64 → imageURL download.
       HTTPError body parsed for errors[0].message. Cost logged.

### GenJob  L583 (@dataclass)  — stem/file_id/edge_map/caption/ccs/cfg/steps/
       seed/neg + use_runware/runware_prompt/runware_w/h/regen_control_image

### GenerationQueue  L604  (single-threaded; one job at a time, local or API)
  L663 can_enqueue   (existing versions + queued) < MAX_PER_STEM per backend
  L691 enqueue       append + counters + _start_worker
  L751 _worker       daemon; pops until empty/cancelled
  L770 _process_local    lazy generator.load() → decode_edge_map (the import
       whose absence silently killed the queue pre-rev-1) → hesitancy clean →
       generate → gen_cache.save_new → _finish_job(…,"local")
  L805 _process_runware  prompt = job.runware_prompt (prepend+caption unit)
       → control = regen_control_image | decoded edge map →
       regens.save_new → _finish_job(…,"runware")
  callbacks: on_job_done(stem,path,backend) on_job_failed on_progress on_gen_status


## 4. BURST LABELER  ·  burst_labels.py  (442L)

  Pure string processing + math.log. No ML, no network, no Qt.

--- word lists ---
  L26 STOP_WORDS(~200)  L56 HEDGE_RESIDUE(×0.1)  L59 GENERIC_ADJ(×0.5)
  L62 AGE_WORDS(×0.2)   L66 SKIN_WORDS(×0.3)     L69 NUMBER_WORDS(×0.3)
  L73 COLORS(×1.5)      L77 DIRECTIONAL(×1.5)    L83 TECH_PHOTO(×1.5)
  L89 HIGH_SIGNAL_ADJECTIVES(survive even if frequent)
  L124 BURST_DEFAULT_NOUNS(×0.3 scene defaults)
  L152 VERB_NORMALIZE  dancing→dance … standing/sitting/performing/wearing→None
  L189 VERB_ING_EXCEPTIONS  morning/lighting/clothing/…

--- regex ---
  L202 COLOR_PAIR_RE       "red and white"→red/white
  L205 DIRECTIONAL_PAIR_RE "low angle"→low-angle, "full body"→full-body
  L210 CAMERA_COMPOUND_RE  close-up / long-exposure
  L214 _FALLBACK_HESITANCY 12 patterns (idempotent over v4-cleaned text)
  + inline gaze/pose compounds: looking-at-camera, arms-outstretched,
    eyes-closed, lying-down, hand-on-hip …

--- pipeline ---
  L236 fallback_hesitancy_strip  L244 _compound  L261 _normalize_verb
  L276 tokenize   lower→compound→stop-strip→verb-normalize
  L304 burst_keywords(captions, selected_idx, pre_stripped=True) → "12-16 words"
      weight = selected_freq × max(log(burst_size/(1+burst_count)), 0)
      rarity floored at 0.1 for bursts>20; boosts/suppressors per lists above;
      proper-noun ×2 (capitalised mid-sentence probe against raw text)
      pick: top-3 guaranteed → non-defaults → relax <30% burst-common → pad → cap 16
      degenerate (burst=1 / identical / all-zero) → verb→adj→noun priority order


## 5. SUPPORT MODULES

### cressida_masks.py (233L)
  L20 RelatedImage(path,label,category,sort_key,mask_index,is_edited,**mtime**)
  L39 discover_related(working_dir,stem) — 9 locations: masks/, masks/prompts/,
      edits/output/, edits/recipes/, editing/raws/(.xmp/.bak), generated/,
      diffusion/, regens/, lightning/(legacy), hed/
      SORT (rev 4): fixed categories by (sort_key,mask_index); generation
      categories {generated,api,lightning} STRICTLY by mtime — the strip reads
      "v4 gen, v1 gen, v5 gen, v2 regen" if that is the true history.

### cressida_hed.py (80L)
  L17 decode_edge_map(data,encoding)   hex→base64 fallback (and vice versa) → RGB PIL
  L58 save_hed_to_file(...)→path|None  writes hed/{stem}_hed.png

### cressida_xmp.py (321L)
  L79 parse_xmp   crs: settings dict   L234 parse_pp3   sections+params
  L215 PP3Data.non_default_sections    L289 find_sidecars(working_dir,stem)

### hesitancy_parser.py (208L)
  L115 HesitancyParser(workspace_dir)  rules from hesitancy.txt (lazy, locked)
  .clean_caption .display_phrases .apply_score_modifiers(caption,scores)
  → (modified, arrows{ch:"up"/"down"}, matched) — drives ScoreBar arrows and
  the negative-score bar-hiding rule.

### cressida.py (79L) + Cressida.bat
  venv detect (Scripts/ or bin/) → CRESSIDA_VENV_PYTHON env → HF cache pinned
  to ./.hf-cache + offline flags → QApplication(Fusion) → CressidaWindow(cwd|argv1).

### cressida_installer.py (1812L)  — out-of-process bootstrap
  L85 VERSION  L89 MANIFEST: 10 python packages (PyQt6, Pillow, torch+tv cu126,
  diffusers, transformers<4.52, accelerate, safetensors, huggingface_hub,
  **peft** — post-torch so pip never fetches the 2.6GB wheel) + 3 HF models
  (SD1.5 ~4.2GB, ControlNet softedge ~1.4GB, Hyper-SD LoRA ~67MB).
  Resumable downloads: aria2c(ctrl-file aware) → curl -C → urllib Range.
  Transfer archive: 7z -v4000m, includes cressida_*.py + burst_labels +
  hesitancy files; _adopt_transfer restores app files (size-equal skip,
  delete-nothing) — pack→extract→repack is lossless (circular 7z).


## 6. THREADING MODEL

  Main(Qt) ─┬─ details worker     (per nav: get_file_details → details_ready)
            ├─ files worker       (per sort/filter/search: → files_ready)
            ├─ related worker     (per selection + per gen_done: → related_ready)
            ├─ keyword worker     (per selection: burst → keywords_ready)
            ├─ keyword BATCH      (once: all captions → keywords_batch ×200)
            └─ GenerationQueue._worker (daemon; lives across jobs;
                                  local SD inference OR Runware HTTP)

  IPC: pyqtSignal only — no widget is ever touched off-main.
  Staleness: _load_gen counter; workers compare before emitting.
  DB: every _DB has its own connection, check_same_thread=False + Lock,
      PRAGMA query_only=ON (writes are structurally impossible).
  QTimers (main thread): status 50ms · marquee 70ms · trap fold 220ms anim ·
      trap pulse 50ms · flash pulses 170ms singleShots.


## 7. STATE MACHINES

### Generate button (per selected file)
```
  no file ──────────────► hidden
  edge+caption, no gen ──► SINGLE  yellow-orange ⚡ Generate (expanded, works off HED)
  local gen exists ──────► DUAL    Generate(orange)|Regen(green)
                                   unhovered → folds to 14px breathing-glow strip
                                   folded click → unfold only; segment click → action
```

### Caption section (per stem)
```
  pre-gen      caption only, verbatim, NOT editable   (1st gen = exact caption)
  post-gen     [9px prepend] ──hr── [11px caption]    one selectable unit
               dbl-click part → editor → click-off commits → per-stem override
               local gen 2+  uses caption override
               regen         sends "prepend\n\ncaption" as positivePrompt
```

### Sort dropdown
```
  user sort (6) ──2+ chars typed──► "Search Label"/"Search Caption" pseudo-entry
       ▲                                   │
       └――― text cleared (restore prior) ――┘
       └――― user picks different sort: search clears, NEW sort kept
  "Edited only" checkbox exists ⇔ sort == Edited First
```

### Tree row icon (col 2)
```
  no artifacts → ""        else newest-by-mtime of
  diffusion/{stem}_gen*.jpg vs regens/{stem}_regen*.png → ⚡ | ☁
  (live: _queue_job_done sets directly; restart: _gen_mark_for re-derives)
```


## 8. NON-OBVIOUS BEHAVIOURS / GOTCHAS  (read before editing)

1. **Cressida never writes ingest.db or edit.db.** `PRAGMA query_only=ON` at
   connection level. Outputs go only to `diffusion/`, `regens/`, `hed/`.
2. **`decode_edge_map` import in cressida_generation.py is load-bearing.**
   The queue worker calls it directly; removing the import resurrects the
   silent "Generate hangs forever" NameError crash (pre-rev-1 bug).
3. **The trapezoid is a child of the canvas QLabel.** Any code path that
   calls `_canvas.setText/clear/setPixmap` must end by re-asserting
   `_position_trap()` (already done in `_show_image`) or the generate
   buttons visually vanish — this was the "No image hides the buttons" bug.
4. **stretchLastSection OFF in Description mode is deliberate.** With it on,
   hiding the Score column dumps its width onto the LAST visible column —
   the ⚡ column balloons (rev-5 bug). Toggle OFF restores it.
5. **⚡/☁ is decided by mtime, not by cache priority.** `_gen_mark_for`
   compares newest artifacts; checking `has_generation()` first regresses
   every regenerated file back to ⚡ on restart (rev-6 bug).
6. **Generation thumbnails sort by mtime on purpose** — true generation
   history order ("v4, v1, v5, v2 regen"), version numbers intentionally do
   NOT impose order. Don't "fix" the sort in discover_related.
7. **The first generation always uses the Florence caption verbatim.**
   PromptUnit refuses edits pre-gen by design (`_on_edit_requested` gate).
   Overrides only exist for generations 2+ and are non-persistent (per-stem
   dicts, gone on restart).
8. **Runware schema:** `model` not `modelId`; `outputType` ∈
   {URL, base64Data, dataURI} (never "DATA_URL"); the guide image rides in
   `inputs.referenceImages` — klein 4B has no controlImage/controlModel keys.
   Dimensions: ×16 multiples in [128, 1280].
9. **The pseudo sort entries are self-removing.** "Search Label"/"Search
   Caption" are added with blocked signals and stripped on restore; any code
   reading `_sort_combo.currentText()` for ordering must fall through to
   `_sort_before_search` (as `_apply_sort` does).
10. **The flash re-locates its row every pulse.** A refresh/re-sort mid-flash
    would otherwise pulse the wrong file; never cache the row index.
11. **The marquee mutates item text.** `_stop_tree_marquee` restores via
    `_tree_label_for`; any new code path that repopulates the tree must call
    `_stop_tree_marquee()` first (as `_populate_tree` does).
12. **Schema tolerance is the DB layer's whole identity.** `_ing_col` emits
    `DEFAULT as col` for missing columns; never write a SELECT against
    ingest.db/edit.db with bare column names.
13. **`_load_gen` guards every worker emit.** Bump it before spawning a
    replacement worker, compare it before emitting — stale results from slow
    DB reads are dropped, not raced.
14. **HF offline is set in three places** (cressida.py, Cressida.bat,
    cressida_generation.py header) because each can be the first import site.
    Removing any one re-enables phone-home in some launch path.
15. **Seed Random is checked by default** (rev 4); the incrementing counter
    branch only runs when unticked. Both _do_generate and _do_regenerate
    have their own copy of the branch — change both.
16. **`runware_dimensions` caps at 1280, not 2048** — matches the proven
    mask-module behaviour; the API max is 2048 but quality/cost tuning says
    shrink-to-1280, never upscale above the 128 minimum.
17. **PromptUnit block tagging depends on the `<hr>` rendering as an empty
    block** (`userState` 0 separator). Changing the HTML structure breaks
    double-click routing — re-test `_UnitView.mouseDoubleClickEvent`.


## 9. BUG-SWEEP FIXES applied (rev 1 → rev 6)

| # | Rev | File | Bug | Fix |
|---|-----|------|-----|-----|
| FIX-1 | 1 | cressida_generation.py | `decode_edge_map` used in `_process_local`/`_process_runware` but never imported → queue thread died with NameError on first job; GUI showed Generate "hanging" forever | module-level `from cressida_hed import decode_edge_map` |
| FIX-2 | 1 | cressida_installer.py | `peft` missing from manifest → diffusers `ValueError: PEFT backend is required` loading Hyper-SD LoRA | added to MANIFEST, installed post-torch; pkg-count log derives from manifest |
| FIX-3 | 2 | cressida_app.py | stale/relative `preview_path` from ingest machine → "No image DSC_xxxx" | `_resolve_path` re-resolves against working dir + previews/ jpg/ thumbs/ by basename; all-modes fallback before giving up |
| FIX-4 | 2 | cressida_app.py | canvas `setText` orphaned the trapezoid overlay → generator buttons disappeared | `_position_trap()`+`_update_gen_button()` re-asserted after every `_show_image` |
| FIX-5 | 2 | cressida_app.py | AI score rows rendered empty bars for missing/negative channels | bars `hide()` entirely; section shrinks; `set_has_data(shown>0)` |
| FIX-6 | 3 | cressida_generation.py | Runware send failed: `modelId`, `outputType:"DATA_URL"`, nonexistent `controlImage`/`controlModel` keys | rewrote to documented schema: `model`, `dataURI`, `inputs.referenceImages`, uuid4 taskUUID, error-body parsing |
| FIX-7 | 3 | cressida_app.py | new generation not in thumbnail strip until click-off/on | `_on_gen_done` re-runs `discover_related` immediately |
| FIX-8 | 5 | cressida_app.py | ⚡ column ballooned in Description mode (hidden Score width dumped via stretchLastSection) | stretch-last OFF in desc mode; col-0 Stretch, ⚡ Fixed 25px min-clamped |
| FIX-9 | 5 | cressida_app.py | lightning column missing at first launch until Description toggled off/on | header resize MODES instead of manual pixel widths (viewport width is 0 at startup) |
| FIX-10 | 6 | cressida_app.py | restart reverted ☁ rows to ⚡ (`has_generation` checked before `has_regen`) | `_gen_mark_for`: newest artifact mtime wins |
| FIX-11 | 4 | cressida_app.py | marquee only scrolled the selected row; hovering another row stayed still | any hovered row marquees; selected-state irrelevant to motion |
| FIX-12 | 4 | cressida_app.py | prepend+caption not selectable as one unit (two separate labels) | PromptUnit rebuilt as single read-only QTextEdit; selection crosses divider; Ctrl+C no-selection copies unit |


## 10. CHANGE RECIPES

- **Add a score channel.** `SCORE_CHANNELS` (cressida_db L151) + column in
  previews; BAR_CHANNELS/ScoreBar pick it up automatically; check
  `hesitancy_parser.apply_score_modifiers` mapping.
- **Swap the Runware model.** Env `RUNWARE_MODEL` (no code change), or
  DEFAULT_RUNWARE_MODEL L64. If the model needs ControlNet-style keys instead
  of referenceImages, branch in `RunwareClient.generate` — don't overwrite
  the klein path.
- **Change the prepend instruction.** DEFAULT_PREPEND (cressida_app L720).
  Per-session edits already flow through `_prepend_overrides`.
- **Add a search side.** Extend `_search_side` values, a third toggle in
  `_build_left_dock`, a branch in `_apply_search` + `_update_search_highlights`,
  and a pseudo-entry name in BOTH `_show_search_dropdown_label` and
  `_restore_sort_dropdown`.
- **Tune the labeler.** Word lists/boosts in burst_labels L26-199; algorithm
  in `burst_keywords` L304. Validate against the Korean-dance burst in
  `__main__` — all 5 frames must stay distinct.
- **Add a related-file source.** New block in `discover_related` with a
  sort_key; if it's a generation type, add its category to GEN_CATS so it
  joins the mtime ordering.
- **New view mode.** `_view_mode` values + `_show_image` chain +
  `_mode_available` + `_cycle_view` order.
- **More per-stem versions.** MAX_PER_STEM (cressida_generation L52) — gate
  counts existing+queued per backend separately.
- **Persist prompt overrides.** Today `_caption_overrides`/`_prepend_overrides`
  are session-only dicts by stem. To persist, serialise them to a JSON
  sidecar in working_dir — do NOT write them into ingest.db/edit.db (read-only
  contract, gotcha #1).


## 11. QUICK SYMBOL LOCATOR  (grep targets)

```
_master_sheet / ScoreBar / TrapezoidGenButton / HighlightDelegate
    → cressida_app.py        (visual primitives)
PromptUnit / _UnitView / _CommitTextEdit / DEFAULT_PREPEND / unit_text
    → cressida_app.py        (caption unit)
_on_desc_toggled / _tree_label_for / _start_tree_marquee / _tick_tree_marquee
    → cressida_app.py        (description mode)
_apply_search / _set_search_side / _show_search_dropdown_label / _caption_search_map
    → cressida_app.py        (search)
_gen_mark_for / _on_gen_flash / _queue_job_done / _update_gen_button
    → cressida_app.py        (gen status + flash)
_show_image / _resolve_path / _position_trap / _cycle_view
    → cressida_app.py        (canvas)
_do_generate / _do_regenerate / _ensure_gen / _prompt_runware_key
    → cressida_app.py        (gen actions)
CressidaDB / FileRow / get_file_list / get_caption_rows / get_burst_captions / _ing_col
    → cressida_db.py
ImageGenerator / RunwareClient / GenerationQueue / GenJob / MAX_PER_STEM
    → cressida_generation.py
GenerationCache / RegensCache / runware_dimensions / read_runware_key
    → cressida_generation.py
burst_keywords / VERB_NORMALIZE / BURST_DEFAULT_NOUNS / tokenize
    → burst_labels.py
discover_related / RelatedImage / GEN_CATS(mtime sort)
    → cressida_masks.py
decode_edge_map / save_hed_to_file
    → cressida_hed.py
parse_xmp / parse_pp3 / find_sidecars / non_default_sections
    → cressida_xmp.py
HesitancyParser / clean_caption / apply_score_modifiers / display_phrases
    → hesitancy_parser.py
MANIFEST / _adopt_transfer / _resumable_download_wheel / _find_7z
    → cressida_installer.py
```


## 12. CONFIG FLOW (prompt override)

  PromptUnit dbl-click → editor → focus-out commit → changed signal
    → _on_prompt_unit_changed → _caption_overrides[stem]/_prepend_overrides[stem]
      → _do_generate (gen 2+): caption=_caption_overrides.get(stem) or fd.caption
        → GenJob.caption → _process_local → hesitancy.clean_caption → SD1.5
      → _do_regenerate: prompt=f"{prepend}\n\n{caption}"
        → GenJob.runware_prompt → _process_runware → RunwareClient.generate
          → payload.positivePrompt   (prepend rides as the API instruction)

## 13. CONFIG FLOW (search)

  QLineEdit.textChanged → _on_search_changed
    ≥2 chars: side==label → _start_keyword_batch (ensure labels)
              _show_search_dropdown_label (pseudo-entry, signals blocked)
              _refresh_files → worker → _apply_filter → _apply_search
                label:   _keyword_cache[file_id] AND-match
                caption: _caption_search_map (one query, lazy) AND-match
              _update_search_highlights
                label → HighlightDelegate.set_terms(terms, GREEN)
                caption → _show_caption → _caption_search_html (BLUE spans)
    <2 chars: _restore_sort_dropdown (prior sort) → _refresh_files
  hover row + active label search → _start_tree_marquee offset pre-spun to hit
