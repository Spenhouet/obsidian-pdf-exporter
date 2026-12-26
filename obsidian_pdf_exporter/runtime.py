"""Runtime helpers: native library discovery, optional dependency probes."""

from __future__ import annotations

import contextlib
import ctypes.util
import glob
import os
import sys
from pathlib import Path

GTK_PATH_ENV = "OBSIDIAN_PDF_GTK_PATH"

_ORIGINAL_FIND_LIBRARY = "__ope_original_find_library__"

_PLATFORM_FALLBACKS: dict[str, tuple[str, ...]] = {
    "win32": (
        r"C:\Program Files\Inkscape\bin",
        r"C:\Program Files\GTK3-Runtime Win64\bin",
        r"C:\msys64\mingw64\bin",
        r"C:\msys64\ucrt64\bin",
        r"C:\GTK\bin",
    ),
    "darwin": (
        "/opt/homebrew/lib",  # Apple Silicon Homebrew
        "/usr/local/lib",  # Intel Homebrew
        "/opt/local/lib",  # MacPorts
    ),
}


def register_native_dependencies() -> None:
    """Make GTK/Pango/Cairo discoverable for WeasyPrint.

    Per platform:
      * Linux: no-op — distro packages install to standard loader paths.
      * macOS: extend ``ctypes.util.find_library`` so ``OBSIDIAN_PDF_GTK_PATH``
        and Homebrew/MacPorts folders are searched and full dylib paths are
        returned. WeasyPrint loads native libs via ``cffi.FFI.dlopen``, which
        falls back to ``ctypes.util.find_library`` and passes the returned full
        path to ``dlopen``; ``ope setup`` uses the same lookup.
      * Windows: register Inkscape/MSYS2/GTK install dirs with
        ``os.add_dll_directory``.

    Set ``OBSIDIAN_PDF_GTK_PATH`` (``os.pathsep``-separated) to add custom
    directories on any OS. Custom dirs take precedence over fallbacks.
    """
    if sys.platform == "win32":
        _register_windows_dll_dirs(candidate_native_dirs())
    elif sys.platform == "darwin":
        _register_darwin_find_library()
    # Linux: rely on system loader / ldconfig.


def candidate_native_dirs() -> list[Path]:
    """Existing directories to probe for GTK/Pango/Cairo libs on this platform.

    Custom dirs from ``OBSIDIAN_PDF_GTK_PATH`` come first, then platform fallbacks.
    """
    dirs = list(dict.fromkeys((*_env_dirs(), *_platform_fallback_dirs())))
    return [p for p in dirs if p.is_dir()]


def ensure_pandoc() -> None:
    """Ensure a pandoc binary is available, downloading via pypandoc if needed."""
    import pypandoc

    try:
        pypandoc.get_pandoc_path()
    except OSError:
        pypandoc.download_pandoc()


def _env_dirs() -> list[Path]:
    raw = os.environ.get(GTK_PATH_ENV, "")
    return [Path(p) for p in raw.split(os.pathsep) if p]


def _platform_fallback_dirs() -> list[Path]:
    dirs: list[Path] = []
    if sys.platform == "darwin":
        homebrew_prefix = os.environ.get("HOMEBREW_PREFIX", "")
        if homebrew_prefix:
            dirs.append(Path(homebrew_prefix) / "lib")
    dirs.extend(Path(p) for p in _PLATFORM_FALLBACKS.get(sys.platform, ()))
    return list(dict.fromkeys(dirs))


def _register_windows_dll_dirs(candidates: list[Path]) -> None:
    if not hasattr(os, "add_dll_directory"):
        return
    for path in candidates:
        with contextlib.suppress(OSError):
            os.add_dll_directory(str(path))


def _register_darwin_find_library() -> None:
    current = ctypes.util.find_library
    if hasattr(current, _ORIGINAL_FIND_LIBRARY):
        return

    def find_library(name: str) -> str | None:
        custom = [p for p in _env_dirs() if p.is_dir()]
        found = _find_dylib(name, custom)
        if found is not None:
            return found
        found = current(name)
        if found is not None:
            return found
        fallbacks = [p for p in _platform_fallback_dirs() if p.is_dir()]
        return _find_dylib(name, fallbacks)

    setattr(find_library, _ORIGINAL_FIND_LIBRARY, current)
    ctypes.util.find_library = find_library


def _find_dylib(name: str, directories: list[Path]) -> str | None:
    """Find a macOS dylib for ``name`` inside ``directories`` and return its path."""
    if not name or "/" in name or os.sep in name:
        return None
    exact = [name] if name.endswith(".dylib") else [f"lib{name}.dylib", f"{name}.dylib"]
    versioned = f"lib{glob.escape(name)}.[0-9]*.dylib"
    for directory in directories:
        for filename in exact:
            candidate = directory / filename
            if candidate.is_file():
                return str(candidate)
        if not name.endswith(".dylib"):
            for candidate in sorted(directory.glob(versioned)):
                if candidate.is_file():
                    return str(candidate)
    return None
