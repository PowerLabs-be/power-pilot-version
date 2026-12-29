"""Tests for the generator and the validator. No network needed.

Run with: python3 -m unittest discover -s tests
"""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import copy
import io
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import generate  # noqa: E402
import validate  # noqa: E402

CONFIG = {
    "channels": {
        "stable": {
            "follow": "stable",
            "core": "2026.12.3",
            "os": None,
            "supervisor": None,
            "hold": {},
        },
        "beta": {"follow": "beta", "core": "2026.12.3", "os": None, "supervisor": None, "hold": {}},
        "dev": {"follow": "beta", "core": "2027.1.0b1", "os": None, "supervisor": None, "hold": {}},
    },
    "supervisor_at_least": "2026.12.5.dev1601",
    "withdrawn": {"core": [], "os": [], "supervisor": []},
    "dropped": [],
    "os_upgrade_stops": {},
    "machines": {"generic-x86-64": "amd64", "green": "aarch64"},
    "boards": {"generic-x86-64": "generic-x86-64", "green": "green"},
    "images_at_least": 16,
}
UPSTREAM = {
    "channel": "stable",
    "supervisor": "2026.12.4",
    "homeassistant": {"default": "2026.12.3", "odroid-n2": "2026.12.3"},
    "hassos": {"green": "18.4", "odroid-n2": "18.4"},
    "hassos-upgrade": {"18": "18.3"},
    "ota": "https://os-artifacts.home-assistant.io/{version}/{os_name}_{board}.raucb",
    "cli": "2026.10.1",
    "dns": "2026.10.0",
    "audio": "2026.10.0",
    "multicast": "2026.10.0",
    "observer": "2026.08.0",
    "images": {
        "core": "ghcr.io/home-assistant/{machine}-homeassistant",
        **{
            name: f"ghcr.io/home-assistant/{{arch}}-hassio-{name}"
            for name in ("supervisor", "cli", "audio", "dns", "observer", "multicast")
        },
    },
}


class World:
    """GitHub and the registry, with everything in order until a test breaks it."""

    def __init__(self, config, files):
        self.published = copy.deepcopy(files)
        self.images = {
            (image.name, image.tag): {
                "architecture": validate.ARCHITECTURES[image.arch],
                "io.hass.version": image.tag,
                "io.hass.type": image.kind,
                "io.hass.machine": image.machine or None,
                "io.hass.arch": image.arch,
            }
            for image in validate.list_images(files, config)
        }
        self.bundles = dict.fromkeys(validate.list_bundles(files), 300_000_000)
        self.verified = []

    def fetch(self, url, headers=None, method="GET"):
        """Answer like the real servers."""
        if method == "HEAD":
            size = self.bundles.get(url)
            return (200, {"Content-Length": str(size)}, b"") if size else (404, {}, b"")
        if "raw.githubusercontent.com" in url:
            data = self.published.get(url.rpartition("/")[2].removesuffix(".json"))
            return (200, {}, json.dumps(data).encode()) if data else (404, {}, b"")
        if "/token?" in url:
            return 200, {}, b'{"token": "x"}'
        path = url.removeprefix("https://ghcr.io/v2/")
        if "/manifests/" in path:
            name, _, tag = path.partition("/manifests/")
            details = self.images.get((f"ghcr.io/{name}", tag))
            if not details:
                return 404, {}, b""
            manifest = {"config": {"digest": f"sha256:{tag}"}}
            return 200, {"Docker-Content-Digest": f"sha256:{tag}"}, _json(manifest)
        name, _, digest = path.partition("/blobs/")
        details = self.images[f"ghcr.io/{name}", digest.removeprefix("sha256:")]
        labels = {key: value for key, value in details.items() if "." in key and value}
        body = {"architecture": details["architecture"], "config": {"Labels": labels}}
        return 200, {}, _json(body)

    def verify(self, name, digest):
        """Take the place of cosign."""
        self.verified.append((name, digest))


def _json(data):
    return json.dumps(data).encode()


class Channels(unittest.TestCase):
    """Common start: a complete and correct set of files."""

    def setUp(self):
        self.config = copy.deepcopy(CONFIG)
        self.build()

    def build(self):
        self.files = {
            name: generate.build(name, self.config, UPSTREAM) for name in self.config["channels"]
        }
        self.world = World(self.config, self.files)

    def check(self):
        with (
            patch.object(validate, "fetch", self.world.fetch),
            patch.object(validate, "verify_signature", self.world.verify),
        ):
            return validate.check_everything(self.config, self.files)[0]

    def assertProblem(self, *texts):
        """There is exactly one problem for each text."""
        problems = self.check()
        self.assertEqual(len(problems), len(texts), problems)
        for text in texts:
            self.assertTrue(any(text in problem for problem in problems), problems)


class TestSignature(unittest.TestCase):
    """verify_signature() in validate.py"""

    def test_one_cosign_at_a_time(self):
        busy = Lock()

        def run(command, **_):
            self.assertTrue(busy.acquire(blocking=False), "two at the same time")
            time.sleep(0.01)
            busy.release()
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(subprocess, "run", run), ThreadPoolExecutor(8) as pool:
            list(pool.map(validate.verify_signature, ["x-power-pilot-core"] * 8, "12345678"))


class TestGenerate(Channels):
    """generate.py"""

    def test_keeps_upstream_names_and_our_own_parts(self):
        stable = self.files["stable"]
        self.assertEqual(set(stable), set(UPSTREAM))
        self.assertEqual(
            stable["homeassistant"],
            {"default": "2026.12.3", "generic-x86-64": "2026.12.3", "green": "2026.12.3"},
        )
        self.assertEqual(stable["hassos"], {})
        self.assertEqual(stable["hassos-upgrade"], {})
        self.assertEqual(stable["images"]["core"], generate.CORE_IMAGE)
        self.assertEqual(stable["images"]["dns"], UPSTREAM["images"]["dns"])
        self.assertEqual(stable["cli"], "2026.10.1")
        self.assertNotIn("os-artifacts.home-assistant.io", json.dumps(stable))

    def test_supervisor_stays_on_the_pin_until_upstream_is_newer(self):
        self.assertEqual(self.files["stable"]["supervisor"], "2026.12.5.dev1601")
        newer = {**UPSTREAM, "supervisor": "2027.01.0"}
        built = generate.build("stable", self.config, newer)
        self.assertEqual(built["supervisor"], "2027.01.0")

    def test_withdrawn_upstream_version_is_held_back_until_there_is_a_newer_one(self):
        self.config["withdrawn"]["supervisor"] = ["2027.01.0"]
        self.config["channels"]["stable"]["hold"] = {"supervisor": "2026.12.6"}
        for upstream, want in (("2027.01.0", "2026.12.6"), ("2027.01.1", "2027.01.1")):
            built = generate.build("stable", self.config, {**UPSTREAM, "supervisor": upstream})
            self.assertEqual(built["supervisor"], want)

    def test_daily_update_after_a_withdrawal(self):
        """For part, what was offered, the replacement, and what Home Assistant has the next days."""
        for part, bad, good, days in (
            # Our minimum itself is bad, and Home Assistant's stable one is still older
            (
                "supervisor",
                "2026.12.5.dev1601",
                "2026.12.5.dev1700",
                {"2026.12.4": "2026.12.5.dev1700", "2026.12.5": "2026.12.5"},
            ),
            # Home Assistant takes it back too, to an older one than our replacement
            (
                "dns",
                "2027.01.0",
                "2027.01.1",
                {"2027.01.0": "2027.01.1", "2026.10.0": "2027.01.1", "2027.02.0": "2027.02.0"},
            ),
        ):
            with self.subTest(part):
                self.config = copy.deepcopy(CONFIG)
                offered = {} if part == "supervisor" else {part: bad}
                self.files = {
                    name: generate.build(name, self.config, {**UPSTREAM, **offered})
                    for name in generate.CHANNELS
                }
                self.world = World(self.config, self.files)
                form = (f"--part={part}", "--channel=stable", f"--version={good}", "--withdraw")
                self.accept(self.run_main(*form)[1])
                for upstream, want in days.items():
                    self.world.published = copy.deepcopy(self.files)
                    _, written = self.run_main(upstream={part: upstream})
                    self.assertEqual(written["stable.json"][part], want)
                    self.accept(written)

    def test_withdrawn_on_beta_never_reaches_stable(self):
        """Home Assistant brings a version to stable after we withdrew it on beta."""
        self.files["beta"]["dns"] = self.files["dev"]["dns"] = "2027.01.0"
        self.world = World(self.config, self.files)
        form = ("--part=dns", "--channel=beta", "--version=2026.10.0", "--withdraw")
        _, written = self.run_main(*form)
        self.assertNotIn("stable.json", written)
        self.accept(written)
        for upstream, want in (("2027.01.0", "2026.10.0"), ("2027.01.1", "2027.01.1")):
            self.world.published = copy.deepcopy(self.files)
            _, written = self.run_main(upstream={"dns": upstream})
            self.assertEqual(written["stable.json"]["dns"], want)
            self.accept(written)

    def test_withdrawn_supervisor_with_our_own_on_another_channel(self):
        """What we hold back must exist as an official version."""
        self.files["beta"]["supervisor"] = self.files["dev"]["supervisor"] = "2027.01.0"
        self.own_supervisor(own="2026.12.5.1", official="2026.12.5")
        self.release("beta", "supervisor", "2026.12.6", withdraw=True)
        holds = [ours["hold"]["supervisor"] for ours in self.config["channels"].values()]
        self.assertEqual(holds, ["2026.12.6"] * 3)

    def test_withdraw_an_os_that_can_not_be_skipped(self):
        for good, stops in (("19.3", {"18": "18.3", "19": "19.3"}), ("18.9", {"18": "18.3"})):
            with self.subTest(good):
                self.config = copy.deepcopy(CONFIG)
                self.config["os_upgrade_stops"] = {"18": "18.3", "19": "19.4"}
                self.config["channels"]["beta"]["os"] = "19.4"
                self.build()
                form = ("--part=os", "--channel=beta", f"--version={good}", "--withdraw")
                _, written = self.run_main(*form)
                self.assertEqual(written[generate.CONFIG]["os_upgrade_stops"], stops)
                self.accept(written)

    def test_os_is_offered_to_every_board(self):
        self.config["channels"]["beta"]["os"] = "19.0"
        built = generate.build("beta", self.config, UPSTREAM)
        self.assertEqual(built["hassos"], {"generic-x86-64": "19.0", "green": "19.0"})

    def cores(self):
        return [ours["core"] for ours in self.config["channels"].values()]

    def release(self, *args, **kwargs):
        return generate.release(self.config, self.files, *args, **kwargs)

    def test_release_changes_one_channel(self):
        self.assertEqual(self.release("beta", "core", "2026.12.4"), ["beta"])
        self.assertEqual(self.cores(), ["2026.12.3", "2026.12.4", "2027.1.0b1"])
        self.assertEqual(self.config["withdrawn"]["core"], [])

    def test_withdraw_replaces_the_bad_version_everywhere(self):
        changed = self.release("stable", "core", "2026.12.2", withdraw=True)
        self.assertEqual(changed, ["stable", "beta"])
        self.assertEqual(self.cores(), ["2026.12.2", "2026.12.2", "2027.1.0b1"])
        self.assertEqual(self.config["withdrawn"]["core"], ["2026.12.3"])

    def test_withdraw_and_go_through_all_checks(self):
        for part, bad, good in (
            ("core", "2026.12.4", "2026.12.3"),
            ("supervisor", "2027.01.0", "2026.12.6"),
            ("dns", "2027.01.0", "2026.10.0"),
            ("os", "19.1", "19.0"),
            ("os", "19.1", None),
        ):
            with self.subTest(part=part, good=good):
                self.config = copy.deepcopy(CONFIG)
                base = dict(UPSTREAM)
                if part in generate.OUR_PARTS:
                    self.config["channels"]["stable"][part] = bad
                else:
                    base[part] = bad
                live = {name: generate.build(name, self.config, base) for name in generate.CHANNELS}
                self.files = copy.deepcopy(live)
                for name in self.release("stable", part, good, withdraw=True):
                    self.files[name] = generate.build(name, self.config, live[name])
                self.world = World(self.config, self.files)
                self.world.published = live
                self.assertNotIn(bad, json.dumps(self.files))
                self.assertEqual(self.check(), [])
                # Without the withdrawal the same step is refused.
                self.config["withdrawn"][part] = []
                self.assertTrue(self.check())

    def test_senseless_releases_are_refused(self):
        for text, *args in (
            ("already has core 2026.12.3", "stable", "core", "2026.12.3"),
            ("already has os none", "stable", "os", None),
            ("no os version to withdraw", "stable", "os", "19.0", True),
            ("dns follows Home Assistant", "stable", "dns", "2026.12.3"),
            ("which version to offer instead", "stable", "dns", None, True),
            ("supervisor follows Home Assistant", "stable", "supervisor", "2027.01.0"),
            ("supervisor follows Home Assistant", "stable", "supervisor", None),
        ):
            with self.subTest(text), self.assertRaisesRegex(ValueError, text):
                self.release(*args)

    def own_supervisor(self, own="2027.01.0.1", official="2027.01.0"):
        """Give stable our own Supervisor, and make that what devices have now."""
        self.config["channels"]["stable"]["supervisor"] = own
        self.files["stable"] = generate.build(
            "stable", self.config, {**UPSTREAM, "supervisor": official}
        )
        self.world = World(self.config, self.files)

    def run_main(self, *args, upstream="2027.01.0"):
        """Run the generator like the form does. Return its answer and the files it wrote.

        Upstream is the Supervisor of Home Assistant, or a dict with other parts too.
        """
        if isinstance(upstream, str):
            upstream = {"supervisor": upstream}
        written = {}
        stored = {generate.CONFIG: self.config}
        stored |= {f"{name}.json": data for name, data in self.files.items()}
        with (
            patch.object(generate, "read", lambda path: copy.deepcopy(stored[path.name])),
            patch.object(generate, "write", lambda path, data: written.update({path.name: data})),
            patch.object(generate, "fetch_upstream", lambda name: {**UPSTREAM, **upstream}),
            patch.object(sys, "argv", ["generate.py", *args]),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            answer = generate.main()
        return answer or output.getvalue(), written

    def accept(self, written):
        """Take over what the generator wrote, and run all checks on it."""
        self.config = written.get(generate.CONFIG, self.config)
        for name in self.files:
            self.files[name] = written.get(f"{name}.json", self.files[name])
        published = self.world.published
        self.world = World(self.config, self.files)
        self.world.published = published
        self.assertEqual(self.check(), [])

    FORM = ("--channel=stable", "--part=supervisor")

    def test_own_supervisor_and_back(self):
        _, written = self.run_main(*self.FORM, "--version=2026.12.5.1")
        self.assertEqual(set(written), {generate.CONFIG, "stable.json"})
        stable = written["stable.json"]
        self.assertEqual(stable["supervisor"], "2026.12.5.1")
        self.assertEqual(stable["images"]["supervisor"], generate.SUPERVISOR_IMAGE)
        self.accept(written)
        self.assertEqual(len(self.world.verified), 8)  # 6 of Core, 2 of the Supervisor

        self.world.published = copy.deepcopy(self.files)
        _, written = self.run_main(*self.FORM, "--version=none")
        stable = written["stable.json"]
        self.assertEqual(stable["supervisor"], "2027.01.0")
        self.assertEqual(stable["images"], self.files["beta"]["images"])
        self.accept(written)

    def test_daily_update_keeps_our_own_supervisor(self):
        self.own_supervisor()
        output, written = self.run_main(upstream="2027.01.1")
        self.assertNotIn(generate.CONFIG, written)
        self.assertEqual(written["stable.json"], self.files["stable"])
        self.assertEqual(written["beta.json"]["supervisor"], "2027.01.1")
        self.assertIn("our own 2027.01.0.1, Home Assistant offers 2027.01.1", output)
        self.accept(written)

    def test_news_about_our_own_supervisor(self):
        self.assertEqual(self.run_main("--news")[0], "")
        self.own_supervisor()
        self.assertEqual(self.run_main("--news", upstream="2027.01.0")[0], "")
        news, written = self.run_main("--news", upstream="2027.01.1")
        self.assertEqual(written, {})
        self.assertTrue(news.startswith("Home Assistant has Supervisor 2027.01.1, "), news)
        self.assertIn("- stable: ours 2027.01.0.1, official 2027.01.1\n", news)

    def test_supervisor_that_devices_ignore_is_refused(self):
        for have, version, upstream in (
            ("2027.01.0.2", "2027.01.0.1", "2027.01.0"),  # lower
            ("2027.01.0.1", "none", "2027.01.0"),  # the official one it is based on
            ("2026.12.5.dev160101", "none", "2026.12.4"),
        ):
            with self.subTest(have=have, version=version):
                self.setUp()
                self.own_supervisor(have)
                answer, written = self.run_main(
                    *self.FORM, f"--version={version}", upstream=upstream
                )
                self.assertIn(f"have Supervisor {have} and would ignore", answer)
                self.assertEqual(written, {})

    def test_withdraw_our_own_supervisor(self):
        for version, want in (("2027.01.0.2", "2027.01.0.2"), ("none", "2027.01.0")):
            with self.subTest(version):
                self.setUp()
                self.own_supervisor()
                _, written = self.run_main(*self.FORM, f"--version={version}", "--withdraw")
                self.assertEqual(written["stable.json"]["supervisor"], want)
                self.assertEqual(
                    written[generate.CONFIG]["withdrawn"]["supervisor"], ["2027.01.0.1"]
                )
                self.accept(written)

    def test_withdrawal_says_what_to_do_by_hand(self):
        self.config["channels"]["stable"]["os"] = "19.1"
        self.build()
        withdraw = ("--channel=stable", "--withdraw")
        for version, text in (("19.0", "for up to a day"), ("none", "until there is a higher")):
            output, _ = self.run_main(*withdraw, "--part=os", f"--version={version}")
            self.assertIn("open release 19.1 in `power-pilot-operating-system`", output)
            self.assertIn(text, output)
        output, _ = self.run_main(*withdraw, "--part=core", "--version=2026.12.2")
        self.assertNotIn("**", output)
        output, _ = self.run_main(*withdraw, "--part=supervisor", "--version=2026.12.5.dev1700")
        self.assertNotIn("**", output)

        self.own_supervisor()
        output, _ = self.run_main(*withdraw, "--part=supervisor", "--version=none")
        title = re.search(r"under \*\*(.+)\*\*", output)[1]
        readme = Path(__file__).resolve().parent.parent / "README.md"
        self.assertIn(f"\n## {title}\n", readme.read_text(encoding="utf-8"))

    def test_our_own_supervisor_instead_of_a_bad_official_one(self):
        for name in self.files:
            self.files[name] = generate.build(
                name, self.config, {**UPSTREAM, "supervisor": "2027.01.1"}
            )
        self.world = World(self.config, self.files)
        _, written = self.run_main(*self.FORM, "--version=2027.01.0.1", "--withdraw")
        self.assertEqual(written["beta.json"]["images"]["supervisor"], generate.SUPERVISOR_IMAGE)
        self.accept(written)

    def test_release_of_core_leaves_our_own_supervisor_alone(self):
        self.own_supervisor()
        _, written = self.run_main("--channel=stable", "--part=core", "--version=2026.12.4")
        self.assertEqual(written["stable.json"]["supervisor"], "2027.01.0.1")
        self.accept(written)

    def test_official_number_is_not_the_way_back(self):
        self.own_supervisor()
        with self.assertRaisesRegex(ValueError, "Say none"):
            self.release("stable", "supervisor", "2027.01.1")

    def test_differences_are_readable(self):
        self.assertEqual(
            generate.differences(
                {"a": "1", "b": {"c": "1", "d": "1", "e": "2"}},
                {"b": {"c": "3", "d": "3", "e": "2"}, "f": {}, "g": {"h": "1"}},
            ),
            ["- a: 1 -> none", "- b: 1 -> 3 (c, d)", "- g: none -> 1 (h)"],
        )


class TestFiles(Channels):
    """validate.py, what shows in the files themselves"""

    def test_everything_in_order(self):
        self.assertEqual(self.check(), [])
        # 2 machines x (2 Core versions + first-boot page), all signed by us
        self.assertEqual(len(self.world.verified), 6)

    def test_mistakes_in_the_file(self):
        def core(version):
            def change(config, file):
                config["channels"]["stable"]["core"] = version
                file["homeassistant"] = dict.fromkeys(file["homeassistant"], version)

            return change

        cases = {
            "'observer' is missing": lambda _, file: file.pop("observer"),
            "'homeassistant' is missing": lambda _, file: file.pop("homeassistant"),
            "image 'dns' is missing": lambda _, file: file["images"].pop("dns"),
            "'surprise' is new": lambda _, file: file.update(surprise=1),
            "channel is 'beta'": lambda _, file: file.update(channel="beta"),
            "'homeassistant' isn't what": lambda _, file: file["homeassistant"].pop("green"),
            "'hassos' isn't what": lambda _, file: file.update(hassos={"green": "19.0"}),
            "'hassos-upgrade' isn't what": lambda _, file: file.update(
                {"hassos-upgrade": {"19": "19.1"}}
            ),
            "'ota' isn't what": lambda _, file: file.update(ota="https://example.com/{version}"),
            "image 'core' must be": lambda _, file: file["images"].update(
                core="ghcr.io/powerlabs-be/{machine}-other"
            ),
            "image 'dns' comes from a place": lambda _, file: file["images"].update(
                dns="ghcr.io/home-assistant.evil/{arch}-hassio-dns"
            ),
            "image 'cli' can only contain {arch}": lambda _, file: file["images"].update(
                cli="ghcr.io/home-assistant/{machine}-hassio-cli"
            ),
            "image 'audio' can only contain {arch}": lambda _, file: file["images"].update(
                audio="ghcr.io/home-assistant/{arch}-$(reboot)"
            ),
            "supervisor 2026.12.4 is too old": lambda _, file: file.update(supervisor="2026.12.4"),
            "dns version 'latest'": lambda _, file: file.update(dns="latest"),
            "dns version '2026.10.0;id'": lambda _, file: file.update(dns="2026.10.0;id"),
            "dns version 'None'": lambda _, file: file.update(dns=None),
            "core version '2026.12.3-pp1'": core("2026.12.3-pp1"),
            "core version '2026.12.3+pp1'": core("2026.12.3+pp1"),
            "core 19.0.rc1: the Supervisor would stop": core("19.0.rc1"),
        }
        for text, change in cases.items():
            with self.subTest(text):
                self.setUp()
                change(self.config, self.files["stable"])
                self.assertProblem(text)

    def test_floor_holds_when_the_config_is_wrong(self):
        self.config["supervisor_at_least"] = "2026.12.4"
        self.build()
        self.assertProblem(*["supervisor 2026.12.4 is too old"] * 3)

    def test_mistakes_in_the_config(self):
        self.config["machines"]["green"] = "arm"
        self.config["boards"]["yellow"] = "yellow"
        self.config["channels"]["dev"]["hold"] = {"core": "1"}
        self.config["channels"]["beta"]["supervisor"] = "2027.01.0"
        problems = validate.check_config(self.config)
        self.assertEqual(len(problems), 4, problems)

    def test_withdrawn_is_what_the_migration_script_expects(self):
        for withdrawn, good in (
            ({"core": [], "os": []}, True),
            ({"core": ["2026.12.4", "2026.12.4.1"], "os": ["19.0.rc1"], "dns": []}, True),
            ({"core": []}, False),
            ({"os": []}, False),
            ({"core": "2026.12.4", "os": []}, False),
            ({"core": ["2026.12.4 "], "os": []}, False),
            ({"core": [], "os": [], "homeassistant": ["2026.12.4"]}, False),
        ):
            with self.subTest(withdrawn):
                self.config["withdrawn"] = withdrawn
                self.assertEqual(not validate.check_config(self.config), good)

    def test_supervisor_is_the_one_we_ask_for(self):
        ours, official = generate.SUPERVISOR_IMAGE, UPSTREAM["images"]["supervisor"]
        for own, image, version, text in (
            (None, ours, "2027.01.0", "asks for the official one"),
            ("2027.01.0.1", official, "2027.01.0.1", "'supervisor' isn't what"),
            ("2027.01.0.1", ours, "2027.01.0", "'supervisor' isn't what"),
        ):
            with self.subTest(own=own, image=image, version=version):
                self.setUp()
                self.config["channels"]["stable"]["supervisor"] = own
                self.files["stable"]["images"]["supervisor"] = image
                self.files["stable"]["supervisor"] = version
                self.assertProblem(text)

    def test_withdrawn_version_is_refused(self):
        self.config["withdrawn"] |= {"core": ["2027.1.0b1"], "dns": ["2026.10.0"]}
        self.assertProblem(
            "stable.json: dns 2026.10.0 is withdrawn",
            "beta.json: dns 2026.10.0 is withdrawn",
            "dev.json: dns 2026.10.0 is withdrawn",
            "dev.json: core 2027.1.0b1 is withdrawn",
        )

    def test_extra_plugin_of_upstream_is_checked_like_the_others(self):
        self.files["beta"]["images"]["matter"] = "ghcr.io/home-assistant/{arch}-matter"
        self.assertProblem("beta.json: 'matter' is missing")
        self.files["beta"]["matter"] = "2027.01.0"
        self.assertProblem("amd64-matter:2027.01.0 isn't", "aarch64-matter:2027.01.0 isn't")


class TestPublished(Channels):
    """validate.py, compared with what devices see now"""

    def test_going_back_is_refused(self):
        self.world.published["stable"]["homeassistant"]["green"] = "2026.12.3.1"
        self.world.published["beta"]["audio"] = "2026.11.0"
        self.assertProblem(
            "core would go back from 2026.12.3.1 to 2026.12.3, only allowed when "
            "2026.12.3.1 is listed under withdrawn (green)",
            "audio would go back from 2026.11.0 to 2026.10.0",
        )

    def test_another_supervisor_image_needs_a_new_number(self):
        published = self.world.published["stable"]
        published["images"]["supervisor"] = generate.SUPERVISOR_IMAGE
        self.assertProblem("supervisor 2026.12.5.dev1601 has another image")
        self.config["withdrawn"]["supervisor"] = ["2026.12.4"]
        published["supervisor"] = "2026.12.4"
        self.assertEqual(self.check(), [])

    def test_going_back_is_allowed_when_withdrawn(self):
        self.world.published["stable"]["homeassistant"]["green"] = "2026.12.3.1"
        self.config["withdrawn"]["core"] = ["2026.12.3.1"]
        self.assertEqual(self.check(), [])

    def test_disappearing_devices_are_refused_unless_dropped(self):
        self.world.published["stable"]["homeassistant"]["yellow"] = "2026.12.3"
        self.world.published["stable"]["hassos"]["yellow"] = "19.0"
        self.assertProblem(
            "core 2026.12.3 would disappear, those devices get no more updates (yellow)",
            "os 19.0 would disappear, those devices get no more updates (yellow)",
        )
        self.config["dropped"] = ["yellow"]
        self.assertEqual(self.check(), [])

    def test_withdrawn_os_may_disappear(self):
        self.world.published["stable"]["hassos"] = {"green": "19.0", "generic-x86-64": "19.0"}
        self.config["withdrawn"]["os"] = ["19.0"]
        self.assertEqual(self.check(), [])

    def test_file_of_the_old_fork(self):
        old = self.world.published["dev"]
        old["power-pilot-core"] = {"green": "2026.5.0.dev202604232255", "tinker": "2025.11.3"}
        del old["homeassistant"], old["hassos"]
        old["ppos"] = {"green": "17.2.dev20260316"}
        self.assertEqual(self.check(), [])

    def test_unreachable_file_is_a_problem(self):
        del self.world.published["beta"]
        with self.assertRaisesRegex(validate.Problem, "answers 404"):
            self.check()


class TestRegistry(Channels):
    """validate.py, images and OS updates"""

    GREEN = "ghcr.io/powerlabs-be/green-power-pilot-core"

    def test_wrong_images(self):
        cases = (
            ("isn't published (404)", None, None),
            ("label io.hass.version=2026.12.3.1", "io.hass.version", "2026.12.3.1"),
            ("label io.hass.type=landingpage", "io.hass.type", "landingpage"),
            ("label io.hass.machine=yellow", "io.hass.machine", "yellow"),
            ("is built for amd64 instead of aarch64", "architecture", "amd64"),
        )
        for text, key, value in cases:
            with self.subTest(text):
                self.setUp()
                if key:
                    self.world.images[self.GREEN, "2026.12.3"][key] = value
                else:
                    del self.world.images[self.GREEN, "2026.12.3"]
                self.assertProblem(f"{self.GREEN}:2026.12.3 ")
                self.assertProblem(text)

    def test_missing_first_boot_page(self):
        del self.world.images[self.GREEN, "landingpage"]
        self.assertProblem(f"{self.GREEN}:landingpage isn't published")

    def test_missing_plugin(self):
        del self.world.images["ghcr.io/home-assistant/aarch64-hassio-observer", "2026.08.0"]
        self.assertProblem("aarch64-hassio-observer:2026.08.0 isn't published")

    def test_bad_signature(self):
        def refuse(name, digest):
            raise validate.Problem("has no valid signature")

        self.world.verify = refuse
        self.assertProblem(*["has no valid signature"] * 6)

    def test_missing_cosign_is_a_problem(self):
        with patch.object(validate.subprocess, "run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(validate.Problem, "cosign isn't installed"):
                validate.verify_signature("ghcr.io/powerlabs-be/x", "sha256:1")

    def test_wrong_label_on_our_own_supervisor(self):
        self.config["channels"]["stable"]["supervisor"] = "2026.12.5.1"
        self.build()
        name = "ghcr.io/powerlabs-be/aarch64-power-pilot-supervisor"
        self.world.images[name, "2026.12.5.1"]["io.hass.arch"] = "amd64"
        self.assertProblem(f"{name}:2026.12.5.1 has label io.hass.arch=amd64")

    def test_supervisor_has_its_own_signer(self):
        signer = validate.signer("ghcr.io/powerlabs-be/amd64-power-pilot-supervisor")
        base = "https://github.com/PowerLabs-be/power-pilot-{}/.github/workflows/build.yml@refs/"
        self.assertRegex(base.format("supervisor") + "heads/power-pilot", signer)
        self.assertNotRegex(base.format("core") + "heads/power-pilot", signer)

    def test_signer(self):
        signer = validate.signer("ghcr.io/powerlabs-be/green-power-pilot-core")
        base = "https://github.com/PowerLabs-be/power-pilot-core/.github/workflows/"
        for identity, good in (
            (f"{base}build.yml@refs/heads/power-pilot", True),
            (f"{base}build.yml@refs/tags/pp-2026.12.4", True),
            (f"{base}build.yml@refs/heads/dev", False),
            (f"{base}build.yml@refs/heads/power-pilot-x", False),
            (f"{base}build.yml@refs/pull/1/merge", False),
            (f"{base.replace('-be/', '-bee/')}build.yml@refs/tags/1", False),
            (f"{base.replace('-core/', '-core-x/')}build.yml@refs/tags/1", False),
            (f"https://evil.example/{base}build.yml@refs/tags/1", False),
        ):
            with self.subTest(identity):
                self.assertEqual(bool(validate.re.search(signer, identity)), good)

    def test_too_few_images(self):
        with patch.object(validate, "list_images", return_value=[]):
            self.assertProblem("Only 0 images were checked, expected at least 16")

    def test_os_updates(self):
        self.config["channels"]["stable"]["os"] = "19.1"
        self.config["os_upgrade_stops"] = {"19": "19.0"}
        self.build()
        self.assertEqual(self.check(), [])
        url = (
            "https://github.com/PowerLabs-be/power-pilot-operating-system/releases/"
            "download/{0}/haos_green-{0}.raucb"
        )
        self.assertEqual(len(self.world.bundles), 4)
        self.world.bundles[url.format("19.0")] = 1000
        del self.world.bundles[url.format("19.1")]
        self.assertProblem("19.1.raucb can't be downloaded (404)", "19.0.raucb is far too small")


class TestRuleset(unittest.TestCase):
    """The settings of GitHub, which are imported by hand"""

    def test_old_green_checks_are_not_enough(self):
        """Else a release that is still open can bring back what was withdrawn since."""
        ruleset = generate.read(generate.ROOT / ".github/ruleset.json")
        rules = {rule["type"]: rule.get("parameters") for rule in ruleset["rules"]}
        self.assertIs(rules["required_status_checks"]["strict_required_status_checks_policy"], True)


if __name__ == "__main__":
    unittest.main()
