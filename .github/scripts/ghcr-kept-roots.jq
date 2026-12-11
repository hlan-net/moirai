# The package versions that housekeeping keeps for their own sake.
#
# Input: the versions of one container package, as the GitHub API lists them.
# Argument: $keep, how many of the newest tagged non-release versions to keep.
# Output: [{id, name, resolve}], where `name` is the version's digest and
# `resolve` says whether the manifests it refers to must be kept too.
#
# Kept: every version with a release tag (x.y.z), the build cache, and the
# $keep newest other versions that have a tag. A version without a tag is
# never kept for its own sake: it is kept only when a kept version refers to
# it (see ghcr-deletable.jq). Counting untagged versions among "the newest"
# is what deleted the platform images of releases.

def is_release: any(.[]; test("^[0-9]+\\.[0-9]+\\.[0-9]+$"));
def is_buildcache: any(.[]; . == "buildcache");

[ .[] | {id, name, created_at, tags: (.metadata.container.tags // [])} ] as $all
| ([ $all[] | select(.tags | is_buildcache) | {id, name, resolve: false} ]) as $cache
| ([ $all[]
     | select((.tags | is_release) and ((.tags | is_buildcache) | not))
     | {id, name, resolve: true} ]) as $releases
| ([ $all[]
     | select((.tags | length) > 0)
     | select(((.tags | is_release) or (.tags | is_buildcache)) | not) ]
   | sort_by(.created_at) | reverse | .[:$keep]
   | map({id, name, resolve: true})) as $recent
| $cache + $releases + $recent
