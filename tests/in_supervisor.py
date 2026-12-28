"""Let the real Supervisor read our channel files.

Runs inside the official Supervisor image without a network, started by
tests/with_supervisor.sh. For every channel, machine and board the Supervisor's
own code fetches the file through SUPERVISOR_VERSION_URL, parses it, stores it
and tells which images and versions it would install.
"""

import asyncio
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

sys.path.insert(0, "/usr/src/supervisor")

from awesomeversion import AwesomeVersion  # noqa: E402
from supervisor.bootstrap import initialize_coresys  # noqa: E402
from supervisor.const import SUPERVISOR_VERSION  # noqa: E402
from supervisor.resolution.evaluations.home_assistant_core_version import (  # noqa: E402
    EvaluateHomeAssistantCoreVersion,
)
from supervisor.resolution.evaluations.os_version import EvaluateOSVersion  # noqa: E402

REPO = Path("/repo")
DATA = Path("/data")
UPDATER = DATA / "updater.json"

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


async def check(channel, machine, arch, board, expected):
    """Compare what the Supervisor understood with what the file says."""

    def same(what, got, want):
        assert str(got) == str(want), f"{what}: Supervisor has {got}, expected {want}"

    for stored in ({}, MIGRATED):
        coresys = await start(channel, machine, arch, board, "19.0.rc1", stored)
        try:
            # The fetch may run once per 30 seconds; this is many devices in one.
            with patch("supervisor.jobs.decorator.Job.last_call", return_value=datetime.min):
                task = await coresys.updater.fetch_data()
            await task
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
                SUPERVISOR_VERSION != expected["supervisor"],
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
            elif not stored:
                assert not coresys.os.need_update, "An OS update is offered"

            # The stored copy has to survive a restart of the Supervisor.
            before = dict(coresys.updater._data)
            await coresys.updater.read_data()
            same("stored data", coresys.updater._data, before)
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
    print(f"Supervisor {SUPERVISOR_VERSION} reads all channels")


def main():
    """Serve the files like GitHub does and start the check."""
    logging.disable(logging.ERROR if "-v" not in sys.argv else logging.NOTSET)

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=REPO))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["SUPERVISOR_VERSION_URL"] = f"http://127.0.0.1:{server.server_port}/{{channel}}.json"
    os.environ.setdefault("SUPERVISOR_SHARE", "/mnt/data/supervisor")
    os.environ.setdefault("SUPERVISOR_NAME", "hassio_supervisor")
    asyncio.run(run())


main()
