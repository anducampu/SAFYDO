#!/usr/bin/env bash
# Everything that can be checked without a board: the tests with the library
# versions of both Raspberry Pi OS releases, the web API as a whole (in a
# sandbox, tests/api_sandbox.py), Python and shell lint, the UI's types.
# About a minute; deploy.sh and make_public.sh refuse to go on when it fails.
#
#   scripts/check.sh            all of it
#   scripts/check.sh --quick    without the API tests and the two slow test files
#
# For a developer's PC, not for the Pi. Needs uv, mpv, ffmpeg, shellcheck, Node.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/safydo-check"
OUT="$(mktemp -d)"
trap 'rm -rf "$OUT"' EXIT
SLOW=(test_schedules test_restream)   # these wait for real audio: one job per class
quick=false
[[ "${1:-}" == --quick ]] && quick=true

for tool in uv mpv ffmpeg shellcheck node; do
    command -v "$tool" >/dev/null || { echo "check: ${tool} is missing" >&2; exit 2; }
done
[[ -x frontend/node_modules/.bin/tsc ]] || { echo "check: run 'npm install' in frontend/ first" >&2; exit 2; }

# One environment per OS release, rebuilt when its requirements change.
venv() {
    local os="$1" py="$2" req="tests/requirements-$1.txt" dir
    dir="${CACHE}/${os}-$(sha256sum "$req" | cut -c1-12)"
    if [[ ! -f "${dir}/.ready" ]]; then
        echo "check: preparing ${os} (Python ${py})..." >&2
        rm -rf "${CACHE:?}/${os}-"*
        uv venv -q --python "$py" "$dir" >&2
        uv pip install -q --python "${dir}/bin/python" -r "$req" >&2
        touch "${dir}/.ready"
    fi
    echo "${dir}/bin"
}
TRIXIE="$(venv trixie 3.13)"
BOOKWORM="$(venv bookworm 3.11)"

export PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=ignore
: > "$OUT/jobs"
# name<TAB>command
job() { printf '%s\t%s\n' "$1" "$2" >> "$OUT/jobs"; }

$quick || job "api on Trixie" "'$TRIXIE/python' -m unittest tests.test_api"
$quick || job "api on Bookworm" "'$BOOKWORM/python' -m unittest tests.test_api"
for file in tests/test_*.py; do
    mod="$(basename "$file" .py)"
    [[ "$mod" == test_api ]] && continue
    if [[ " ${SLOW[*]} " == *" $mod "* ]]; then
        $quick && continue
        while read -r cls; do
            job "${mod}.${cls}" "'$TRIXIE/python' -m unittest tests.${mod}.${cls}"
            job "${mod}.${cls} on Bookworm" "'$BOOKWORM/python' -m unittest tests.${mod}.${cls}"
        done < <(python3 - "$file" <<'PY'
import ast, sys
# Only the classes that hold tests, their own or inherited: Python 3.12+ fails a
# run without any.
found = set()
for node in ast.parse(open(sys.argv[1]).read()).body:
    if isinstance(node, ast.ClassDef) and (any(getattr(n, "name", "").startswith("test") for n in node.body)
                                           or any(getattr(b, "id", "") in found for b in node.bases)):
        found.add(node.name)
        print(node.name)
PY
)
    else
        job "$mod" "'$TRIXIE/python' -m unittest tests.${mod}"
        job "${mod} on Bookworm" "'$BOOKWORM/python' -m unittest tests.${mod}"
    fi
done
job "python lint" "'$TRIXIE/ruff' check --quiet --no-cache --select F,E9,B006,PLE backend scripts tests"
job "python 3.11 syntax" "'$BOOKWORM/python' -c 'import ast,glob; [ast.parse(open(f).read(), f) for f in glob.glob(\"backend/**/*.py\", recursive=True) + glob.glob(\"scripts/*.py\")]'"
job "shell lint" "shellcheck -S warning -e SC2010,SC2011,SC2034,SC2054,SC2076,SC2155,SC2190,SC2294 install.sh scripts/*.sh"
job "ui types" "cd frontend && node_modules/.bin/tsc --noEmit"

run_job() {
    local name="${1%%$'\t'*}" cmd="${1#*$'\t'}" file start=$SECONDS
    file="$OUT/$(tr -c 'a-zA-Z0-9\n' _ <<<"$name").log"
    if timeout 180 bash -c "$cmd" >"$file" 2>&1; then
        printf 'ok    %4ss  %s\n' "$((SECONDS - start))" "$name"
    else
        printf 'FAIL  %4ss  %s\n' "$((SECONDS - start))" "$name"
        { echo; echo "=== ${name}"; tail -n 60 "$file"; } >> "$OUT/failed"
    fi
}
export -f run_job
export OUT

# Half the cores: some tests judge timing, and the PC stays usable.
n=$(( $(nproc) / 2 )); (( n >= 2 )) || n=2; (( n <= 12 )) || n=12
start=$SECONDS
tr '\n' '\0' < "$OUT/jobs" | xargs -0 -P "$n" -I{} bash -c 'run_job "$1"' _ {} | sort -k1,1r -k2,2rn > "$OUT/report"
grep FAIL "$OUT/report" || true
if [[ -s "$OUT/failed" ]]; then
    cat "$OUT/failed"
    echo "check: $(grep -c '^FAIL' "$OUT/report") of $(wc -l < "$OUT/jobs") failed, nothing was deployed or published" >&2
    exit 1
fi
(( $(wc -l < "$OUT/report") == $(wc -l < "$OUT/jobs") )) || { echo "check: some checks never ran" >&2; exit 1; }
echo "check: all $(wc -l < "$OUT/jobs") passed in $((SECONDS - start)) s (slowest: $(head -1 "$OUT/report" | sed 's/  */ /g'))"
