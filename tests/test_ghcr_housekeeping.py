"""What GHCR housekeeping keeps and deletes (`.github/scripts/*.jq`).

A multi-platform image is an index with a tag; its platform images and
attestations are package versions of their own, without a tag. Housekeeping
counted those among "the newest five non-release versions" and deleted the
platform images of releases, so `:0.13.1` could not be pulled.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / ".github" / "scripts"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")


def _jq(script: str, data: list, *args: str) -> str:
    return subprocess.run(
        ["jq", "-c", "-r", *args, "-f", str(SCRIPTS / script)],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _version(vid: int, name: str, tags: list[str], day: int) -> dict:
    return {
        "id": vid,
        "name": f"sha256:{name}",
        "created_at": f"2026-12-{day:02d}T00:00:00Z",
        "metadata": {"container": {"tags": tags}},
    }


def _image(vid: int, name: str, tags: list[str], day: int) -> list[dict]:
    """An index and the three untagged versions it refers to."""
    parts = [f"{name}-arm64", f"{name}-amd64", f"{name}-attestation"]
    return [_version(vid, name, tags, day)] + [
        _version(vid + n, part, [], day) for n, part in enumerate(parts, start=1)
    ]


# Two releases, then seven newer development images, the cache and a leftover.
VERSIONS = (
    _image(10, "release-old", ["0.13.0"], 1)
    + _image(20, "release", ["0.13.1", "0.13", "0", "latest"], 2)
    + [
        v
        for d in range(1, 8)
        for v in _image(100 + 10 * d, f"dev{d}", [f"sha-{d}"], 2 + d)
    ]
    + [_version(900, "cache", ["buildcache"], 10), _version(901, "leftover", [], 3)]
)
CUTOFF = "2026-12-20T00:00:00Z"


def _kept(keep: int = 5) -> list[dict]:
    return json.loads(
        _jq("ghcr-kept-roots.jq", VERSIONS, "--argjson", "keep", str(keep))
    )


def _referenced(kept: list[dict]) -> list[str]:
    """What the workflow reads from the registry: the parts of each kept index."""
    return [
        f"{root['name']}-{part}"
        for root in kept
        if root["resolve"]
        for part in ("arm64", "amd64", "attestation")
    ]


def _deleted(kept: list[dict], referenced: list[str], cutoff: str = CUTOFF) -> set[int]:
    out = _jq(
        "ghcr-deletable.jq",
        VERSIONS,
        "--argjson",
        "kept",
        json.dumps(kept),
        "--argjson",
        "referenced",
        json.dumps(referenced),
        "--arg",
        "cutoff",
        cutoff,
    )
    return {int(line) for line in out.split()}


def test_releases_the_cache_and_the_newest_tagged_versions_are_kept():
    kept = {root["name"]: root["resolve"] for root in _kept()}

    assert kept == {
        "sha256:cache": False,
        "sha256:release-old": True,
        "sha256:release": True,
        **{f"sha256:dev{d}": True for d in range(3, 8)},
    }


def test_the_platform_images_of_a_release_survive_newer_development_images():
    kept = _kept()
    deleted = _deleted(kept, _referenced(kept))

    # The two oldest development images with their parts, and the leftover.
    assert deleted == {110, 111, 112, 113, 120, 121, 122, 123, 901}


def test_without_the_registry_answer_the_parts_would_be_deleted():
    """Why the workflow stops when a kept manifest cannot be read."""
    deleted = _deleted(_kept(), [])

    assert {11, 12, 13, 21, 22, 23} <= deleted


def test_a_version_younger_than_the_cutoff_is_left_alone():
    kept = _kept()
    deleted = _deleted(kept, _referenced(kept), cutoff="2026-12-04T00:00:00Z")

    # Only the first development image (day 3) and the leftover are older.
    assert deleted == {110, 111, 112, 113, 901}


def test_keeping_none_still_keeps_releases_and_the_cache():
    kept = _kept(keep=0)

    assert {root["name"] for root in kept} == {
        "sha256:cache",
        "sha256:release-old",
        "sha256:release",
    }
