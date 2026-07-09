#!/usr/bin/env python3
"""
LVS_viewer_install.py — LVS Viewer Installer
AGPL v3 · ArcticWinter

Hardened installer for the LVS Viewer. Renamed from cressida_installer.

What this installer downloads (PC #1 / "online" install):
  pip:  PyQt6, Pillow, torch+CUDA, torchvision+CUDA, diffusers, transformers,
        accelerate, safetensors, huggingface_hub, peft
  AI:   SD 1.5 (~4.2 GB), ControlNet softedge (~1.4 GB), Hyper-SD LoRA (~67 MB)

Download chain: aria2c (16 connections, live progress) → curl → urllib.
PyTorch CUDA wheels are fetched via aria2/curl/urllib (resumable), never pip's
downloader, so an interrupted run resumes from downloads\\wheels.

Transfer to PC #2 — the archive is now a PURE BINARY PAYLOAD:
  • .hf-cache/hub/...           (all AI models, no re-download)
  • venv/Lib/site-packages/...  (torch / PyQt6 / diffusers / ... — no re-download)
  • _transfer_meta.json         (Python version + platform, so PC #2 can detect mismatches)
It deliberately does NOT carry app source, logs, .txt mirrors, the installer
script, or launchers — those are small text files you copy over yourself. The
old design zipped editable .txt/.py files with -ssw (compress-open-files), which
was the root cause of the recurring "Data Error : cressida_installer.txt" CRC
corruption. This version removes -ssw, ships only binaries, and TESTS every
archive with `7z t` before trusting it.

PC #2 workflow:
  1. Copy these next to the .7z parts (manually, they are tiny text files):
        LVS_viewer_install.py, LVS_viewer_install.bat, LVS_Viewer.bat,
        viewer_gui.py, viewer_cli.py + viewer_*.py app modules / .ui / .qss
  2. Double-click LVS_viewer_install.bat.
     → creates a fresh venv, merges the payload's site-packages into it,
       merges the HF cache, verifies everything imports. No large downloads.

Usage:
    python LVS_viewer_install.py              # full install
    python LVS_viewer_install.py --audit      # report what's present
    python LVS_viewer_install.py --packages   # pip only
    python LVS_viewer_install.py --models     # models only
    python LVS_viewer_install.py --package    # create transfer archive
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import urllib.parse
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Reconfigure stdout/stderr to use UTF-8 with replacement for invalid characters.
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ── Paths ───────────────────────────────────────────────────────────────

REAL_SCRIPT_DIR = Path(__file__).resolve().parent
RUN_DIR = Path.cwd().resolve()
APP_FOLDER_NAME = "LVS_Viewer"

VERSION = "2.0.0-lvs-venv-transfer"

# Module-level (immutable) constants.
# NOTE: these used to be mutable class attributes (a set and a list), which is a
# classic Python anti-pattern (mutable class-level state shared across all
# instances). They are now immutable tuples at module scope.
TORCH_PKGS: Tuple[str, ...] = ("torch", "torchvision")

CUDA_INDEXES: Tuple[Tuple[str, str], ...] = (
    ("cu126", "https://download.pytorch.org/whl/cu126"),
    ("cu128", "https://download.pytorch.org/whl/cu128"),
    ("cu124", "https://download.pytorch.org/whl/cu124"),
    ("cu121", "https://download.pytorch.org/whl/cu121"),
)


def _choose_install_dir() -> Path:
    """Install directly into the directory the installer is run from.

    Set LVS_INSTALL_DIR to override. By default this uses the current working
    directory itself. That means venv, .hf-cache, downloads, launchers, and
    transfer archives are created/detected in the folder where the user runs
    LVS_viewer_install.bat / python installer from.
    """
    override = os.environ.get("LVS_INSTALL_DIR", os.environ.get("CRESSIDA_INSTALL_DIR", "")).strip()
    if override:
        return Path(override).expanduser().resolve()
    return RUN_DIR


SCRIPT_DIR = _choose_install_dir()
if platform.system() == "Windows":
    VENV_PY = SCRIPT_DIR / "venv" / "Scripts" / "python.exe"
else:
    VENV_PY = SCRIPT_DIR / "venv" / "bin" / "python"
VENV_DIR = SCRIPT_DIR / "venv"
HF_CACHE = SCRIPT_DIR / ".hf-cache"
DL_DIR = SCRIPT_DIR / "downloads"


def _site_packages_rel() -> Path:
    """Relative path of the venv site-packages dir (platform-aware)."""
    if platform.system() == "Windows":
        return Path("venv") / "Lib" / "site-packages"
    py = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return Path("venv") / "lib" / py / "site-packages"


SITE_PKG_REL = _site_packages_rel()
SITE_PKG_DIR = SCRIPT_DIR / SITE_PKG_REL

for d in (SCRIPT_DIR, HF_CACHE, DL_DIR):
    d.mkdir(parents=True, exist_ok=True)

os.environ["HF_HOME"] = str(HF_CACHE)
os.environ["HF_HUB_CACHE"] = str(HF_CACHE / "hub")
os.environ["TRANSFORMERS_CACHE"] = str(HF_CACHE / "transformers")

# ── Manifest ────────────────────────────────────────────────────────────

MANIFEST: Dict[str, Any] = {
    "version": VERSION,
    "python_packages": {
        "PyQt6":         {"pip": "PyQt6",         "import": "PyQt6",         "desc": "Qt6 GUI framework"},
        "Pillow":        {"pip": "Pillow",        "import": "PIL",           "desc": "Image processing"},
        "torch":         {"pip": "torch",         "import": "torch",
                          "index": "https://download.pytorch.org/whl/cu126",
                          "desc": "PyTorch CUDA (~2.5 GB)"},
        "torchvision":   {"pip": "torchvision",   "import": "torchvision",
                          "index": "https://download.pytorch.org/whl/cu126",
                          "desc": "TorchVision CUDA"},
        "diffusers":     {"pip": "diffusers>=0.25", "import": "diffusers",  "desc": "SD pipeline"},
        "transformers":  {"pip": "transformers>=4.45,<4.52.0",
                          "import": "transformers", "desc": "Tokenizer (diffusers dep)"},
        "accelerate":    {"pip": "accelerate",    "import": "accelerate",    "desc": "Device dispatch"},
        "safetensors":   {"pip": "safetensors",   "import": "safetensors",   "desc": "Model loading"},
        "huggingface_hub":{"pip": "huggingface_hub","import": "huggingface_hub","desc": "HF Hub client"},
        "peft":          {"pip": "peft",          "import": "peft",
                          "desc": "PEFT backend (required by diffusers to load Hyper-SD LoRA)"},
    },
    "hf_models": {
        "sd15": {
            "model_id": "stable-diffusion-v1-5/stable-diffusion-v1-5",
            "files": [
                "model_index.json",
                "scheduler/scheduler_config.json",
                "text_encoder/config.json",
                "text_encoder/model.safetensors",
                "tokenizer/merges.txt",
                "tokenizer/special_tokens_map.json",
                "tokenizer/tokenizer_config.json",
                "tokenizer/vocab.json",
                "unet/config.json",
                "unet/diffusion_pytorch_model.safetensors",
                "vae/config.json",
                "vae/diffusion_pytorch_model.safetensors",
            ],
            "total_mb": 4200,
            "desc": "Stable Diffusion 1.5 (~4.2 GB)",
        },
        "controlnet-softedge": {
            "model_id": "lllyasviel/control_v11p_sd15_softedge",
            "files": ["config.json", "diffusion_pytorch_model.safetensors"],
            "total_mb": 1440,
            "desc": "ControlNet softedge (~1.4 GB)",
        },
        "hyper-sd-lora": {
            "model_id": "ByteDance/Hyper-SD",
            "files": ["Hyper-SD15-4steps-lora.safetensors"],
            "total_mb": 67,
            "desc": "Hyper-SD 4-step LoRA (~67 MB)",
        },
    },
}

# ── Helpers ─────────────────────────────────────────────────────────────

def human(n: float) -> str:
    for u in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024:
            return f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PB"

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _detect_nvidia_gpu_names() -> List[str]:
    """Detect NVIDIA adapters even when nvidia-smi is missing from PATH."""
    names: List[str] = []

    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            r = _run([smi, "--query-gpu=name", "--format=csv,noheader"],
                     capture_output=True, text=True, timeout=15, check=False)
            if r.returncode == 0:
                names += [x.strip() for x in r.stdout.splitlines() if x.strip()]
        except Exception:
            pass

    if platform.system() == "Windows":
        probes = [
            ["wmic", "path", "win32_VideoController", "get", "name"],
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
             "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }"],
        ]
        for cmd in probes:
            try:
                r = _run(cmd, capture_output=True, text=True, timeout=20, check=False)
                if r.returncode == 0 and r.stdout:
                    for line in r.stdout.splitlines():
                        line = line.strip()
                        if line and line.lower() != "name" and "nvidia" in line.lower():
                            names.append(line)
            except Exception:
                pass
            if names:
                break

    out: List[str] = []
    seen = set()
    for n in names:
        k = n.lower()
        if k not in seen:
            seen.add(k)
            out.append(n)
    return out


def _has_nvidia_gpu() -> bool:
    return bool(_detect_nvidia_gpu_names())

def _run(cmd, **kw):
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    kw.setdefault("env", env)
    kw.setdefault("timeout", 7200)
    return subprocess.run(cmd, **kw)

def _find_winget() -> bool:
    if shutil.which("winget"):
        return True
    local = os.environ.get("LOCALAPPDATA", "")
    wa = Path(local) / "Microsoft" / "WindowsApps" / "winget.exe"
    if wa.exists():
        os.environ["PATH"] = str(wa.parent) + os.pathsep + os.environ.get("PATH", "")
        return True
    return False


def _refresh_tool_paths():
    """Add common installer locations to this process PATH after winget installs."""
    paths = []
    if platform.system() == "Windows":
        paths += [
            r"C:\Program Files\7-Zip",
            r"C:\Program Files (x86)\7-Zip",
            r"C:\Program Files\aria2",
            r"C:\Program Files (x86)\aria2",
        ]
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            paths.append(str(Path(local) / "Microsoft" / "WindowsApps"))
    for path in paths:
        if Path(path).exists() and path not in os.environ.get("PATH", ""):
            os.environ["PATH"] = path + os.pathsep + os.environ.get("PATH", "")


def _find_7z() -> Optional[str]:
    _refresh_tool_paths()
    for n in ("7z", "7z.exe", "7za", "7za.exe"):
        p = shutil.which(n)
        if p:
            return p
    if platform.system() == "Windows":
        for c in [r"C:\Program Files\7-Zip\7z.exe",
                  r"C:\Program Files (x86)\7-Zip\7z.exe"]:
            if Path(c).exists():
                parent = str(Path(c).parent)
                if parent not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = parent + os.pathsep + os.environ.get("PATH", "")
                return c
    return None


def _winget_install(wid: str, label: str, timeout: int = 900) -> bool:
    if not _find_winget():
        return False
    cmd = ["winget", "install", "--id", wid, "-e", "--source", "winget",
           "--accept-package-agreements", "--accept-source-agreements",
           "--disable-interactivity"]
    rc, last = _run_streaming(cmd, f"winget install {label}", timeout=timeout)
    _refresh_tool_paths()
    if rc != 0:
        print(f"  ~ winget {label} failed (exit {rc}) {last[:120]}")
        return False
    return True


# ═══════════════════════════════════════════════════════════════════════
# DOWNLOAD ENGINE
# ═══════════════════════════════════════════════════════════════════════

def hf_url(model_id: str, filename: str) -> str:
    return f"https://huggingface.co/{model_id}/resolve/main/{filename}"


def _get_remote_size(url: str) -> int:
    """Get Content-Length via HEAD request. 0 if unknown."""
    try:
        from urllib.request import urlopen, Request
        req = Request(url, method="HEAD")
        req.add_header("User-Agent", "lvs-installer/2.0")
        with urlopen(req, timeout=30) as resp:
            cl = resp.headers.get("Content-Length")
            if cl:
                return int(cl)
    except Exception:
        pass
    return 0


def _show_bar(current: int, total: int, speed: float, prefix: str = "    "):
    """Print an in-place progress bar."""
    if total > 0:
        pct = min(int(current * 100 / total), 100)
        bw = 25
        filled = pct * bw // 100
        bar = "\u2588" * filled + "\u2591" * (bw - filled)
        if speed > 0:
            rem = max(total - current, 0)
            eta = int(rem / speed)
            m, s = divmod(eta, 60)
            sys.stdout.write(
                f"\r{prefix}[{bar}] {pct:3d}% "
                f"{human(current)}/{human(total)} "
                f"{human(speed)}/s ETA {m}:{s:02d}  "
            )
        else:
            sys.stdout.write(
                f"\r{prefix}[{bar}] {pct:3d}% "
                f"{human(current)}/{human(total)}  "
            )
    elif current > 0:
        sys.stdout.write(
            f"\r{prefix}\u2193 {human(current)} {human(speed)}/s  "
        )
    sys.stdout.flush()


def _show_step(current: int, total: int, label: str = "", prefix: str = "    "):
    """Progress bar for known step counts."""
    total = max(total, 1)
    current = min(max(current, 0), total)
    pct = int(current * 100 / total)
    bw = 25
    filled = pct * bw // 100
    bar = "\u2588" * filled + "\u2591" * (bw - filled)
    sys.stdout.write(f"\r{prefix}[{bar}] {pct:3d}% {current}/{total} {label:<40}")
    sys.stdout.flush()


def _run_streaming(cmd, label: str, timeout: int = 7200, cwd: Optional[Path] = None, parse_percent: bool = False) -> Tuple[int, str]:
    """Run a command with a single clean status line."""
    import queue
    import threading

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    last = ""
    start = time.time()
    spinner = "|/-\\"
    pct_seen: Optional[int] = None

    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            cwd=str(cwd) if cwd else None, env=env
        )
    except Exception as e:
        print(f"\r    \u2717 {label}: {e}                                     ")
        return -1, str(e)

    q: "queue.Queue[Optional[str]]" = queue.Queue()

    def _reader():
        try:
            assert proc.stdout is not None
            buf = ""
            while True:
                ch = proc.stdout.read(1)
                if ch == "":
                    break
                if ch in ("\r", "\n"):
                    if buf.strip():
                        q.put(buf.strip())
                    buf = ""
                else:
                    buf += ch
                    if len(buf) > 500:
                        q.put(buf.strip())
                        buf = ""
            if buf.strip():
                q.put(buf.strip())
        finally:
            q.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    reader_done = False
    last_draw = 0.0

    while True:
        try:
            item = q.get(timeout=0.1)
        except queue.Empty:
            item = ""

        if item is None:
            reader_done = True
        elif item:
            cleaned = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", item).strip()
            if cleaned:
                last = cleaned
                if parse_percent:
                    matches = re.findall(r"(?<![A-Za-z0-9_.-])(\d{1,3})%(?![A-Za-z0-9])", cleaned)
                    if matches:
                        pct_seen = max(0, min(100, int(matches[-1])))

        now = time.time()
        if now - last_draw >= 0.2 or reader_done:
            elapsed = int(now - start)
            if pct_seen is not None:
                bw = 25
                filled = pct_seen * bw // 100
                bar = "\u2588" * filled + "\u2591" * (bw - filled)
                sys.stdout.write(f"\r    [{bar}] {pct_seen:3d}% {label}: {last[:64]:<64}")
            else:
                spin = spinner[elapsed % len(spinner)]
                tail = f": {last[:76]}" if last else ""
                sys.stdout.write(f"\r    {spin} {label} ({elapsed}s){tail:<86}")
            sys.stdout.flush()
            last_draw = now

        if proc.poll() is not None and reader_done:
            break
        if time.time() - start > timeout:
            proc.kill()
            print(f"\r    \u2717 {label}: timed out after {timeout}s{'':<60}")
            return -9, last

    rc = proc.wait()
    print("\r" + " " * 160 + "\r", end="")
    return rc, last


def _run_passthrough(cmd, label: str, timeout: int = 7200, cwd: Optional[Path] = None) -> Tuple[int, str]:
    """Run a console command directly so native progress bars stay intact."""
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    print(f"    \u2192 {label}")
    try:
        r = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, cwd=str(cwd) if cwd else None,
            env=env, timeout=timeout, check=False
        )
        return r.returncode, ""
    except subprocess.TimeoutExpired:
        print(f"    \u2717 {label}: timed out after {timeout}s")
        return -9, "timeout"
    except Exception as e:
        print(f"    \u2717 {label}: {e}")
        return -1, str(e)


def _run_quiet_spinner(cmd, label: str, timeout: int = 7200, cwd: Optional[Path] = None, size_glob: Optional[str] = None) -> Tuple[int, str]:
    """Run noisy tools quietly with a clean Hermes-style status line.

    If `size_glob` is set (a glob like "out.7z*"), the spinner additionally
    monitors the total size of matching files in `cwd` and reports MB/s +
    current size — used so archive compression shows throughput instead of a
    bare elapsed timer.
    """
    import queue
    import threading

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    spinner = "\u280b\u280c\u2807\u2838\u283c\u2834\u2826\u2827\u2807\u280f"
    start = time.time()
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", cwd=str(cwd) if cwd else None, env=env
        )
    except Exception as e:
        print(f"    \u2717 {label}: {e}")
        return -1, str(e)

    q: "queue.Queue[Optional[str]]" = queue.Queue()

    def _reader():
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                q.put(line)
        finally:
            q.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    tail = ""
    done = False

    def _size_total() -> int:
        if not size_glob or cwd is None:
            return 0
        tot = 0
        for p in Path(cwd).glob(size_glob):
            try:
                tot += p.stat().st_size
            except OSError:
                pass
        return tot

    # Rolling window for compression throughput.
    sz_samples: List[Tuple[float, int]] = []

    while True:
        try:
            item = q.get(timeout=0.2)
        except queue.Empty:
            item = ""
        if item is None:
            done = True
        elif item:
            clean = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", item).strip()
            if clean:
                if not clean.startswith(("A ", "Compressing ", "Extracting ", "Testing ", "U - ", "I - ")):
                    tail = clean[-70:]
        now = time.time()
        elapsed = int(now - start)
        spin = spinner[elapsed % len(spinner)]
        if size_glob and cwd is not None:
            cur = _size_total()
            sz_samples.append((now, cur))
            cutoff = now - 15
            sz_samples[:] = [(t, s) for t, s in sz_samples if t > cutoff]
            if len(sz_samples) >= 2:
                dt = sz_samples[-1][0] - sz_samples[0][0]
                ds = sz_samples[-1][1] - sz_samples[0][1]
                rate = ds / max(dt, 0.01)
            else:
                rate = cur / max(now - start, 0.01)
            sys.stdout.write(
                f"\r    {spin} {label}  {human(cur)}  {human(rate)}/s  "
                f"elapsed {elapsed//60:02d}:{elapsed%60:02d}  {tail[:40]:<40}")
        else:
            sys.stdout.write(f"\r    {spin} {label}  elapsed {elapsed//60:02d}:{elapsed%60:02d}  {tail[:70]:<70}")
        sys.stdout.flush()
        if proc.poll() is not None and done:
            break
        if now - start > timeout:
            proc.kill()
            print(f"\r    \u2717 {label}: timed out after {timeout}s{'':<80}")
            return -9, tail

    rc = proc.wait()
    print("\r" + " " * 150 + "\r", end="")
    if rc == 0:
        print(f"    \u2713 {label}")
    else:
        print(f"    \u2717 {label} failed (exit {rc}) {tail[:90]}")
    return rc, tail


def _safe_rmtree(path: Path):
    """Remove a generated temp dir only if it is inside the install folder."""
    try:
        rp = path.resolve()
        root = SCRIPT_DIR.resolve()
        if rp == root or root not in rp.parents:
            raise ValueError(f"refusing to delete outside install folder: {rp}")
        shutil.rmtree(rp, ignore_errors=True)
    except Exception as e:
        print(f"  ~ Cleanup skipped: {e}")


def _monitor_download(proc, dest: Path, total: int) -> int:
    """Watch file size while an external downloader process runs."""
    t0 = time.time()
    last_sz = -1
    stall = 0
    samples: List[Tuple[float, int]] = []

    while proc.poll() is None:
        sz = 0
        if dest.exists():
            try:
                sz = dest.stat().st_size
            except OSError:
                pass

        now = time.time()

        if sz > 0:
            samples.append((now, sz))
            cutoff = now - 20
            samples[:] = [(t, s) for t, s in samples if t > cutoff]
            if len(samples) >= 2:
                dt = samples[-1][0] - samples[0][0]
                ds = samples[-1][1] - samples[0][1]
                spd = ds / max(dt, 0.01)
            else:
                spd = sz / max(now - t0, 0.01)
            _show_bar(sz, total, spd)
        else:
            elapsed = now - t0
            sys.stdout.write(f"\r    Connecting\u2026 {elapsed:.0f}s  ")
            sys.stdout.flush()

        if sz == last_sz:
            stall += 1
        else:
            stall = 0
            last_sz = sz

        if stall > 360:  # ~180 s stall -> kill
            proc.terminate()
            break

        time.sleep(0.5)

    sys.stdout.write("\n")
    sys.stdout.flush()
    try:
        rc = proc.wait(timeout=30)
    except Exception:
        proc.kill()
        try:
            rc = proc.wait(timeout=5)
        except Exception:
            rc = -1

    if rc == 0 and dest.exists():
        actual_size = dest.stat().st_size
        if total > 0 and actual_size < total:
            return 0
        return actual_size
    return 0


# ── aria2c ────────────────────────────────────────────────────────────

def _aria2c(url: str, dest: Path, total: int) -> Tuple[bool, int]:
    """Download via aria2c using aria2's own real progress.

    Do NOT monitor dest.stat().st_size here — on Windows/aria2 a partially
    downloaded file can have its final logical size while the .aria2 control
    file tracks what is actually complete.
    """
    ctrl = Path(str(dest) + ".aria2")
    cmd = [
        "aria2c",
        "--console-log-level=error",
        "--summary-interval=10",
        "--download-result=hide",
        f"--dir={dest.parent}",
        f"--out={dest.name}",
        "--max-connection-per-server=16",
        "--split=16",
        "--min-split-size=1M",
        "--continue=true",
        "--auto-file-renaming=false",
        "--allow-overwrite=true",
        "--file-allocation=none",
        "--max-tries=0",
        "--retry-wait=5",
        "--connect-timeout=30",
        "--timeout=300",
        url,
    ]
    try:
        print("    aria2c resume/download progress:")
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, timeout=7200, check=False)
    except subprocess.TimeoutExpired:
        print("    aria2c: timed out")
        return False, 0
    except Exception as e:
        print(f"    aria2c: {e}")
        return False, 0

    if r.returncode == 0 and dest.exists() and not ctrl.exists():
        actual_size = dest.stat().st_size
        if total > 0 and actual_size != total:
            print(f"    aria2c: size mismatch {human(actual_size)} != {human(total)}")
            return False, 0
        return True, actual_size

    if ctrl.exists():
        print("    aria2c: incomplete control file still present; re-run will resume")
    elif r.returncode != 0:
        print(f"    aria2c: exit {r.returncode}")

    if dest.exists() and dest.stat().st_size < 4096:
        for p in dest.parent.glob(dest.name + "*"):
            try:
                p.unlink()
            except Exception:
                pass
    return False, 0

# ── curl ──────────────────────────────────────────────────────────────

def _curl(url: str, dest: Path, total: int) -> Tuple[bool, int]:
    """Download via curl with our own progress bar."""
    cmd = [
        "curl", "-fSL", "-C", "-", "--retry", "3",
        "--connect-timeout", "30", "--max-time", "7200",
        "-o", str(dest), url,
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except Exception:
        return False, 0

    sz = _monitor_download(proc, dest, total)

    if sz > 0:
        return True, sz

    try:
        err = proc.stderr.read().decode("utf-8", errors="replace").strip()
        if err:
            print(f"    curl: {err[-300:]}")
    except Exception:
        pass

    if dest.exists() and dest.stat().st_size < 4096:
        try:
            dest.unlink()
        except Exception:
            pass

    return False, 0


# ── urllib ────────────────────────────────────────────────────────────

def _urllib_dl(url: str, dest: Path, total: int) -> Tuple[bool, int]:
    """Download via urllib with progress bar and resume support."""
    from urllib.request import Request, urlopen
    import urllib.error

    curr_sz = 0
    mode = "wb"
    req = Request(url)
    req.add_header("User-Agent", "lvs-installer/2.0")

    if dest.exists() and dest.stat().st_size > 0:
        curr_sz = dest.stat().st_size
        if total > 0 and curr_sz >= total:
            return True, curr_sz
        req.add_header("Range", f"bytes={curr_sz}-")
        mode = "ab"

    t0 = time.time()
    try:
        try:
            resp = urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                req = Request(url)
                req.add_header("User-Agent", "lvs-installer/2.0")
                resp = urlopen(req, timeout=600)
                mode = "wb"
                curr_sz = 0
            else:
                raise

        if resp.status == 200 and mode == "ab":
            mode = "wb"
            curr_sz = 0

        resp_cl = resp.headers.get("Content-Length")
        remaining = int(resp_cl) if resp_cl else 0
        expected_total = total if total > 0 else (curr_sz + remaining)

        got = curr_sz
        block_sz = 1 << 20
        with open(dest, mode) as f:
            while True:
                chunk = resp.read(block_sz)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                elapsed = max(time.time() - t0, 0.01)
                _show_bar(got, expected_total, (got - curr_sz) / elapsed)

        sys.stdout.write("\n")
        sys.stdout.flush()

        actual_sz = dest.stat().st_size
        if expected_total > 0 and actual_sz < expected_total:
            return False, 0
        return True, actual_sz
    except Exception as e:
        sys.stdout.write("\n")
        sys.stdout.flush()
        print(f"    urllib error: {e}")
        if dest.exists() and dest.stat().st_size < 4096:
            try:
                dest.unlink()
            except Exception:
                pass
    return False, 0


# ── dispatcher ────────────────────────────────────────────────────────

def download_file(url: str, dest: Path) -> Tuple[bool, int, str]:
    """Try aria2c -> curl -> urllib. Returns (ok, bytes, method_name).

    The remote size is resolved ONCE here and passed to each downloader so we
    don't fire redundant HEAD requests (which also reduces flakiness).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)

    expected_size = _get_remote_size(url)
    aria2_ctrl = Path(str(dest) + ".aria2")

    if dest.exists() and expected_size > 0 and dest.stat().st_size == expected_size and not aria2_ctrl.exists():
        return True, expected_size, "cached"
    if aria2_ctrl.exists():
        print(f"    Resuming partial download: {dest.name}")

    if shutil.which("aria2c"):
        ok, sz = _aria2c(url, dest, expected_size)
        if ok:
            return True, sz, "aria2c"

    if shutil.which("curl"):
        ok, sz = _curl(url, dest, expected_size)
        if ok:
            return True, sz, "curl"

    ok, sz = _urllib_dl(url, dest, expected_size)
    if ok:
        return True, sz, "urllib"

    return False, 0, "failed"


def _wheel_platform_tag() -> str:
    if platform.system() == "Windows":
        return "win_amd64" if platform.machine().lower() in {"amd64", "x86_64"} else "win32"
    if platform.system() == "Linux":
        return "manylinux" if platform.machine().lower() in {"x86_64", "amd64"} else platform.machine().lower()
    return platform.machine().lower()


def _parse_version_key(v: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", v)
    return tuple(int(x) for x in nums[:4]) or (0,)


def _select_pytorch_wheel_url(package: str, index_url: str) -> Optional[Tuple[str, str]]:
    """Pick the newest compatible PyTorch wheel URL from the PyTorch simple index."""
    from urllib.request import Request, urlopen
    from html import unescape

    py_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    plat = _wheel_platform_tag()
    page_url = f"{index_url.rstrip('/')}/{package}/"
    req = Request(page_url, headers={"User-Agent": "lvs-installer/2.0"})
    try:
        with urlopen(req, timeout=60) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        print(f"    ~ Could not read PyTorch index {page_url}: {e}")
        return None

    links = re.findall(r'href=["\']([^"\']+\.whl(?:#[^"\']*)?)["\']', text, flags=re.I)
    candidates: List[Tuple[Tuple[int, ...], str, str]] = []
    for href in links:
        full = urllib.parse.urljoin(page_url, unescape(href))
        parsed = urllib.parse.urlparse(full)
        fname = urllib.parse.unquote(Path(parsed.path).name)
        low = fname.lower()
        if not low.startswith(package.lower().replace("-", "_") + "-"):
            continue
        if py_tag not in low:
            continue
        if plat.lower() not in low:
            continue
        if "cp313t" in low or "cp314t" in low:
            continue
        m = re.match(rf"{re.escape(package).replace('-', '[-_]')}-([^-]+)-", fname, flags=re.I)
        ver_key = _parse_version_key(m.group(1) if m else "0")
        clean_url = urllib.parse.urlunparse(parsed._replace(fragment=""))
        candidates.append((ver_key, fname, clean_url))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    _, fname, url = candidates[0]
    return url, fname


def _resumable_download_wheel(package: str, index_url: str, dest_dir: Path) -> Optional[Path]:
    """Resolve then download a PyTorch wheel with aria2/curl/urllib resume support."""
    sel = _select_pytorch_wheel_url(package, index_url)
    if not sel:
        return None
    url, fname = sel
    dest = dest_dir / fname
    print(f"    {package}: {fname}")
    ok, sz, method = download_file(url, dest)
    if not ok:
        print(f"    \u2717 {package} wheel download failed")
        return None
    print(f"    \u2713 {package} wheel ready: {human(sz)} via {method}")
    return dest


def plant_hf(local: Path, model_id: str, filename: str):
    """Plant a downloaded file into HF cache layout for transformers/diffusers."""
    slug = model_id.replace("/", "--")
    root = HF_CACHE / "hub" / f"models--{slug}"
    blobs = root / "blobs"
    refs = root / "refs"

    rf = refs / "main"
    snap_dir_name = "main"
    if rf.exists():
        try:
            val = rf.read_text(encoding="utf-8").strip()
            if len(val) == 40 and all(c in "0123456789abcdef" for c in val):
                snap_dir_name = val
        except Exception:
            pass
    else:
        try:
            refs.mkdir(parents=True, exist_ok=True)
            rf.write_text("main", encoding="utf-8")
        except Exception:
            pass

    snap = root / "snapshots" / snap_dir_name
    blobs.mkdir(parents=True, exist_ok=True)
    snap.mkdir(parents=True, exist_ok=True)

    fh = sha256_file(local)
    blob = blobs / fh

    if not blob.exists():
        try:
            os.link(str(local), str(blob))
        except (OSError, AttributeError):
            shutil.copy2(local, blob)

    target = snap / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        if target.exists() or target.is_symlink():
            target.unlink()
        try:
            os.link(str(blob), str(target))
        except (OSError, AttributeError):
            try:
                target.symlink_to(blob)
            except (OSError, NotImplementedError):
                shutil.copy2(blob, target)
    except Exception:
        pass


def _merge_tree_counted(src: Path, dst: Path) -> Tuple[int, int]:
    """Merge src into dst, returning (files_copied, files_failed).

    Unlike the silent _merge_tree, this reports counts so the critical
    site-packages merge can surface failures instead of hiding them.
    """
    copied = 0
    failed = 0
    try:
        dst.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    try:
        entries = list(src.iterdir())
    except Exception:
        return 0, 0
    for e in entries:
        t = dst / e.name
        try:
            if e.is_dir():
                c, f = _merge_tree_counted(e, t)
                copied += c
                failed += f
            elif e.is_file():
                if t.exists() and t.stat().st_size == e.stat().st_size:
                    copied += 1
                    continue
                shutil.copy2(e, t)
                copied += 1
        except Exception:
            failed += 1
    return copied, failed


# ═══════════════════════════════════════════════════════════════════════
# INSTALLER
# ═══════════════════════════════════════════════════════════════════════

class Installer:
    def __init__(self):
        self.errors: List[str] = []
        self.from_archive = False
        self._download_start: float = 0
        self._total_dl_bytes: int = 0
        # Transfer-payload state (set by _adopt_transfer, consumed after venv build).
        self._staged_site_packages: Optional[Path] = None
        self._site_pkg_compatible: bool = True
        self._transfer_meta: Dict[str, Any] = {}

    def log(self, msg: str = ""):
        print(msg)

    def _venv_pkg_score(self, py: Path) -> int:
        """How many required packages import in this venv. -1 if unusable/wrong Python."""
        if not py.exists():
            return -1
        try:
            ver = _run([str(py), "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"],
                       capture_output=True, text=True, timeout=20, check=False)
            want = f"{sys.version_info.major}.{sys.version_info.minor}"
            if ver.returncode != 0 or ver.stdout.strip() != want:
                return -1
        except Exception:
            return -1
        score = 0
        for name, info in MANIFEST["python_packages"].items():
            imp = info.get("import", name)
            r = _run([str(py), "-c", f"import {imp}"], capture_output=True, text=True, timeout=30, check=False)
            if r.returncode == 0:
                score += 1
        return score

    def _merge_or_move_dir(self, src: Path, dst: Path, label: str):
        """Move generated installer data into the install folder, merging safe caches."""
        if not src.exists() or src.resolve() == dst.resolve():
            return
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                shutil.move(str(src), str(dst))
                self.log(f"  \u2713 Adopted existing {label}: {src} \u2192 {dst}")
                return
            if label in {"HF cache", "downloads"}:
                self._merge_tree(src, dst)
                self.log(f"  \u2713 Merged existing {label}: {src} \u2192 {dst}")
        except Exception as e:
            self.log(f"  ~ Could not adopt {label} from {src}: {e}")

    def adopt_existing_install_state(self):
        """Adopt old generated state if an override install dir is used.

        No-op unless LVS_INSTALL_DIR points somewhere other than RUN_DIR.
        """
        if RUN_DIR.resolve() == SCRIPT_DIR.resolve():
            return

        src_venv = RUN_DIR / "venv"
        dst_venv = SCRIPT_DIR / "venv"
        if src_venv.exists():
            src_py = src_venv / ("Scripts/python.exe" if platform.system() == "Windows" else "bin/python")
            dst_py = dst_venv / ("Scripts/python.exe" if platform.system() == "Windows" else "bin/python")
            src_score = self._venv_pkg_score(src_py)
            dst_score = self._venv_pkg_score(dst_py)
            if src_score >= 0 and src_score > dst_score:
                try:
                    if dst_venv.exists():
                        backup = SCRIPT_DIR / f"venv.incomplete-{time.strftime('%Y%m%d-%H%M%S')}"
                        shutil.move(str(dst_venv), str(backup))
                        self.log(f"  \u2713 Backed up incomplete install venv: {backup.name}")
                    shutil.move(str(src_venv), str(dst_venv))
                    self.log(f"  \u2713 Adopted existing venv ({src_score}/{len(MANIFEST['python_packages'])} packages already present)")
                except Exception as e:
                    self.log(f"  ~ Could not move existing venv: {e}")
                    self.log("  ~ Will continue with install-folder venv")
            elif src_score >= 0 and dst_score >= src_score:
                self.log(f"  \u2713 Existing install-folder venv is best ({dst_score}/{len(MANIFEST['python_packages'])} packages present)")
            elif src_score < 0:
                self.log("  ~ Old root venv exists but is not compatible with this Python; ignoring it")

        self._merge_or_move_dir(RUN_DIR / ".hf-cache", SCRIPT_DIR / ".hf-cache", "HF cache")
        self._merge_or_move_dir(RUN_DIR / "downloads", SCRIPT_DIR / "downloads", "downloads")

    def report_excluded_generated_items(self) -> List[Path]:
        """Report generated junk that is excluded from transfer archives.

        Important: this function intentionally deletes nothing.
        """
        patterns = [
            "venv", "venv.*", "venv.incomplete-*", "venv.bak-*", "venv.old-*",
            "downloads", "_transfer_unpack", "lvs-viewer-transfer-*.7z*",
            "cressida-transfer-*.7z*", "__pycache__",
        ]
        found: List[Path] = []
        for pat in patterns:
            found.extend(SCRIPT_DIR.glob(pat))
        unique = sorted({x.resolve(): x for x in found}.values(), key=lambda x: x.name.lower())
        return unique


    def prepare_install_folder(self):
        """Make the run folder self-contained and adopt previous generated state."""
        SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
        self.adopt_existing_install_state()
        # Copy the installer itself and common app files if they are next to it.
        # These are LOCAL copies so the viewer runs; they are NOT put in the archive.
        patterns = [
            "LVS_viewer_install.py", "viewer_gui.py", "viewer_cli.py",
            "viewer_*.py", "burst_labels.py", "hesitancy_parser.py", "hesitancy*.txt",
            "*.ui", "*.qss", "assets", "models", "resources"
        ]
        copied = 0
        for pat in patterns:
            for src in REAL_SCRIPT_DIR.glob(pat):
                if src.resolve() == SCRIPT_DIR.resolve() or SCRIPT_DIR.resolve() in src.resolve().parents:
                    continue
                dst = SCRIPT_DIR / src.name
                try:
                    if src.is_dir():
                        if dst.exists():
                            continue
                        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "venv", ".hf-cache", "downloads"))
                        copied += 1
                    elif src.is_file() and (not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime):
                        shutil.copy2(src, dst)
                        copied += 1
                except Exception as e:
                    self.log(f"  ~ Could not copy {src.name}: {e}")
        installer_target = SCRIPT_DIR / "LVS_viewer_install.py"
        if not installer_target.exists():
            try:
                shutil.copy2(Path(__file__).resolve(), installer_target)
            except Exception:
                pass
        (SCRIPT_DIR / "LVS_viewer_install.bat").write_text(
            "@echo off\r\n"
            "title LVS Viewer Installer\r\n"
            "cd /d \"%~dp0\"\r\n"
            "python \"LVS_viewer_install.py\" %*\r\n"
            "echo.\r\n"
            "echo LVS Viewer installer finished. Press any key to close this window.\r\n"
            "pause >nul\r\n", encoding="utf-8")
        if copied:
            self.log(f"  \u2713 Copied {copied} app file(s)/folder(s) into install folder")

    # ── 1. Environment ──────────────────────────────────────────────

    def detect_env(self):
        title = f"LVS VIEWER INSTALLER v{VERSION}"
        width = max(46, len(title) + 6)
        self.log("  \u2554" + "\u2550" * width + "\u2557")
        self.log("  \u2551" + title.center(width) + "\u2551")
        self.log("  \u255a" + "\u2550" * width + "\u255d")
        self.log("")
        self.log(f"  Platform: {platform.system()} {platform.release()} ({platform.machine()})")
        self.log(f"  Python:   {sys.version.split()[0]}  [{sys.executable}]")
        self.log(f"  Run from: {RUN_DIR}")
        self.log(f"  Install:  {SCRIPT_DIR}")
        self.log(f"  Admin:    {'yes' if is_admin() else 'no'}")
        try:
            st = shutil.disk_usage(str(SCRIPT_DIR))
            gb = st.free / (1024**3)
            self.log(f"  Disk:     {gb:.1f} GB free")
            if gb < 8:
                self.log("  \u26a0 ~8 GB free recommended for models")
        except Exception:
            pass

        smi = shutil.which("nvidia-smi")
        gpu_logged = False
        if smi:
            try:
                r = _run([smi, "--query-gpu=name,memory.total",
                          "--format=csv,noheader"],
                         capture_output=True, text=True, timeout=15, check=False)
                if r.returncode == 0 and r.stdout.strip():
                    p = r.stdout.strip().splitlines()[0].split(",")
                    self.log(f"  GPU:      {p[0].strip()} ({p[1].strip() if len(p)>1 else '?'})")
                    gpu_logged = True
            except Exception:
                pass
        if not gpu_logged:
            names = _detect_nvidia_gpu_names()
            if names:
                self.log(f"  GPU:      {names[0]} (nvidia-smi unavailable; install/update NVIDIA driver for CUDA)")
            else:
                self.log("  GPU:      None detected (CPU fallback)")
        self.log("")

    # ── 2. System tools ─────────────────────────────────────────────

    def install_sys_deps(self):
        self.log("  \u2500\u2500 System tools \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("")
        if self.from_archive:
            self.log("  > Transfer payload present \u2014 skipping aria2c.")
            self._ensure_7z()
            self.log("")
            return

        _refresh_tool_paths()

        if shutil.which("aria2c"):
            self.log("  \u2713 aria2c found")
        elif _find_winget():
            self.log("  \u22ef winget install aria2c\u2026")
            _winget_install("aria2.aria2", "aria2c", timeout=900)
            self.log("  \u2713 aria2c installed" if shutil.which("aria2c") else "  ~ aria2c not installed (curl/urllib fallback OK)")
        else:
            self.log("  ~ aria2c missing (curl/urllib fallback OK)")

        seven = _find_7z()
        if seven:
            self.log(f"  \u2713 7-Zip found: {seven}")
        elif _find_winget():
            self.log("  \u22ef winget install 7-Zip\u2026")
            _winget_install("7zip.7zip", "7-Zip", timeout=900)
            seven = _find_7z()
            self.log(f"  \u2713 7-Zip installed: {seven}" if seven else "  ~ 7-Zip not found after winget (transfer archives disabled)")
        else:
            self.log("  ~ 7-Zip missing (transfer archives disabled)")
        self.log("")

    def _ensure_7z(self) -> Optional[str]:
        p = _find_7z()
        if p:
            return p
        if _find_winget():
            self.log("  \u22ef Installing 7-Zip via winget\u2026")
            _winget_install("7zip.7zip", "7-Zip", timeout=900)
            p = _find_7z()
            if p:
                return p
        return None


    # ── 3. Venv ────────────────────────────────────────────────────

    def make_venv(self):
        self.log("  \u2500\u2500 Python environment \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("")
        if not VENV_PY.exists():
            self.log("  \u22ef Creating venv\u2026")
            # --copies is explicit so the venv uses real python.exe copies (default on
            # Windows) rather than symlinks; this keeps the environment robust and
            # predictable for the site-packages merge that follows.
            rc, last = _run_streaming([sys.executable, "-m", "venv", "--copies", str(VENV_DIR)],
                                      "Creating venv", timeout=300)
            if rc != 0:
                # Retry once after wiping a half-built venv.
                self.log(f"  ~ venv creation failed (exit {rc}); clearing and retrying\u2026")
                _safe_rmtree(VENV_DIR)
                rc, last = _run_streaming([sys.executable, "-m", "venv", "--copies", str(VENV_DIR)],
                                          "Creating venv (retry)", timeout=300)
                if rc != 0:
                    raise RuntimeError(f"venv creation failed: {last}")
            self.log("  \u2713 venv created")
        else:
            self.log("  \u2713 venv exists")
        self.log("  \u22ef Upgrading pip\u2026")
        # Pin setuptools<82: torch 2.12+cu126 declares setuptools<82 as a
        # build/runtime requirement, so letting pip pull setuptools 82.x here
        # creates a spurious dependency-conflict warning later. This matches the
        # cap used in install_torch_family_resumable().
        rc, last = _run_passthrough([str(VENV_PY), "-m", "pip", "install", "--upgrade",
              "pip", "setuptools<82", "wheel", "--progress-bar", "on"], "Upgrading pip", timeout=600)
        if rc != 0:
            self.errors.append(f"pip upgrade: {last}")
            self.log(f"  ~ pip upgrade returned exit {rc}")
        self.log("")

    def install_transferred_site_packages(self):
        """Merge site-packages staged by _adopt_transfer into the freshly built venv.

        This is what lets PC #2 inherit torch / PyQt6 / diffusers / ... from the
        transfer payload without downloading them. It is a no-op when there is no
        staged payload (normal online install) or when the payload was built for a
        different Python/platform (detected via _transfer_meta.json).
        """
        staged = self._staged_site_packages
        if not staged or not staged.is_dir():
            return

        dst = SITE_PKG_DIR
        try:
            dst.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

        self.log("  \u2500\u2500 Reusing transferred Python packages \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("  Merging torch / PyQt6 / diffusers / ... into the new venv (no download).")
        copied, failed = _merge_tree_counted(staged, dst)
        self.log(f"  \u2713 Merged {copied} site-packages entries into venv")
        if failed:
            self.log(f"  ~ {failed} file(s) could not be copied; affected packages will reinstall.")
        # Drop the staging area now that its contents are inside the venv.
        tmp = SCRIPT_DIR / "_transfer_unpack"
        if tmp.exists():
            _safe_rmtree(tmp)
        self._staged_site_packages = None
        self.log("")

    # ── 4. Packages ────────────────────────────────────────────────

    def _package_import_ok(self, name: str, info: Dict[str, Any]) -> Tuple[bool, str]:
        imp = info.get("import", name)
        r = _run([str(VENV_PY), "-c",
                  f"import {imp}; print(getattr({imp},'__version__','?'))"],
                 capture_output=True, text=True, timeout=30, check=False)
        return r.returncode == 0, (r.stdout.strip() if r.returncode == 0 else "")

    def install_torch_family_resumable(self, force: bool = False) -> bool:
        """Install torch + torchvision via resumable wheel downloads, not pip's downloader."""
        torch_info = MANIFEST["python_packages"]["torch"]
        tv_info = MANIFEST["python_packages"]["torchvision"]
        torch_ok, torch_ver = self._package_import_ok("torch", torch_info)
        tv_ok, tv_ver = self._package_import_ok("torchvision", tv_info)
        cuda_ok = False
        if torch_ok:
            r = _run([str(VENV_PY), "-c", "import torch; print(torch.version.cuda or '')"],
                     capture_output=True, text=True, timeout=30, check=False)
            cuda_ok = bool(r.stdout.strip()) if r.returncode == 0 else False

        if not force and torch_ok and tv_ok and (cuda_ok or not _has_nvidia_gpu()):
            self.log(f"  \u2713 torch {torch_ver} \u2014 PyTorch CUDA")
            self.log(f"  \u2713 torchvision {tv_ver} \u2014 TorchVision CUDA")
            return True

        self.log("  \u2500\u2500 PyTorch CUDA wheels \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("  Using resumable wheel downloads (aria2/curl/urllib), not pip download.")
        self.log("  If interrupted, re-run and it resumes from downloads\\wheels.")
        wheels_dir = DL_DIR / "wheels"
        wheels_dir.mkdir(parents=True, exist_ok=True)

        _run_passthrough([str(VENV_PY), "-m", "pip", "install", "--upgrade",
                          "filelock", "typing-extensions", "sympy", "networkx", "jinja2",
                          "fsspec", "setuptools<82", "--progress-bar", "on"],
                         "Installing PyTorch support deps", timeout=900)

        indexes: List[Tuple[str, str]] = []
        primary = torch_info.get("index")
        if primary:
            indexes.append(("primary", primary))
        for tag, url in CUDA_INDEXES:
            if url not in [u for _, u in indexes]:
                indexes.append((tag, url))

        for tag, url in indexes:
            self.log(f"  \u22ef Resolving wheels from {tag}: {url}")
            torch_whl = _resumable_download_wheel("torch", url, wheels_dir)
            tv_whl = _resumable_download_wheel("torchvision", url, wheels_dir)
            if not torch_whl or not tv_whl:
                self.log(f"  ~ Could not get both wheels from {tag}; trying next index\u2026")
                continue

            self.log("  \u22ef Installing local torch wheel\u2026")
            rc, last = _run_passthrough([str(VENV_PY), "-m", "pip", "install", "--no-deps",
                                         str(torch_whl)], "Installing local torch wheel", timeout=2400)
            if rc != 0:
                self.log(f"  ~ torch local install failed: {last[:120]}")
                continue

            self.log("  \u22ef Installing local torchvision wheel\u2026")
            rc, last = _run_passthrough([str(VENV_PY), "-m", "pip", "install", "--no-deps",
                                         str(tv_whl)], "Installing local torchvision wheel", timeout=900)
            if rc != 0:
                self.log(f"  ~ torchvision local install failed: {last[:120]}")
                continue

            check = _run([str(VENV_PY), "-c",
                          "import torch, torchvision; print(torch.__version__); print(torchvision.__version__); print(torch.version.cuda or 'CPU')"],
                         capture_output=True, text=True, timeout=60, check=False)
            if check.returncode == 0:
                lines = check.stdout.strip().splitlines()
                self.log(f"  \u2713 torch {lines[0] if lines else '?'}")
                self.log(f"  \u2713 torchvision {lines[1] if len(lines)>1 else '?'}")
                self.log(f"  \u2713 backend {lines[2] if len(lines)>2 else '?'}")
                return True
            self.log(f"  ~ local wheels installed but import check failed: {check.stderr[-200:]}")

        self.errors.append("torch/torchvision: resumable wheel install failed")
        return False

    def _install_one_package(self, name: str, info: Dict[str, Any], idx: int, total_pkgs: int, no_deps: bool = False) -> bool:
        """Install one non-torch package. Never use this for torch/torchvision."""
        if name in TORCH_PKGS:
            raise RuntimeError("internal error: torch packages must use resumable wheel installer")
        imp = info.get("import", name)
        r = _run([str(VENV_PY), "-c",
                  f"import {imp}; print(getattr({imp},'__version__','?'))"],
                 capture_output=True, text=True, timeout=30, check=False)
        if r.returncode == 0:
            ver = r.stdout.strip()
            self.log(f"  \u2713 {name} {ver} \u2014 {info['desc']}")
            return True

        self.log(f"  \u2717 {name} MISSING \u2014 {info['desc']}")
        pip = [str(VENV_PY), "-m", "pip", "install", "--progress-bar", "on"]
        if no_deps:
            pip.append("--no-deps")
        if info.get("index"):
            pip += ["--index-url", info["index"],
                    "--extra-index-url", "https://pypi.org/simple"]
        pip.append(info["pip"])
        self.log(f"  \u22ef Installing {name}{' (no deps)' if no_deps else ''}\u2026")
        try:
            rc, last = _run_passthrough(pip, f"Installing {name}", timeout=3600)
            if rc == 0:
                _show_step(idx, total_pkgs, f"installed {name}", prefix="  ")
                print()
                self.log(f"  \u2191 {name} installed")
                return True
            self.log(f"  \u2717 {name} FAILED (exit {rc}) {last[:100]}")
            self.errors.append(f"pip {name}: exit {rc}")
            return False
        except Exception as e:
            self.log(f"  \u2717 {name} FAILED: {e}")
            self.errors.append(f"pip {name}: {e}")
            return False

    def install_packages(self):
        self.log("  \u2500\u2500 Software components \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("")

        total_pkgs = len(MANIFEST["python_packages"])
        infos = MANIFEST["python_packages"]

        pre_torch = ["PyQt6", "Pillow", "safetensors", "huggingface_hub", "transformers"]
        post_torch = ["diffusers", "accelerate", "peft"]
        step_index = 0

        for name in pre_torch:
            if name not in infos:
                continue
            step_index += 1
            _show_step(step_index - 1, total_pkgs, f"checking {name}", prefix="  ")
            print()
            self._install_one_package(name, infos[name], step_index, total_pkgs)

        for name in ("torch", "torchvision"):
            step_index += 1
            _show_step(step_index - 1, total_pkgs, f"checking {name}", prefix="  ")
            print()
        torch_ok = self.install_torch_family_resumable(force=False)
        if not torch_ok:
            self.log("  \u2717 PyTorch failed; refusing to let pip fetch torch as a dependency.")
            self.log("  Re-run the installer to resume downloads\\wheels, or run with --models later after packages complete.")
            self.log("")
            return

        for name in post_torch:
            if name not in infos:
                continue
            step_index += 1
            _show_step(step_index - 1, total_pkgs, f"checking {name}", prefix="  ")
            print()
            self._install_one_package(name, infos[name], step_index, total_pkgs)

        handled = set(pre_torch) | set(post_torch) | set(TORCH_PKGS)
        for name, info in infos.items():
            if name in handled:
                continue
            step_index += 1
            _show_step(step_index - 1, total_pkgs, f"checking {name}", prefix="  ")
            print()
            self._install_one_package(name, info, step_index, total_pkgs)

        self.log("")

    def fix_torch_cuda(self):
        """If CUDA GPU present but torch is CPU-only, force reinstall with resumable wheels."""
        if not _has_nvidia_gpu():
            return

        self.log("  \u2500\u2500 CUDA check \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("")

        r = _run([str(VENV_PY), "-c",
                  "import torch; print(torch.version.cuda or 'None')"],
                 capture_output=True, text=True, timeout=30, check=False)
        if r.returncode != 0:
            self.log("  ~ Could not check torch CUDA status; installing/checking with resumable wheels.")
            self.install_torch_family_resumable(force=False)
            self.log("")
            return
        cv = r.stdout.strip()
        if cv and cv not in ("None", ""):
            self.log(f"  \u2713 torch has CUDA {cv} \u2014 OK")
            self.log("")
            return

        self.log("  \u26a0 torch is CPU-only but CUDA GPU detected \u2014 reinstalling with resumable CUDA wheels.")
        _run([str(VENV_PY), "-m", "pip", "uninstall", "-y", "torch", "torchvision"],
             capture_output=True, text=True, timeout=180, check=False)
        self.install_torch_family_resumable(force=True)
        self.log("")

    # ── 5. HF cache check ──────────────────────────────────────────

    def _cached(self, mid: str, files: List[str]) -> Dict[str, Path]:
        slug = mid.replace("/", "--")
        result: Dict[str, Path] = {}
        for base in (HF_CACHE / "hub", HF_CACHE):
            snaps = base / f"models--{slug}" / "snapshots"
            if not snaps.exists():
                continue
            for s in sorted(snaps.iterdir(), reverse=True):
                if not s.is_dir():
                    continue
                for f in files:
                    if f in result:
                        continue
                    p = s / f
                    if p.exists() and p.stat().st_size > 0:
                        result[f] = p
                if result:
                    break
            if result:
                break
        return result

    # ── 6. Model downloads ─────────────────────────────────────────

    def download_models(self):
        self.log("  \u2500\u2500 AI models (viewer generation only) \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("")

        dl_method = "aria2c" if shutil.which("aria2c") else \
                    "curl" if shutil.which("curl") else "urllib"
        self.log(f"  Download method: {dl_method}")
        self.log("")

        plan: List[Tuple[str, str, str, str]] = []
        for mname, minfo in MANIFEST["hf_models"].items():
            mid = minfo["model_id"]
            cached = self._cached(mid, minfo["files"])
            missing = [f for f in minfo["files"] if f not in cached]
            nc = len(minfo["files"]) - len(missing)
            if missing:
                self.log(f"  [{mname}] {minfo['desc']}")
                self.log(f"    {mid}")
                self.log(f"    {nc}/{len(minfo['files'])} cached, "
                         f"{len(missing)} to download")
                for fname in missing:
                    plan.append((mname, mid, fname, hf_url(mid, fname)))
            else:
                self.log(f"  \u2713 [{mname}] {minfo['desc']} \u2014 all cached")

        if not plan:
            self.log("")
            self.log("  \u2713 All models present \u2014 nothing to download.")
            self.log("")
            return

        self.log("")
        total_mb = sum(
            minfo.get("total_mb", 0)
            for mn, minfo in MANIFEST["hf_models"].items()
            if any(mname == mn for mname, _, _, _ in plan)
        )
        self.log(f"  {len(plan)} file(s) to download "
                 f"(~{total_mb} MB, {total_mb/1024:.1f} GB)")
        self.log("")

        self._download_start = time.time()
        self._total_dl_bytes = 0
        failed = 0

        for i, (mname, mid, fname, url) in enumerate(plan, 1):
            _show_step(i - 1, len(plan), f"models: next {mname}", prefix="  ")
            print()
            slug = mid.replace("/", "--")
            dl_dest = DL_DIR / slug / fname.replace("/", "_")
            label = fname if len(fname) < 50 else "..." + fname[-47:]
            self.log(f"  [{i}/{len(plan)}] {mname}: {label}")

            ok, sz, method = download_file(url, dl_dest)

            if ok and method != "cached":
                plant_hf(dl_dest, mid, fname)
                self._total_dl_bytes += sz
                elapsed = time.time() - self._download_start
                speed = self._total_dl_bytes / max(elapsed, 0.01)
                _show_step(i, len(plan), f"models: done {mname}", prefix="  ")
                print()
                self.log(f"    \u2713 {human(sz)} via {method}  "
                         f"({human(speed)}/s overall, "
                         f"{human(self._total_dl_bytes)} done)")
            elif ok and method == "cached":
                self._total_dl_bytes += sz
                _show_step(i, len(plan), f"models: cached {mname}", prefix="  ")
                print()
                self.log(f"    \u2713 {human(sz)} (cached)")
            else:
                failed += 1
                self.errors.append(f"hf {mname}/{fname}")
                self.log(f"    \u2717 FAILED")

        elapsed = time.time() - self._download_start
        if self._total_dl_bytes > 0:
            speed = self._total_dl_bytes / max(elapsed, 0.01)
            self.log("")
            self.log(f"  Downloaded {human(self._total_dl_bytes)} in "
                     f"{elapsed:.0f}s ({human(speed)}/s avg)")
        if failed:
            self.log(f"  \u2717 {failed} file(s) failed \u2014 re-run to retry")
        self.log("")

    # ── 7. Launchers ───────────────────────────────────────────────

    def write_launchers(self):
        # Viewer (no console). Launches viewer_gui.py (the GUI entry point).
        (SCRIPT_DIR / "LVS_Viewer.bat").write_text(
            "@echo off\r\n"
            f"cd /d \"{SCRIPT_DIR}\"\r\n"
            f"set HF_HOME={SCRIPT_DIR}\\.hf-cache\r\n"
            f"set HF_HUB_CACHE={SCRIPT_DIR}\\.hf-cache\\hub\r\n"
            f"set TRANSFORMERS_CACHE={SCRIPT_DIR}\\.hf-cache\\transformers\r\n"
            "if exist \"venv\\Scripts\\pythonw.exe\" (\r\n"
            "    start \"\" \"venv\\Scripts\\pythonw.exe\" \"viewer_gui.py\" %*\r\n"
            ") else (\r\n"
            "    \"venv\\Scripts\\python.exe\" \"viewer_gui.py\" %*\r\n"
            ")\r\n", encoding="utf-8")

        self.log(f"  \u2713 Launcher: LVS_Viewer.bat")

    def _write_receipt(self):
        lines = [
            f"# LVS Viewer v{VERSION} \u2014 Receipt",
            f"- **Date:** {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- **Platform:** {platform.system()} {platform.release()}",
            f"- **Dir:** {SCRIPT_DIR}",
            f"- **Errors:** {len(self.errors)}",
        ]
        if self.errors:
            lines += ["", "## Errors"] + [f"- \u2717 {e}" for e in self.errors]
        (SCRIPT_DIR / "receipt.md").write_text("\n".join(lines), encoding="utf-8")
        self.log(f"  \u2713 receipt.md")

    # ── 8. Transfer archive ────────────────────────────────────────

    def _write_transfer_meta(self):
        meta = {
            "created_by": "LVS Viewer Installer",
            "version": VERSION,
            "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "platform": platform.system(),
            "machine": platform.machine(),
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            (SCRIPT_DIR / "_transfer_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        except Exception as e:
            self.log(f"  ~ Could not write transfer meta: {e}")

    def _read_transfer_meta(self, meta_path: Path):
        self._transfer_meta = {}
        self._site_pkg_compatible = True
        if not meta_path.exists():
            return
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self._transfer_meta = meta
            src_py = str(meta.get("python", ""))
            src_plat = str(meta.get("platform", ""))
            cur_py = f"{sys.version_info.major}.{sys.version_info.minor}"
            src_minor = ".".join(src_py.split(".")[:2])
            self.log(f"  + Archive created: {meta.get('created','?')}  ({src_plat} Python {src_py})")
            if src_minor and src_minor != cur_py:
                self.log(f"  \u26a0 Archive was built with Python {src_minor}; this PC runs Python {cur_py}.")
                self.log(f"    Transferred binary wheels may NOT load \u2014 will install packages fresh.")
                self._site_pkg_compatible = False
            if src_plat and src_plat != platform.system():
                self.log(f"  \u26a0 Archive was built for {src_plat}; this PC is {platform.system()}. Cannot reuse venv packages.")
                self._site_pkg_compatible = False
        except Exception as e:
            self.log(f"  ~ Could not read transfer meta: {e}")

    def offer_package(self):
        """Create a PURE PAYLOAD .7z: HF cache + venv site-packages + meta only.

        Reliability measures vs. the old corrupt-archive bug:
          * No -ssw: files open for writing are NOT silently captured (that was
            the root cause of 'Data Error : <file>.txt').
          * -ms=off: non-solid archive, so one bad block costs one file, not all.
          * No app source / logs / .txt mirror inside (nothing editable to corrupt).
          * Mandatory `7z t` integrity test after creation; on failure retry once
            with -mx=1 and test again. A corrupt archive is never trusted.
        """
        if self.errors:
            self.log("  Skipping transfer archive (install incomplete).")
            return
        sz = self._ensure_7z()
        if not sz:
            self.log("  ~ No 7-Zip; skipping transfer archive.")
            return

        site_src = SITE_PKG_DIR
        hf_ok = HF_CACHE.is_dir() and any(HF_CACHE.glob("**/*"))
        if not site_src.is_dir() and not hf_ok:
            self.log("  \u2717 Nothing to archive (no venv site-packages and no HF cache).")
            return

        try:
            space = shutil.disk_usage(str(SCRIPT_DIR)).free / (1024**3)
            if space < 12:
                self.log(f"  \u26a0 Only {space:.1f} GB free; building the archive may run out of space.")
        except Exception:
            pass

        self.log("")
        self.log("  \u250c\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2510")
        self.log("  \u2502     TRANSFER TO ANOTHER PC (PAYLOAD)     \u2502")
        self.log("  \u2514\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2518")
        self.log("  Payload only: AI models + venv packages. No app source / logs.")
        self.log("  PC #2: copy LVS_viewer_install.py + .bat + LVS_Viewer.bat + viewer_*.py")
        self.log("        next to the .7z parts, then run LVS_viewer_install.bat.")
        self.log("")
        try:
            ans = input("  Create transfer archive? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if ans not in ("y", "yes"):
            self.log("  Skipped. Run --package later.")
            self.log("")
            return

        ts = time.strftime("%Y%m%d-%H%M%S")
        out = SCRIPT_DIR / f"lvs-viewer-transfer-{ts}.7z"
        self._write_transfer_meta()

        # Pure payload include list (NO app source / logs / .txt / installer).
        include_names = [".hf-cache", "_transfer_meta.json"]
        include_paths: List[str] = []
        seen: set = set()
        for name in include_names:
            m = SCRIPT_DIR / name
            if m.exists() and name not in seen:
                seen.add(name)
                include_paths.append(name)
        site_rel = str(SITE_PKG_REL)
        if site_src.is_dir():
            if site_rel not in seen:
                seen.add(site_rel)
                include_paths.append(site_rel)
        if not include_paths:
            self.log("  \u2717 Nothing clean to archive.")
            return

        excluded = self.report_excluded_generated_items()
        if excluded:
            self.log("  Not shipped (whole-venv shell, downloads, old archives):")
            for e in excluded[:12]:
                self.log(f"    - {e.name}")
            if len(excluded) > 12:
                self.log(f"    - ...and {len(excluded)-12} more")

        exclude_args = [
            "-xr!__pycache__", "-xr!*.pyc", "-xr!*.pyo",
            "-xr!*.log",
            "-xr!xet",                       # drop hf-xet chunk cache (models live in hub/)
            "-xr!downloads", "-xr!_transfer_unpack",
            "-xr!receipt.md",
        ]
        base_opts = ["-t7z", "-ms=off", "-mmt=on", "-bb0", "-bsp0", "-v4000m"]

        def make_cmd(mx: int) -> List[str]:
            return [sz, "a", f"-mx={mx}"] + base_opts + [str(out)] + include_paths + exclude_args

        self.log(f"  \u22ef Creating {out.name} (models + venv packages) \u2026")
        rc, last = _run_quiet_spinner(make_cmd(5), "Creating transfer archive", timeout=14400, cwd=SCRIPT_DIR, size_glob=out.name + "*")
        if rc != 0:
            self.log(f"  \u2717 Archive creation failed (7z exit {rc}) {last[:120]}")
            return

        parts = self._collect_archive_parts(out)
        if not parts:
            self.log("  \u2717 Archive file not found after creation.")
            return

        # Mandatory integrity test. This is the key guard against the recurring
        # 'corrupted files out of nowhere' CRC errors.
        ok = self._test_archive(sz, parts[0], "Verifying archive (7z t)")
        if not ok:
            self.log("  \u2717 Integrity test FAILED \u2014 archive is corrupt and must not be used.")
            self.log("  Retrying once with reduced compression (-mx=1) \u2026")
            for p in parts:
                try:
                    p.unlink()
                except Exception:
                    pass
            rc2, last2 = _run_quiet_spinner(make_cmd(1), "Re-creating archive (fast)", timeout=14400, cwd=SCRIPT_DIR, size_glob=out.name + "*")
            if rc2 != 0:
                self.log(f"  \u2717 Re-creation failed (exit {rc2}) {last2[:120]}")
                return
            parts = self._collect_archive_parts(out)
            if not parts:
                self.log("  \u2717 Archive file not found after re-creation.")
                return
            ok = self._test_archive(sz, parts[0], "Verifying archive (7z t, 2)")
            if not ok:
                self.log("  \u2717 Archive still corrupt after retry. Abandoning \u2014 do NOT transfer it.")
                return

        total = sum(p.stat().st_size for p in parts)
        self.log(f"  \u2713 Verified OK. {len(parts)} part(s), {human(total)}:")
        for p in parts:
            self.log(f"      {p.name}  ({human(p.stat().st_size)})")
        self.log("")
        self.log("  PC #2: put the parts next to LVS_viewer_install.bat + the app files,")
        self.log("         run LVS_viewer_install.bat \u2192 venv + packages + models auto-merge.")
        self.log("")

    def _collect_archive_parts(self, out: Path) -> List[Path]:
        parts = sorted(SCRIPT_DIR.glob(out.name + ".*"))
        if not parts and out.exists():
            parts = [out]
        return parts

    def _test_archive(self, sz: str, first_part: Path, label: str) -> bool:
        rc, _ = _run_quiet_spinner([sz, "t", str(first_part)], label, timeout=14400, cwd=SCRIPT_DIR)
        return rc == 0

    def _archive_search_dirs(self) -> List[Path]:
        dirs: List[Path] = []
        for d in (SCRIPT_DIR, RUN_DIR, REAL_SCRIPT_DIR):
            try:
                rd = d.resolve()
            except Exception:
                rd = d
            if rd not in dirs:
                dirs.append(rd)
        return dirs

    def _split_archive_parts(self, first_part: Path) -> List[Path]:
        if not re.search(r"\.7z\.001$", first_part.name, flags=re.I):
            return []
        base = first_part.name[:-4]
        parts = []
        for p in first_part.parent.glob(base + ".???"):
            suffix = p.name[-3:]
            if suffix.isdigit():
                parts.append(p)
        parts.sort(key=lambda p: int(p.name[-3:]))
        return parts

    def _validate_split_archive(self, first_part: Path) -> bool:
        parts = self._split_archive_parts(first_part)
        if not parts:
            self.log(f"  ~ Only first split volume visible: {first_part.name}")
            return first_part.exists() and first_part.stat().st_size > 0
        nums = [int(p.name[-3:]) for p in parts]
        expected = list(range(1, nums[-1] + 1))
        if nums != expected:
            missing = sorted(set(expected) - set(nums))
            self.log(f"  \u2717 Split archive is missing volume(s): {', '.join(f'{n:03d}' for n in missing)}")
            self.log("    Put all .7z.001, .7z.002, ... parts in the same folder and re-run.")
            return False
        empty = [p.name for p in parts if p.stat().st_size == 0]
        if empty:
            self.log(f"  \u2717 Split archive has empty volume(s): {', '.join(empty)}")
            return False
        self.log(f"  + Split archive volumes detected: {len(parts)} part(s) ({parts[0].name} \u2192 {parts[-1].name})")
        return True

    def _find_transfer_archive(self) -> Optional[Path]:
        """Find the newest transfer archive (new lvs-viewer-transfer-* or legacy
        cressida-transfer-*), preferring first split volumes."""
        candidates: List[Path] = []
        for d in self._archive_search_dirs():
            for pat in ("lvs-viewer-transfer-*.7z", "lvs-viewer-transfer-*.7z.001",
                        "cressida-transfer-*.7z", "cressida-transfer-*.7z.001"):
                candidates.extend(d.glob(pat))

        uniq = {p.resolve(): p for p in candidates if p.exists() and p.is_file()}
        if not uniq:
            return None

        def sort_key(p: Path):
            m = re.search(r"(20\d{6}-\d{6})", p.name)
            ts = m.group(1) if m else ""
            split_bonus = 1 if re.search(r"\.7z\.001$", p.name, flags=re.I) else 0
            try:
                mt = p.stat().st_mtime
            except Exception:
                mt = 0
            return (ts, mt, split_bonus, p.name)

        ordered = sorted(uniq.values(), key=sort_key, reverse=True)
        return ordered[0]

    def _adopt_transfer(self) -> bool:
        """Extract the transfer payload (HF cache + venv site-packages) and stage it.

        Site-packages are staged (not merged yet) because the venv must be created
        first. run_full() calls install_transferred_site_packages() after make_venv().
        """
        archive = self._find_transfer_archive()
        if not archive:
            return False
        self.log(f"  + Transfer archive: {archive.name}")
        if archive.parent.resolve() != SCRIPT_DIR.resolve():
            self.log(f"    found in: {archive.parent}")
        if re.search(r"\.7z\.001$", archive.name, flags=re.I):
            if not self._validate_split_archive(archive):
                return False
        sz = self._ensure_7z()
        if not sz:
            self.log("  \u2717 No 7-Zip for extraction.")
            return False

        tmp = SCRIPT_DIR / "_transfer_unpack"
        if tmp.exists():
            _safe_rmtree(tmp)
        tmp.mkdir(parents=True)

        self.log("  \u22ef Extracting transfer payload (models + venv packages) \u2026")
        site_filter = str(SITE_PKG_REL).replace("\\", "/") + "/*"
        include_args = [
            ".hf-cache/*",
            site_filter,
            "_transfer_meta.json",
        ]
        exclude_args = [
            "-xr!__pycache__", "-xr!*.pyc", "-xr!*.pyo",
            "-xr!xet",
            "-xr!downloads", "-xr!_transfer_unpack",
        ]
        cmd = [sz, "x", str(archive), "-y", "-bb0", "-bsp0", "-bso0", "-bse1",
               f"-o{tmp}"] + include_args + exclude_args
        rc, last = _run_quiet_spinner(cmd, "Extracting transfer archive", timeout=14400)
        data_error = (rc != 0)

        src_hf = tmp / ".hf-cache"
        staged_site = tmp / SITE_PKG_REL
        if data_error and not src_hf.is_dir() and not staged_site.is_dir():
            self.log(f"  \u2717 Extraction failed (exit {rc}) and no payload extracted: {last[:120]}")
            self.log("    Archive may be corrupt. Re-create it on the source PC (it is tested on creation now).")
            _safe_rmtree(tmp)
            return False
        if data_error:
            self.log(f"  ~ 7-Zip reported errors (exit {rc}); using whatever extracted cleanly.")
            self.log(f"    Missing items will be downloaded / reinstalled. hint: {last[:140]}")

        self._read_transfer_meta(tmp / "_transfer_meta.json")

        if src_hf.is_dir():
            self._merge_tree(src_hf, HF_CACHE)
            self.log("  \u2713 HF cache merged")
        else:
            self.log("  ~ No HF cache in archive; models will be downloaded.")

        if staged_site.is_dir():
            if self._site_pkg_compatible:
                self._staged_site_packages = staged_site
                self.log("  \u2713 Transferred venv packages staged (merged after venv creation).")
            else:
                self.log("  ~ Transferred venv packages are from a different Python/platform; ignoring.")
        else:
            self.log("  ~ No venv packages in archive (legacy archive); packages will install fresh.")

        models_ok = True
        for mn, mi in MANIFEST["hf_models"].items():
            c = self._cached(mi["model_id"], mi["files"])
            m = [f for f in mi["files"] if f not in c]
            if m:
                models_ok = False
                self.log(f"  \u2717 {mn}: {len(m)} missing")

        # Keep _transfer_unpack only while site-packages are staged (cleaned up
        # after the merge). Otherwise drop it now.
        if not self._staged_site_packages:
            _safe_rmtree(tmp)

        if models_ok:
            self.log("  \u2713 Transfer archive adopted.")
            return True
        self.log("  ~ Incomplete archive; will download missing models.")
        return False

    def _merge_tree(self, src: Path, dst: Path):
        dst.mkdir(parents=True, exist_ok=True)
        for e in src.iterdir():
            t = dst / e.name
            if e.is_dir():
                self._merge_tree(e, t)
            elif e.is_file():
                if t.exists() and t.stat().st_size == e.stat().st_size:
                    continue
                try:
                    shutil.copy2(e, t)
                except Exception:
                    pass

    # ── 9. Audit ──────────────────────────────────────────────────

    def audit(self):
        self.detect_env()
        print("  \u2500\u2500 Packages \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        print()
        for name, info in MANIFEST["python_packages"].items():
            imp = info.get("import", name)
            if not VENV_PY.exists():
                print(f"  \u2717 {name} MISSING (venv not created yet)")
                continue
            r = _run([str(VENV_PY), "-c",
                      f"import {imp}; print(getattr({imp},'__version__','?'))"],
                     capture_output=True, text=True, timeout=30, check=False)
            tag = "\u2713" if r.returncode == 0 else "\u2717"
            ver = r.stdout.strip() if r.returncode == 0 else "MISSING"
            print(f"  {tag} {name} {ver}")
        print()
        print("  \u2500\u2500 Models \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        print()
        for name, info in MANIFEST["hf_models"].items():
            c = self._cached(info["model_id"], info["files"])
            m = [f for f in info["files"] if f not in c]
            tag = "\u2713" if not m else f"\u2717 {len(m)} missing"
            print(f"  {tag} {name}: {info['desc']}")
            for f in m:
                print(f"        missing: {f}")
        print()
        if VENV_PY.exists():
            r = _run([str(VENV_PY), "-c",
                      "import torch; print('CUDA' if torch.version.cuda else 'CPU')"],
                     capture_output=True, text=True, timeout=30, check=False)
            if r.returncode == 0:
                print(f"  torch backend: {r.stdout.strip()}")
        else:
            print("  torch backend: not installed (venv missing)")
        print()

    # ── Main flow ─────────────────────────────────────────────────

    def run_full(self):
        self.detect_env()

        self.log("  \u2500\u2500 Transfer archive \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
        self.log("")
        self._staged_site_packages = None
        self.from_archive = self._adopt_transfer()
        self.log("")

        self.install_sys_deps()
        self.make_venv()
        self.install_transferred_site_packages()
        self.install_packages()
        self.fix_torch_cuda()

        if self.from_archive:
            self.log("  \u2500\u2500 AI models \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500")
            self.log("  \u2713 Already present from transfer archive.")
            self.log("")
        else:
            self.download_models()

        self.write_launchers()
        self._write_receipt()

        self.log("")
        self.log("  \u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550")
        if self.errors:
            self.log(f"  Finished with {len(self.errors)} error(s):")
            for e in self.errors:
                self.log(f"    - {e}")
            self.log("")
            self.log("  Re-run LVS_viewer_install.bat to retry.")
        else:
            self.log("  LVS Viewer setup complete. \u26a1")
            self.log("  Double-click LVS_Viewer.bat to start.")
        self.log(f"  Folder: {SCRIPT_DIR}")
        self.log("  \u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550\u2550")
        self.log("")

        if not self.errors:
            self.offer_package()


# ── CLI ─────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description=f"LVS Viewer Installer v{VERSION}")
    p.add_argument("--audit", action="store_true")
    p.add_argument("--packages", action="store_true")
    p.add_argument("--models", action="store_true")
    p.add_argument("--package", action="store_true")
    args = p.parse_args()
    inst = Installer()
    inst.prepare_install_folder()

    if args.audit:
        inst.audit()
    elif args.package:
        for name, info in MANIFEST["hf_models"].items():
            c = inst._cached(info["model_id"], info["files"])
            if any(f not in c for f in info["files"]):
                print(f"  \u2717 {name} incomplete. Run full install first.")
                sys.exit(1)
        inst.offer_package()
    elif args.packages:
        inst.detect_env()
        inst.make_venv()
        inst.install_packages()
        inst.fix_torch_cuda()
    elif args.models:
        inst.detect_env()
        inst.make_venv()
        inst._staged_site_packages = None
        inst.from_archive = inst._adopt_transfer()
        if not inst.from_archive:
            inst.download_models()
    else:
        inst.run_full()

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n  Interrupted.")
        sys.exit(130)
    except Exception as e:
        print(f"\n\n  FATAL: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
