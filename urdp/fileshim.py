"""Build the fixes that xfreerdp3 preloads, as one library.

- winpr 3.32 cannot turn the file list Windows sends into text/uri-list, so a
  file copied on Windows pastes as nothing on Linux.  ``native/filelist.c``
  wraps ``ClipboardGetData`` and builds the list itself when winpr fails.
- xfreerdp3 drops its list of local files whenever the X selection is announced
  again, so a large copy to Windows fails half way.  The same file keeps it.
- KDE's XWayland rounds each monitor's position and size on its own, so
  neighbours can end up a few pixels apart, and FreeRDP then refuses to
  connect with them.  ``native/monitors.c`` moves such edges together.

See the comment at the top of each file.  The library is compiled on first
use with the system C compiler and cached under a name derived from the
sources, so an edited source is rebuilt and a machine without a compiler
simply runs without the fixes.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "native" / "filelist.c"
MONITORS = SOURCE.with_name("monitors.c")
SOURCES = (SOURCE, MONITORS)
#: Built from SOURCES at packaging time (the AppImage ships one), so machines
#: without a C compiler still get the fixes.  Never present in a source
#: checkout.
PREBUILT = SOURCE.with_name("libfilelist.so")


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "urdp"


def library_path(sources: tuple[Path, ...] = SOURCES) -> Path:
    digest = hashlib.sha256()
    for source in sources:
        digest.update(source.name.encode() + b"\0" + source.read_bytes())
    return cache_dir() / f"libfilelist-{digest.hexdigest()[:12]}.so"


def _private(path: Path) -> bool:
    """Owned by us and writable by nobody else -- or not there yet.

    The cached library is preloaded into xfreerdp3, so whoever can write it
    runs code as this user.  That only matters when XDG_CACHE_HOME points
    somewhere shared, but then it matters a lot.
    """
    try:
        st = path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
        return False
    return not st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def _claim(folder: Path) -> bool:
    """Make *folder* writable for us alone; False if it is not ours to take.

    Under a umask of 002, the default on Debian and Ubuntu, folders come out
    writable for the group.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _private(folder):
        return True
    st = folder.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
            or st.st_mode & stat.S_IWOTH):
        return False
    folder.chmod(0o700)
    return True


def ensure(sources: tuple[Path, ...] = SOURCES) -> tuple[Path | None, str]:
    """Return (library, note).  The library is None when it cannot be built."""
    if sources == SOURCES and PREBUILT.is_file():
        return PREBUILT, "bundled"
    try:
        target = library_path(sources)
    except OSError as exc:
        return None, f"source missing: {exc}"
    try:
        if not _claim(target.parent):
            return None, "cache directory is not private"
        if os.path.lexists(target):
            if _private(target):
                return target, "cached"
            target.unlink()
    except OSError as exc:
        return None, f"cache directory: {exc}"
    compiler = next((c for c in ("cc", "gcc", "clang") if shutil.which(c)), None)
    if compiler is None:
        return None, "no C compiler (cc, gcc or clang)"
    try:
        partial = target.with_suffix(f".{os.getpid()}.tmp")
        result = subprocess.run(
            [compiler, "-O2", "-shared", "-fPIC", "-o", str(partial),
             *(str(source) for source in sources), "-ldl"],
            capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            partial.unlink(missing_ok=True)
            return None, "build failed: " + result.stderr.strip()[-300:]
        partial.chmod(0o700)
        partial.replace(target)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"build failed: {exc}"
    for old in target.parent.glob("libfilelist-*.so"):
        if old != target:
            old.unlink(missing_ok=True)
    return target, "built"


def preload_value(library: Path, current: str | None) -> str:
    """LD_PRELOAD with *library* first, keeping whatever was already there."""
    parts = [p for p in (current or "").replace(":", " ").split() if p]
    if str(library) in parts:
        return " ".join(parts)
    return " ".join([str(library)] + parts)
