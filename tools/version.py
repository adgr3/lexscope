"""The program version of this code folder (U07): the one place for the version string.

VERSION is what a user and an agent see ("LexScope 0.1.0-beta.4"), TAG the GitHub
release tag of this code. pyproject.toml keeps the plain "0.1.0" (PEP 440 and uv.lock;
packages and release manifests compare that numeric core as code.min_version), so the
numeric core of VERSION must equal it (test_update checks).

UPDATE_DEV_KEY is the public key a program update trusts for the signed release manifest
(lexscope.py update). It is the beta test key printed in agents/install.md, annex B. A
release signed by any other key is refused unless that key is a published production key
of tools/package_keys.json. A future key change ships a new pin in a release still signed
by this key, or the production key.
"""

import re

VERSION = "0.1.0-beta.4"
TAG = f"v{VERSION}"
UPDATE_DEV_KEY = "18aa47981b268659e156d13a1e7d4d16eca80fa1e1527be69d696835a5732ce5"

# semver-ish: MAJOR.MINOR.PATCH with an optional -prerelease of dot-separated parts
SEMVER = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*))?")
RELEASE_TAG = re.compile(r"v(" + SEMVER.pattern + r")")
# VERSION = "..." in another code folder's tools/version.py, read without importing it
SOURCE_LINE = re.compile(r'^VERSION = "([^"\n]+)"$', re.MULTILINE)


def parse(version):
    """Sort key of a version (semver precedence) or None when it is not semver-ish.

    0.1.0-beta.2 < 0.1.0-beta.10 < 0.1.0-rc.1 < 0.1.0 < 0.1.1."""
    m = SEMVER.fullmatch(str(version or "").removeprefix("v"))
    if not m:
        return None
    core = tuple(int(x) for x in m.groups()[:3])
    if m[4] is None:
        return (*core, 1, ())
    pre = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in m[4].split("."))
    return (*core, 0, pre)


def numeric(version):
    """MAJOR.MINOR.PATCH of a version, e.g. 0.1.0 for 0.1.0-beta.4."""
    key = parse(version)
    return None if key is None else ".".join(str(x) for x in key[:3])


def of_tag(tag):
    """Version of a release tag v<semver>, else None."""
    m = RELEASE_TAG.fullmatch(str(tag or ""))
    return m[1] if m else None


def newer(a, b):
    """Is version a newer than version b? Unknown versions are never newer."""
    ka, kb = parse(a), parse(b)
    if ka is None:
        return False
    return kb is None or ka > kb


def of_folder(folder):
    """Version of another code folder: its tools/version.py, else the folder name
    lexscope-<version> of an unpacked release ZIP, else None."""
    from pathlib import Path

    folder = Path(folder)
    try:
        m = SOURCE_LINE.search(
            (folder / "tools" / "version.py").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError):
        m = None
    if m and parse(m[1]):
        return m[1]
    name = folder.name
    if name.startswith("lexscope-") and parse(name[len("lexscope-") :]):
        return name[len("lexscope-") :]
    return None
