# Paragon PR7-FL

Writes disk images to USB drives and SD cards, the way **balenaEtcher** does, in the Paragon family look (PR7-Z ...
PR7-HW, PR7-H). Python and PySide6.

![Ready to flash](docs/screenshots/ready.png)

## What it does

Three steps, left to right: **SOURCE**, **TARGET**, **FLASH!**

- **Source:**
  - **Flash from file:** a disk image (`.img` `.iso` `.raw` `.bin` `.dd` `.wic` and the like), also packed as `.zip`,
    `.gz`, `.xz` or `.bz2`. Packed images are unpacked as they're written, never to a temporary copy (a zip from a
    URL is the exception: it's downloaded first, because a zip's directory sits at its end).
  - **Flash from URL:** written straight from the web.
  - **Clone drive:** copies one drive onto others.
  - Or drop an image on the window, or open one with PR7-FL (Explorer's Open with).
- **Target:** one drive or several at once. The list shows each drive's size and where it's mounted (E:\, or
  DISK 3 when it has no letter). A drive too small for the image, or the source drive itself, can't be ticked.
  Warnings, which you confirm:
  - **Large drive** (over 128 GB): probably not the USB stick you meant.
  - **System drive:** the drive Windows runs from. Hidden unless you turn on **Show System Drives**, which asks
    first.
- **Flash!:** writes every drive together, then reads each back and compares it with the image (**Verify After
  Writing**, on by default; **Skip Verifying** while it runs). Speed and time left as it goes. A drive that fails
  drops out and the others carry on; the outcome lists each drive with its result and the reason when one failed.
  **Flash Another** starts again; **Use Same Image** keeps the image for the next drives.
- The drive list refreshes itself when a drive is plugged in or removed (F5 refreshes it too).

![Choosing drives](docs/screenshots/targets.png)

**How it writes (Windows).** The drive is cleaned with diskpart first, as Etcher does, so Windows lets go of its
volumes; then it's written directly (`\\.\PhysicalDriveN`, unbuffered), with the first 4 MB (the partition table)
written last, so Windows can't mount a half-written drive. Writing needs administrator rights: PR7-FL itself runs
without them and asks Windows (the usual prompt) for each flash, through a small helper (`PR7-FL.exe --helper`)
that does only the writing.

![Flashing](docs/screenshots/flashing.png)

![Done](docs/screenshots/done.png)

## Keys

Ctrl+O image file · Ctrl+U URL · Ctrl+D clone a drive · Ctrl+T choose targets · F5 refresh drives ·
Ctrl+Enter flash

## Command line

    PR7-FL.exe IMAGE                         open with this image chosen
    PR7-FL.exe --flash IMAGE --to 3 [--to 4] [--no-verify]
                                             write without the window; a disk number or a device; without
                                             administrator rights Windows asks for them; the system drive is refused
    PR7-FL.exe --list-drives OUT.json        the drives PR7-FL sees
    PR7-FL.exe --version

## Building

`pip install -r requirements.txt -r requirements-dev.txt`, `python -m pytest`, `pyinstaller pr7fl.spec`, then Inno
Setup: `iscc /DAppVersion=x.y.z installer\pr7fl.iss`. CI also installs it and flashes a virtual disk (an attached
VHD) with the installed exe, then compares it byte for byte.
