# Paragon PR7-FL: notes for Claude

**Paragon PR7-FL** writes disk images to USB drives and SD cards **the way balenaEtcher works**, in the Paragon family
look (PR7-Z, PR7-HW, PR7-H ...). Python (**PySide6**); Windows 10/11 x64 is the target, it runs on Linux for tests.
The skeleton (theme, settings, finish, updates, update_ui, family, widgets, installer, CI) is PR7-HW's. The owner
writes Python; explain the why of changes.

## How it's built

- `pr7fl/drives.py` (no Qt): `Drive` (device `\\.\PhysicalDriveN` or `/dev/sdX`, name, size, bus, removable,
  system, read_only, mounts, number; `large` > 128 GB, `where` = letters, else "DISK n", else the device),
  `list_drives(run, platform)` (Windows: PowerShell Get-Disk / Get-Partition as JSON, `parse_windows`; Linux:
  `lsblk --json`, `parse_lsblk`), `shown`, `problems(drive, need, source_device, show_system)` (source / locked /
  small block; system / large warn), `usable`, `size_text` (decimal units, as drives are sold).
- `pr7fl/source.py` (no Qt): `inspect(path)` -> `Source` (kind file|url|drive, size: gzip ISIZE, the xz index, the
  zip's directory; bz2 unknown -> progress by compressed bytes), `probe_url`, module-level `open_url` (tests replace
  it; never online in tests), `open_stream` (a URL zip is downloaded to a temp file first), `from_drive`.
- `pr7fl/flash.py` (no Qt): `flash(src, targets, verify, progress, cancelled, skip, ...)` -> `Result`s. All targets
  written in parallel; **the first 4 MiB (partition table) is written last** so Windows can't mount a half-written
  drive; a failing drive drops out, the rest go on; verify = BLAKE2b of the source vs the read-back. `WindowsDisk`
  (ctypes: diskpart `clean` first, as Etcher; unbuffered aligned writes; IOCTL_DISK_UPDATE_PROPERTIES on close),
  `FileTarget` (files in tests, device nodes on Linux), `DriveReader` (clone).
- `pr7fl/job.py`: the elevated helper. The window never runs as admin: `write_job` puts job.json in a temp folder,
  `start_helper` starts `PR7-FL.exe --helper JOB` through ShellExecuteEx "runas" (UAC; declined = `HelperRefused`)
  or pkexec; the helper (`run_job`) writes JSON lines to progress.jsonl (`Watcher.poll` reads whole lines); cancel /
  skip are flag files. Not needed for file targets (tests, selftest: `in_process`).
- `pr7fl/main_window.py`: Etcher's three steps (SOURCE, TARGET, FLASH) as `Step` frames; `TargetDialog` (ticked
  drives, SHOW SYSTEM DRIVES); every question through `_ask(kind)` (tests: `window.answers`); `sync=True` lists
  drives on the GUI thread (tests, selftest, screenshots). WM_DEVICECHANGE refreshes the drives (Linux: a 3 s poll).
- `pr7fl/app.py`: one window per user (QLocalSocket hand-off of an image path), `--helper`, `--selftest OUT.json`
  (the window offscreen, an image to two file drives, verified), `--flash IMAGE --to N` (headless; refuses the
  system drive), `--list-drives OUT.json`.
- CI (`tools/verify_install.py installed`): installs, runs the selftest, and **flashes a real virtual disk**: a 64 MB
  fixed VHD attached by diskpart, written by the installed exe, detached and compared byte for byte. GitHub's runners
  are administrators, so `--flash` writes in-process there. That is the only test of the Windows disk code.

## Rules

- Never write a drive the user didn't tick; the system drive stays hidden unless "show system drives" is on, and
  `--flash` refuses it. Tests use files as drives and never touch a real disk, the network, the real settings or
  the registry.
- The look: the family theme (`theme.py` is the family's, same in every app: PR7-FL's additions go in
  `MainWindow.restyle`); labels UPPER CASE; names keep case.
- The mark: PR7 + F + L (`widgets.F_OUTER`, `L_OUTER`); icon by `tools/make_icon.py`, wizard art by
  `tools/make_installer_art.py`; screenshots `QT_SCALE_FACTOR=2 python tools/screenshots.py docs/screenshots`.
- AppId **{27ED6BE8-0F83-4438-99E5-9C1307D1112E}** is permanent.
- Releases: bump `__version__` in `pr7fl/__init__.py` and add a `## x.y.z` section to CHANGELOG.md; CI publishes a
  new version pushed to main.
