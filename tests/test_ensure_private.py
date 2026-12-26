"""setup makes the root 0700, and leaves one that is 0700 already alone."""
import pathlib
import stat

import pytest

from sessionphone import paths


@pytest.mark.parametrize("was", [0o755, 0o500, None])
def test_setup_makes_the_root_private(was, tmp_path):
    root = tmp_path / "a" / "root"
    if was is not None:
        root.mkdir(parents=True)
        root.chmod(was)
    paths.ensure_private(create=True, at=root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_a_private_root_is_not_touched(tmp_path, monkeypatch):
    """In the demo's fence a change of ROOT itself is refused, to the mode it has as well."""
    tmp_path.chmod(0o700)

    def refuse(self, mode, **kw):
        raise PermissionError("the fence")
    monkeypatch.setattr(pathlib.Path, "chmod", refuse)
    paths.ensure_private(create=True, at=tmp_path)
