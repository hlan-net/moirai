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


# Three releases of 0.x, then seven newer development images, the cache and
# a leftover.
VERSIONS = (
    _image(5, "release-oldest", ["0.12.1"], 1)
    + _image(10, "release-old", ["0.13.0"], 1)
    + _image(20, "release", ["0.13.1", "0.13", "0", "latest"], 2)
    + [
        v
        for d in range(1, 8)
        for v in _image(100 + 10 * d, f"dev{d}", [f"sha-{d}"], 2 + d)
    ]
    + [_version(900, "cache", ["buildcache"], 10), _version(901, "leftover", [], 3)]
)
CUTOFF = "2026-12-20T00:00:00Z"


def _kept(
    keep: int = 5, versions: list | None = None, cutoff: str = CUTOFF
) -> list[dict]:
    return json.loads(
        _jq(
            "ghcr-kept-roots.jq",
            VERSIONS if versions is None else versions,
            "--argjson",
            "keep",
            str(keep),
            "--arg",
            "cutoff",
            cutoff,
        )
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


def _names(kept: list[dict]) -> set[str]:
    return {root["name"].removeprefix("sha256:") for root in kept}


def test_the_two_latest_releases_the_cache_and_the_newest_tagged_versions_are_kept():
    kept = {root["name"]: root["resolve"] for root in _kept()}

    assert kept == {
        "sha256:cache": False,
        "sha256:release": True,
        "sha256:release-old": True,
        **{f"sha256:dev{d}": True for d in range(3, 8)},
    }


def test_a_third_release_of_the_same_major_goes_with_its_platform_images():
    kept = _kept()
    deleted = _deleted(kept, _referenced(kept))

    # 0.12.1 and its parts, the two oldest development images with theirs,
    # and the leftover. 0.13.1, 0.13.0 and their parts stay.
    assert deleted == {5, 6, 7, 8, 110, 111, 112, 113, 120, 121, 122, 123, 901}


def test_the_owners_example():
    """0.12.1, 0.13.0 and 0.13.1: 0.13.1 and 0.13.0 stay, 0.12.1 goes. After
    1.0.0, the last two of 0.x stay with it."""
    versions = (
        _image(10, "zero-twelve-one", ["0.12.1"], 1)
        + _image(20, "zero-thirteen-zero", ["0.13.0"], 2)
        + _image(30, "zero-thirteen-one", ["0.13.1", "0.13", "0", "latest"], 3)
    )
    assert _names(_kept(keep=0, versions=versions)) == {
        "zero-thirteen-one",
        "zero-thirteen-zero",
    }

    with_one = versions + _image(40, "one-zero-zero", ["1.0.0", "1.0", "1"], 4)
    assert _names(_kept(keep=0, versions=with_one)) == {
        "zero-thirteen-one",
        "zero-thirteen-zero",
        "one-zero-zero",
    }


def test_a_major_with_only_one_release_keeps_it():
    versions = _image(10, "only", ["2.0.0"], 1)

    assert _names(_kept(keep=0, versions=versions)) == {"only"}


def test_the_two_latest_of_each_major_are_kept_after_a_new_major_is_released():
    versions = (
        VERSIONS
        + _image(30, "one-zero-zero", ["1.0.0"], 11)
        + _image(40, "one-zero-one", ["1.0.1", "1.0", "1", "latest"], 12)
    )

    assert _names(_kept(keep=0, versions=versions)) == {
        "cache",
        "release",  # 0.13.1 and 0.13.0, the last two of 0.x
        "release-old",
        "one-zero-one",
        "one-zero-zero",
    }


def test_a_release_stays_while_the_one_after_it_is_younger_than_a_day():
    """A release built and superseded by a hotfix on the same day has not
    been deployed: production still pulls the one before both."""
    versions = (
        _image(10, "oldest", ["0.12.0"], 1)
        + _image(20, "production", ["0.12.1"], 2)
        + _image(30, "superseded", ["0.13.0"], 11)
        + _image(40, "hotfix", ["0.13.1", "0.13", "0", "latest"], 11)
    )

    young = _kept(keep=0, versions=versions, cutoff="2026-12-10T12:00:00Z")
    assert _names(young) == {"production", "superseded", "hotfix"}

    a_day_later = _kept(keep=0, versions=versions, cutoff="2026-12-11T12:00:00Z")
    assert _names(a_day_later) == {"superseded", "hotfix"}


def test_several_releases_on_one_day_keep_the_one_production_runs():
    versions = (
        _image(10, "production", ["0.12.1"], 2)
        + _image(20, "first", ["0.13.0"], 11)
        + _image(30, "second", ["0.13.1"], 11)
        + _image(40, "third", ["0.13.2"], 11)
    )

    young = _kept(keep=0, versions=versions, cutoff="2026-12-10T12:00:00Z")
    assert _names(young) == {"production", "first", "second", "third"}


def test_versions_without_tags_or_metadata_are_not_releases():
    versions = [
        {"id": 1, "name": "sha256:a", "created_at": "2026-12-01T00:00:00Z"},
        {
            "id": 2,
            "name": "sha256:b",
            "created_at": "2026-12-01T00:00:00Z",
            "metadata": {},
        },
        {
            "id": 3,
            "name": "sha256:c",
            "created_at": "2026-12-01T00:00:00Z",
            "metadata": {"container": {"tags": None}},
        },
    ]

    assert _kept(versions=versions) == []
    assert _kept(versions=[]) == []


def test_latest_is_by_version_number_not_by_date():
    """0.9.0 built after 0.13.10, and 0.13.10 against 0.13.9."""
    versions = (
        _image(10, "rebuilt-old", ["0.9.0"], 9)
        + _image(20, "nine", ["0.13.9"], 2)
        + _image(30, "ten", ["0.13.10"], 1)
        + _image(40, "eight", ["0.13.8"], 3)
    )

    assert _names(_kept(keep=0, versions=versions)) == {"ten", "nine"}


def test_without_the_registry_answer_the_parts_would_be_deleted():
    """Why the workflow stops when a kept manifest cannot be read."""
    deleted = _deleted(_kept(), [])

    assert {21, 22, 23} <= deleted


def test_a_version_younger_than_the_cutoff_is_left_alone():
    kept = _kept()
    deleted = _deleted(kept, _referenced(kept), cutoff="2026-12-04T00:00:00Z")

    # Older than the cutoff: 0.12.1 (day 1), the first development image
    # (day 3) and the leftover.
    assert deleted == {5, 6, 7, 8, 110, 111, 112, 113, 901}


def test_keeping_none_still_keeps_the_two_latest_releases_and_the_cache():
    assert _names(_kept(keep=0)) == {"cache", "release", "release-old"}
