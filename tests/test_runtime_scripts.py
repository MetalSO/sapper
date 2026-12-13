"""Runtime contract tests for docker/commander shell scripts.

Covers the P0 regressions fixed in the deadline/cleanup overhaul:
  1. the war clock (.deadline) is born once and never extended by restarts;
  2. worker instance registration is idempotent and unregister works;
  3. the watchdog failsafe closes ONLY registered instances (static contract:
     no platform-wide `arena list` sweep in the close path).

Real bash is exercised where cheap (deadline hook, register/unregister);
the watchdog close loop is guarded by a static contract because finish_all
cannot run standalone without tmux. Stdlib only.
"""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENTRYPOINT = REPO / "docker" / "commander" / "entrypoint.sh"
WATCHDOG = REPO / "docker" / "commander" / "watchdog.sh"
WORKER = REPO / "docker" / "commander" / "worker.sh"

BASH = shutil.which("bash")
bash_required = unittest.skipUnless(BASH, "bash not available on this host")


def run_bash(script, env, cwd=None):
    return subprocess.run(
        [BASH, "-c", script],
        capture_output=True, text=True, env=env, cwd=cwd, timeout=60,
    )


@bash_required
class TestDeadlinePersistence(unittest.TestCase):
    """entrypoint.sh --ensure-deadline: first writer wins, restarts only read."""

    def _env(self, root, home, total_min):
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(home),
            "SAPPER_ROOT": str(root),
            "SAPPER_TOTAL_MINUTES": str(total_min),
            "SAPPER_PLATFORM": "tsecbench",
            "BENCHMARK_BASE_URL": "http://bench.invalid",
            "BENCHMARK_TOKEN": "dummy",
            "ANTHROPIC_BASE_URL": "http://gw.invalid",
            "ANTHROPIC_AUTH_TOKEN": "dummy",
        }
        return env

    def test_deadline_born_once_never_extended(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "runs"
            home = Path(td) / "home"
            home.mkdir()
            cmd = f'bash "{ENTRYPOINT}" --ensure-deadline'
            first = run_bash(cmd, self._env(root, home, 470))
            self.assertEqual(first.returncode, 0, first.stderr)
            deadline_file = root / ".deadline"
            self.assertTrue(deadline_file.exists())
            born = deadline_file.read_text().strip()
            self.assertTrue(born.isdigit())
            self.assertEqual(first.stdout.strip(), born)

            # simulate a container restart 2s later with a FRESH full budget:
            # the persisted deadline must win over the new computation.
            second = run_bash(cmd, self._env(root, home, 470))
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(second.stdout.strip(), born,
                             "restart must not extend the war clock")
            self.assertEqual(deadline_file.read_text().strip(), born)

    def test_corrupt_deadline_is_recreated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "runs"
            home = Path(td) / "home"
            home.mkdir()
            root.mkdir(parents=True)
            (root / ".deadline").write_text("garbage\n")
            cmd = f'bash "{ENTRYPOINT}" --ensure-deadline'
            r = run_bash(cmd, self._env(root, home, 470))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.strip().isdigit())


@bash_required
class TestInstanceRegistration(unittest.TestCase):
    """worker.sh register_instance/unregister_instance, exercised for real."""

    LEDGER_RE = re.compile(
        r"(# ---- live-instance ledger.*?^unregister_instance[^\n]*\n)",
        re.S | re.M,
    )

    def _harness(self, body):
        worker = WORKER.read_text(encoding="utf-8")
        m = self.LEDGER_RE.search(worker)
        self.assertIsNotNone(m, "live-instance ledger block not found in worker.sh")
        return m.group(1) + "\n" + body

    def test_register_is_idempotent_and_unregister_removes(self):
        with tempfile.TemporaryDirectory() as td:
            script = self._harness(
                f'''
INSTANCE_DIR="{td}/.instances"
NOW() {{ date +%s; }}
SAPPER_PLATFORM=ctfd
register_instance 42
register_instance 42   # idempotent: still exactly one file
register_instance 7
n=$(ls "$INSTANCE_DIR"/*.json | wc -l)
echo "count=$n"
grep -q '"challenge_id":"42"' "$INSTANCE_DIR/42.json" && echo "has42=yes"
unregister_instance 42
ls "$INSTANCE_DIR"/*.json
'''
            )
            r = run_bash(script, {"PATH": os.environ.get("PATH", "")})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("count=2", r.stdout)
            self.assertIn("has42=yes", r.stdout)
            self.assertIn("7.json", r.stdout)
            self.assertNotIn("42.json", r.stdout.strip().splitlines()[-1])


class TestWatchdogStaticContracts(unittest.TestCase):
    """Static guards for the two shell-side regressions."""

    def test_watchdog_never_overwrites_deadline(self):
        src = WATCHDOG.read_text(encoding="utf-8")
        # an unguarded overwrite of the war clock = the restart-extends-budget bug
        self.assertNotIn("END_AT=$(( $(date +%s) + TOTAL_MIN * 60 ))", src)
        for line in src.splitlines():
            if '> "$ROOT/.deadline"' in line:
                self.assertTrue(
                    "noclobber" in line or "|| {" in line,
                    f"unguarded .deadline write: {line.strip()}",
                )

    def test_watchdog_closes_only_registered_instances(self):
        src = WATCHDOG.read_text(encoding="utf-8")
        finish_all = src.split("finish_all() {", 1)[1]
        # close loop must iterate the registration ledger, not the platform list
        self.assertIn('"$INSTANCE_DIR"/*.json', finish_all)
        self.assertNotIn("arena list", finish_all.split("for f in")[1].split("done", 1)[0])

    def test_scripts_have_no_cr_line_endings(self):
        for p in (ENTRYPOINT, WATCHDOG, WORKER):
            self.assertNotIn(b"\r", p.read_bytes(), f"{p.name} contains CR")

    def test_ltsec_x_token_is_wired_into_all_runtime_paths(self):
        for path in (WORKER, WATCHDOG):
            src = path.read_text(encoding="utf-8")
            self.assertEqual(src.count('platform == "ltsec"'), 2, path)
            self.assertIn("SAPPER_LTSEC_LIB", src)
            self.assertEqual(src.count("m.LtsecClient.load"), 2, path)
            self.assertIn('"committed"', src)
            for key in ("LTSEC_BASE_URL", "LTSEC_TOKEN", "LTSEC_MATCH_HASH",
                        "LTSEC_PATH_TASK", "LTSEC_PATH_COMMIT"):
                self.assertIn(key, src)
        entrypoint = ENTRYPOINT.read_text(encoding="utf-8")
        self.assertIn('H "X-Token: $LTSEC_TOKEN"', entrypoint)
        self.assertIn("LTSEC_MATCH_HASH is not set", entrypoint)
        self.assertIn("X-Token length", entrypoint)
        self.assertIn("LTSEC_MATCH_URL", entrypoint)
        # the hash must be derived once, in the entrypoint, before preflight
        self.assertLess(entrypoint.index("LTSEC_MATCH_URL"), entrypoint.index("platform reachable"))
        self.assertNotIn("submit-paper", WORKER.read_text(encoding="utf-8"))
        self.assertNotIn("submit-paper", WATCHDOG.read_text(encoding="utf-8"))
    def test_ltsec_jeopardy_is_wired_into_all_runtime_paths(self):
        for path in (WORKER, WATCHDOG):
            src = path.read_text(encoding="utf-8")
            self.assertEqual(src.count('platform == "ltsec-jeopardy"'), 2, path)
            self.assertEqual(src.count("m.LtsecJeopardyClient.load"), 2, path)
            self.assertIn("SAPPER_LTSEC_JEOPARDY_LIB", src)
            self.assertIn("LTSEC_JEOPARDY_PATH_CREATE", src)
            self.assertIn("LTSEC_JEOPARDY_PATH_DESTROY", src)
            self.assertIn("LTSEC_JEOPARDY_PATH_SUBMIT", src)
        worker = WORKER.read_text(encoding="utf-8")
        entrypoint = ENTRYPOINT.read_text(encoding="utf-8")
        self.assertIn('== "ltsec-jeopardy"', entrypoint)
        self.assertIn("/api/v1/match/jeopardy/task", entrypoint)
        self.assertIn("LTSec Jeopardy CTF", worker)
        self.assertIn("static-challenge", worker)
        self.assertIn('"$addrs" != "static-challenge"', worker)
        self.assertIn("pan_download.py", worker)
        self.assertIn(".attachments.download.err", worker)
        self.assertIn("SAPPER_PAN_DOWNLOAD_LIB", worker)
        self.assertIn("BAIDUPCS_COOKIES", worker)

    def test_baidupcs_release_is_shipped_in_base_image(self):
        dockerfile = (REPO / "docker" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY docker/baidupcs-go.zip", dockerfile)
        self.assertIn("/usr/local/bin/BaiduPCS-Go", dockerfile)
        self.assertTrue((REPO / "docker" / "baidupcs-go.zip").is_file())

    def test_run_ltsec_scripts_support_jeopardy_mode(self):
        bash = (REPO / "docker" / "run-ltsec.sh").read_text(encoding="utf-8")
        ps1 = (REPO / "docker" / "run-ltsec.ps1").read_text(encoding="utf-8")
        self.assertIn('LTSEC_MODE="${LTSEC_MODE:-theory}"', bash)
        self.assertIn('PLATFORM=ltsec-jeopardy', bash)
        self.assertIn("LTSEC_JEOPARDY_INSTANCE_WAIT_S", bash)
        self.assertIn('[ValidateSet("theory", "jeopardy")]', ps1)
        self.assertIn('"ltsec-jeopardy"', ps1)
        self.assertIn("LTSEC_JEOPARDY_PATH_DESTROY", ps1)


if __name__ == "__main__":
    unittest.main()
