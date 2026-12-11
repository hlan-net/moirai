# The package versions that housekeeping keeps for their own sake.
#
# Input: the versions of one container package, as the GitHub API lists them.
# Arguments: $keep, how many of the newest tagged non-release versions to
# keep; $cutoff, a UTC time (the same as in ghcr-deletable.jq).
# Output: [{id, name, resolve}], where `name` is the version's digest and
# `resolve` says whether the manifests it refers to must be kept too.
#
# Kept: the two latest releases (x.y.z) of each major version, the build
# cache, and the $keep newest other versions that have a tag. The second is a
# rollback reserve: the release before the current one can always be pulled.
# So with 0.12.1, 0.13.0 and 0.13.1 published, 0.13.1 and 0.13.0 are kept and
# 0.12.1 goes; after 1.0.0 is released, 0.13.1 and 0.13.0 are still kept, the
# last two of 0.x. "Latest" is by version number, not by date: a rebuilt older
# release does not win, and 0.13.10 is newer than 0.13.9.
# An older release is kept as well while the release after it is younger than
# $cutoff: when a release is superseded by a hotfix on the day it is built,
# production may still run the one before both, and that must stay pullable
# until the new one has had a day to be deployed.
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
   | map(sort_by(.release) | reverse
         | . as $major
         | range(0; length)
         | select(. < 2 or $major[. - 1].created_at >= $cutoff)
         | $major[.] | {id, name, resolve: true})) as $releases
| ([ $all[]
     | select((.tags | length) > 0)
     | select(.release == null and ((.tags | is_buildcache) | not)) ]
   | sort_by(.created_at) | reverse | .[:$keep]
   | map({id, name, resolve: true})) as $recent
| $cache + $releases + $recent
