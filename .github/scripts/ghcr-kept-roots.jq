# The package versions that housekeeping keeps for their own sake.
#
# Input: the versions of one container package, as the GitHub API lists them.
# Argument: $keep, how many of the newest tagged non-release versions to keep.
# Output: [{id, name, resolve}], where `name` is the version's digest and
# `resolve` says whether the manifests it refers to must be kept too.
#
# Kept: the latest release (x.y.z) of each major version, the build cache,
# and the $keep newest other versions that have a tag. So 0.13.1 is kept while
# it is the latest 0.x, also after 1.0.0 is released; 0.13.0 is not. "Latest"
# is by version number, not by date: a rebuilt older release does not win.
#
# A version without a tag is never kept for its own sake: it is kept only
# when a kept version refers to it (see ghcr-deletable.jq). Counting untagged
# versions among "the newest" is what deleted the platform images of releases.

def release_numbers:
  [ .[] | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+$")) | split(".") | map(tonumber) ] | max;
def is_buildcache: any(.[]; . == "buildcache");

[ .[]
  | {id, name, created_at, tags: (.metadata.container.tags // [])}
  | .release = (.tags | release_numbers) ] as $all
| ([ $all[] | select(.tags | is_buildcache) | {id, name, resolve: false} ]) as $cache
| ([ $all[] | select(.release != null and ((.tags | is_buildcache) | not)) ]
   | group_by(.release[0])
   | map(max_by(.release) | {id, name, resolve: true})) as $releases
| ([ $all[]
     | select((.tags | length) > 0)
     | select(.release == null and ((.tags | is_buildcache) | not)) ]
   | sort_by(.created_at) | reverse | .[:$keep]
   | map({id, name, resolve: true})) as $recent
| $cache + $releases + $recent
