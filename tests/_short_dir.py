"""short_dir: a fresh folder short enough for a Unix socket below it.

macOS caps a socket's path (sun_path) at 104 bytes, and pytest's tmp_path is longer, so a rig
that binds a socket makes its root under /tmp. A sandbox that shuts /tmp (the worker fence
gives TMPDIR only) refuses that; this tries /tmp first, so a host run is unchanged, then the
temp dir, and keeps the first whose `<d>/<tail>` fits, measured as given and where its links
lead."""
import os
import shutil
import tempfile
from pathlib import Path

FITS = 100   # bytes: under the 104 of sun_path, with room for the NUL


def short_dir(prefix: str, tail: str = "s" * 40) -> Path:
    """A new folder under /tmp, else under the temp dir, whose `<d>/<tail>` is at most FITS bytes.
    Raises OSError when neither can hold one; the caller removes the folder."""
    for base in ("/tmp", tempfile.gettempdir()):
        try:
            d = tempfile.mkdtemp(prefix=prefix, dir=base)
        except OSError:
            continue
        longest = max(d, os.path.realpath(d), key=lambda p: len(os.fsencode(p)))
        if len(os.fsencode(os.path.join(longest, tail))) <= FITS:
            return Path(d)
        shutil.rmtree(d, ignore_errors=True)
    raise OSError(f"no socket folder fits {FITS} bytes: /tmp and {tempfile.gettempdir()} refused or too long")
