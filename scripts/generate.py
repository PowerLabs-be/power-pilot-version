"""Write stable.json, beta.json and dev.json.

Core, OS, machines and boards come from power-pilot.json, the rest comes from
Home Assistant's own channel files.

  Take over what is new at Home Assistant:
    generate.py
  Release a version of our own:
    generate.py --channel stable --part core --version 2026.12.4
  Take back the version that is on a channel now, and offer another one:
    generate.py --channel stable --part core --version 2026.12.3 --withdraw
  Give devices our own Supervisor, and later the official one again:
    generate.py --channel stable --part supervisor --version 2026.12.5.1
    generate.py --channel stable --part supervisor --version none
  Tell when Home Assistant has a newer Supervisor than our own:
    generate.py --news
"""

import argparse
import json
from pathlib import Path
import re
import sys
import urllib.request

from awesomeversion import AwesomeVersion

ROOT = Path(__file__).resolve().parent.parent
CONFIG = "power-pilot.json"
CHANNELS = ("stable", "beta", "dev")
OUR_PARTS = ("core", "os")
UPSTREAM_PARTS = ("supervisor", "cli", "dns", "audio", "multicast", "observer")
# The source of version.home-assistant.io, which refuses Python's web client.
UPSTREAM_URL = "https://raw.githubusercontent.com/home-assistant/version/master/{channel}.json"
CORE_IMAGE = "ghcr.io/powerlabs-be/{machine}-power-pilot-core"
# Only when we need a fix that Home Assistant did not release yet. Made by
# power-pilot-supervisor, which adds a number to the official version it is based on.
SUPERVISOR_IMAGE = "ghcr.io/powerlabs-be/{arch}-power-pilot-supervisor"
OWN_SUPERVISOR = re.compile(r"[0-9]+(\.[0-9]+){2}\.([0-9]{1,2}|dev[0-9]{6})")
OTA_URL = (
    "https://github.com/PowerLabs-be/power-pilot-operating-system/releases/download/"
    "{version}/{os_name}_{board}-{version}.raucb"
)


def read(path):
    """Read a JSON file."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, data):
    """Write a JSON file."""
    Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def fetch_upstream(channel):
    """Return Home Assistant's own channel file."""
    url = UPSTREAM_URL.format(channel=channel)
    with urllib.request.urlopen(url, timeout=30) as response:
        data = json.load(response)
    if data.get("channel") != channel:
        raise ValueError(f"{url} is not a {channel} file")
    return data


def take_supervisor(base, upstream):
    """Return base with the Supervisor of Home Assistant."""
    images = {**base["images"], "supervisor": upstream["images"]["supervisor"]}
    return {**base, "supervisor": upstream["supervisor"], "images": images}


def newest(*versions):
    """Return the highest version, the way a device compares them."""
    return str(max(map(AwesomeVersion, versions)))


def build(channel, config, base):
    """Return the channel file: base with our own parts on top.

    Keys that Home Assistant adds later come along. validate.py stops when it
    doesn't know how to check them.
    """
    ours = config["channels"][channel]
    data = {**base, "channel": channel}
    data["supervisor"] = newest(data["supervisor"], config["supervisor_at_least"])
    # After the minimum, because that one can be withdrawn too
    for part, version in ours["hold"].items():
        bad = data[part] in config["withdrawn"].get(part, [])
        data[part] = version if bad else newest(data[part], version)
    data["homeassistant"] = dict.fromkeys(["default", *config["machines"]], ours["core"])
    data["hassos"] = dict.fromkeys(config["boards"], ours["os"]) if ours["os"] else {}
    data["hassos-upgrade"] = config["os_upgrade_stops"]
    data["ota"] = OTA_URL
    data["images"] = {**base["images"], "core": CORE_IMAGE}
    if ours["supervisor"]:
        data["supervisor"] = ours["supervisor"]
        data["images"]["supervisor"] = SUPERVISOR_IMAGE
    return data


def release(config, files, channel, part, version, withdraw=False):
    """Put a version in the config and return the channels that change.

    With withdraw, the version that is on the channel now is marked as bad and
    replaced on every channel that has it.
    """

    def current(name):
        return config["channels"][name][part] if part in OUR_PARTS else files[name][part]

    # With our own Supervisor on, no version means: the official one again
    have_own = part == "supervisor" and config["channels"][channel][part]
    want_own = part == "supervisor" and version and OWN_SUPERVISOR.fullmatch(version)
    if have_own and version and not want_own:
        raise ValueError("Say none to go back to the official Supervisor, not its version")
    ours_changes = part in OUR_PARTS or have_own or want_own
    if not ours_changes and not (withdraw and version):
        raise ValueError(
            f"{part} follows Home Assistant by itself. You can only withdraw a "
            "version, and then you have to say which version to offer instead"
        )
    old = current(channel)
    if version == old:
        raise ValueError(f"{channel} already has {part} {version or 'none'}")
    if withdraw and not old:
        raise ValueError(f"{channel} has no {part} version to withdraw")

    changed = [channel]
    if withdraw:
        config["withdrawn"].setdefault(part, []).append(old)
        changed = [name for name in config["channels"] if current(name) == old]
    for name in changed:
        ours = config["channels"][name]
        (ours if ours_changes else ours["hold"])[part] = version
    if withdraw and not ours_changes:
        # Home Assistant can bring the bad version to the other channels later
        for name in set(config["channels"]) - set(changed):
            ours = config["channels"][name]
            own = part == "supervisor" and ours["supervisor"]
            ours["hold"][part] = version if own else current(name)
    if withdraw and part == "os" and old in config["os_upgrade_stops"].values():
        # Every channel file has the stops
        changed = list(config["channels"])
        for major, stop in list(config["os_upgrade_stops"].items()):
            if stop == old and version and version.partition(".")[0] == major:
                config["os_upgrade_stops"][major] = version
            elif stop == old:
                del config["os_upgrade_stops"][major]
    return changed


def after_withdrawal(part, bad, version):
    """Return what the owner has to do by hand after a withdrawal, or nothing."""
    if part == "os":
        until = "for up to a day" if version else "until there is a higher version here"
        return (
            f"**After merging, also do this:** open release {bad} in "
            "`power-pilot-operating-system`, click the pencil, delete the files that end in "
            "`.raucb`, and click **Update release**. Without those files nobody can install it. "
            f"Devices that read about {bad} already keep offering it {until}.\n"
        )
    if part == "supervisor" and OWN_SUPERVISOR.fullmatch(bad):
        return (
            f"**Do devices not start with {bad}?** Then merging is not enough. The README says "
            "what else to do, under **When our own Supervisor does not start**.\n"
        )
    return ""


def check_supervisor_goes_up(channel, old, new):
    """Raise when devices would not take this Supervisor.

    They only look at the number. Another image with the same number is ignored too.
    """
    if AwesomeVersion(new["supervisor"]) <= AwesomeVersion(old["supervisor"]):
        raise ValueError(
            f"Devices on {channel} have Supervisor {old['supervisor']} and would ignore "
            f"{new['supervisor']}, because its number isn't higher"
        )


def supervisor_news(config, upstream):
    """Return title and text of an issue when our own Supervisor is behind, or nothing."""
    behind = {
        channel: (ours["supervisor"], upstream[ours["follow"]]["supervisor"])
        for channel, ours in config["channels"].items()
        if ours["supervisor"]
        and AwesomeVersion(ours["supervisor"])
        < AwesomeVersion(upstream[ours["follow"]]["supervisor"])
    }
    if not behind:
        return ""
    newest = str(max(AwesomeVersion(official) for _, official in behind.values()))
    lines = [f"- {name}: ours {own}, official {new}" for name, (own, new) in behind.items()]
    return "\n".join(
        [
            f"Home Assistant has Supervisor {newest}, devices still get our own one",
            *lines,
            "",
            "Nothing changed by itself, because our fix may not be in the official one yet. "
            "But devices now miss all other improvements, also for security.",
            "",
            "Is our fix in it? In `power-pilot-supervisor`, run **Actions > Upstream**. It "
            f"opens an issue with the answer. Or run `./fixes.sh check {newest}` there.",
            "",
            "- **Yes:** go back. Here, run **Actions > Release or update** with part "
            "`supervisor` and version `none`. First on beta, a day later on stable.",
            "- **No:** make a new version of our own, based on the new official one. The "
            "README of `power-pilot-supervisor` says how. Then release it here.",
        ]
    )


def differences(old, new):
    """Return a readable list of what changed between two files."""
    lines = []
    for key in dict.fromkeys([*old, *new]):
        before, after = old.get(key), new.get(key)
        if isinstance(before or after, dict):
            groups = {}
            for name in dict.fromkeys([*(before or {}), *(after or {})]):
                pair = (before or {}).get(name), (after or {}).get(name)
                groups.setdefault(pair, []).append(name)
            changes = [(*pair, f" ({', '.join(names)})") for pair, names in groups.items()]
        else:
            changes = [(before, after, "")]
        lines += [
            f"- {key}: {before or 'none'} -> {after or 'none'}{names}"
            for before, after, names in changes
            if before != after
        ]
    return lines


def main():
    """Run the generator."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--channel", choices=CHANNELS)
    parser.add_argument("--part", choices=OUR_PARTS + UPSTREAM_PARTS)
    parser.add_argument("--version", help="'none' for no OS, or for the official Supervisor")
    parser.add_argument("--withdraw", action="store_true")
    parser.add_argument("--news", action="store_true")
    args = parser.parse_args()

    config = read(ROOT / CONFIG)
    files = {channel: read(ROOT / f"{channel}.json") for channel in CHANNELS}
    follow = {channel: config["channels"][channel]["follow"] for channel in CHANNELS}
    if args.news:
        news = supervisor_news(config, {name: fetch_upstream(name) for name in follow.values()})
        if news:
            print(news)
        return 0
    if args.version:
        if not args.channel or not args.part:
            return "Say which channel and which part this version is for"
        optional = args.part in ("os", "supervisor")
        version = None if optional and args.version == "none" else args.version
        try:
            changed = release(config, files, args.channel, args.part, version, args.withdraw)
        except ValueError as err:
            return str(err)
        # Touch nothing else: a release or a step back must not bring along
        # whatever Home Assistant published this morning.
        bases = {channel: files[channel] for channel in changed}
        if args.part == "supervisor" and not version:
            bases = {
                channel: take_supervisor(base, fetch_upstream(follow[channel]))
                for channel, base in bases.items()
            }
    elif args.withdraw:
        return "Say which version to offer instead of the bad one"
    else:
        upstream = {name: fetch_upstream(name) for name in set(follow.values())}
        bases = {channel: upstream[follow[channel]] for channel in CHANNELS}

    built = {channel: build(channel, config, base) for channel, base in bases.items()}
    if args.version and args.part == "supervisor" and not args.withdraw:
        try:
            for channel, new in built.items():
                check_supervisor_goes_up(channel, files[channel], new)
        except ValueError as err:
            return str(err)

    if args.version:
        write(ROOT / CONFIG, config)
        if args.withdraw:
            print(after_withdrawal(args.part, config["withdrawn"][args.part][-1], version))
    for channel, new in built.items():
        write(ROOT / f"{channel}.json", new)
        print(f"### {channel}")
        print("\n".join(differences(files[channel], new)) or "No change")
        if not args.version:
            ours, official = config["channels"][channel], bases[channel]
            print(
                f"\nCore: we offer {ours['core']}, "
                f"Home Assistant offers {official['homeassistant']['default']}"
            )
            if ours["supervisor"]:
                print(
                    f"\nSupervisor: we offer our own {ours['supervisor']}, "
                    f"Home Assistant offers {official['supervisor']}"
                )
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
