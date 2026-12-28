"""Write stable.json, beta.json and dev.json.

Core, OS, machines and boards come from power-pilot.json, the rest comes from
Home Assistant's own channel files.

  Take over what is new at Home Assistant:
    generate.py
  Release a version of our own:
    generate.py --channel stable --part core --version 2026.12.4
  Take back the version that is on a channel now, and offer another one:
    generate.py --channel stable --part core --version 2026.12.3 --withdraw
"""

import argparse
import json
from pathlib import Path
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


def build(channel, config, base):
    """Return the channel file: base with our own parts on top.

    Keys that Home Assistant adds later come along. validate.py stops when it
    doesn't know how to check them.
    """
    ours = config["channels"][channel]
    data = {**base, "channel": channel}
    for part, version in ours["hold"].items():
        if data[part] in config["withdrawn"].get(part, []):
            data[part] = version
    data["supervisor"] = str(
        max(
            AwesomeVersion(data["supervisor"]),
            AwesomeVersion(config["supervisor_at_least"]),
        )
    )
    data["homeassistant"] = dict.fromkeys(["default", *config["machines"]], ours["core"])
    data["hassos"] = dict.fromkeys(config["boards"], ours["os"]) if ours["os"] else {}
    data["hassos-upgrade"] = config["os_upgrade_stops"]
    data["ota"] = OTA_URL
    data["images"] = {**base["images"], "core": CORE_IMAGE}
    return data


def release(config, files, channel, part, version, withdraw=False):
    """Put a version in the config and return the channels that change.

    With withdraw, the version that is on the channel now is marked as bad and
    replaced on every channel that has it.
    """

    def current(name):
        return config["channels"][name][part] if part in OUR_PARTS else files[name][part]

    if part not in OUR_PARTS and not (withdraw and version):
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
        (ours if part in OUR_PARTS else ours["hold"])[part] = version
    return changed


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
    parser.add_argument("--version", help="'none' to offer no OS")
    parser.add_argument("--withdraw", action="store_true")
    args = parser.parse_args()

    config = read(ROOT / CONFIG)
    files = {channel: read(ROOT / f"{channel}.json") for channel in CHANNELS}
    if args.version:
        if not args.channel or not args.part:
            return "Say which channel and which part this version is for"
        version = None if (args.part, args.version) == ("os", "none") else args.version
        try:
            changed = release(config, files, args.channel, args.part, version, args.withdraw)
        except ValueError as err:
            return str(err)
        write(ROOT / CONFIG, config)
        # Touch nothing else: a release or a step back must not bring along
        # whatever Home Assistant published this morning.
        bases = {channel: files[channel] for channel in changed}
    elif args.withdraw:
        return "Say which version to offer instead of the bad one"
    else:
        follow = {channel: config["channels"][channel]["follow"] for channel in CHANNELS}
        upstream = {name: fetch_upstream(name) for name in set(follow.values())}
        bases = {channel: upstream[follow[channel]] for channel in CHANNELS}

    for channel, base in bases.items():
        new = build(channel, config, base)
        write(ROOT / f"{channel}.json", new)
        print(f"### {channel}")
        print("\n".join(differences(files[channel], new)) or "No change")
        if not args.version:
            print(
                f"\nCore: we offer {config['channels'][channel]['core']}, "
                f"Home Assistant offers {base['homeassistant']['default']}"
            )
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
