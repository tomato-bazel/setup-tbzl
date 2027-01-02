#!/usr/bin/env bash
# Pin an action.yml at a published release: pin.sh TAG CHECKSUMS [ACTION_DIR]
#
# Writes TAG into action.yml and CHECKSUMS to checksums/TAG.txt. The Action compares its
# download with that file, so the commit a workflow names fixes the program it runs. A
# checksum file downloaded from the release would not: whoever can replace the program there
# can replace the file beside it.
#
# ⛔ THE PUBLISHED FILES ARE READ BACK AND COMPARED FIRST. If the release holds other bytes
# than CHECKSUMS says, for example because a re-run built them again, every consumer's
# download would fail. Stop here, before v1 moves. A new merge cuts a new release.
#
# ⚠ Runs on macOS and Linux, so no `sed -i`: BSD and GNU disagree about its argument.
set -euo pipefail
tag=$1 sums=$2 dir=${3:-.}
base="https://github.com/tomato-bazel/setup-tbzl/releases/download/${tag}"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

for asset in tbzl-setup-linux-amd64 tbzl-setup-linux-arm64 tbzl-setup-darwin-arm64; do
  want=$(awk -v a="$asset" '$NF == a { print $1 }' "$sums")
  [ -n "$want" ] || { echo "::error::${sums} has no checksum for ${asset}"; exit 1; }
  curl -sSL --fail-with-body --retry 3 -o "$tmp/$asset" "${base}/${asset}"
  got=$(shasum -a 256 "$tmp/$asset" | awk '{ print $1 }')
  [ "$want" = "$got" ] || { echo "::error::${tag} publishes ${asset} as ${got}, but ${sums} says ${want}. Not pinning it"; exit 1; }
done

current=$(sed -n 's/^ *SETUP_TAG: *\(.*\)$/\1/p' "$dir/action.yml" | head -1)
[ -n "$current" ] || { echo "::error::could not read SETUP_TAG from action.yml"; exit 1; }
sed "s|SETUP_TAG: ${current}|SETUP_TAG: ${tag}|" "$dir/action.yml" > "$tmp/action.yml"
# sed exits 0 whether or not it matched anything.
grep -q "SETUP_TAG: ${tag}\$" "$tmp/action.yml" || { echo "::error::pin rewrite did not take effect (still ${current})"; exit 1; }
mkdir -p "$dir/checksums"
cp "$sums" "$dir/checksums/${tag}.txt"
cat "$tmp/action.yml" > "$dir/action.yml"
echo "::notice::pinned action.yml at ${tag}"
