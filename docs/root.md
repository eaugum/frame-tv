# Root on the TV

Optional. `tools/root/` uses temporary root on the TV ([frame-privacy](https://github.com/OsloSwede88/frame-privacy)
and its quiet-tizen tools) to turn off Samsung's tracking and to make the remote's Home button open Frame TV. Tested on
one 2022 Frame (TQ50LS03B, Tizen 6.5, EU firmware 1720.7, build 20260225); other models and firmware may differ, and
the script stops unless the TV reports exactly the build in `root.local.env`. Firmware 1722.1 closed the way to root:
`check` stops with "package-name shell execution was not confirmed" (AUG-1948).

## What it changes

All of it is listed in [`tools/root/tv/frame.sh`](../tools/root/tv/frame.sh):

- **42 apps turned off** in the TV's app registry: ACR and viewing analysis, ads, analytics, voice assistants
  (Bixby, Alexa, Google Assistant, wake words), context suggestions, Samsung TV Plus, Gaming Hub, Samsung Health.
- **Four preferences off:** voice recognition, assistant prelaunch, TV Plus autorun, preloading apps by country.
- **Four services kept from starting** with Samsung's own stop files: PISA, canalysis and the two context-aware
  services. TV Plus's provider (`slive-provider-daemon`) is left running: with it stopped, the TV restarts every time
  it should go to standby, and after a few rounds it switches off completely and drops off the network, so Home
  Assistant can't turn it on.
- **The Home button** opens Frame TV (see [Troubleshooting](troubleshooting.md#on-the-tv)). On the tested firmware this
  also makes the TV start in Frame TV; it still turns on in Art Mode.
- **Step C:** four services that watch the network and report from the TV (`wifi-presence`, `kpi-logging`,
  `contents-recognition-service`, `activity-inference-service`) are stopped. They have no stop file, so this lasts
  until the next restart (standby keeps it).

Kept on purpose: SmartThings, the screen reader and text-to-speech, HbbTV, screen mirroring (Frame Art uses ports 8001
and 8002) and `user-presence` (stopping it after a restart made the tested Frame drop off Wi-Fi).

## Running it

1. Developer Mode on the TV, with this Mac as Host PC IP ([install step 2](install.md#2-turn-on-developer-mode-on-the-tv)).
2. Copy `tools/root/root.example.env` to `root.local.env` (gitignored) and fill in the TV: its IP, the model and
   firmware from Settings → Support → About This TV, and `TV_BUILD`, the eight digits after `RELEASE_` in
   `/proc/target_version` (`check` stops and says which build the TV reports when it isn't that one).
3. `tools/root/root.sh check` fetches what it needs into `tools/root/work/` (sdb and .NET SDK 6.0.428, each checked
   against its pinned checksum, and frame-privacy and its quiet-tizen at pinned commits; Samsung's sdb needs Rosetta on
   Apple Silicon), builds what runs on the TV, and checks root and the build. It changes nothing on the TV. What it
   built is recorded in `tools/root/work/build-stamp.txt`, and it is all built again when a pinned commit, the
   runtime-check patch, .NET, `TV_MODEL`, `TV_FIRMWARE` or Probe's sources change, or Probe in `tools/root/work/`
   changed since it was built.

Then from the setup page (`python3 tools/setup.py`, "Root on the TV") or the terminal:

| Button | `root.sh` | What it does |
|---|---|---|
| Status | `status` | Reads what's on; changes nothing |
| Apply everything | `apply` | Backup (one a day), the TV's own values recorded once, then everything above |
| Undo everything | `restore` | Puts back the TV's own values: Smart Hub on Home, every app and service on |

Each change checks first: an app record is only changed while it still has the value recorded (or ours), so something
Samsung changed in between is left alone and reported as `SKIPPED`, and nothing is changed that has no usable recorded
value to undo it with. App records, preferences, `preloadByCountry`, Home and the stop markers are read back after
each write; services are stopped and started without waiting (`systemctl --no-block`), so for them only systemctl's
answer is checked. `apply` and `restore` run every step even when one fails, and end with a summary: each step's
result (`OK`, `OK, 2 skipped` or `NOT OK`) and the total; they exit with an error when a step failed. `SKIPPED` is
something left as it is that isn't ours (changed by someone else, say), and the total then reads "Done, except …";
Undo that has to leave one of our own values in place, for want of a usable record, is `NOT OK`. `apply` can be run
again and changes only what isn't done, so after a restart it puts step C back and leaves the rest.

## Undo and what to watch

- The TV's own values are kept on the TV in `/opt/usr/share/frame-tv-root/original.txt` (and a copy in
  `tools/root/work/original.txt`), written on the first `apply` and never overwritten. They are recorded only when
  every value could be read, and not when Home already opens Frame TV or every app on the list is already off: those
  aren't the TV's own. If the TV's record ever differs from the copy on the Mac, `apply` keeps the copy and saves the
  TV's next to it as `tools/root/work/original-<date>-<time>.txt`; compare them before Undo. Backups of the databases
  are in `/opt/usr/share/quiet-tizen-backups/`.
- Undo puts back what was recorded, also for an entry that has since been taken off the lists in `frame.sh` (such as
  the stop marker for `slive-provider-daemon` from the first version). A unit the TV doesn't have is left alone. A
  preference this TV doesn't have is recorded as `unset` and left so; an empty Home key goes back empty. Step C
  records each service's state in `masked.txt` next to `original.txt` before it masks it, and Undo starts only the
  ones that were running.
- Undo before uninstalling Frame TV, or Home points at an app that's gone.
- Undoing needs root too. A firmware update can reset some of this, or close the way to root (1722.1 did, on the
  tested TV). Before Apply, block updates in two places:
  - **On the router:** block `ospserver.net` (Samsung's firmware server; apps keep updating) for the TV, as in
    frame-privacy's `docs/router.md` ("Pin the firmware"). Check that the rule's source is this TV's MAC address,
    not just a device name. `tools/root/root.sh dns` checks the privacy list but not this domain; check it with
    `tools/root/root.sh exec --command 'nslookup fota-cloud-dn.ospserver.net'`, which should give the router's block
    address.
  - **On the TV:** Settings → Support → Software Update → Auto Update off.

  Run Status after any update.
- Root sessions are short-lived: nothing keeps running on the TV afterwards.
- Home is read and set by `Probe.dll`, which root runs with the TV's .NET. Apply and Undo copy it, with its
  runtimeconfig, from SDB's upload folder into `/opt/usr/share/frame-tv-root` (700, files 600) only when the
  sha256 on the TV matches the build on the Mac, checked in the upload folder and again after the copy; every run
  checks it again against the checksums `root.sh` sends, so a file changed on the TV never runs (Status then reads
  no Home, and Apply or Undo puts the built one back). The folder must be root's and writable by root only: if it is
  a link, belongs to anyone else, or its group or others can write to it, nothing is copied into it or run from it.
  This needs `sha256sum`, `ls` and `id` on the TV, in `/usr/bin` or `/bin` (never from `PATH`): without `sha256sum`
  nothing is copied or run and Undo puts back everything but Home; without `id` no TV script runs. Before the first
  Apply or Undo with this version, check that they are there:
  `tools/root/root.sh exec --command 'ls -l /usr/bin/sha256sum /bin/sha256sum /bin/ls /usr/bin/ls /usr/bin/id /bin/id'`.
- `tizen/install.py` can't reach the TV while sdb holds it; `root.sh` lets go when it's done.

## Undo on another build

After a firmware update the TV reports another build, and `apply` and `restore` stop. To undo anyway, from the
terminal, with the build the TV reports (eight digits; `restore` names it):

    tools/root/root.sh restore --build 20260301

It runs only when that is exactly the build the TV reports, and only for `restore`: `apply` never runs on a build
other than `TV_BUILD`. When `/proc/target_version` has no single eight-digit build after `RELEASE_`, `apply`,
`restore` (also with `--build`) and `check` stop; `status`, `exec` and `dns` don't check the build and still run. Read
it with `tools/root/root.sh exec --command 'cat /proc/target_version'` and check before you change `TV_BUILD`.

## If original.txt is lost or wrong

Undo says so (`NOT OK`, "incomplete", "damaged" or "keeps our …") when the record on the TV is missing lines, has lines
that aren't records, or has Frame TV as the TV's own Home. It still puts back everything it can. To put the copy on the
Mac back on the TV, from the repository folder:

    tools/root/root.sh push "$PWD/tools/root/work/original.txt" original.txt
    tools/root/root.sh exec --command 'cp /home/owner/share/tmp/sdk_tools/quiet-tizen/original.txt /opt/usr/share/frame-tv-root/original.txt && chmod 600 /opt/usr/share/frame-tv-root/original.txt'

then run Undo again. Check the copy first: it is the TV's own values only if Home in it isn't `FrameTVapp.FrameTV`.
Without a usable copy, the database backups in `/opt/usr/share/quiet-tizen-backups/` hold the app records, and Home
can be pointed back by hand as in [Troubleshooting](troubleshooting.md#on-the-tv).
