"""Tests for propose.sh, with a GitHub of our own. Needs git, jq and bash, no network."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
# Every open pull request has the number 7, except when it is the one to make
GH = """#!/bin/bash
echo "$*" >>"$GH_LOG"
[[ "$1 $2" != "pr list" || ! "$*" =~ --head\\ ($OPEN)\\  ]] || echo 7
"""


class TestPropose(unittest.TestCase):
    """propose.sh"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / "bin").mkdir()
        (self.home / "bin/gh").write_text(GH)
        (self.home / "bin/gh").chmod(0o755)
        self.work = self.home / "work"
        self.git("init", "--quiet", "--bare", "origin.git", cwd=self.home)
        self.git("init", "--quiet", "--initial-branch=master", "work", cwd=self.home)
        self.git("remote", "add", "origin", str(self.home / "origin.git"))
        self.write(stable="2026.12.3", beta="2026.12.4")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message=start")
        self.git("push", "--quiet", "origin", "master")

    def git(self, *args, cwd=None):
        """Run git without the settings of this computer."""
        return self.run_command("git", *args, cwd=cwd)

    def run_command(self, *args, cwd=None, **env):
        """Run a command, return what it says."""
        names = {
            f"GIT_{who}_{what}": "test"
            for who in ("AUTHOR", "COMMITTER")
            for what in ("NAME", "EMAIL")
        }
        path = f"{self.home / 'bin'}:{os.environ['PATH']}"
        base = {"PATH": path, "HOME": str(self.home), "GH_LOG": str(self.home / "gh.log"), **names}
        result = subprocess.run(
            args,
            cwd=cwd or self.work,
            env={**base, **env},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def write(self, withdrawn=(), **cores):
        """Write power-pilot.json."""
        config = {
            "channels": {name: {"core": core} for name, core in cores.items()},
            "withdrawn": {"core": list(withdrawn)},
        }
        (self.work / "power-pilot.json").write_text(json.dumps(config, indent=2))

    def propose(self, channel, version, withdraw="false", still_open="none"):
        """Run the script like the workflow does, return what it asked from GitHub."""
        (self.home / "changes.md").write_text("changes")
        (self.home / "gh.log").write_text("")
        self.run_command(
            ROOT / "scripts/propose.sh",
            str(self.home / "changes.md"),
            CHANNEL=channel,
            PART="core",
            VERSION=version,
            WITHDRAW=withdraw,
            OPEN=still_open,
        )
        self.git("switch", "--quiet", "master")
        self.git("branch", "--quiet", "-D", f"release/{channel}-core")
        return (self.home / "gh.log").read_text()

    def test_withdrawal_closes_an_open_release_of_the_bad_version(self):
        for version, closed in (("2026.12.4", True), ("2026.12.3.1", False)):
            with self.subTest(version):
                self.setUp()
                self.write(stable=version, beta="2026.12.4")
                calls = self.propose("stable", version)
                self.assertIn("pr create --base master --head release/stable-core", calls)
                self.assertNotIn("pr close", calls)

                self.write(stable="2026.12.3", beta="2026.12.3", withdrawn=["2026.12.4"])
                calls = self.propose("beta", "2026.12.3", "true", "release/stable-core")
                self.assertEqual("pr close 7 --comment core 2026.12.4 is bad" in calls, closed)
                self.assertIn("pr create --base master --head release/beta-core", calls)

    def test_no_change(self):
        output = self.run_command(ROOT / "scripts/propose.sh", "x", VERSION="", WITHDRAW="")
        self.assertEqual(output, "Nothing to change\n")


if __name__ == "__main__":
    unittest.main()
