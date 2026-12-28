"""Let the real Supervisor read our channel files.

Runs inside the image of the Supervisor without a network, started by
tests/with_supervisor.sh. For every channel, machine and board the Supervisor's
own code fetches the file through SUPERVISOR_VERSION_URL, parses it, stores it
and tells which images and versions it would install. Then it switches from the
official Supervisor to one of our own and back, and withdraws a bad OS version.
"""

import asyncio
import copy
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import shutil
import sys
import threading
from unittest.mock import AsyncMock, MagicMock, patch

sys.path[:0] = ["/usr/src/supervisor", "/repo/scripts"]

from awesomeversion import AwesomeVersion  # noqa: E402
import generate  # noqa: E402
from supervisor.bootstrap import initialize_coresys  # noqa: E402
from supervisor.const import SUPERVISOR_VERSION  # noqa: E402
from supervisor.exceptions import HassOSUpdateVersionNotFoundError  # noqa: E402
from supervisor.resolution.evaluations.home_assistant_core_version import (  # noqa: E402
    EvaluateHomeAssistantCoreVersion,
)
from supervisor.resolution.evaluations.os_version import EvaluateOSVersion  # noqa: E402

REPO = Path("/repo")
WWW = Path("/tmp/www")
DATA = Path("/data")
UPDATER = DATA / "updater.json"

OFFICIAL = "ghcr.io/home-assistant/{arch}-hassio-supervisor"

# What a device that comes from Home Assistant OS still has on its disk.
MIGRATED = {
    "homeassistant": "2026.12.1",
    "supervisor": "2026.12.4",
    "hassos_unrestricted": "18.5",
    "image": {
        "homeassistant": "ghcr.io/home-assistant/{machine}-homeassistant",
        "supervisor": "ghcr.io/home-assistant/{arch}-hassio-supervisor",
    },
}


async def start(channel, machine, arch, board, os_version, stored):
    """Return the Supervisor's objects for one kind of device."""
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir()
    UPDATER.write_text(json.dumps({"channel": channel, **stored}))
    os.environ["SUPERVISOR_MACHINE"] = machine
    docker = MagicMock()
    docker.system.info = AsyncMock(
        return_value={
            "ServerVersion": "29.0.0",
            "Driver": "overlay2",
            "LoggingDriver": "journald",
            "CgroupVersion": "2",
        }
    )
    with (
        patch("supervisor.docker.manager.aiodocker.Docker", return_value=docker),
        patch("supervisor.docker.manager.DockerNetwork") as network,
    ):
        network.return_value.post_init = AsyncMock()
        coresys = await initialize_coresys()
    await coresys.init_websession()
    # Things the Supervisor learns from Docker, the OS and the internet.
    coresys.supervisor.instance._meta = {"Config": {"Labels": {"io.hass.arch": arch}}}
    await coresys.arch.load()
    coresys.os._available = True
    coresys.os._board = board
    coresys.os._os_name = "haos"
    coresys.os._version = AwesomeVersion(os_version)
    coresys.supervisor.check_and_update_connectivity = AsyncMock()
    return coresys


async def fetch(coresys):
    """Download the version file. That may run once per 30 seconds, but not here."""
    with patch("supervisor.jobs.decorator.Job.last_call", return_value=datetime.min):
        task = await coresys.updater.fetch_data()
    await task


async def check(channel, machine, arch, board, expected):
    """Compare what the Supervisor understood with what the file says."""

    def same(what, got, want):
        assert str(got) == str(want), f"{what}: Supervisor has {got}, expected {want}"

    for stored in ({}, MIGRATED):
        coresys = await start(channel, machine, arch, board, "19.0.rc1", stored)
        try:
            await fetch(coresys)
            same("stored channel", coresys.updater.channel, channel)

            core_image = expected["images"]["core"].format(machine=machine)
            core = expected["homeassistant"][machine]
            same("Core version", coresys.homeassistant.latest_version, core)
            same("Core image", coresys.homeassistant.default_image, core_image)
            same("Core install image", coresys.homeassistant.install_image, core_image)
            coresys.homeassistant.version = AwesomeVersion("2026.12.1")
            assert coresys.homeassistant.need_update, "Core update isn't offered"
            coresys.homeassistant.version = AwesomeVersion(core)
            assert not coresys.homeassistant.need_update, "Core update offered twice"
            for evaluation in (EvaluateHomeAssistantCoreVersion, EvaluateOSVersion):
                blocked = await evaluation(coresys).evaluate()
                assert not blocked, f"{evaluation.__name__} would stop all updates"

            want = expected["images"]["supervisor"].format(arch=arch)
            same("Supervisor image", coresys.updater.image_supervisor, want)
            same("Supervisor", coresys.supervisor.latest_version, expected["supervisor"])
            same(
                "Supervisor update offered",
                coresys.supervisor.need_update,
                AwesomeVersion(SUPERVISOR_VERSION) < AwesomeVersion(expected["supervisor"]),
            )

            for plugin in coresys.plugins.all_plugins:
                want = expected["images"][plugin.slug].format(arch=arch)
                same(f"{plugin.slug} image", plugin.default_image, want)
                same(f"{plugin.slug} version", plugin.latest_version, expected[plugin.slug])

            if os_version := expected["hassos"].get(board):
                same("OS version", coresys.os.latest_version_unrestricted, os_version)
                first = coresys.os.latest_version  # may be a stop on the way
                assert first in (os_version, *expected["hassos-upgrade"].values())
                same(
                    "OS download",
                    coresys.os._get_download_url(first),
                    f"{expected['ota'].split('{')[0]}{first}/haos_{board}-{first}.raucb",
                )
            else:
                old = stored.get("hassos_unrestricted")
                same("OS version", coresys.os.latest_version_unrestricted, old)
                assert not coresys.os.need_update, "An OS update is offered"

            # The stored copy has to survive a restart of the Supervisor.
            before = dict(coresys.updater._data)
            await coresys.updater.read_data()
            same("stored data", coresys.updater._data, before)
        finally:
            await coresys.websession.close()


async def switch(config, runs, own, official):
    """Offer a Supervisor to a device that runs another one. Return if it is installed.

    With own, the generator offers our own Supervisor, else the official one.
    """
    board, machine = next(iter(config["boards"].items()))
    arch = config["machines"][machine]
    config = copy.deepcopy(config)
    config["channels"]["stable"] |= {"supervisor": own, "hold": {}}
    config["supervisor_at_least"] = official
    base = json.loads((REPO / "stable.json").read_text())
    base["supervisor"] = official
    base["images"]["supervisor"] = OFFICIAL
    offered = generate.build("stable", config, base)
    (WWW / "stable.json").write_text(json.dumps(offered))

    # The OS starts the tag "latest" of the official name, whatever is behind it.
    start_name = OFFICIAL.format(arch=arch)
    image = offered["images"]["supervisor"].format(arch=arch)
    images = {
        "sha256:old": {"Id": "sha256:old", "RepoTags": [f"{start_name}:latest"]},
        f"{image}:{offered['supervisor']}": {"Id": "sha256:new", "RepoTags": []},
    }
    with patch("supervisor.supervisor.SUPERVISOR_VERSION", runs):
        coresys = await start("stable", machine, arch, board, "19.0", {})
        supervisor = coresys.supervisor
        docker = coresys.docker.docker
        container = docker.containers.container.return_value
        container.show = AsyncMock(return_value={"ImageID": "sha256:old", "Image": "sha256:old"})
        docker.images.inspect = AsyncMock(side_effect=images.__getitem__)
        docker.images.tag = AsyncMock()
        coresys.core.stop = AsyncMock()
        supervisor.update_apparmor = AsyncMock()
        supervisor.instance.install = AsyncMock()
        try:
            await fetch(coresys)
            if not supervisor.need_update:
                return False
            await (await supervisor.update())
        finally:
            await coresys.websession.close()

    supervisor.instance.install.assert_awaited_once_with(offered["supervisor"], image=image)
    docker.images.tag.assert_any_await("sha256:new", start_name, tag="latest")
    coresys.core.stop.assert_called_once()
    return True


async def check_switches(config):
    """Check that devices follow us to our own Supervisor and back to the official one."""
    for text, runs, own, official, expected in (
        ("official -> our own", "2027.01.0", "2027.01.0.1", "2027.01.0", True),
        ("our own -> our next", "2027.01.0.1", "2027.01.0.2", "2027.01.0", True),
        ("our own -> next official", "2027.01.0.2", None, "2027.01.1", True),
        ("development -> our own", "2026.12.5.dev1601", "2026.12.5.dev160101", "2026.12.4", True),
        ("our own -> its release", "2026.12.5.dev160101", None, "2026.12.5", True),
        # validate.py and generate.py refuse these, because devices do this:
        ("same number, other image", "2027.01.0.1", "2027.01.0.1", "2027.01.0", False),
        ("our own -> same official", "2027.01.0.1", None, "2027.01.0", False),
    ):
        got = await switch(config, runs, own, official)
        assert got == expected, f"{text}: installed is {got}, expected {expected}"
        print(f"ok  {text}: {'installed' if got else 'ignored'}")


async def check_withdrawn_os(config):
    """Check what a device does that read about an OS version before it is withdrawn.

    The README and generate.py tell the owner what to do because of this.
    """
    board, machine = next(iter(config["boards"].items()))
    config = copy.deepcopy(config) | {"os_upgrade_stops": {}}
    base = json.loads((REPO / "stable.json").read_text())
    coresys = await start("stable", machine, config["machines"][machine], board, "19.0", {})
    try:
        for text, version, offered in (
            ("bad OS is offered", "19.1", "19.1"),
            ("no OS instead of the bad one", None, "19.1"),  # it keeps what it knows
            ("the last good OS instead", "19.0", None),
            ("a repaired OS", "19.1.1", "19.1.1"),
        ):
            config["channels"]["stable"]["os"] = version
            data = generate.build("stable", config, base)
            # Our own server has no updates, like GitHub after somebody deleted the files
            data["ota"] = os.environ["SUPERVISOR_VERSION_URL"].replace(
                "{channel}.json", "{version}/{os_name}_{board}-{version}.raucb"
            )
            (WWW / "stable.json").write_text(json.dumps(data))
            await fetch(coresys)
            got = str(coresys.os.latest_version) if coresys.os.need_update else None
            assert got == offered, f"{text}: device offers {got}, expected {offered}"
            if version is None:
                url = coresys.os._get_download_url(coresys.os.latest_version)
                try:
                    await coresys.os._download_raucb(url, DATA / "update", offered)
                except HassOSUpdateVersionNotFoundError:
                    got += ", but without its files that can't be installed"
                else:
                    raise AssertionError(f"{text}: installed anyway")
            print(f"ok  {text}: device offers {got}")
    finally:
        await coresys.websession.close()


async def run():
    """Check every channel for every kind of device."""
    config = json.loads((REPO / "power-pilot.json").read_text())
    for channel in config["channels"]:
        expected = json.loads((REPO / f"{channel}.json").read_text())
        for board, machine in config["boards"].items():
            try:
                arch = config["machines"][machine]
                await check(channel, machine, arch, board, expected)
            except Exception as err:
                raise SystemExit(
                    f"{channel}, {board} ({machine}): {type(err).__name__}: {err}"
                ) from err
            print(f"ok  {channel}  {board} ({machine})")
    await check_switches(config)
    await check_withdrawn_os(config)
    print(f"Supervisor {SUPERVISOR_VERSION} reads all channels")


def main():
    """Serve the files like GitHub does and start the check."""
    logging.disable(logging.ERROR if "-v" not in sys.argv else logging.NOTSET)

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    WWW.mkdir()
    for file in REPO.glob("*.json"):
        shutil.copy(file, WWW)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=WWW))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["SUPERVISOR_VERSION_URL"] = f"http://127.0.0.1:{server.server_port}/{{channel}}.json"
    os.environ.setdefault("SUPERVISOR_SHARE", "/mnt/data/supervisor")
    os.environ.setdefault("SUPERVISOR_NAME", "hassio_supervisor")
    asyncio.run(run())


main()
