# Changelog

## 0.1.1

- **.img.xz files that failed now flash.** An .xz file can hold several streams (parts packed separately and joined)
  with zeros between or after them. PR7-FL stopped at those zeros ("Compressed file ended before the end-of-stream
  marker was reached") and counted only the last stream's size; it now reads every stream and skips the zeros. A file
  that's really cut short says so ("The .xz file ends too early").
- **--flash without administrator rights** asks Windows for them, as the window does, instead of failing to open the
  drive. `--through-helper` takes that route always (CI uses it: the window's way of writing is now tested on Windows
  too, flashing a virtual disk from such an .img.xz).

## 0.1.0

- **First release: PR7-FL writes disk images to USB drives and SD cards, the way balenaEtcher does.**
  - Flash from a file (`.img` `.iso` and the like, also inside `.zip` `.gz` `.xz` `.bz2`, unpacked as it writes),
    from a URL, or clone a drive.
  - Several drives at once; each is read back and compared with the image afterwards (Verify After Writing).
  - Drives too small, or the source itself, can't be chosen; large drives (over 128 GB) and the system drive are
    warned about, and the system drive is hidden unless Show System Drives is on.
  - PR7-FL runs without administrator rights and asks Windows for them for each flash.
  - The family look (OBSIDIAN / AURORA), Check for Updates, and a command line (`--flash`, `--list-drives`).
