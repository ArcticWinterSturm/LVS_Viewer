#!/usr/bin/env python3
"""
cressida_installer.py — Cressida Viewer Installer
AGPL v3 · ArcticWinter

Downloads ONLY what the viewer needs:
  pip:  PyQt6, Pillow, torch+CUDA, torchvision+CUDA, diffusers, transformers,
        accelerate, safetensors, huggingface_hub
  AI:   SD 1.5 (4.2 GB), ControlNet softedge (1.4 GB), Hyper-SD LoRA (67 MB)
  NOT:  Florence-2, CLIP, model.pt, HED weights (those are ingest pipeline)

Download chain: aria2c (16 connections, live progress) → curl → urllib
After install: creates transfer .7z for PC #2 (extract + run = no downloads).

Usage:
    python cressida_installer.py              # full install
    python cressida_installer.py --audit      # report what's present
    python cressida_installer.py --packages   # pip only
    python cressida_installer.py --models     # models only
    python cressida_installer.py --package    # create transfer archive
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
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

# Reconfigure stdout/stderr to use UTF-8 with replacement for invalid characters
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
APP_FOLDER_NAME = "Cressida"

def _choose_install_dir() -> Path:
    """Install into a sub-folder of the directory the installer is run from.

    Set CRESSIDA_INSTALL_DIR to override. By default this ALWAYS uses
    ./Cressida under the current working directory, including when launched
    from a folder already named cressida. This keeps installer output contained.
    """
    override = os.environ.get("CRESSIDA_INSTALL_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (RUN_DIR / APP_FOLDER_NAME).resolve()

SCRIPT_DIR = _choose_install_dir()
if platform.system() == "Windows":
    VENV_PY = SCRIPT_DIR / "venv" / "Scripts" / "python.exe"
else:
    VENV_PY = SCRIPT_DIR / "venv" / "bin" / "python"
VENV_DIR = SCRIPT_DIR / "venv"
HF_CACHE = SCRIPT_DIR / ".hf-cache"
DL_DIR = SCRIPT_DIR / "downloads"

for d in (SCRIPT_DIR, HF_CACHE, DL_DIR):
    d.mkdir(parents=True, exist_ok=True)

os.environ["HF_HOME"] = str(HF_CACHE)
os.environ["HF_HUB_CACHE"] = str(HF_CACHE / "hub")
os.environ["TRANSFORMERS_CACHE"] = str(HF_CACHE / "transformers")

VERSION = "1.0.4-win-clean-archive-no-delete"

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
        req.add_header("User-Agent", "cressida-installer/1.0")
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
    """Run a command with a single clean status line.

    Important: pip and winget output is not reliably parseable when piped on
    Windows. We therefore show a spinner and the latest meaningful message by
    default. Percent parsing is only enabled for tools such as 7-Zip that emit
    plain `NN%` progress, not for pip package names like `torch-...%2Bcu126`.
    """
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
        print(f"\r    ✗ {label}: {e}                                     ")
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
                    # Only accept normal progress percentages, not URL escapes
                    # such as torch-2.12.0%2Bcu126.
                    matches = re.findall(r"(?<![A-Za-z0-9_.-])(\d{1,3})%(?![A-Za-z0-9])", cleaned)
                    if matches:
                        pct_seen = max(0, min(100, int(matches[-1])))

        now = time.time()
        if now - last_draw >= 0.2 or reader_done:
            elapsed = int(now - start)
            if pct_seen is not None:
                bw = 25
                filled = pct_seen * bw // 100
                bar = "█" * filled + "░" * (bw - filled)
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
            print(f"\r    ✗ {label}: timed out after {timeout}s{'':<60}")
            return -9, last

    rc = proc.wait()
    print("\r" + " " * 160 + "\r", end="")
    return rc, last


def _run_passthrough(cmd, label: str, timeout: int = 7200, cwd: Optional[Path] = None) -> Tuple[int, str]:
    """Run a console command directly so native progress bars stay intact."""
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    print(f"    → {label}")
    try:
        r = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, cwd=str(cwd) if cwd else None,
            env=env, timeout=timeout, check=False
        )
        return r.returncode, ""
    except subprocess.TimeoutExpired:
        print(f"    ✗ {label}: timed out after {timeout}s")
        return -9, "timeout"
    except Exception as e:
        print(f"    ✗ {label}: {e}")
        return -1, str(e)


def _run_quiet_spinner(cmd, label: str, timeout: int = 7200, cwd: Optional[Path] = None) -> Tuple[int, str]:
    """Run noisy tools quietly with a clean Hermes-style status line."""
    import queue
    import threading

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    start = time.time()
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", cwd=str(cwd) if cwd else None, env=env
        )
    except Exception as e:
        print(f"    ✗ {label}: {e}")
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
                # Keep useful final output, but avoid 7z per-file spam in display.
                if not clean.startswith(("A ", "Compressing ", "Extracting ")):
                    tail = clean[-70:]
        elapsed = int(time.time() - start)
        spin = spinner[elapsed % len(spinner)]
        sys.stdout.write(f"\r    {spin} {label}  elapsed {elapsed//60:02d}:{elapsed%60:02d}  {tail[:70]:<70}")
        sys.stdout.flush()
        if proc.poll() is not None and done:
            break
        if time.time() - start > timeout:
            proc.kill()
            print(f"\r    ✗ {label}: timed out after {timeout}s{'':<80}")
            return -9, tail

    rc = proc.wait()
    print("\r" + " " * 150 + "\r", end="")
    if rc == 0:
        print(f"    ✓ {label}")
    else:
        print(f"    ✗ {label} failed (exit {rc}) {tail[:90]}")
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
    """Watch file size while an external downloader process runs.

    Returns final file size if successful, or 0 on failure.
    """
    t0 = time.time()
    last_sz = -1
    stall = 0
    # Rolling window for speed (last ~20 s)
    samples: list[tuple[float, int]] = []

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
            # keep last 20 s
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

        # 360 iters × 0.5 s = 180 s stall → kill
        if stall > 360:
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

def _aria2c(url: str, dest: Path) -> Tuple[bool, int]:
    """Download via aria2c using aria2's own real progress.

    Do NOT monitor dest.stat().st_size here. On Windows/aria2 a partially
    downloaded file can have its final logical size while the .aria2 control file
    tracks what is actually complete. Watching file size produces fake 30 GB/s
    and can mark incomplete wheels as complete.
    """
    total = _get_remote_size(url)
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

    # Only clean up tiny obvious error pages, never large partial wheels/models.
    if dest.exists() and dest.stat().st_size < 4096:
        for p in dest.parent.glob(dest.name + "*"):
            try:
                p.unlink()
            except Exception:
                pass
    return False, 0

# ── curl ──────────────────────────────────────────────────────────────

def _curl(url: str, dest: Path) -> Tuple[bool, int]:
    """Download via curl with our own progress bar."""
    total = _get_remote_size(url)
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

    # Only clean up if tiny (potential error page)
    if dest.exists() and dest.stat().st_size < 4096:
        try:
            dest.unlink()
        except Exception:
            pass

    return False, 0


# ── urllib ────────────────────────────────────────────────────────────

def _urllib_dl(url: str, dest: Path) -> Tuple[bool, int]:
    """Download via urllib with progress bar and resume support."""
    from urllib.request import Request, urlopen
    import urllib.error

    total = _get_remote_size(url)
    curr_sz = 0
    mode = "wb"
    req = Request(url)
    req.add_header("User-Agent", "cressida-installer/1.0")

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
                req.add_header("User-Agent", "cressida-installer/1.0")
                resp = urlopen(req, timeout=600)
                mode = "wb"
                curr_sz = 0
            else:
                raise e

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
    """Try aria2c → curl → urllib. Returns (ok, bytes, method_name)."""
    dest.parent.mkdir(parents=True, exist_ok=True)

    expected_size = _get_remote_size(url)
    
    aria2_ctrl = Path(str(dest) + ".aria2")

    # Check if already complete. If a .aria2 control file exists, the download is
    # NOT complete even when the wheel/model file has its final logical size.
    # aria2 must be allowed to resume/verify it.
    if dest.exists() and expected_size > 0 and dest.stat().st_size == expected_size and not aria2_ctrl.exists():
        return True, expected_size, "cached"
    if aria2_ctrl.exists():
        print(f"    Resuming partial download: {dest.name}")

    # If Content-Length is unknown, do not blindly trust downloads/ files.
    # Re-run the downloader so it can resume/validate instead of planting a
    # possibly partial file into the HF cache.

    if shutil.which("aria2c"):
        ok, sz = _aria2c(url, dest)
        if ok:
            return True, sz, "aria2c"

    if shutil.which("curl"):
        ok, sz = _curl(url, dest)
        if ok:
            return True, sz, "curl"

    ok, sz = _urllib_dl(url, dest)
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
    req = Request(page_url, headers={"User-Agent": "cressida-installer/1.0"})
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
        print(f"    ✗ {package} wheel download failed")
        return None
    print(f"    ✓ {package} wheel ready: {human(sz)} via {method}")
    return dest


def plant_hf(local: Path, model_id: str, filename: str):
    """Plant a downloaded file into HF cache layout for transformers/diffusers."""
    slug = model_id.replace("/", "--")
    root = HF_CACHE / "hub" / f"models--{slug}"
    blobs = root / "blobs"
    refs = root / "refs"
    
    # Check if refs/main exists and contains a snapshot directory name
    rf = refs / "main"
    snap_dir_name = "main"
    if rf.exists():
        try:
            val = rf.read_text(encoding="utf-8").strip()
            # If it looks like a git commit hash (40 hex chars)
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
    
    # Use hard link or copy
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


# ═══════════════════════════════════════════════════════════════════════
# INSTALLER
# ═══════════════════════════════════════════════════════════════════════

class Installer:
    def __init__(self):
        self.errors: List[str] = []
        self.from_archive = False
        self._download_start: float = 0
        self._total_dl_bytes: int = 0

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
                self.log(f"  ✓ Adopted existing {label}: {src} → {dst}")
                return
            # Merge caches/downloads; do not blindly overlay arbitrary dirs.
            if label in {"HF cache", "downloads"}:
                self._merge_tree(src, dst)
                self.log(f"  ✓ Merged existing {label}: {src} → {dst}")
        except Exception as e:
            self.log(f"  ~ Could not adopt {label} from {src}: {e}")

    def adopt_existing_install_state(self):
        """Bring previous root-folder installer output into ./Cressida.

        This is what prevents re-downloading/re-installing when a prior run put
        venv/.hf-cache/downloads directly in the run folder.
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
                        self.log(f"  ✓ Backed up incomplete install venv: {backup.name}")
                    shutil.move(str(src_venv), str(dst_venv))
                    self.log(f"  ✓ Adopted existing venv ({src_score}/{len(MANIFEST['python_packages'])} packages already present)")
                except Exception as e:
                    self.log(f"  ~ Could not move existing venv: {e}")
                    self.log("  ~ Will continue with install-folder venv")
            elif src_score >= 0 and dst_score >= src_score:
                self.log(f"  ✓ Existing install-folder venv is best ({dst_score}/{len(MANIFEST['python_packages'])} packages present)")
            elif src_score < 0:
                self.log("  ~ Old root venv exists but is not compatible with this Python; ignoring it")

        self._merge_or_move_dir(RUN_DIR / ".hf-cache", SCRIPT_DIR / ".hf-cache", "HF cache")
        self._merge_or_move_dir(RUN_DIR / "downloads", SCRIPT_DIR / "downloads", "downloads")

    def report_excluded_generated_items(self) -> List[Path]:
        """Report generated junk that will be excluded from transfer archives.

        Important: this function intentionally deletes nothing. Broken/incomplete
        venvs, partial downloads, and old archives are ignored by packaging but
        left on disk for the user to inspect/remove manually.
        """
        patterns = [
            "venv", "venv.*", "venv.incomplete-*", "venv.bak-*", "venv.old-*",
            "downloads", "_transfer_unpack", "cressida-transfer-*.7z*",
            "__pycache__",
        ]
        found: List[Path] = []
        for pat in patterns:
            found.extend(SCRIPT_DIR.glob(pat))
        # Stable order, unique paths.
        unique = sorted({x.resolve(): x for x in found}.values(), key=lambda x: x.name.lower())
        return unique


    def prepare_install_folder(self):
        """Make the install folder self-contained and adopt previous generated state."""
        SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
        self.adopt_existing_install_state()
        # Copy the installer itself and common app files if they are next to it.
        # This keeps all generated state in ./Cressida while still allowing the
        # script to be launched from Downloads/Desktop/etc.
        patterns = [
            "cressida_installer.py", "cressida_installer.txt", "cressida.py",
            "CRESSIDA_INSTALLER_ARCHITECTURE.md",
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
        # Always write a stable installer launcher into the install folder.
        installer_target = SCRIPT_DIR / "cressida_installer.py"
        if not installer_target.exists():
            try:
                shutil.copy2(Path(__file__).resolve(), installer_target)
            except Exception:
                pass
        (SCRIPT_DIR / "Cressida-Install.bat").write_text(
            "@echo off\r\n"
            "title Cressida Installer\r\n"
            "cd /d \"%~dp0\"\r\n"
            "python \"cressida_installer.py\" %*\r\n"
            "echo.\r\n"
            "echo Cressida installer finished. Press any key to close this window.\r\n"
            "pause >nul\r\n", encoding="utf-8")
        if copied:
            self.log(f"  ✓ Copied {copied} app file(s)/folder(s) into install folder")

    # ── 1. Environment ──────────────────────────────────────────────

    def detect_env(self):
        title = f"CRESSIDA VIEWER INSTALLER v{VERSION}"
        width = max(46, len(title) + 6)
        self.log("  ╔" + "═" * width + "╗")
        self.log("  ║" + title.center(width) + "║")
        self.log("  ╚" + "═" * width + "╝")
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
                self.log("  ⚠ ~8 GB free recommended for models")
        except Exception:
            pass

        smi = shutil.which("nvidia-smi")
        if smi:
            try:
                r = _run([smi, "--query-gpu=name,memory.total",
                          "--format=csv,noheader"],
                         capture_output=True, text=True, timeout=15, check=False)
                if r.returncode == 0 and r.stdout.strip():
                    p = r.stdout.strip().splitlines()[0].split(",")
                    self.log(f"  GPU:      {p[0].strip()} ({p[1].strip() if len(p)>1 else '?'})")
            except Exception:
                pass
        else:
            self.log("  GPU:      None detected (CPU fallback)")
        self.log("")

    # ── 2. System tools ─────────────────────────────────────────────

    def install_sys_deps(self):
        self.log("  ── System tools ───────────────────────────")
        self.log("")
        if self.from_archive:
            self.log("  > Transfer archive present — skipping aria2c.")
            self._ensure_7z()
            self.log("")
            return

        _refresh_tool_paths()

        if shutil.which("aria2c"):
            self.log("  ✓ aria2c found")
        elif _find_winget():
            self.log("  ⋯ winget install aria2c…")
            _winget_install("aria2.aria2", "aria2c", timeout=900)
            self.log("  ✓ aria2c installed" if shutil.which("aria2c") else "  ~ aria2c not installed (curl/urllib fallback OK)")
        else:
            self.log("  ~ aria2c missing (curl/urllib fallback OK)")

        seven = _find_7z()
        if seven:
            self.log(f"  ✓ 7-Zip found: {seven}")
        elif _find_winget():
            self.log("  ⋯ winget install 7-Zip…")
            _winget_install("7zip.7zip", "7-Zip", timeout=900)
            seven = _find_7z()
            self.log(f"  ✓ 7-Zip installed: {seven}" if seven else "  ~ 7-Zip not found after winget (only transfer archives disabled)")
        else:
            self.log("  ~ 7-Zip missing (only transfer archives disabled)")
        self.log("")

    def _ensure_7z(self) -> Optional[str]:
        p = _find_7z()
        if p:
            return p
        if _find_winget():
            self.log("  ⋯ Installing 7-Zip via winget…")
            _winget_install("7zip.7zip", "7-Zip", timeout=900)
            p = _find_7z()
            if p:
                return p
        return None


    # ── 3. Venv ────────────────────────────────────────────────────

    def make_venv(self):
        self.log("  ── Python environment ─────────────────────")
        self.log("")
        if not VENV_PY.exists():
            self.log(f"  ⋯ Creating venv…")
            rc, last = _run_streaming([sys.executable, "-m", "venv", str(VENV_DIR)], "Creating venv", timeout=300)
            if rc != 0:
                raise RuntimeError(f"venv creation failed: {last}")
            self.log("  ✓ venv created")
        else:
            self.log("  ✓ venv exists")
        self.log("  ⋯ Upgrading pip…")
        rc, last = _run_passthrough([str(VENV_PY), "-m", "pip", "install", "--upgrade",
              "pip", "setuptools", "wheel", "--progress-bar", "on"], "Upgrading pip", timeout=600)
        if rc != 0:
            self.errors.append(f"pip upgrade: {last}")
            self.log(f"  ~ pip upgrade returned exit {rc}")
        self.log("")

    # ── 4. Packages ────────────────────────────────────────────────

    TORCH_PKGS = {"torch", "torchvision"}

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

        if not force and torch_ok and tv_ok and (cuda_ok or not shutil.which("nvidia-smi")):
            self.log(f"  ✓ torch {torch_ver} — PyTorch CUDA")
            self.log(f"  ✓ torchvision {tv_ver} — TorchVision CUDA")
            return True

        self.log("  ── PyTorch CUDA wheels ───────────────────")
        self.log("  Using resumable wheel downloads (aria2/curl/urllib), not pip download.")
        self.log("  If interrupted, re-run and it resumes from downloads\\wheels.")
        wheels_dir = DL_DIR / "wheels"
        wheels_dir.mkdir(parents=True, exist_ok=True)

        # Install small deps first; this avoids pip re-solving the giant wheel path.
        _run_passthrough([str(VENV_PY), "-m", "pip", "install", "--upgrade",
                          "filelock", "typing-extensions", "sympy", "networkx", "jinja2",
                          "fsspec", "setuptools<82", "--progress-bar", "on"],
                         "Installing PyTorch support deps", timeout=900)

        indexes: List[Tuple[str, str]] = []
        primary = torch_info.get("index")
        if primary:
            indexes.append(("primary", primary))
        for tag, url in self.CUDA_INDEXES:
            if url not in [u for _, u in indexes]:
                indexes.append((tag, url))

        for tag, url in indexes:
            self.log(f"  ⋯ Resolving wheels from {tag}: {url}")
            torch_whl = _resumable_download_wheel("torch", url, wheels_dir)
            tv_whl = _resumable_download_wheel("torchvision", url, wheels_dir)
            if not torch_whl or not tv_whl:
                self.log(f"  ~ Could not get both wheels from {tag}; trying next index…")
                continue

            self.log("  ⋯ Installing local torch wheel…")
            rc, last = _run_passthrough([str(VENV_PY), "-m", "pip", "install", "--no-deps",
                                         str(torch_whl)], "Installing local torch wheel", timeout=2400)
            if rc != 0:
                self.log(f"  ~ torch local install failed: {last[:120]}")
                continue

            self.log("  ⋯ Installing local torchvision wheel…")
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
                self.log(f"  ✓ torch {lines[0] if lines else '?'}")
                self.log(f"  ✓ torchvision {lines[1] if len(lines)>1 else '?'}")
                self.log(f"  ✓ backend {lines[2] if len(lines)>2 else '?'}")
                return True
            self.log(f"  ~ local wheels installed but import check failed: {check.stderr[-200:]}")

        self.errors.append("torch/torchvision: resumable wheel install failed")
        return False

    def _install_one_package(self, name: str, info: Dict[str, Any], idx: int, total_pkgs: int, no_deps: bool = False) -> bool:
        """Install one non-torch package. Never use this for torch/torchvision."""
        if name in self.TORCH_PKGS:
            raise RuntimeError("internal error: torch packages must use resumable wheel installer")
        imp = info.get("import", name)
        r = _run([str(VENV_PY), "-c",
                  f"import {imp}; print(getattr({imp},'__version__','?'))"],
                 capture_output=True, text=True, timeout=30, check=False)
        if r.returncode == 0:
            ver = r.stdout.strip()
            self.log(f"  ✓ {name} {ver} — {info['desc']}")
            return True

        self.log(f"  ✗ {name} MISSING — {info['desc']}")
        pip = [str(VENV_PY), "-m", "pip", "install", "--progress-bar", "on"]
        if no_deps:
            pip.append("--no-deps")
        if info.get("index"):
            pip += ["--index-url", info["index"],
                    "--extra-index-url", "https://pypi.org/simple"]
        pip.append(info["pip"])
        self.log(f"  ⋯ Installing {name}{' (no deps)' if no_deps else ''}…")
        try:
            rc, last = _run_passthrough(pip, f"Installing {name}", timeout=3600)
            if rc == 0:
                _show_step(idx, total_pkgs, f"installed {name}", prefix="  ")
                print()
                self.log(f"  ↑ {name} installed")
                return True
            self.log(f"  ✗ {name} FAILED (exit {rc}) {last[:100]}")
            self.errors.append(f"pip {name}: exit {rc}")
            return False
        except Exception as e:
            self.log(f"  ✗ {name} FAILED: {e}")
            self.errors.append(f"pip {name}: {e}")
            return False

    def install_packages(self):
        self.log("  ── Software components ────────────────────")
        self.log("")

        total_pkgs = len(MANIFEST["python_packages"])
        infos = MANIFEST["python_packages"]

        # CRITICAL ORDER:
        # 1) Install small/safe packages first.
        # 2) Install torch+torchvision with resumable aria2/curl/urllib wheels.
        # 3) Only after torch exists, install packages like accelerate that declare
        #    torch as a dependency. This prevents pip from ever downloading the
        #    2.6 GB torch wheel itself.
        pre_torch = ["PyQt6", "Pillow", "safetensors", "huggingface_hub", "transformers"]
        # peft declares torch as dependency → must be installed post-torch,
        # same rule as accelerate, so pip never fetches the 2.6 GB wheel itself.
        post_torch = ["diffusers", "accelerate", "peft"]
        step_index = 0

        for name in pre_torch:
            if name not in infos:
                continue
            step_index += 1
            _show_step(step_index - 1, total_pkgs, f"checking {name}", prefix="  ")
            print()
            self._install_one_package(name, infos[name], step_index, total_pkgs)

        # Show skipped manifest slots cleanly, then do both wheels together.
        for name in ("torch", "torchvision"):
            step_index += 1
            _show_step(step_index - 1, total_pkgs, f"checking {name}", prefix="  ")
            print()
        torch_ok = self.install_torch_family_resumable(force=False)
        if not torch_ok:
            self.log("  ✗ PyTorch failed; refusing to let pip fetch torch as a dependency.")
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

        # If manifest changes later, handle extras after torch is safely present.
        handled = set(pre_torch) | set(post_torch) | self.TORCH_PKGS
        for name, info in infos.items():
            if name in handled:
                continue
            step_index += 1
            _show_step(step_index - 1, total_pkgs, f"checking {name}", prefix="  ")
            print()
            self._install_one_package(name, info, step_index, total_pkgs)

        self.log("")


    # CUDA indexes to try — newest first (cu126/cu128 have Python 3.14 wheels)
    CUDA_INDEXES = [
        ("cu126", "https://download.pytorch.org/whl/cu126"),
        ("cu128", "https://download.pytorch.org/whl/cu128"),
        ("cu124", "https://download.pytorch.org/whl/cu124"),
        ("cu121", "https://download.pytorch.org/whl/cu121"),
    ]

    def fix_torch_cuda(self):
        """If CUDA GPU present but torch is CPU-only, force reinstall with resumable wheels."""
        if not shutil.which("nvidia-smi"):
            return

        self.log("  ── CUDA check ─────────────────────────────")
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
            self.log(f"  ✓ torch has CUDA {cv} — OK")
            self.log("")
            return

        self.log("  ⚠ torch is CPU-only but CUDA GPU detected — reinstalling with resumable CUDA wheels.")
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
        self.log("  ── AI models (viewer generation only) ─────")
        self.log("")

        dl_method = "aria2c" if shutil.which("aria2c") else \
                    "curl" if shutil.which("curl") else "urllib"
        self.log(f"  Download method: {dl_method}")
        self.log("")

        # Collect all missing files — show per-model summary
        plan: List[Tuple[str, str, str, str]] = []  # (model_name, mid, fname, url)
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
                self.log(f"  ✓ [{mname}] {minfo['desc']} — all cached")

        if not plan:
            self.log("")
            self.log("  ✓ All models present — nothing to download.")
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
                self.log(f"    ✓ {human(sz)} via {method}  "
                         f"({human(speed)}/s overall, "
                         f"{human(self._total_dl_bytes)} done)")
            elif ok and method == "cached":
                self._total_dl_bytes += sz
                _show_step(i, len(plan), f"models: cached {mname}", prefix="  ")
                print()
                self.log(f"    ✓ {human(sz)} (cached)")
            else:
                failed += 1
                self.errors.append(f"hf {mname}/{fname}")
                self.log(f"    ✗ FAILED")

        elapsed = time.time() - self._download_start
        if self._total_dl_bytes > 0:
            speed = self._total_dl_bytes / max(elapsed, 0.01)
            self.log("")
            self.log(f"  Downloaded {human(self._total_dl_bytes)} in "
                     f"{elapsed:.0f}s ({human(speed)}/s avg)")
        if failed:
            self.log(f"  ✗ {failed} file(s) failed — re-run to retry")
        self.log("")

    # ── 7. Launchers ───────────────────────────────────────────────

    def write_launchers(self):
        # Viewer (no console)
        (SCRIPT_DIR / "Cressida.bat").write_text(
            "@echo off\r\n"
            f"cd /d \"{SCRIPT_DIR}\"\r\n"
            f"set HF_HOME={SCRIPT_DIR}\\.hf-cache\r\n"
            f"set HF_HUB_CACHE={SCRIPT_DIR}\\.hf-cache\\hub\r\n"
            f"set TRANSFORMERS_CACHE={SCRIPT_DIR}\\.hf-cache\\transformers\r\n"
            f"if exist \"venv\\Scripts\\pythonw.exe\" (\r\n"
            f"    start \"\" \"venv\\Scripts\\pythonw.exe\" \"cressida.py\" %*\r\n"
            f") else (\r\n"
            f"    \"venv\\Scripts\\python.exe\" \"cressida.py\" %*\r\n"
            f")\r\n", encoding="utf-8")

        self.log(f"  ✓ Launcher: Cressida.bat")

    def _write_receipt(self):
        lines = [
            f"# Cressida Viewer v{VERSION} — Receipt",
            f"- **Date:** {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"- **Platform:** {platform.system()} {platform.release()}",
            f"- **Dir:** {SCRIPT_DIR}",
            f"- **Errors:** {len(self.errors)}",
        ]
        if self.errors:
            lines += ["", "## Errors"] + [f"- ✗ {e}" for e in self.errors]
        (SCRIPT_DIR / "receipt.md").write_text("\n".join(lines), encoding="utf-8")
        self.log(f"  ✓ receipt.md")

    # ── 8. Transfer archive ────────────────────────────────────────

    def offer_package(self):
        if self.errors:
            self.log("  Skipping transfer archive (install incomplete).")
            return
        sz = self._ensure_7z()
        if not sz:
            self.log("  ~ No 7-Zip; skipping transfer archive.")
            return
        self.log("")
        self.log("  ┌──────────────────────────────────────┐")
        self.log("  │     TRANSFER TO ANOTHER PC            │")
        self.log("  └──────────────────────────────────────┘")
        self.log("  Create portable .7z with all models.")
        self.log("  PC #2: extract → run Cressida-Install.bat → done.")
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
        out = SCRIPT_DIR / f"cressida-transfer-{VERSION}-{ts}.7z"
        self.log(f"  ⋯ Creating {out.name}…")
        include_names = [
            ".hf-cache",
            "cressida_installer.py",
            "Cressida-Install.bat",
            "Cressida.bat",
            "cressida.py",
            # App modules — required so a pack → extract → repack cycle on
            # PC #2 stays lossless (circular 7z behavior).
            "cressida_*.py",
            "burst_labels.py",
            "hesitancy_parser.py",
            "hesitancy*.txt",
            "assets",
            "resources",
            "models",
            "*.ui",
            "*.qss",
            "*.md",
        ]
        include_paths: List[str] = []
        seen: set = set()
        for name in include_names:
            matches = list(SCRIPT_DIR.glob(name)) if any(ch in name for ch in "*?") else [SCRIPT_DIR / name]
            for m in matches:
                rel = str(m.relative_to(SCRIPT_DIR)) if m.exists() else None
                if rel and rel not in seen and m.name.lower() not in {"receipt.md"}:
                    seen.add(rel)
                    include_paths.append(rel)
        excluded = self.report_excluded_generated_items()
        if excluded:
            self.log("  Archive will ignore generated/non-transfer folders:")
            for e in excluded[:12]:
                self.log(f"    - {e.name}")
            if len(excluded) > 12:
                self.log(f"    - ...and {len(excluded)-12} more")
        if not include_paths:
            self.log("  ✗ Nothing clean to archive.")
            return
        cmd = [sz, "a", "-t7z", "-mx=5", "-mmt=on", "-ssw", "-bb0", "-bsp0",
               "-v4000m", str(out)] + include_paths
        try:
            rc, last = _run_quiet_spinner(cmd, "Creating transfer archive", timeout=7200, cwd=SCRIPT_DIR)
            if rc == 0:
                parts = sorted(SCRIPT_DIR.glob(str(out.name) + ".*"))
                if parts:
                    total = sum(p.stat().st_size for p in parts)
                    self.log(f"  Done. {len(parts)} file(s), {human(total)}:")
                    for p in parts:
                        self.log(f"      {p.name}  ({human(p.stat().st_size)})")
                elif out.exists():
                    self.log(f"  Done. {out.name} ({human(out.stat().st_size)})")
                self.log("")
                self.log("  PC #2: extract → double-click Cressida-Install.bat")
            else:
                self.log(f"  ✗ Archive failed (7z exit {rc}) {last[:100]}")
        except Exception as e:
            self.log(f"  ✗ Archive failed: {e}")
        self.log("")

    def _adopt_transfer(self) -> bool:
        cands = list(SCRIPT_DIR.glob("cressida-transfer-*.7z"))
        cands += list(SCRIPT_DIR.glob("cressida-transfer-*.7z.001"))
        if not cands:
            return False
        cands.sort(key=lambda p: p.name, reverse=True)
        archive = cands[0]
        self.log(f"  + Transfer archive: {archive.name}")
        sz = self._ensure_7z()
        if not sz:
            self.log("  ✗ No 7-Zip for extraction.")
            return False
        tmp = SCRIPT_DIR / "_transfer_unpack"
        if tmp.exists():
            _safe_rmtree(tmp)
        tmp.mkdir(parents=True)
        self.log("  ⋯ Extracting…")
        rc, last = _run_quiet_spinner([sz, "x", str(archive), "-y", "-bb0", "-bsp0", f"-o{tmp}"],
                                      "Extracting transfer archive", timeout=7200)
        if rc != 0:
            self.log(f"  ✗ Extraction failed (exit {rc}) {last[:100]}")
            return False
        src_hf = tmp / ".hf-cache"
        if src_hf.is_dir():
            self._merge_tree(src_hf, HF_CACHE)
            self.log("  ✓ HF cache merged")
        # Circular un7z: restore app files (py modules, bats, assets) too, so
        # extract → install → re-package round-trips losslessly. Existing
        # files of identical size are skipped by _merge_tree (never clobbers).
        for entry in tmp.iterdir():
            if entry.name == ".hf-cache":
                continue
            dst = SCRIPT_DIR / entry.name
            if entry.is_dir():
                self._merge_tree(entry, dst)
            elif entry.is_file() and not dst.exists():
                try:
                    shutil.copy2(entry, dst)
                except Exception:
                    pass
        self.log("  ✓ App files restored from archive")
        ok = True
        for mn, mi in MANIFEST["hf_models"].items():
            c = self._cached(mi["model_id"], mi["files"])
            m = [f for f in mi["files"] if f not in c]
            if m:
                ok = False
                self.log(f"  ✗ {mn}: {len(m)} missing")
        if ok:
            _safe_rmtree(tmp)
            self.log("  ✓ Transfer archive adopted.")
            return True
        self.log("  ~ Incomplete archive; will download missing.")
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
                try: shutil.copy2(e, t)
                except Exception: pass

    # ── 9. Audit ──────────────────────────────────────────────────

    def audit(self):
        self.detect_env()
        print("  ── Packages ───────────────────────────────")
        print()
        for name, info in MANIFEST["python_packages"].items():
            imp = info.get("import", name)
            if not VENV_PY.exists():
                print(f"  ✗ {name} MISSING (venv not created yet)")
                continue
            r = _run([str(VENV_PY), "-c",
                      f"import {imp}; print(getattr({imp},'__version__','?'))"],
                     capture_output=True, text=True, timeout=30, check=False)
            tag = "✓" if r.returncode == 0 else "✗"
            ver = r.stdout.strip() if r.returncode == 0 else "MISSING"
            print(f"  {tag} {name} {ver}")
        print()
        print("  ── Models ─────────────────────────────────")
        print()
        for name, info in MANIFEST["hf_models"].items():
            c = self._cached(info["model_id"], info["files"])
            m = [f for f in info["files"] if f not in c]
            tag = "✓" if not m else f"✗ {len(m)} missing"
            print(f"  {tag} {name}: {info['desc']}")
            for f in m:
                print(f"        missing: {f}")
        # torch CUDA check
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

        self.log("  ── Transfer archive ───────────────────────")
        self.log("")
        self.from_archive = self._adopt_transfer()
        self.log("")

        self.install_sys_deps()
        self.make_venv()
        self.install_packages()
        self.fix_torch_cuda()

        if self.from_archive:
            self.log("  ── AI models ──────────────────────────────")
            self.log("  ✓ Already present from transfer archive.")
            self.log("")
        else:
            self.download_models()

        self.write_launchers()
        self._write_receipt()

        self.log("")
        self.log("  ══════════════════════════════════════════")
        if self.errors:
            self.log(f"  Finished with {len(self.errors)} error(s):")
            for e in self.errors:
                self.log(f"    - {e}")
            self.log("")
            self.log("  Re-run Cressida-Install.bat to retry.")
        else:
            self.log("  Cressida Viewer setup complete. ⚡")
            self.log("  Double-click Cressida.bat to start.")
        self.log(f"  Folder: {SCRIPT_DIR}")
        self.log("  ══════════════════════════════════════════")
        self.log("")

        if not self.errors:
            self.offer_package()


# ── CLI ─────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description=f"Cressida Viewer Installer v{VERSION}")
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
                print(f"  ✗ {name} incomplete. Run full install first.")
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
