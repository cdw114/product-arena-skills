"""Create scratch directories that a restricted sandbox token can actually write into.

`tempfile.mkdtemp()` creates the directory with mode 0700. Under a Windows
restricted-token sandbox the *owner* of that directory is not the token, so every
later write inside it is denied and even `os.chmod` on it fails. Creating the
directory with plain `os.makedirs()` inherits the parent's ACL, which the token
does have. This module therefore never uses `mkdtemp` or `TemporaryDirectory`.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import uuid

_CREATED = []


def _candidates(prefix):
    env = os.environ.get("INTROGRAPH_SCRATCH_ROOT") or ""
    if env.strip():
        yield os.path.abspath(env.strip())
    tmp = (os.environ.get("TMP") or os.environ.get("TEMP")
           or os.environ.get("TMPDIR") or tempfile.gettempdir())
    if tmp:
        yield os.path.abspath(tmp)
    yield os.path.join(os.getcwd(), "work")


def _probe(path):
    """Return True only if we can really create, write inside and remove a dir here."""
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return False
    probe_dir = os.path.join(path, "_probe")
    probe_file = os.path.join(probe_dir, "a", "b.txt")
    try:
        os.makedirs(os.path.dirname(probe_file), exist_ok=True)
        with open(probe_file, "w", encoding="utf-8") as handle:
            handle.write("ok")
        with open(probe_file, encoding="utf-8") as handle:
            handle.read()
        shutil.rmtree(probe_dir, ignore_errors=True)
        return True
    except OSError:
        shutil.rmtree(probe_dir, ignore_errors=True)
        try:
            os.rmdir(path)
        except OSError:
            pass
        return False


def make_scratch(prefix="intrograph_"):
    """Create and return a unique, writable scratch directory path.

    Raises RuntimeError with the attempted roots when no candidate is writable,
    so the caller can report an infrastructure failure instead of guessing.
    """
    stamp = "%s%s_%s" % (prefix, time.strftime("%Y%m%d%H%M%S"), uuid.uuid4().hex[:8])
    tried = []
    for root in _candidates(prefix):
        tried.append(root)
        path = os.path.join(root, stamp)
        if _probe(path):
            _CREATED.append(path)
            return path
    raise RuntimeError("no writable scratch root; tried: %s" % ", ".join(tried))


def cleanup(path):
    """Best-effort removal that never masks the real test result."""
    if not path:
        return
    shutil.rmtree(path, ignore_errors=True)
    try:
        _CREATED.remove(path)
    except ValueError:
        pass
