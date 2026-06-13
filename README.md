# Cressida — Dark-Glass Viewer
---

A Qt6-based desktop viewer and dual-backend image generation cockpit built over the Latent Vision Studio (LVS) photo databases. Designed to let you visually inspect editing choices your AI made without having to dig through endless logs.

### Key Workflow & Design Intent
- **Log-Free Verification** — View the choices made by upstream edit/masking pipelines (Batonpass/Rifinire) without digging through text logs.
- **Aesthetic Variation Sandbox** — Using a softedge map of the original image, create endless variations with custom color schemes and choices via local and API-driven generation backends.
- **Deterministic Guidance Loop** — Points downstream editing AI modules to a generated mockup (featuring your preferred colors) as a reference/guide to edit and mask the real image through a deterministic path.


```
┌─────────────────────────────────────────────────────────────┐
│   cressida_app.py           [Presentation Layer]            │
│   ─────────────────────────────────────────────────────────  │
│   Qt6 GUI • Custom Canvas • Trapezoid Buttons • Queue UI    │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│   cressida_db.py            [Data Access Layer]             │
│   ─────────────────────────────────────────────────────────  │
│   CressidaDB Interface • Ingest & Edit DBs • Column Tolerance│
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│   cressida_generation.py    [Generation Layer]              │
│   ─────────────────────────────────────────────────────────  │
│   Local SD 1.5 + Hyper-SD • Runware FLUX.2 API Client        │
└─────────────────────────────────────────────────────────────┘
```

---

| Component | Role | Status | Notes |
|---|---|---|---|
| **Browse** | Tree-based photo explorer with burst grouping | ✅ Stable | Custom highlight delegates, 2-char searches |
| **Inspect** | Exif details, collapsible sections, shrinking score bars | ✅ Stable | Captions editable post-gen via prompt overrides |
| **View** | Main canvas displaying previews, generated files, or HED | ✅ Stable | Auto-resolves stale paths, cycles view modes |
| **Generate** | Background worker queue for local SD 1.5 and Runware | ✅ Stable | Single worker thread, lock-safe database operations |

---

### Core Capabilities

- **Adaptive Image Browsing** — Multi-column list with burst keyword grouping (TF-IDF CPU-based engine), instant prefix highlight matching, and offline-gen indicators (`⚡` / `☁`).
- **Dynamic Aesthetic Inspecting** — Displays EXIF metadata, sidecar files (XMP, PP3), and 6 distinct aesthetic score channels (overall, quality, composition, lighting, color, dof, content) with automatic hiding for null/negative values.
- **Tri-Mode Canvas Viewer** — Cycle through preview JPEGs, edge maps (decoded HED format), or generated versions via the spacebar, with path resolution fallback for offline drives.
- **Dual-Backend Generation** —
  - *Local Mode*: Stable Diffusion 1.5 + ControlNet Softedge + Hyper-SD 4-step LoRA.
  - *API Mode*: Runware FLUX.2 [klein] 4B generator via custom REST payload.

---

### Directory Structure

Cressida runs off a specified directory containing SQLite databases and photo caches:

```
working_dir/
├── ingest.db            # READ-ONLY input (files, previews, bursts, sessions)
├── edit.db              # READ-ONLY input (edits, mask_prompts, recognise, edit_job)
├── previews/            # Fallback preview JPEGs (searched when database paths are stale)
├── masks/               # Mask JPEGs and edit macro prompts
├── diffusion/           # OUTPUT local SD 1.5 results ({stem}_gen{NNN}.jpg)
├── regens/              # OUTPUT Runware FLUX.2 results ({stem}_regen{NNN}.png)
├── hed/                 # Saved HED edge map outputs ({stem}_hed.png)
├── hesitancy.txt        # Optional caption filters and score modification rules
├── runware.key          # Optional API key (bare key or KEY=value lines)
└── .hf-cache/           # Offline HuggingFace cache directory (HF_HUB_OFFLINE=1)
```

---

### System Requirements

#### Minimum
- Python 3.9+
- 8 GB RAM
- 6 GB disk (local models & cached weights)
- Modern CPU for GUI and TF-IDF processing

#### Recommended
- NVIDIA GPU with CUDA compatibility (for local SD 1.5 pipeline acceleration)
- 16 GB RAM
- SSD storage for preview and output caches

---

### Dependencies

Local package requirements managed by the setup bootstrapper:
```
# Core GUI
PyQt6 Pillow
# AI Inference & Hardware acceleration
torch torchvision diffusers transformers accelerate safetensors huggingface_hub peft
```

---

### Installation & Launch

#### Linux (Manual)
```bash
# 1. Clone LVS_Viewer into your workspace
cd /home/user/Documents/new/LVS_Viewer

# 2. Set up virtual environment and install packages
python3 -m venv venv
source venv/bin/activate
pip install PyQt6 Pillow
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121
pip install diffusers transformers accelerate safetensors huggingface_hub peft

# 3. Launch Cressida (automatically enforces offline HuggingFace environment)
python cressida.py
```

#### Windows (Bootstrapped)
Run the automated installer wrapper to set up the runtime environment, dependencies, and download necessary model weights:
```cmd
Cressida.bat
```

---

### UI Controls & Keyboard Shortcuts

| Action | Shortcut / Trigger | Description |
|---|---|---|
| **Navigate** | `Left` / `Right` Arrow keys | Step to previous or next file in the active tree list |
| **Jump** | `Home` / `End` | Navigate directly to the first or last file in the list |
| **Cycle View** | `Spacebar` | Toggle through Preview ↔ Generated ↔ Edge canvas modes |
| **Generate (Local)** | `G` key / Trapezoid Left Click | Run local SD 1.5 generation queue on current file's HED map |
| **Regenerate (API)** | `R` or `Enter` / Trapezoid Right Click | Run Runware FLUX.2 API generation using local gen as reference |
| **Unload Models** | `Ctrl + U` | Free local PyTorch GPU VRAM cache |
| **Aesthetic Presets**| Keys `1` through `5` | Apply aesthetic score slider presets |
| **Quit** | `Ctrl + Q` | Close application window safely |

---

### UI State Mechanics

#### 1. The Trapezoid Cockpit
```
  [No File Selected] ───► Hidden
  [Edge + Caption]  ───► Single State: Yellow "⚡ Generate" button (enqueues local SD)
  [Local Gen Exists] ───► Dual State: Split "Generate (Left)" & "Regen (Right)"
                          └─ Unhovered: Folds to a 14px breathing-glow strip
                          └─ Click: Unfolds on first click, triggers segment action on second
```

#### 2. The Selective Prompt Unit
```
  [Pre-Generation]  ───► Florence caption is verbatim and non-editable.
  [Post-Generation] ───► Interactive unit rendered as:
                          [Prepend Instruction]
                          ──────────────────────────
                          [Florence Caption]
                          └─ Double-click either segment to edit.
                          └─ Commit by clicking off (focus out).
                          └─ Generates 2+ use overrides; Runware sends combined positive prompt.
```

---

### Developer Gotchas & Architectural Rules

> [!IMPORTANT]
> Keep these constraints in mind before modifying or refactoring codebase modules:

1. **Read-Only Database Contract**: Cressida operates entirely as a viewer. It must *never* perform write queries to `ingest.db` or `edit.db`. Database handles are configured with `PRAGMA query_only=ON`.
2. **Load-Bearing HED Import**: Do not clean up the `decode_edge_map` import in `cressida_generation.py`. It is invoked dynamically by the queue background thread; omitting it causes silent generation failures.
3. **Canvas Ownership of Trapezoid**: The TrapezoidGenButton widget is a child of the `_canvas` QLabel. Calling methods like `.setText()`, `.clear()`, or `.setPixmap()` on the canvas destroys or masks this button. Always call `_position_trap()` and `_update_gen_button()` following canvas modifications.
4. **Description Mode Column Restraints**: Keep `stretchLastSection` set to `OFF` while in description mode. Toggling it `ON` causes hidden aesthetic score column widths to expand the status indicator column, breaking the panel layout.
5. **MTime-Based Version Order**: Offline/Online state indicators (`⚡` / `☁`) and the thumbnail gallery strip are sorted strictly by file modification time (`mtime`). Do not implement alphanumeric version ordering, as it breaks the chronological history display.
6. **Prompt Override Lifespan**: Caption and prepend overrides are kept in-memory only and are discarded on application exit. Do not write them back to SQLite. If persistence is needed, implement a JSON sidecar system.

---

### License
```
AGPLv3 — GNU Affero General Public License v3
Copyright (C) 2026 ArcticWinter
```
