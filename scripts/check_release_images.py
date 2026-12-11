"""Check that the images of a release can be pulled, before it is deployed.

The deploy of 0.13.1 failed because its arm64 images had been deleted from
GHCR while the tag and its index were still there (#478, #480). Reading the
index (``docker buildx imagetools inspect``) does not show that: this script
fetches, for each image, the index of the tag, the platform's manifest by its
digest, and checks that the config and every layer are there.

It reads the registry anonymously, with the standard library only, so it runs
with any ``python3`` and needs no Docker, crane or login while the packages
are public:

    python3 scripts/check_release_images.py 0.13.1
    python3 scripts/check_release_images.py 0.13.1 --platform linux/amd64

Exit status: 0 when every image can be pulled, 1 when one cannot, 2 when the
script could not tell (network error, a package that cannot be read
anonymously, an unexpected answer).
"""

import argparse
import http.client
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping

DEFAULT_REGISTRY = "ghcr.io"
DEFAULT_REPOSITORIES = ["hlan-net/moirai", "hlan-net/moirai-ui"]
# Every node of the production cluster is arm64.
DEFAULT_PLATFORM = "linux/arm64"

INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
TIMEOUT = 30

# fetch(url, headers, method) -> (status, response headers, body)
Fetch = Callable[[str, Mapping[str, str], str], tuple[int, Mapping[str, str], bytes]]


class CannotTell(Exception):
    """The registry's answer does not say whether the image can be pulled."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # A redirect of a blob leads to a CDN; following it would send the bearer
    # token along. The redirect itself says the blob is there.
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urlopen_fetch(
    url: str, headers: Mapping[str, str], method: str
) -> tuple[int, Mapping[str, str], bytes]:
    request = urllib.request.Request(url, headers=dict(headers), method=method)
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


def _parse_platform(platform: str) -> tuple[str, str, str | None]:
    parts = platform.split("/")
    if len(parts) not in (2, 3) or not all(parts):
        raise argparse.ArgumentTypeError(
            f"platform must be os/architecture[/variant], not {platform!r}"
        )
    return parts[0], parts[1], parts[2] if len(parts) == 3 else None


def _platform_name(entry: Mapping) -> str:
    platform = entry.get("platform") or {}
    name = f"{platform.get('os', '?')}/{platform.get('architecture', '?')}"
    if platform.get("variant"):
        name += f"/{platform['variant']}"
    return name


def _is_attestation(entry: Mapping) -> bool:
    platform = entry.get("platform") or {}
    annotations = entry.get("annotations") or {}
    return (
        platform.get("os") == "unknown"
        or annotations.get("vnd.docker.reference.type") == "attestation-manifest"
    )


def _token(registry: str, repository: str, fetch: Fetch) -> str:
    query = urllib.parse.urlencode(
        {"scope": f"repository:{repository}:pull", "service": registry}
    )
    status, _, body = fetch(f"https://{registry}/token?{query}", {}, "GET")
    if status in (401, 403):
        raise CannotTell(
            f"cannot read {registry}/{repository} anonymously; is the package public?"
        )
    if status != 200:
        raise CannotTell(f"token for {registry}/{repository}: HTTP {status}")
    try:
        return json.loads(body)["token"]
    except (ValueError, KeyError, TypeError) as error:
        raise CannotTell(f"token for {registry}/{repository}: {error!r}") from error


def _get_json(url: str, headers: Mapping[str, str], fetch: Fetch) -> tuple[int, dict]:
    status, _, body = fetch(url, headers, "GET")
    if status in (401, 403):
        raise CannotTell(f"{url}: HTTP {status}")
    if status == 404:
        return status, {}
    if status != 200:
        raise CannotTell(f"{url}: HTTP {status}")
    try:
        return status, json.loads(body)
    except ValueError as error:
        raise CannotTell(f"{url}: not JSON ({error})") from error


def check_image(
    registry: str,
    repository: str,
    version: str,
    platform: str,
    fetch: Fetch,
) -> tuple[list[str], str]:
    """Return the problems that keep the image from being pulled, and its digest.

    Raises CannotTell when the registry's answers do not settle it.
    """
    os_name, arch, variant = _parse_platform(platform)
    image = f"{registry}/{repository}:{version}"
    base = f"https://{registry}/v2/{repository}"
    auth = {"Authorization": f"Bearer {_token(registry, repository, fetch)}"}

    status, index = _get_json(
        f"{base}/manifests/{version}",
        {**auth, "Accept": ", ".join(INDEX_TYPES + MANIFEST_TYPES)},
        fetch,
    )
    if status == 404:
        return [f"{image}: tag not found"], ""
    if "manifests" not in index:
        return [f"{image} is not a multi-platform image"], ""

    entries = [e for e in index.get("manifests", []) if not _is_attestation(e)]
    matches = [
        e
        for e in entries
        if (e.get("platform") or {}).get("os") == os_name
        and (e.get("platform") or {}).get("architecture") == arch
        and (variant is None or (e.get("platform") or {}).get("variant") == variant)
    ]
    if not matches:
        has = ", ".join(sorted(_platform_name(e) for e in entries)) or "none"
        return [f"{image} has no {platform} image (has: {has})"], ""
    digest = matches[0]["digest"]

    status, manifest = _get_json(
        f"{base}/manifests/{digest}",
        {**auth, "Accept": ", ".join(MANIFEST_TYPES)},
        fetch,
    )
    if status == 404:
        return [
            f"{image} lists {platform} ({digest}) but that image was deleted "
            "from the registry"
        ], digest

    blobs = [manifest.get("config", {}).get("digest")]
    blobs += [layer.get("digest") for layer in manifest.get("layers", [])]
    if not all(blobs) or len(blobs) < 2:
        raise CannotTell(f"{image} {platform}: manifest {digest} has no layers")

    problems = []
    for blob in blobs:
        # GHCR answers 200 to a HEAD of a blob it has; a registry that sends
        # blobs from a CDN may answer with a redirect instead.
        status, _, _ = fetch(f"{base}/blobs/{blob}", auth, "HEAD")
        if status == 404:
            problems.append(f"{image} {platform}: blob {blob} is missing")
        elif status not in (200, 307, 302):
            raise CannotTell(f"{image} {platform}: blob {blob}: HTTP {status}")
    return problems, digest


def main(argv: list[str] | None = None, fetch: Fetch = _urlopen_fetch) -> int:
    parser = argparse.ArgumentParser(
        description="Check that the images of a release can be pulled."
    )
    parser.add_argument("version", help="the image tag, e.g. 0.13.1")
    parser.add_argument(
        "--platform",
        default=DEFAULT_PLATFORM,
        type=lambda value: (_parse_platform(value), value)[1],
        help=f"os/architecture[/variant] (default: {DEFAULT_PLATFORM})",
    )
    parser.add_argument("--registry", default=DEFAULT_REGISTRY)
    parser.add_argument(
        "--repository",
        action="append",
        help="repeat for each image (default: " + ", ".join(DEFAULT_REPOSITORIES) + ")",
    )
    args = parser.parse_args(argv)
    version = args.version.removeprefix("v")

    not_pullable = cannot_tell = False
    for repository in args.repository or DEFAULT_REPOSITORIES:
        image = f"{args.registry}/{repository}:{version}"
        try:
            problems, digest = check_image(
                args.registry, repository, version, args.platform, fetch
            )
        except (CannotTell, OSError, http.client.HTTPException) as error:
            print(f"??  {image} {args.platform}: {error}")
            cannot_tell = True
            continue
        except (KeyError, TypeError, AttributeError) as error:
            # An answer that is not shaped like a manifest: the registry did
            # not say that the image is missing, so this is not a "NO".
            print(
                f"??  {image} {args.platform}: unexpected answer from the "
                f"registry ({type(error).__name__}: {error})"
            )
            cannot_tell = True
            continue
        if problems:
            for problem in problems:
                print(f"NO  {problem}")
            not_pullable = True
        else:
            print(f"ok  {image} {args.platform} {digest}")

    if not_pullable:
        return 1
    return 2 if cannot_tell else 0


if __name__ == "__main__":
    sys.exit(main())
