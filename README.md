# Power Pilot versions

Every Power Pilot device downloads one file from this repository once a day and
does what it says. **What is on the `master` branch is what our customers get.**

| File | What it is |
|---|---|
| `stable.json` | What normal devices read |
| `beta.json`, `dev.json` | For devices that are set to the beta or dev channel |
| `power-pilot.json` | Our own choices. The only file that people edit |

The three channel files are made by `scripts/generate.py`. Core and the operating
system (OS) are ours. The Supervisor and the plugins are the official ones of Home
Assistant, and their version numbers are copied from there. Only when we need a fix in
the Supervisor, it can be one of our own for a while, see below.

After a file changes:

- The **Supervisor and the plugins** install themselves, usually within a day.
- **Core and the OS** are offered as an update. Core can also install small updates
  by itself on the stable channel, if the user has turned that on.

## Release a version

1. Release Core in `power-pilot-core`, or the OS in `power-pilot-operating-system`.
2. Here, open **Actions > Release or update > Run workflow**. Choose `beta`, choose
   `core` or `os`, and type the version, for example `2026.12.4`.
3. Open the run after a few minutes. **It ends in red with a link, and that is normal:**
   a workflow may not open a pull request here. Open the link and create the pull request
   yourself. (When [the box for that](#why-this-repository-needs-protection) is ticked, it
   appears by itself. If it then shows a button **Approve workflows to run**, click it.)
   Merge when the checks are green. Does GitHub say that the branch is out of date? Click
   **Update branch** and wait for the checks again.
4. Use it for a day on your own device that is set to beta. Then do the same for
   `stable`.

No link in the red run? Then it says what is wrong: usually an image isn't published yet.

The very first time, go in this order, because the OS build reads `stable.json`:
publish Core and the first-boot page, merge the first version of these files, build and
publish the OS, then release the OS here.

## Our own Supervisor, for a while

Normally off: `supervisor` is `null` for every channel in `power-pilot.json`. When we
need a fix that Home Assistant did not release yet:

1. Make and publish our own version in `power-pilot-supervisor`. Its README says how. The
   number is the official one plus one more, for example `2026.12.5.1`.
2. Here, open **Actions > Release or update > Run workflow**. Choose `beta`, part
   `supervisor`, and type that number. Merge the pull request.
3. Check on your own device that it runs. A day later, do the same for `stable`.

Devices install it by themselves, usually within a day.

**Going back** works the same way: type `none` instead of a number. That only works when
the official number is higher than ours, because devices ignore anything else. The form
says so.

While our own Supervisor is on:

- The daily update leaves it alone. The plugins still get their updates.
- When Home Assistant has a newer Supervisor, an issue appears here that says what to do.
  **Don't ignore it:** devices miss all other improvements of the Supervisor, also for
  security, until you go back or make a new version of ours. (Issues must be switched on
  under **Settings > General**. If not, the daily job fails, and GitHub sends an email.)
- If a device can't download our image, it keeps working with the Supervisor it has. But it
  gets no other updates until it can. So never delete an image that is listed here.
- Does it turn out to be bad? See [Stop a bad release](#stop-a-bad-release).

## Stop a bad release

Do this right away. Each device looks once a day, so every hour counts.

1. Open **Actions > Release or update > Run workflow**. Choose the channel and the
   part that is broken.
2. Type the **last good version** and tick the box that says the current one is bad.
3. Approve the checks and merge. The bad version is now gone from every channel that
   had it, and it can't be released again.

About five minutes later devices read the new file. A device that looked earlier today
still knows the bad version until it looks again, so it can take a day before nobody is
offered it any more.

**Devices that already have the bad version keep it.** Nothing moves them back. Help
them with a new version that has a higher number: fix the problem, publish for example
`2026.12.4.1`, and release that.

An open pull request that releases the same bad version on another channel is closed for
you. Don't use GitHub's **Revert** button. The check refuses it, because versions may only
go down when the bad one is written down as withdrawn.

What else to do depends on the part:

- **The OS.** After merging, open the bad release in `power-pilot-operating-system`, click
  the pencil, delete the files that end in `.raucb`, and click **Update release**. Then
  nobody can install it any more, also not on a device that still offers it.
- **The first OS release.** There is no older one, so type `none`. New devices then get no
  offer. But a device that read about the bad version keeps offering it, not for a day but
  **until there is a higher version here**: for a device, no version means no news. So
  never skip deleting the files. After that it can still be seen under the updates, but
  installing gives an error and changes nothing. Release a repaired version soon.
- **Core.** Nothing else. When Core doesn't start after an update, the device puts the old
  version back by itself. A Core that starts but has another problem stays, until there is
  a higher number. **Never delete the image of a bad Core.** That repairs nothing, and a
  device with that version that has to download it again gets an older Core instead, which
  may not understand its data.
- **Our own Supervisor.** Type a newer one of ours, or `none` for the official one. Does
  it not start on devices? Then that is not enough, see below.
- **A Supervisor or plugin from Home Assistant.** Nothing else. As soon as they publish a
  newer one, the daily update proposes it again.

## When our own Supervisor does not start

You notice it because updates, apps and backups give errors on every device that got the
new version. Core still runs, so automations go on, but **only until the device
restarts**. Tell your customers right away: **don't restart or unplug it yet.**

1. Withdraw it, as described above, and merge.
2. Wait ten minutes. Then open
   [stable.json](https://raw.githubusercontent.com/PowerLabs-be/power-pilot-version/master/stable.json)
   and [beta.json](https://raw.githubusercontent.com/PowerLabs-be/power-pilot-version/master/beta.json).
   The bad number must be gone from both.
3. Delete the bad version from the two packages, because devices keep downloading it as
   long as it exists. On GitHub, go to the page of `PowerLabs-be` and open **Packages**,
   then `amd64-power-pilot-supervisor`, then **View and manage all versions**. Click the
   three dots next to the bad number, and **Delete version**. Do the same for
   `aarch64-power-pilot-supervisor`. This is the only time that you delete a published
   image. (After 5,000 downloads of a version, only the support of GitHub can delete it.)
4. Now every device repairs itself, without anybody touching it: it tries again every six
   hours, finds out that the bad version is gone, and takes the good one from `stable.json`.
   All data stays. Is somebody in a hurry? From now on they can **unplug the device and plug
   it in again**. Then it takes a few minutes.

A device that was on the beta channel is on stable afterwards.

**It still doesn't work after a day, or after unplugging it?** Then this Supervisor goes
wrong a little later, when the device already thinks that it is good and doesn't download it
again. Somebody has to connect a keyboard and a screen to the device. Press Ctrl+C for a
prompt, and type:

```sh
docker rm -f hassio_supervisor
docker rmi -f $(docker images -q --filter label=io.hass.type=supervisor | sort -u)
rm /mnt/data/supervisor/updater.json
reboot
```

## The daily update

Every morning a job looks at what Home Assistant published. When there is a new
Supervisor or plugin, it prepares a pull request, and you open it with the link in the red
run, as [above](#release-a-version). Read the change, wait a day or two if you like, and
merge. The next day the run is green again, also when you did not open the pull request
yet: it proposes the same change only once. So if you close the pull request without
deleting its branch, it stays away until something else changes.

The job also checks that everything we offer today still exists. **If it fails, GitHub
sends an email. Read it:** it can mean that new devices can't start.

It doesn't release a new Core. The pull request does say which Core Home Assistant has.

GitHub switches off daily jobs when nothing happens in a repository for 60 days. It
warns by email. Switch the job on again under **Actions > Release or update**.

## Why this repository needs protection

A device believes these files without asking questions. It doesn't check who wrote
them. The Supervisor named here has full control over the device and installs itself.
So **whoever can change `master` controls every device of every customer within a
day.** That could be a stolen password, but also a typing mistake.

Keep these settings as they are:

1. The ruleset *Versions for all devices* protects `master` since 29 December 2026.
   `master` only changes through a pull request with green checks, for you too. The
   checks must have run on the newest `master`, so an old pull request can't bring back a
   version that was withdrawn since. Did the ruleset disappear? Import
   `.github/ruleset.json` again under **Settings > Rules > Rulesets**.
2. **Settings > Actions > General > Workflow permissions**: choose *Read repository
   contents and packages permissions*. The box *Allow GitHub Actions to create and
   approve pull requests* can stay off. Then a run of **Release or update** ends in red
   with a link, and you open the pull request with that link. To let the job do it, tick
   the box here and also in the settings of the organisation.
3. Use two-factor login for everybody with access, and keep the recovery codes offline.
4. Don't create access tokens that can write here. The jobs don't need one.

**Never rename or delete** this repository, the `master` branch or the `PowerLabs-be`
organisation. The address is built into every device, and whoever takes over the name
takes over the devices.

## What the checks do

- The files contain everything the Supervisor needs, and nothing we don't know.
- Images come from `ghcr.io/powerlabs-be/` or `ghcr.io/home-assistant/`, nowhere else.
- Every image exists, is public, is built for the right processor, and carries the same
  version on its label as in our file.
- Our own images are signed by the workflow of `power-pilot-core`, or of
  `power-pilot-supervisor` for a Supervisor of our own.
- OS updates can be downloaded.
- No version is lower than what devices read now, and no device type disappears.
- The Supervisor is at least `2026.12.5.dev1601`. Older ones ignore our files: they go
  back to Home Assistant's channel and replace our Core.
- Our own Supervisor is only there when `power-pilot.json` asks for it, and never with a
  number that devices ignore.
- The real Supervisor itself reads the files, for every type of device. It also switches
  from the official one to one of our own and back, and shows what a device does when an
  OS version is withdrawn.

If that last check fails after a Supervisor update, Home Assistant probably changed
something that `tests/in_supervisor.py` uses. Fix the test before you merge.

## Settings in `power-pilot.json`

| Setting | Meaning |
|---|---|
| `channels` | Per channel: which Home Assistant channel to follow, our Core and OS version, and our own Supervisor (`null` for the official one) |
| `hold` | Version to use while Home Assistant offers one that we withdrew, or an older one. The form fills this in |
| `supervisor_at_least` | Used until Home Assistant's own version is newer |
| `withdrawn` | Bad versions, see below. The form fills this in |
| `machines`, `boards` | Which hardware we support, for Core and for the OS |
| `dropped` | Hardware we stopped supporting. Add the name here when you remove it above. Those devices get no more updates |
| `os_upgrade_stops` | OS versions that can't be skipped, for example `{"19": "19.4"}`: first 19.4, then 20 |
| `images_at_least` | The check fails if it saw fewer images than this. Lower it when you remove machines |

**`withdrawn`** has a list for each part, with the numbers exactly as they were published.
`core` is about Power Pilot Core, not about the version of Home Assistant with the same
number. A version in the list:

- is never offered again on any channel, because the check refuses it;
- may be replaced by a lower one here;
- is never put on a device that moves from Home Assistant to Power Pilot. The migration
  script of `power-pilot-operating-system` normally installs Power Pilot Core with the
  number that the device has. It reads this file from `master`, and stops when that number
  is in `core`, or when its own release is in `os`.

So never take a version off the list. `core` and `os` must always be there, also empty.

After editing this file, run the generator and commit everything together. It needs
Python 3.9 or newer; the last line also needs Docker and `jq`.

```sh
pip install -r requirements.txt
python3 scripts/generate.py
python3 -m unittest discover -s tests
tests/with_supervisor.sh
```

---

Power Pilot is based on the open source project Home Assistant. It is not affiliated
with or endorsed by the Open Home Foundation or Nabu Casa.
