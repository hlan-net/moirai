# The ids of the package versions that housekeeping may delete.
#
# Input: the versions of one container package, as the GitHub API lists them.
# Arguments: $kept, the output of ghcr-kept-roots.jq; $referenced, the
# digests that the kept versions refer to (the platform images and the
# attestations of a multi-platform image are versions of their own, without
# a tag); $cutoff, a UTC time: a version created after it is left alone, so
# that an image being pushed, whose parts arrive before the tag that refers
# to them, is not taken for leftovers.
# Output: one id per line.

($kept | map(.id)) as $kept_ids
| .[]
| select(.id as $id | $kept_ids | index($id) | not)
| select(.name as $name | $referenced | index($name) | not)
| select(.created_at < $cutoff)
| .id
