#!/usr/bin/env bash
# test_runtime_scripts.sh — regression tests for the commander runtime scripts
# (docker/commander/{entrypoint,watchdog,worker}.sh). Pure bash + python3 stdlib.
#
#   a) .deadline is born once: repeated entrypoint/watchdog starts never extend it
#   b) deadline failsafe closes ONLY registered instances (no platform-wide sweep)
#   c) concurrent finish_flags writers never corrupt the flag ledger JSON,
#      and a bare HTTP 409 is NOT mis-marked as "already submitted"
#
# Run from the repo root:  bash tests/test_runtime_scripts.sh
set -uo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
EP="$REPO/docker/commander/entrypoint.sh"
WD="$REPO/docker/commander/watchdog.sh"
WK="$REPO/docker/commander/worker.sh"

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
fails=0
ok()   { printf 'ok   %s\n' "$1"; }
bad()  { printf 'FAIL %s\n' "$1"; fails=$((fails+1)); }
check(){ if eval "$2"; then ok "$1"; else bad "$1"; fi; }

# ---------------------------------------------------------------- fixtures --
mkdir -p "$TMP/bin"
cat > "$TMP/bin/tmux" <<'EOF'
#!/usr/bin/env bash
# minimal tmux stub: session exists, only the commander window, prompt ready
case "${1:-}" in
  has-session)  exit 0 ;;
  list-windows) echo commander ;;
  capture-pane) echo '❯' ;;
  *)            exit 0 ;;
esac
EOF
chmod +x "$TMP/bin/tmux"

cat > "$TMP/fake_arena.py" <<'EOF'
import os, time
class ArenaError(Exception): pass
class ArenaClient:
    @classmethod
    def load(cls, root): return cls()
    def list_challenges(self):
        # the platform hosts many unfinished challenges we never started
        return [{"unique_code": "web1",    "is_completed": False},
                {"unique_code": "crypto2", "is_completed": False},
                {"unique_code": "evil999", "is_completed": False}]
    def start_challenge(self, code): return {}
    def close_challenge(self, code):
        with open(os.environ["FAKE_CLOSED_LOG"], "a") as fh:
            fh.write(code + "\n")
        return {}
    def submit_flag(self, code, flag):
        mode = os.environ.get("FAKE_SUBMIT_MODE", "ok")
        if mode == "conflict":
            raise ArenaError("arena POST /submit -> HTTP 409: max active challenge instances")
        if mode == "dup":
            raise ArenaError("arena POST /submit -> HTTP 409: flag already submitted")
        time.sleep(float(os.environ.get("FAKE_SUBMIT_SLEEP", "0")))
        return {"correct": True, "status": 200, "result": {}}
EOF

# extract the REAL finish_flags python body out of worker.sh (verbatim)
awk '/<<.PYFIN.$/{inf=1;next} /^PYFIN$/{inf=0} inf' "$WK" > "$TMP/finish_flags.py"
grep -q 'store_update' "$TMP/finish_flags.py" || { bad "extract finish_flags from worker.sh"; exit 1; }

BASE_ENV=(SAPPER_PLATFORM=tsecbench SAPPER_ARENA_LIB="$TMP/fake_arena.py"
          BENCHMARK_BASE_URL=http://x BENCHMARK_TOKEN=x
          ANTHROPIC_BASE_URL=http://x ANTHROPIC_AUTH_TOKEN=x)

# -------------------------------------------------- a) deadline born once --
RA="$TMP/runs-a"; mkdir -p "$RA"
env SAPPER_ROOT="$RA" "${BASE_ENV[@]}" bash "$EP" --ensure-deadline >/dev/null
d1=$(cat "$RA/.deadline")
sleep 1.2
env SAPPER_ROOT="$RA" "${BASE_ENV[@]}" bash "$EP" --ensure-deadline >/dev/null   # entrypoint "restart"
env SAPPER_ROOT="$RA" bash "$WD" --ensure-deadline >/dev/null                   # watchdog poll
d2=$(cat "$RA/.deadline")
check "a1: .deadline unchanged across entrypoint/watchdog restarts" '[[ "$d1" == "$d2" ]]'
now=$(date +%s)
check "a2: first-boot deadline = now + TOTAL_MIN*60 (±30s)" \
      '(( d1 >= now + 470*60 - 30 && d1 <= now + 470*60 + 30 ))'
echo "garbage" > "$RA/.deadline"
env SAPPER_ROOT="$RA" bash "$WD" --ensure-deadline >/dev/null
check "a3: corrupt .deadline is recreated as a valid epoch" \
      '[[ $(cat "$RA/.deadline") =~ ^[0-9]+$ ]]'

# --------------------------------- b) failsafe closes only registered ids --
RB="$TMP/runs-b"; mkdir -p "$RB/.sapper/active_instances"
printf '{"challenge_id":"web1","started_at":1,"platform":"tsecbench"}\n'    > "$RB/.sapper/active_instances/web1.json"
printf '{"challenge_id":"crypto2","started_at":1,"platform":"tsecbench"}\n' > "$RB/.sapper/active_instances/crypto2.json"
printf '%s\n' "$(( $(date +%s) - 10 ))" > "$RB/.deadline"   # past deadline: main loop skipped -> finish_all
: > "$TMP/closed.txt"
env SAPPER_ROOT="$RB" "${BASE_ENV[@]}" FAKE_CLOSED_LOG="$TMP/closed.txt" \
    PATH="$TMP/bin:$PATH" bash "$WD" >/dev/null 2>&1
closed=$(sort "$TMP/closed.txt" | tr '\n' ' ')
check "b1: only registered instances closed (got: $closed)" '[[ "$closed" == "crypto2 web1 " ]]'
check "b2: registrations removed after confirmed close" \
      '! ls "$RB/.sapper/active_instances"/*.json >/dev/null 2>&1'

# ----------------------- c) concurrent ledger writes stay valid JSON -------
RC="$TMP/runs-c"; FD="$RC/t1/.sapper/facts"; mkdir -p "$FD"
python3 - "$FD" <<'EOF'
import json, os, sys
fd = sys.argv[1]
for i in range(100):
    fact = {"id": f"f{i:03d}", "kind": "flag",
            "data": {"value": f"flag{{{i}}}", "status": "recorded"}}
    json.dump(fact, open(os.path.join(fd, f"f{i:03d}.json"), "w"))
EOF
run_ff() {  # run_ff <code> [extra env...]
  env SAPPER_ROOT="$RC" "${BASE_ENV[@]}" "$@" python3 "$TMP/finish_flags.py" "$1" >/dev/null 2>&1
}
run_ff t1 FAKE_SUBMIT_SLEEP=0.02 & p1=$!
run_ff t1 FAKE_SUBMIT_SLEEP=0.02 & p2=$!
wait "$p1" "$p2"
check "c1: 100 facts x 2 concurrent writers — every ledger file still parses" \
  'python3 - "$FD" <<'"'"'EOF'"'"'
import glob, json, sys
files = glob.glob(sys.argv[1] + "/*.json")
assert len(files) == 100, len(files)
for f in files:
    json.load(open(f))
EOF'
check "c2: all flags ended up submitted" \
  '! grep -L "\"submitted\"" "$FD"/*.json | grep -q .'

# 409 semantics: only an explicit "already submitted" is absorbed
mkdir -p "$RC/t2/.sapper/facts" "$RC/t3/.sapper/facts"
printf '{"id":"f001","kind":"flag","data":{"value":"flag{a}","status":"recorded"}}' > "$RC/t2/.sapper/facts/f001.json"
printf '{"id":"f001","kind":"flag","data":{"value":"flag{b}","status":"recorded"}}' > "$RC/t3/.sapper/facts/f001.json"
run_ff t2 FAKE_SUBMIT_MODE=conflict
check "c3: bare 409 (max active) stays retryable (status=recorded)" \
  'grep -q "\"recorded\"" "$RC/t2/.sapper/facts/f001.json"'
run_ff t3 FAKE_SUBMIT_MODE=dup
check "c4: explicit already-submitted 409 is absorbed (status=submitted)" \
  'grep -q "\"submitted\"" "$RC/t3/.sapper/facts/f001.json"'

echo
if (( fails )); then printf '%d test(s) FAILED\n' "$fails"; exit 1; fi
echo "all tests passed"
