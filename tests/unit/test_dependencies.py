"""Tests for native-dep discovery, diagnosis, and setup verification."""

from __future__ import annotations

import ctypes.util
from typing import TYPE_CHECKING

import cffi.api
import pytest
from typer.testing import CliRunner

from obsidian_pdf_exporter import dependencies
from obsidian_pdf_exporter import main as cli_main
from obsidian_pdf_exporter import runtime
from obsidian_pdf_exporter.core import exporter
from obsidian_pdf_exporter.templates.builtin.default import DefaultTemplate

if TYPE_CHECKING:
    from pathlib import Path


_TSCHOONJ_DLLS = (
    "libgobject-2.0-0.dll",
    "libpango-1.0-0.dll",
    "libpangoft2-1.0-0.dll",
    "libharfbuzz-0.dll",
    "libfontconfig-1.dll",
)

_HOMEBREW_DYLIBS = (
    "libgobject-2.0.dylib",
    "libpango-1.0.dylib",
    "libpangoft2-1.0.dylib",
    "libharfbuzz.dylib",
    "libharfbuzz-subset.dylib",
    "libfontconfig.dylib",
)


@pytest.fixture
def fake_gtk_dir(tmp_path: Path) -> Path:
    """Directory mimicking a tschoonj GTK3-Runtime-Win64 ``bin`` install."""
    gtk = tmp_path / "GTK3-Runtime Win64" / "bin"
    gtk.mkdir(parents=True)
    for name in _TSCHOONJ_DLLS:
        (gtk / name).write_bytes(b"")
    return gtk


@pytest.fixture
def fake_homebrew_lib(tmp_path: Path) -> Path:
    """Directory mimicking Apple Silicon Homebrew ``/opt/homebrew/lib``."""
    lib = tmp_path / "opt" / "homebrew" / "lib"
    lib.mkdir(parents=True)
    for name in _HOMEBREW_DYLIBS:
        (lib / name).write_bytes(b"")
    return lib


def _setup_fake_darwin(
    monkeypatch: pytest.MonkeyPatch,
    fallbacks: tuple[str, ...],
    base_find_library=None,  # noqa: ANN001 - test stub callable
) -> None:
    """Simulate macOS where the system dyld search does not find Homebrew libs."""
    monkeypatch.setattr(runtime.sys, "platform", "darwin")
    monkeypatch.setattr(dependencies.sys, "platform", "darwin")
    monkeypatch.delenv(runtime.GTK_PATH_ENV, raising=False)
    monkeypatch.delenv("HOMEBREW_PREFIX", raising=False)
    monkeypatch.setitem(runtime._PLATFORM_FALLBACKS, "darwin", fallbacks)
    monkeypatch.setattr(
        ctypes.util,
        "find_library",
        base_find_library or (lambda _name: None),
    )


def test_windows_lib_present_matches_mingw_naming(
    monkeypatch: pytest.MonkeyPatch, fake_gtk_dir: Path
) -> None:
    """Detection accepts ``lib<name>-<so>.dll`` from the tschoonj package."""
    monkeypatch.setattr(dependencies.sys, "platform", "win32")
    monkeypatch.setattr(dependencies, "candidate_native_dirs", lambda: [fake_gtk_dir])
    for lib in (
        "gobject-2.0",
        "pango-1.0",
        "pangoft2-1.0",
        "harfbuzz",
        "fontconfig",
    ):
        assert dependencies._lib_present(lib), lib


def test_windows_harfbuzz_subset_accepts_bundled_libharfbuzz(
    monkeypatch: pytest.MonkeyPatch, fake_gtk_dir: Path
) -> None:
    """Bundled libharfbuzz-0.dll counts: tschoonj ships no separate subset DLL."""
    monkeypatch.setattr(dependencies.sys, "platform", "win32")
    monkeypatch.setattr(dependencies, "candidate_native_dirs", lambda: [fake_gtk_dir])
    assert dependencies._lib_present("harfbuzz-subset")


def test_windows_lib_absent_when_dir_empty(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Empty candidate dirs report every lib as missing."""
    monkeypatch.setattr(dependencies.sys, "platform", "win32")
    monkeypatch.setattr(dependencies, "candidate_native_dirs", lambda: [tmp_path])
    for lib in dependencies._REQUIRED_LIBS:
        assert not dependencies._lib_present(lib), lib


def test_darwin_register_resolves_homebrew_dylibs(
    monkeypatch: pytest.MonkeyPatch, fake_homebrew_lib: Path
) -> None:
    """On macOS, ``ctypes.util.find_library`` resolves Homebrew libs by full path."""
    _setup_fake_darwin(monkeypatch, (str(fake_homebrew_lib),))

    runtime.register_native_dependencies()

    for lib in dependencies._REQUIRED_LIBS:
        assert ctypes.util.find_library(lib) == str(fake_homebrew_lib / f"lib{lib}.dylib")


def test_darwin_register_matches_versioned_and_explicit_dylib_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Versioned ``lib<name>.<ver>.dylib`` works without matching sibling libs."""
    lib_dir = tmp_path / "lib"
    lib_dir.mkdir()
    (lib_dir / "libgobject-2.0.0.dylib").write_bytes(b"")
    (lib_dir / "libharfbuzz-subset.0.dylib").write_bytes(b"")
    _setup_fake_darwin(monkeypatch, (str(lib_dir),))

    runtime.register_native_dependencies()

    assert ctypes.util.find_library("gobject-2.0") == str(lib_dir / "libgobject-2.0.0.dylib")
    assert ctypes.util.find_library("libgobject-2.0.0.dylib") == str(
        lib_dir / "libgobject-2.0.0.dylib"
    )
    assert ctypes.util.find_library("harfbuzz-subset") == str(
        lib_dir / "libharfbuzz-subset.0.dylib"
    )
    assert ctypes.util.find_library("harfbuzz") is None


def test_darwin_register_precedence_custom_then_system_then_fallback(
    monkeypatch: pytest.MonkeyPatch, fake_homebrew_lib: Path, tmp_path: Path
) -> None:
    """``OBSIDIAN_PDF_GTK_PATH`` beats system lookup, which beats fallbacks."""
    custom_dir = tmp_path / "custom"
    custom_dir.mkdir()
    (custom_dir / "libgobject-2.0.dylib").write_bytes(b"")

    def fake_system(name: str) -> str | None:
        if name in {"gobject-2.0", "pango-1.0"}:
            return f"/usr/local/lib/lib{name}.dylib"
        return None

    _setup_fake_darwin(monkeypatch, (str(fake_homebrew_lib),), base_find_library=fake_system)
    monkeypatch.setenv(runtime.GTK_PATH_ENV, str(custom_dir))

    runtime.register_native_dependencies()

    assert ctypes.util.find_library("gobject-2.0") == str(custom_dir / "libgobject-2.0.dylib")
    assert ctypes.util.find_library("pango-1.0") == "/usr/local/lib/libpango-1.0.dylib"
    assert ctypes.util.find_library("harfbuzz") == str(fake_homebrew_lib / "libharfbuzz.dylib")


def test_darwin_register_uses_homebrew_prefix_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``HOMEBREW_PREFIX`` adds ``<prefix>/lib`` to the macOS fallback search."""
    prefix = tmp_path / "custom-brew"
    lib_dir = prefix / "lib"
    lib_dir.mkdir(parents=True)
    (lib_dir / "libpango-1.0.dylib").write_bytes(b"")
    _setup_fake_darwin(monkeypatch, ())
    monkeypatch.setenv("HOMEBREW_PREFIX", str(prefix))

    runtime.register_native_dependencies()

    assert ctypes.util.find_library("pango-1.0") == str(lib_dir / "libpango-1.0.dylib")
    assert lib_dir in runtime.candidate_native_dirs()


def test_darwin_register_is_idempotent(
    monkeypatch: pytest.MonkeyPatch, fake_homebrew_lib: Path
) -> None:
    """Calling ``register_native_dependencies`` repeatedly does not double-wrap."""
    _setup_fake_darwin(monkeypatch, (str(fake_homebrew_lib),))

    runtime.register_native_dependencies()
    first_wrapper = ctypes.util.find_library
    runtime.register_native_dependencies()

    assert ctypes.util.find_library is first_wrapper


def test_darwin_cffi_dlopen_passes_full_path_to_backend(
    monkeypatch: pytest.MonkeyPatch, fake_homebrew_lib: Path
) -> None:
    """``cffi`` falls back to ``find_library`` and passes the full path to ``dlopen``."""
    _setup_fake_darwin(monkeypatch, (str(fake_homebrew_lib),))
    runtime.register_native_dependencies()

    attempted: list[str] = []

    class FakeBackend:
        def load_library(self, name: str, _flags: int) -> str:
            attempted.append(name)
            if name.startswith("/"):
                return f"loaded:{name}"
            msg = f"dlopen({name}): no such file"
            raise OSError(msg)

    result = cffi.api._load_backend_lib(FakeBackend(), "gobject-2.0", 0)

    expected = str(fake_homebrew_lib / "libgobject-2.0.dylib")
    assert result == f"loaded:{expected}"
    assert attempted == ["gobject-2.0", expected]


def test_darwin_diagnose_checks_same_folders_as_export(
    monkeypatch: pytest.MonkeyPatch, fake_homebrew_lib: Path
) -> None:
    """``diagnose()`` finds all required libs in the Homebrew fallback folder."""
    _setup_fake_darwin(monkeypatch, (str(fake_homebrew_lib),))
    monkeypatch.setattr(dependencies.shutil, "which", lambda name: "/usr/bin/" + name)

    diagnosis = dependencies.diagnose()

    assert diagnosis.missing_libs == []
    assert diagnosis.ok


def test_macos_plan_without_brew_mentions_ope_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """When Homebrew is absent on macOS, the note points to ``ope setup``."""
    monkeypatch.setattr(dependencies.shutil, "which", lambda _name: None)

    pm, cmd, notes = dependencies._macos_plan(["gobject-2.0"])

    assert pm is None
    assert cmd is None
    assert any("ope setup" in note for note in notes)


@pytest.mark.parametrize("kind", ["export", "redline"])
def test_exporter_registers_native_deps_before_weasyprint_import(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    """Native library discovery must run before patches import WeasyPrint."""
    calls: list[str] = []

    def record(name: str) -> None:
        calls.append(name)

    def stop_here(*_args: object, **_kwargs: object) -> None:
        calls.append("apply_weasyprint_patches")
        msg = "stop before full export"
        raise RuntimeError(msg)

    monkeypatch.setattr(exporter, "register_native_dependencies", lambda: record("register"))
    monkeypatch.setattr(exporter, "apply_weasyprint_patches", stop_here)
    monkeypatch.setattr(exporter, "apply_svg_text_fix", lambda: record("svg_text"))

    if kind == "export":
        req = exporter.ExportRequest(
            root=tmp_path,
            output=tmp_path / "out.pdf",
            template=DefaultTemplate(),
        )
        with pytest.raises(RuntimeError, match="stop before full export"):
            exporter.export_pdf(req)
    else:
        req_r = exporter.RedlineRequest(
            root=tmp_path,
            output=tmp_path / "out.pdf",
            template=DefaultTemplate(),
            from_commit="HEAD~1",
        )
        with pytest.raises(RuntimeError, match="stop before full export"):
            exporter.export_redline(req_r)

    assert calls == ["register", "apply_weasyprint_patches"]


def test_setup_cli_fails_when_libs_still_missing_after_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``ope setup`` does not claim libs are installed when they stay missing."""
    still_missing = dependencies.Diagnosis(
        platform="darwin",
        missing_libs=["gobject-2.0", "pango-1.0"],
        pandoc_present=True,
        package_manager="brew",
        fix_command="brew install pango",
    )
    monkeypatch.setattr(dependencies, "diagnose", lambda: still_missing)
    monkeypatch.setattr(dependencies, "apply_fix", lambda _d, **_kwargs: 0)

    result = CliRunner().invoke(cli_main.app, ["setup", "--yes"])

    assert result.exit_code == 1
    assert "Installed:" not in result.output
    assert "Still missing:" in result.output
    assert "gobject-2.0" in result.output
    assert "OBSIDIAN_PDF_GTK_PATH" in result.output


def test_setup_cli_reports_partial_install_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When only pandoc becomes available, only pandoc is reported installed."""
    before = dependencies.Diagnosis(
        platform="darwin",
        missing_libs=["gobject-2.0"],
        pandoc_present=False,
        package_manager="brew",
        fix_command="brew install pango",
    )
    after = dependencies.Diagnosis(
        platform="darwin",
        missing_libs=["gobject-2.0"],
        pandoc_present=True,
        package_manager="brew",
        fix_command="brew install pango",
    )
    states = iter([before, after])
    monkeypatch.setattr(dependencies, "diagnose", lambda: next(states))
    monkeypatch.setattr(dependencies, "apply_fix", lambda _d, **_kwargs: 0)

    result = CliRunner().invoke(cli_main.app, ["setup", "--yes"])

    assert result.exit_code == 1
    assert "Installed: pandoc." in result.output
    assert "Still missing: gobject-2.0." in result.output


def test_setup_cli_succeeds_when_recheck_is_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ope setup`` prints Installed and exits 0 once re-diagnosis passes."""
    before = dependencies.Diagnosis(
        platform="darwin",
        missing_libs=["gobject-2.0", "pango-1.0"],
        pandoc_present=False,
        package_manager="brew",
        fix_command="brew install pango",
    )
    after = dependencies.Diagnosis(
        platform="darwin",
        missing_libs=[],
        pandoc_present=True,
        package_manager="brew",
        fix_command=None,
    )
    states = iter([before, after])
    monkeypatch.setattr(dependencies, "diagnose", lambda: next(states))
    monkeypatch.setattr(dependencies, "apply_fix", lambda _d, **_kwargs: 0)

    result = CliRunner().invoke(cli_main.app, ["setup", "--yes"])

    assert result.exit_code == 0
    assert "Installed: gobject-2.0, pango-1.0, pandoc." in result.output
    assert "Still missing:" not in result.output
