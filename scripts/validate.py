"""Check the channel files before they reach a device.

Devices trust these files completely: they install what is listed, without
checking a signature. So everything a device can't check is checked here, and
anything that can't be checked counts as a problem.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys
from threading import Lock
import time
import urllib.error
import urllib.request

from awesomeversion import AwesomeVersion, AwesomeVersionStrategy

from generate import (
    CHANNELS,
    CONFIG,
    CORE_IMAGE,
    OTA_URL,
    OWN_SUPERVISOR,
    ROOT,
    SUPERVISOR_IMAGE,
    read,
)

OURS = "ghcr.io/powerlabs-be/"
ALLOWED = (OURS, "ghcr.io/home-assistant/")
# What the Supervisor needs. Images other than core have a version with the same name.
NEEDED_IMAGES = {"core", "supervisor", "cli", "dns", "audio", "multicast", "observer"}
OTHER_KEYS = {"channel", "homeassistant", "hassos", "hassos-upgrade", "ota", "images"}
ARCHITECTURES = {"amd64": "amd64", "aarch64": "arm64"}  # Home Assistant: registry
# First Supervisor that reads our address. Older ones go back to Home Assistant's
# channel and replace our Core by theirs.
SUPERVISOR_FLOOR = AwesomeVersion("2026.12.5.dev1601")
# A plain number: safe as image tag, as file name and in a shell.
VERSION = re.compile(r"[0-9]+(\.[0-9]+){1,3}(\.?(dev|rc|b)[0-9]+)?")
PUBLISHED_URL = (
    "https://raw.githubusercontent.com/PowerLabs-be/power-pilot-version/master/{channel}.json"
)
# An image is signed by the workflow of the repository with the same name.
SIGNER = (
    r"^https://github\.com/PowerLabs-be/{repository}/\.github/workflows/[^/@]+"
    r"@refs/(heads/power-pilot|tags/[^@]+)$"
)
SIGNER_ISSUER = "https://token.actions.githubusercontent.com"
MANIFESTS = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
SMALLEST_BUNDLE = 50_000_000


class Problem(Exception):
    """Something that must not reach a device."""


@dataclass(frozen=True)
class Image:
    """An image a device may install, and what must be on its label."""

    name: str
    tag: str
    arch: str
    kind: str
    machine: str = ""


def valid(version):
    """Return if this is a version both a registry and the Supervisor understand."""
    return bool(
        isinstance(version, str) and VERSION.fullmatch(version) and AwesomeVersion(version).valid
    )


def fetch(url, headers=None, method="GET"):
    """Return status, headers and body. Retries when the other side has a hiccup."""
    for attempt in range(4):
        if attempt:
            time.sleep(3**attempt)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "version-check", **(headers or {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as err:
            if err.code != 429 and err.code < 500:
                return err.code, err.headers, b""
            reason = err
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            reason = err
    raise Problem(f"No answer from {url}: {reason}")


# --- The files themselves -------------------------------------------------------


def check_config(config):
    """Return problems in the hand-edited file."""
    problems = []
    if set(config["channels"]) != set(CHANNELS):
        problems.append(f"channels must be exactly {', '.join(CHANNELS)}")
    for channel, ours in config["channels"].items():
        for name in set(ours["hold"]) - (NEEDED_IMAGES - {"core"}):
            problems.append(f"{channel}: hold can't contain '{name}'")
        if ours["supervisor"] and not OWN_SUPERVISOR.fullmatch(ours["supervisor"]):
            problems.append(
                f"{channel}: supervisor {ours['supervisor']} isn't a version of our own, "
                "such as 2026.12.5.1. Use null for the official one"
            )
    # The migration script of power-pilot-operating-system reads the ones of core and os
    for part, versions in {"core": None, "os": None, **config["withdrawn"]}.items():
        if (
            part not in NEEDED_IMAGES | {"os"}
            or not isinstance(versions, list)
            or not all(map(valid, versions))
        ):
            problems.append(f"withdrawn: '{part}' must be a list with versions of a part we have")
    for machine, arch in config["machines"].items():
        if arch not in ARCHITECTURES:
            problems.append(f"machine {machine}: unknown processor type '{arch}'")
    for board, machine in config["boards"].items():
        if machine not in config["machines"]:
            problems.append(f"board {board} needs machine {machine}, which isn't listed")
    return [f"{CONFIG}: {problem}" for problem in problems]


def check_file(channel, data, config):
    """Return problems in one channel file that show without asking anyone else."""
    problems = []
    ours = config["channels"][channel]
    images = data.get("images", {})
    plain = (NEEDED_IMAGES | set(images)) - {"core"}  # keys that are just a version

    for key in sorted((OTHER_KEYS | plain) - set(data)):
        problems.append(f"'{key}' is missing")
    for key in sorted(set(data) - OTHER_KEYS - plain):
        problems.append(f"'{key}' is new, find out what it does and how to check it")
    for key in sorted(NEEDED_IMAGES - set(images)):
        problems.append(f"image '{key}' is missing")
    if problems:
        return [f"{channel}.json: {problem}" for problem in problems]

    if data["channel"] != channel:
        problems.append(f"channel is '{data['channel']}'")

    # Our own part has to be what power-pilot.json asks for.
    for key, want in (
        ("homeassistant", dict.fromkeys(["default", *config["machines"]], ours["core"])),
        ("hassos", dict.fromkeys(config["boards"], ours["os"]) if ours["os"] else {}),
        ("hassos-upgrade", config["os_upgrade_stops"]),
        ("ota", OTA_URL),
    ):
        if data[key] != want:
            problems.append(f"'{key}' isn't what {CONFIG} says, run scripts/generate.py")
    if images["core"] != CORE_IMAGE:
        problems.append(f"image 'core' must be {CORE_IMAGE}")
    # The official Supervisor, or exactly the one of our own that we ask for.
    if ours["supervisor"]:
        if (images["supervisor"], data["supervisor"]) != (SUPERVISOR_IMAGE, ours["supervisor"]):
            problems.append(f"'supervisor' isn't what {CONFIG} says, run scripts/generate.py")
    elif str(images["supervisor"]).startswith(OURS):
        problems.append(f"image 'supervisor' is ours, but {CONFIG} asks for the official one")

    for name, image in images.items():
        field = "machine" if name == "core" else "arch"
        if not isinstance(image, str) or not image.startswith(ALLOWED):
            problems.append(f"image '{name}' comes from a place we don't allow: {image}")
        elif not re.fullmatch(r"[a-z0-9./_-]+", image.replace(f"{{{field}}}", "x")):
            problems.append(f"image '{name}' can only contain {{{field}}}: {image}")

    versions = [("core", version) for version in data["homeassistant"].values()]
    versions += [("os", version) for version in data["hassos"].values()]
    versions += [("os", version) for version in data["hassos-upgrade"].values()]
    versions += [(name, data[name]) for name in plain]
    for part, version in dict.fromkeys(versions):
        if not valid(version):
            problems.append(f"{part} version '{version}' isn't a usable version")
        elif version in config["withdrawn"].get(part, []):
            problems.append(f"{part} {version} is withdrawn")
        elif part == "core" and AwesomeVersion(version).strategy != AwesomeVersionStrategy.CALVER:
            problems.append(f"core {version}: the Supervisor would stop all updates")
        elif part == "supervisor" and AwesomeVersion(version) < max(
            SUPERVISOR_FLOOR, AwesomeVersion(config["supervisor_at_least"])
        ):
            problems.append(
                f"supervisor {version} is too old: it ignores our files and puts "
                "Home Assistant's Core back"
            )
    return [f"{channel}.json: {problem}" for problem in problems]


# --- Compared with what devices see now -----------------------------------------


def flatten(data):
    """Return {(part, machine or board): version}."""
    # Until December 2026 Core had another name here. That file never served a
    # released device, so its machines and OS versions don't count.
    core = data.get("homeassistant") or data.get("power-pilot-core", {})
    return {
        **{("core", machine): version for machine, version in core.items()},
        **{("os", board): version for board, version in data.get("hassos", {}).items()},
        **{(name, ""): data[name] for name in data["images"] if name != "core"},
    }


def check_not_lower(channel, data, published, config):
    """Return problems with versions that go down or disappear."""
    new = flatten(data)
    problems = {}
    for (part, name), old in flatten(published).items():
        version = new.get((part, name))
        if old in config["withdrawn"].get(part, []) or name in config["dropped"]:
            continue  # on purpose
        if version is None and "homeassistant" in published:
            text = f"{part} {old} would disappear, those devices get no more updates"
        elif version and AwesomeVersion(version) < AwesomeVersion(old):
            text = (
                f"{part} would go back from {old} to {version}, "
                f"only allowed when {old} is listed under withdrawn"
            )
        else:
            continue
        problems.setdefault(text, []).append(name)
    # Core and the plugins do look at the image name, the Supervisor doesn't for itself.
    version, image = data["supervisor"], data["images"]["supervisor"]
    if version == published["supervisor"] and image != published["images"]["supervisor"]:
        problems[f"supervisor {version} has another image, devices ignore that"] = [""]
    return [
        f"{channel}.json: {text}" + (f" ({', '.join(names)})" if any(names) else "")
        for text, names in problems.items()
    ]


def fetch_published(channel):
    """Return the channel file devices read right now."""
    url = PUBLISHED_URL.format(channel=channel)
    status, _, body = fetch(url)
    if status != 200:
        raise Problem(f"{url} answers {status}, can't compare with what is published")
    return json.loads(body)


# --- Images ---------------------------------------------------------------------


def list_images(files, config):
    """Return every image a device could install from these files."""
    images = set()
    for data in files.values():
        for machine, arch in config["machines"].items():
            name = data["images"]["core"].format(machine=machine)
            version = data["homeassistant"][machine]
            images.add(Image(name, version, arch, "core", machine))
            # Installed first on a new device, while Core is still downloading.
            images.add(Image(name, "landingpage", arch, "landingpage"))
        for name, template in data["images"].items():
            if name != "core":
                for arch in ARCHITECTURES:
                    images.add(Image(template.format(arch=arch), data[name], arch, name))
    return sorted(images, key=lambda image: (image.name, image.tag))


def inspect(image):
    """Return digest, processor type and labels of an image in the registry."""
    host, _, repository = image.name.partition("/")
    status, _, body = fetch(f"https://{host}/token?scope=repository:{repository}:pull")
    if status != 200:
        raise Problem(f"isn't public or doesn't exist ({status})")
    auth = {"Authorization": f"Bearer {json.loads(body)['token']}"}

    def get(path):
        status, headers, body = fetch(
            f"https://{host}/v2/{repository}/{path}", {**auth, "Accept": MANIFESTS}
        )
        if status != 200:
            raise Problem(f"isn't published ({status})")
        return headers, json.loads(body)

    headers, manifest = get(f"manifests/{image.tag}")
    digest = headers["Docker-Content-Digest"]
    if "manifests" in manifest:
        fitting = [
            entry["digest"]
            for entry in manifest["manifests"]
            if entry["platform"]["architecture"] == ARCHITECTURES[image.arch]
        ]
        if not fitting:
            raise Problem(f"has nothing for {image.arch}")
        _, manifest = get(f"manifests/{fitting[0]}")
    _, details = get(f"blobs/{manifest['config']['digest']}")
    return digest, details["architecture"], details["config"].get("Labels") or {}


def signer(name):
    """Return who must have signed an image of ours."""
    return SIGNER.format(repository="power-pilot-" + name.rpartition("-power-pilot-")[2])


# Two at the same time can fail, because they write to the same cache
ONE_COSIGN = Lock()


def verify_signature(name, digest):
    """Check that our own workflow built exactly this image."""
    command = [
        "cosign",
        "verify",
        f"--certificate-identity-regexp={signer(name)}",
        f"--certificate-oidc-issuer={SIGNER_ISSUER}",
        f"{name}@{digest}",
    ]
    try:
        with ONE_COSIGN:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=180, check=False
            )
    except FileNotFoundError:
        raise Problem("can't be verified, cosign isn't installed") from None
    except subprocess.TimeoutExpired:
        raise Problem("can't be verified, cosign takes too long") from None
    if result.returncode:
        lines = result.stderr.strip().splitlines() or ["no reason given"]
        raise Problem(f"has no valid signature from our own workflow: {lines[-1]}")


def check_image(image):
    """Return the problem with an image, or None."""
    try:
        digest, architecture, labels = inspect(image)
        if architecture != ARCHITECTURES[image.arch]:
            raise Problem(f"is built for {architecture} instead of {image.arch}")
        for label, want in (
            ("io.hass.version", image.tag),
            ("io.hass.type", image.kind),
            ("io.hass.machine", image.machine),
            # The Supervisor chooses the plugins for its own processor type
            ("io.hass.arch", image.arch if image.kind == "supervisor" else ""),
        ):
            if want and labels.get(label) != want:
                raise Problem(f"has label {label}={labels.get(label)}, expected {want}")
        if image.name.startswith(OURS):
            verify_signature(image.name, digest)
    except Problem as err:
        return f"{image.name}:{image.tag} {err}"
    return None


# --- OS updates -----------------------------------------------------------------


def list_bundles(files):
    """Return the download address of every OS update a device could install."""
    return sorted(
        {
            # The Supervisor always fills in haos.
            data["ota"].format(version=version, board=board, os_name="haos")
            for data in files.values()
            for board, current in data["hassos"].items()
            for version in {current, *data["hassos-upgrade"].values()}
        }
    )


def check_bundle(url):
    """Return the problem with an OS update, or None."""
    try:
        status, headers, _ = fetch(url, method="HEAD")
        if status != 200:
            raise Problem(f"can't be downloaded ({status})")
        if int(headers.get("Content-Length") or 0) < SMALLEST_BUNDLE:
            raise Problem("is far too small for an OS update")
    except Problem as err:
        return f"{url} {err}"
    return None


# --- All together ---------------------------------------------------------------


def check_everything(config, files):
    """Return problems and a one-line summary."""
    problems = check_config(config)
    for channel, data in files.items():
        problems += check_file(channel, data, config)
    if problems:
        return problems, "Stopped before looking at images, fix the files first"

    for channel, data in files.items():
        published = fetch_published(channel)
        problems += check_not_lower(channel, data, published, config)

    images, bundles = list_images(files, config), list_bundles(files)
    with ThreadPoolExecutor(8) as pool:
        problems += filter(None, pool.map(check_image, images))
        problems += filter(None, pool.map(check_bundle, bundles))
    if len(images) < config["images_at_least"]:
        problems.append(
            f"Only {len(images)} images were checked, expected at least "
            f"{config['images_at_least']} (images_at_least in {CONFIG})"
        )
    own = sum(image.name.startswith(OURS) for image in images)
    return problems, (
        f"Looked at {len(images)} images ({own} of them ours) and {len(bundles)} OS updates"
    )


def main():
    """Run all checks."""
    try:
        problems, summary = check_everything(
            read(ROOT / CONFIG),
            {channel: read(ROOT / f"{channel}.json") for channel in CHANNELS},
        )
    except Problem as err:
        problems, summary = [str(err)], "Stopped"
    marker = "::error::" if os.environ.get("GITHUB_ACTIONS") else "PROBLEM  "
    for problem in problems:
        print(f"{marker}{problem}")
    print(f"{summary}: {len(problems) or 'no'} problem{'s' * (len(problems) != 1)}")
    return bool(problems)


if __name__ == "__main__":
    sys.exit(main())
