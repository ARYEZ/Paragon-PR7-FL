"""Check for updates (no Qt): the family's apps publish releases on GitHub (public repositories), so the newest
version is asked for at GitHub's public "latest release" address. GitHub answers that (its API) only 60 times an
hour per internet address, and PR7-U asks for every family app at once; when the API says no, the same release is
read from GitHub's web pages instead (`from_web`), which that limit doesn't cover. Nothing about the user is sent:
the request names only the app ("Paragon-PR7-FL-updater"). The installer is downloaded to a temporary folder and run with
/SILENT; "/relaunch=1" makes it start PR7-FL again when it's done (the installer's Relaunch check)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

APP = "PR7-FL"
REPO = "ARYEZ/Paragon-PR7-FL"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"
WEB = "https://github.com/{repo}/releases/latest"                    # redirects to the latest release's page
ASSETS = "https://github.com/{repo}/releases/expanded_assets/{tag}"  # the files list that page loads
CHANGES = "https://raw.githubusercontent.com/{repo}/{tag}/CHANGELOG.md"
_api_rests_until = 0.0     # after GitHub's API said "rate limit", it isn't asked again until it resets
EVERY = 24 * 3600          # automatic checks: at most once a day
INSTALLER = re.compile(rf"^{re.escape(APP)}-Setup-[\w.\-]+\.exe$", re.I)


class UpdateError(Exception):
    """Shown to the user as it is."""


@dataclass
class Release:
    version: str               # "1.1.0"
    page: str                  # the release's web page
    installer: str             # the installer's download address
    size: int
    notes: str                 # the release notes (the version's CHANGELOG section)


def version_tuple(v: str) -> tuple[int, ...]:
    """ "v1.2.10" -> (1, 2, 10, 0): compared number by number (1.10 is newer than 1.9)."""
    nums = [int(n) for n in re.findall(r"\d+", (v or "").lstrip("vV").split("-")[0])]
    return tuple((nums + [0, 0, 0, 0])[:4])


def is_newer(latest: str, current: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def _fetch(url: str, timeout: float = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"Paragon-{APP}-updater",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - a fixed https address
        return r.read()


def _api_refused(e: OSError) -> None:
    """Remember a rate-limit answer (403 / 429), so the web pages are used straight away until the API resets."""
    global _api_rests_until
    if getattr(e, "code", None) in (403, 429):
        headers = getattr(e, "headers", None)
        try:
            reset = float(headers.get("X-RateLimit-Reset") or 0) if headers is not None else 0
        except (TypeError, ValueError):
            reset = 0
        _api_rests_until = reset if reset > time.time() else time.time() + 3600


def api_resting() -> bool:
    return time.time() < _api_rests_until


def from_api(repo: str, installer: re.Pattern, fetch=None) -> Release | None:
    """The latest release as GitHub's API gives it; raises OSError / ValueError as the request or answer fails."""
    data = json.loads((fetch or _fetch)(f"https://api.github.com/repos/{repo}/releases/latest"))
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    asset = next((a for a in data.get("assets", []) if installer.match(a.get("name", ""))), None)
    if asset is None:
        return None
    return Release(data.get("tag_name", "").lstrip("vV"), data.get("html_url", f"https://github.com/{repo}/releases"),
                   asset.get("browser_download_url", ""), int(asset.get("size") or 0),
                   (data.get("body") or "").replace("\r\n", "\n").strip())


def changelog_section(text: str, version: str) -> str:
    """The "## <version>" section of a CHANGELOG.md: the same text CI publishes as the release's notes."""
    m = re.search(rf"^##\s+v?{re.escape(version)}\s*$(.*?)(?=^##\s|\Z)", text.replace("\r\n", "\n"), re.M | re.S)
    return m.group(1).strip() if m else ""


def from_web(repo: str, installer: re.Pattern, fetch=None) -> Release | None:
    """The latest release read from GitHub's web pages (not counted by the API's hourly limit): the latest-release
    page names its tag (a repository without one shows its releases list instead: None; drafts and test builds are
    never "latest"), the tag's files list names the installer, the tag's CHANGELOG.md gives the notes. The size isn't
    on the pages: `download` checks the download's own length instead. Raises OSError as a request fails."""
    get = fetch or _fetch
    page = get(WEB.format(repo=repo)).decode("utf-8", "replace")
    m = re.search(r'<meta property="og:url" content="[^"]*/releases/tag/([^"/?#]+)"', page)
    if not m:
        return None
    tag = urllib.parse.unquote(m.group(1))
    files = get(ASSETS.format(repo=repo, tag=urllib.parse.quote(tag))).decode("utf-8", "replace")
    links = re.findall(r'href="([^"]*/releases/download/[^"]+)"', files)
    url = next((u for u in links if installer.match(urllib.parse.unquote(u.rsplit("/", 1)[-1]))), None)
    if url is None:
        return None
    version = tag.lstrip("vV")
    try:
        notes = changelog_section(get(CHANGES.format(repo=repo, tag=urllib.parse.quote(tag))).decode("utf-8", "replace"),
                                  version)
    except (OSError, UnicodeError):
        notes = ""                                  # the notes are a nicety: the update is still offered
    return Release(version, f"https://github.com/{repo}/releases/tag/{tag}",
                   url if url.startswith("http") else "https://github.com" + url, 0, notes)


def find_latest(repo: str, installer: re.Pattern, fetch=None) -> Release | None:
    """The API first (exact size, one request); its web pages when the API refuses or can't be reached."""
    first_error = None
    if not api_resting():
        try:
            return from_api(repo, installer, fetch)
        except OSError as e:
            if getattr(e, "code", None) == 404:      # a repository with no releases answers 404
                return None
            _api_refused(e)
            first_error = UpdateError(f"GitHub couldn’t be reached ({getattr(e, 'reason', e)}).")
        except ValueError:
            first_error = UpdateError("GitHub’s answer couldn’t be read.")
    try:
        return from_web(repo, installer, fetch)
    except (OSError, ValueError) as e:
        raise first_error or UpdateError(f"GitHub couldn’t be reached ({getattr(e, 'reason', e)}).") from e


def latest(fetch=None) -> Release | None:
    """The newest published release with an installer, or None when there's none yet."""
    return find_latest(REPO, INSTALLER, fetch)


def check(current: str, fetch=None) -> Release | None:
    """A release newer than `current`, or None."""
    rel = latest(fetch)
    return rel if rel is not None and is_newer(rel.version, current) else None


def due(last: float, now: float | None = None) -> bool:
    return (now or time.time()) - (last or 0) >= EVERY


def download(rel: Release, folder: str | None = None, progress=None, cancelled=lambda: False,
             opener=None) -> str:
    """The installer, to a temporary folder (".part" until it's whole, so a broken download is never run)."""
    folder = folder or os.path.join(tempfile.gettempdir(), f"{APP}-update")
    os.makedirs(folder, exist_ok=True)
    name = rel.installer.rsplit("/", 1)[-1] or f"{APP}-Setup.exe"
    path = os.path.join(folder, name)
    part = path + ".part"
    req = urllib.request.Request(rel.installer, headers={"User-Agent": f"Paragon-{APP}-updater"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=30) as r, open(part, "wb") as fh:
            # A release read from the web pages has no size: the download's own length stands in.
            headers = getattr(r, "headers", None)
            size = rel.size or int((headers.get("Content-Length") if headers is not None else 0) or 0)
            got = 0
            while True:
                if cancelled():
                    raise UpdateError("Cancelled.")
                buf = r.read(1 << 16)
                if not buf:
                    break
                fh.write(buf)
                got += len(buf)
                if progress:
                    progress(got, size)
        if size and os.path.getsize(part) != size:
            raise UpdateError("The download was incomplete. Try again.")
        os.replace(part, path)
    except OSError as e:
        raise UpdateError(f"The download failed ({getattr(e, 'reason', e)}).") from e
    finally:
        if os.path.exists(part):
            os.remove(part)
    return path


def install(path: str, relaunch: bool = True) -> None:
    """Run the installer over this copy: /SILENT shows only its progress; Inno Setup closes PR7-FL first
    (CloseApplications) and, with /relaunch=1, starts it again afterwards."""
    if sys.platform != "win32":
        raise UpdateError("Installing updates is for Windows.")
    args = [path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"]
    if relaunch:
        args.append("/relaunch=1")
    subprocess.Popen(args, close_fds=True)
