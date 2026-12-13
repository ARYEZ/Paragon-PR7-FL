# Changelog

## 0.1.0

- **First release: PR7-FL writes disk images to USB drives and SD cards, the way balenaEtcher does.**
  - Flash from a file (`.img` `.iso` and the like, also inside `.zip` `.gz` `.xz` `.bz2`, unpacked as it writes),
    from a URL, or clone a drive.
  - Several drives at once; each is read back and compared with the image afterwards (Verify After Writing).
  - Drives too small, or the source itself, can't be chosen; large drives (over 128 GB) and the system drive are
    warned about, and the system drive is hidden unless Show System Drives is on.
  - PR7-FL runs without administrator rights and asks Windows for them for each flash.
  - The family look (OBSIDIAN / AURORA), Check for Updates, and a command line (`--flash`, `--list-drives`).
