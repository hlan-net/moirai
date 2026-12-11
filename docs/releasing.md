# Release Process

This document describes how Moirai releases are created and deployed.

---

## Branch Strategy

```
main                    ← always releasable; every release is a tag on main
 ├── feat/some-feature   ← feature and fix branches, PR into main
 ├── fix/some-bug
 └── release/X.Y.Z       ← short-lived: version bump + changelog only
```

- **Feature and fix branches** target `main` via PR and are squash-merged. CI (pytest, Playwright, formatting checks, SonarCloud, CodeQL) runs on every PR.
- **`release/X.Y.Z`** is a branch for the release PR only. It carries the version bump and the changelog, not features.
- **Tags** `vX.Y.Z` on `main` trigger the image build.

## Version Management

Every release updates these files together, in the release PR:

| File | What changes |
|---|---|
| `CHANGELOG.md` | A `## [vX.Y.Z] — YYYY-MM-DD` heading at the top, above the previous release. If an `[Unreleased / In Development]` heading is present, rename it; otherwise add the heading. Add entries for anything merged without one. |
| `helm/Chart.yaml` | `version` and `appVersion`. |
| `ui/package.json` | `version`. |
| `docs/readme.md` | The "Latest Version" line. |

`version.py` is not edited. It reads `APP_VERSION` and `BUILD_NUMBER` from `/etc/moirai/build-info`, which the image build writes from the git tag.

The lifecycle is: **release PR → merge → tag → image build → GitHub Release → image check → deploy → verify**.

---

## Creating a Release

### 1. Open the release PR

```bash
git checkout main && git pull
git checkout -b release/X.Y.Z
# edit the four files listed above
git commit -am "release: X.Y.Z"
git push -u origin release/X.Y.Z
gh pr create --title "release: X.Y.Z"
```

Wait for CI and read the review comments before merging.

### 2. Merge and tag

```bash
gh pr merge --squash --delete-branch
git checkout main && git pull
git tag -a vX.Y.Z -m "vX.Y.Z"
git push origin vX.Y.Z
```

The tag must point at the squash-merged release commit on `main`.

### 3. Wait for the image build

The `docker-release.yml` workflow triggers on `v*.*.*` tags. It first waits for the CI run of the tagged commit (the push to `main`) and stops if that run did not succeed; it does not run the tests again. Then it builds and pushes `ghcr.io/hlan-net/moirai` and `ghcr.io/hlan-net/moirai-ui` tagged `X.Y.Z`, `X.Y`, `X` and `latest`.

```bash
# The run for the tag appears a few seconds after the push; wait for it,
# then watch that run and fail if it fails.
until RUN_ID=$(gh run list --workflow docker-release.yml --branch vX.Y.Z \
    --limit 1 --json databaseId --jq '.[0].databaseId') && [ -n "$RUN_ID" ]; do
  sleep 5
done
gh run watch "$RUN_ID" --exit-status
```

`--branch vX.Y.Z` selects the run started by this tag, not an earlier release's. Do not continue until it has succeeded: a tag without images cannot be deployed.

### 4. Create the GitHub Release

```bash
gh release create vX.Y.Z --generate-notes --verify-tag
```

### 5. Check that the images can be pulled

```bash
git checkout main && git pull
python3 scripts/check_release_images.py X.Y.Z
```

The script reads GHCR anonymously, so it needs no login while the packages are public, and it needs only `python3`. For both images, `ghcr.io/hlan-net/moirai` and `ghcr.io/hlan-net/moirai-ui`, it fetches the index of the tag, the linux/arm64 image it lists, and checks that the image's config and layers are there. It prints one line per image and exits 0 when both can be pulled, 1 when one cannot, and 2 when it could not tell (a network error, or a package that cannot be read anonymously).

Every node of the production cluster is arm64. To confirm that once:

```bash
kubectl get nodes -o jsonpath='{range .items[*]}{.status.nodeInfo.architecture}{"\n"}{end}' | sort -u
```

For another platform, pass `--platform linux/amd64`.

Do not deploy if it fails. The likely causes are that the image build of step 3 has not finished, or that housekeeping deleted platform images of the release (#478).

### 6. Deploy to Production

```bash
git fetch --tags
CHART_DIR=$(mktemp -d)
git archive vX.Y.Z helm | tar -x -C "$CHART_DIR"
helm upgrade moirai-release "$CHART_DIR/helm" \
  --namespace moirai-release \
  --reuse-values \
  --set api.image.tag=X.Y.Z \
  --set ui.image.tag=X.Y.Z \
  --rollback-on-failure \
  --timeout 10m
```

The chart comes from the release tag. `main` can hold chart changes that are not released, and the OCI chart (`oci://ghcr.io/hlan-net/charts/moirai`) is pushed again by every change to `helm/` on `main`, under the version that `Chart.yaml` holds there. The tag's chart includes its CouchDB dependency (`helm/charts/`), so it installs as it is.

`--rollback-on-failure` is the flag of Helm 4. **With Helm 3, write `--atomic` in its place**: Helm 3 does not know `--rollback-on-failure` and stops with an error before it upgrades. Either waits for the workloads and returns to the previous revision if they are not ready within `--timeout`. Ten minutes leaves time for the first pull of the API image on the arm64 nodes, which takes minutes; an image that cannot be pulled is stopped by step 5, not by the timeout.

### 7. Verify

- `helm history moirai-release -n moirai-release --max 3`: the last revision is `deployed` with the new chart. A description "Rollback to N" means that the upgrade failed and was undone.
- `kubectl get deploy -n moirai-release -o wide`: the images of the api, mcp-server, worker and ui Deployments end in `:X.Y.Z` (nginx and redis have their own), and every Deployment is READY.
- `kubectl get pods -n moirai-release` a minute or two later: the worker pod has RESTARTS 0, and `kubectl logs deploy/moirai-release-worker -n moirai-release` has reached "Starting workers". The worker has no readiness probe: the rollout waits 30 seconds for it to stay up, and a worker that fails later than that is seen only here.
- `kubectl get cronjob,jobs -n moirai-release -o wide`: no scheduler job is active with an image other than `:X.Y.Z`, and at the next 10-minute slot a job with `:X.Y.Z` reaches COMPLETIONS 1/1.
- After a rollback, a scheduler job of the failed version ends by itself after `scheduler.activeDeadlineSeconds` (8 minutes); `kubectl delete job <name> -n moirai-release` ends it at once. A job started before the chart of #480 was deployed has no deadline and must be deleted by hand.
- The About page shows `Moirai vX.Y.Z (<build number>)`.
- Work through the "after deploy" items in the release PR and in the changelog entries of the release.

---

## Guardrails & Verification

- **Tag Alignment:** The tag must point exactly to the version-bump commit. Check with `git show vX.Y.Z`.
- **Order of Operations:** Never create a GitHub Release before the git tag is pushed and its image build has succeeded.
- **Which images are kept:** the nightly `ghcr-housekeeping.yml` keeps the two latest releases of each major version (the last two `0.x`, the last two `1.x`, ...), the newest development images and the build cache, each with what it refers to (the platform images and attestations of a multi-platform image are versions without a tag). So **a rollback to the previous release can always pull its image**; a rollback further back works only while that image is in the nodes' cache. A third release of the same major is deleted in the first nightly run after the release above it is a day old, so deploy a new release within a day of building it. It plans the deletions of every package first, and stops without deleting anything from any of them if it cannot read a kept manifest. Before a deploy, step 5 checks that the platform images are there. `docker buildx imagetools inspect` is not enough: it shows the index, not whether the platform images behind it still exist, and in 0.13.1 the index survived its arm64 images.
- **Every version gets a tag.** A release commit without a tag has no images (this happened to v0.10.1; its changes shipped in v0.10.2).

### Correcting Mistakes
If a release is created on the wrong commit:
1. Force-update the local tag: `git tag -f vX.Y.Z <correct-sha>`
2. Force-push the tag: `git push origin -f vX.Y.Z`
3. Edit the GitHub release if notes need updating: `gh release edit vX.Y.Z --notes "..."`

---

## Hotfixes

A hotfix follows the same flow with a PATCH version: the fix goes to `main` through a PR, then a release PR bumps the version.

```bash
git checkout main && git pull
git checkout -b fix/description
# ... make fix, write tests ...
git push -u origin fix/description
gh pr create --base main --title "fix: ..."
```

After it is merged, cut `X.Y.Z+1` as described under "Creating a Release".

---

## CI Triggers

| Event | Branches | Jobs run |
|-------|----------|----------|
| Push / PR | `main`, `release/**` | CI: pytest, ui-test (Playwright and the security API tests), formatting checks; SonarCloud, CodeQL |
| Push | `main` | CI job `dev-images`, after the tests pass (build + push `:main` and `:sha-<hash>` images) |
| Tag push `v*.*.*` | any | docker-release (check that CI passed for the commit, build + push release images) |

If CI for the tagged commit was cancelled (a later push to `main` cancels a run in progress) or failed, the release workflow stops. Re-run that CI run, then re-run the release workflow.

---

## Version Numbering

`MAJOR.MINOR.PATCH` — semantic versioning:

- **PATCH** (X.Y.**Z**): hotfixes, no new features
- **MINOR** (X.**Y**.0): new features, backward compatible
- **MAJOR** (**X**.0.0): breaking changes

`APP_VERSION` in running containers comes from the image tag. `BUILD_NUMBER` is the GitHub Actions run number (local dev builds use a timestamp instead).
