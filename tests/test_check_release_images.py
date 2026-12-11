"""The pre-deploy image check (`scripts/check_release_images.py`, #480).

A fake registry stands in for GHCR; nothing goes to the network. Its answers
follow what GHCR was seen to send: 200 with the index for a tag, 404 for a
tag, manifest or blob it does not have, 200 to a HEAD of a blob it has, and
403 from the token endpoint for a package it does not show anonymously.
"""

import json

import pytest

from scripts.check_release_images import main

REGISTRY = "ghcr.io"
API = "hlan-net/moirai"
UI = "hlan-net/moirai-ui"


def _digest(name: str) -> str:
    return "sha256:" + (name * 64)[:64]


class FakeRegistry:
    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], tuple[int, bytes]] = {}
        self.requests: list[tuple[str, str, dict]] = []

    def set(self, method: str, path: str, status: int, body: object = b"") -> None:
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.answers[(method, f"https://{REGISTRY}{path}")] = (status, body)

    def __call__(self, url: str, headers: dict, method: str) -> tuple[int, dict, bytes]:
        self.requests.append((method, url, dict(headers)))
        status, body = self.answers.get((method, url), (404, b""))
        return status, {}, body

    def add_image(self, repo: str, tag: str, platforms: list[str]) -> dict[str, str]:
        """An index for the tag, with a manifest, config and layer per platform."""
        self.set(
            "GET",
            f"/token?scope=repository%3A{repo.replace('/', '%2F')}%3Apull"
            f"&service={REGISTRY}",
            200,
            {"token": "anonymous"},
        )
        entries, digests = [], {}
        for platform in platforms:
            os_name, arch, *variant = platform.split("/")
            # arm64 images have digests of a's, amd64 of d's.
            key = {"arm64": "a", "amd64": "d"}.get(arch, arch[0])
            key += variant[0] if variant else ""
            digest = _digest(key)
            digests[platform] = digest
            entry = {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": digest,
                "platform": {"os": os_name, "architecture": arch},
            }
            if variant:
                entry["platform"]["variant"] = variant[0]
            entries.append(entry)
            config, layer = _digest(key + "c"), _digest(key + "l")
            self.set(
                "GET",
                f"/v2/{repo}/manifests/{digest}",
                200,
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "config": {"digest": config},
                    "layers": [{"digest": layer}],
                },
            )
            self.set("HEAD", f"/v2/{repo}/blobs/{config}", 200)
            self.set("HEAD", f"/v2/{repo}/blobs/{layer}", 200)
            # The attestation that buildx adds for each platform image.
            entries.append(
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": _digest(key + "a"),
                    "annotations": {
                        "vnd.docker.reference.digest": digest,
                        "vnd.docker.reference.type": "attestation-manifest",
                    },
                    "platform": {"os": "unknown", "architecture": "unknown"},
                }
            )
        self.set(
            "GET",
            f"/v2/{repo}/manifests/{tag}",
            200,
            {
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": entries,
            },
        )
        return digests


@pytest.fixture
def registry() -> FakeRegistry:
    fake = FakeRegistry()
    fake.add_image(API, "1.2.3", ["linux/amd64", "linux/arm64"])
    fake.add_image(UI, "1.2.3", ["linux/amd64", "linux/arm64"])
    return fake


def test_a_complete_release_can_be_pulled(registry: FakeRegistry, capsys) -> None:
    assert main(["1.2.3"], fetch=registry) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"ok  ghcr.io/{API}:1.2.3 linux/arm64 {_digest('a')}",
        f"ok  ghcr.io/{UI}:1.2.3 linux/arm64 {_digest('a')}",
    ]


def test_blobs_are_checked_without_following_a_redirect(
    registry: FakeRegistry,
) -> None:
    # A registry that serves blobs from a CDN answers a HEAD with a redirect;
    # it says the blob is there.
    registry.set("HEAD", f"/v2/{API}/blobs/{_digest('al')}", 307)

    assert main(["1.2.3"], fetch=registry) == 0
    heads = [r for r in registry.requests if r[0] == "HEAD"]
    assert len(heads) == 4
    assert all(h[2] == {"Authorization": "Bearer anonymous"} for h in heads)


def test_a_missing_tag_is_reported_and_the_other_image_still_checked(
    registry: FakeRegistry, capsys
) -> None:
    del registry.answers[("GET", f"https://{REGISTRY}/v2/{API}/manifests/1.2.3")]

    assert main(["1.2.3"], fetch=registry) == 1

    out = capsys.readouterr().out
    assert f"NO  ghcr.io/{API}:1.2.3: tag not found" in out
    assert f"ok  ghcr.io/{UI}:1.2.3 linux/arm64" in out


def test_a_release_without_the_platform_names_the_ones_it_has(capsys) -> None:
    fake = FakeRegistry()
    fake.add_image(API, "1.2.3", ["linux/amd64"])
    fake.add_image(UI, "1.2.3", ["linux/amd64", "linux/arm64"])

    assert main(["1.2.3"], fetch=fake) == 1

    out = capsys.readouterr().out
    assert f"ghcr.io/{API}:1.2.3 has no linux/arm64 image (has: linux/amd64)" in out


def test_a_platform_image_deleted_behind_its_index_is_found(
    registry: FakeRegistry, capsys
) -> None:
    """The 0.13.1 case: the index survived, its arm64 image did not (#478)."""
    del registry.answers[
        ("GET", f"https://{REGISTRY}/v2/{API}/manifests/{_digest('a')}")
    ]

    assert main(["1.2.3"], fetch=registry) == 1

    out = capsys.readouterr().out
    assert (
        f"NO  ghcr.io/{API}:1.2.3 lists linux/arm64 ({_digest('a')}) "
        "but that image was deleted from the registry"
    ) in out


def test_a_missing_layer_is_found(registry: FakeRegistry, capsys) -> None:
    del registry.answers[("HEAD", f"https://{REGISTRY}/v2/{UI}/blobs/{_digest('al')}")]

    assert main(["1.2.3"], fetch=registry) == 1

    assert f"blob {_digest('al')} is missing" in capsys.readouterr().out


def test_a_package_that_cannot_be_read_anonymously_cannot_be_told(
    registry: FakeRegistry, capsys
) -> None:
    for (method, url), _ in list(registry.answers.items()):
        if "/token?" in url and "moirai-ui" in url:
            registry.answers[(method, url)] = (403, b"{}")

    assert main(["1.2.3"], fetch=registry) == 2

    out = capsys.readouterr().out
    assert "is the package public?" in out
    assert f"ok  ghcr.io/{API}:1.2.3" in out


def test_a_network_error_cannot_be_told(capsys) -> None:
    def offline(url: str, headers: dict, method: str) -> tuple[int, dict, bytes]:
        raise OSError("Network is unreachable")

    assert main(["1.2.3"], fetch=offline) == 2
    assert "Network is unreachable" in capsys.readouterr().out


def test_a_malformed_answer_cannot_be_told_and_the_other_image_is_checked(
    registry: FakeRegistry, capsys
) -> None:
    """A platform entry without a digest is not a missing image."""
    registry.set(
        "GET",
        f"/v2/{API}/manifests/1.2.3",
        200,
        {"manifests": [{"platform": {"os": "linux", "architecture": "arm64"}}]},
    )

    assert main(["1.2.3"], fetch=registry) == 2

    out = capsys.readouterr().out
    assert f"??  ghcr.io/{API}:1.2.3 linux/arm64: unexpected answer" in out
    assert f"ok  ghcr.io/{UI}:1.2.3 linux/arm64" in out


def test_a_missing_image_outweighs_one_that_cannot_be_told(
    registry: FakeRegistry,
) -> None:
    del registry.answers[("GET", f"https://{REGISTRY}/v2/{API}/manifests/1.2.3")]
    for (method, url), _ in list(registry.answers.items()):
        if "/token?" in url and "moirai-ui" in url:
            registry.answers[(method, url)] = (401, b"{}")

    assert main(["1.2.3"], fetch=registry) == 1


def test_a_single_platform_image_is_refused(registry: FakeRegistry, capsys) -> None:
    registry.set(
        "GET",
        f"/v2/{API}/manifests/1.2.3",
        200,
        {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {"digest": _digest("x")},
            "layers": [],
        },
    )

    assert main(["1.2.3"], fetch=registry) == 1
    assert "is not a multi-platform image" in capsys.readouterr().out


def test_a_variant_counts_only_when_asked_for(capsys) -> None:
    fake = FakeRegistry()
    fake.add_image(API, "1.2.3", ["linux/arm64/v8"])

    assert main(["1.2.3", "--repository", API], fetch=fake) == 0
    assert (
        main(["1.2.3", "--repository", API, "--platform", "linux/arm64/v8"], fetch=fake)
        == 0
    )
    assert (
        main(["1.2.3", "--repository", API, "--platform", "linux/arm64/v7"], fetch=fake)
        == 1
    )
    assert "(has: linux/arm64/v8)" in capsys.readouterr().out


def test_a_v_before_the_version_is_dropped(registry: FakeRegistry) -> None:
    assert main(["v1.2.3"], fetch=registry) == 0


def test_a_malformed_platform_is_refused(registry: FakeRegistry) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["1.2.3", "--platform", "arm64"], fetch=registry)

    assert exit_.value.code == 2
