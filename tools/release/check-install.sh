#!/usr/bin/env bash
# Run the Action's own download steps against a published release: check-install.sh TAG CHECKSUMS
#
# The steps are read out of action.yml, so this tests what a consumer runs, not a copy of it.
# Each is then run again with the checksums changed, and must refuse.
set -euo pipefail
tag=$1 sums=$2
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/action" "$tmp/runner"
cp -R action.yml checksums "$tmp/action"
bash tools/release/pin.sh "$tag" "$sums" "$tmp/action"

cat > "$tmp/step.py" <<'P'
import sys, yaml
manifest = yaml.safe_load(open(sys.argv[1]))
step, = [s for s in manifest["runs"]["steps"] if s.get("id") == sys.argv[2]]
print(step["run"] if sys.argv[3] == "run" else step["env"][sys.argv[3]])
P
helper=$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["inputs"]["cred-helper-version"]["default"])' action.yml)
install() { # step id
  python3 "$tmp/step.py" "$tmp/action/action.yml" "$1" run > "$tmp/$1.sh"
  env -u TBZL_SETUP_BIN GITHUB_ACTION_PATH="$tmp/action" RUNNER_TEMP="$tmp/runner" GITHUB_OUTPUT="$tmp/output" \
    SETUP_TAG="$(python3 "$tmp/step.py" "$tmp/action/action.yml" bin SETUP_TAG)" CRED_HELPER_TAG="$helper" \
    bash "$tmp/$1.sh"
}
install bin
install helper

# The same downloads, against a commit that expects other bytes.
for f in "$tmp"/action/checksums/*.txt; do
  sed 's/^[0-9a-f]\{8\}/00000000/' "$f" > "$tmp/changed"
  cp "$tmp/changed" "$f"
done
for id in bin helper; do
  if install "$id" > "$tmp/log" 2>&1; then
    echo "::error::step '${id}' installed a program that the commit's checksums do not name"; exit 1
  fi
  grep -q 'checksum mismatch' "$tmp/log" || { cat "$tmp/log"; echo "::error::step '${id}' failed for another reason"; exit 1; }
done
# And a release commit that lost its checksums installs nothing.
rm "$tmp/action/checksums/${tag}.txt"
if install bin > "$tmp/log" 2>&1; then echo "::error::installed tbzl-setup without a checksum"; exit 1; fi
echo "::notice::both programs install, and neither does when the commit's checksums differ"
