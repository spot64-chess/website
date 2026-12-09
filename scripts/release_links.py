"""Check public Spot64 release links using metadata only (no installer downloads)."""

from dataclasses import dataclass
from http.client import HTTPException
import json
import os
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

RELEASES = "https://github.com/spot64-chess/spot64/releases"
LATEST = RELEASES + "/latest"
API = "https://api.github.com/repos/spot64-chess/spot64/releases"
FIXTURE = Path(__file__).parent / "fixtures" / "releases.json"
INSTALLERS = {
    "mac": "Spot64_{version}_aarch64.dmg",
    "windows": "Spot64_{version}_x64-setup.exe",
    "linux": "Spot64_{version}_amd64.AppImage",
    "deb": "Spot64_{version}_amd64.deb",
}


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    state: str


@dataclass(frozen=True)
class Release:
    tag: str
    url: str
    draft: bool
    prerelease: bool
    published_at: str | None
    assets: tuple[Asset, ...]


class MetadataError(Exception):
    def __init__(self, status: str, message: str) -> None:
        self.status = status
        super().__init__(message)


def decode_release(data: object) -> Release:
    try:
        if not isinstance(data, dict):
            raise ValueError("expected release object")
        tag = data["tag_name"]
        url = data["html_url"]
        draft, prerelease = data["draft"], data["prerelease"]
        published_at, raw_assets = data["published_at"], data["assets"]
        if not (
            isinstance(tag, str)
            and bool(tag)
            and isinstance(url, str)
            and isinstance(draft, bool)
            and isinstance(prerelease, bool)
            and (published_at is None or isinstance(published_at, str))
            and isinstance(raw_assets, list)
        ):
            raise ValueError("invalid release fields")
        assets = []
        for asset in raw_assets:
            fields = (asset["name"], asset["browser_download_url"], asset["state"])
            if not all(isinstance(field, str) for field in fields):
                raise ValueError("invalid asset fields")
            assets.append(Asset(*fields))
        return Release(tag, url, draft, prerelease, published_at, tuple(assets))
    except (KeyError, TypeError, ValueError) as exc:
        raise MetadataError("UNAVAILABLE", "malformed release metadata") from exc


Lookup = Callable[[str | None], Release]


def fixture_lookup(path: Path = FIXTURE) -> Lookup:
    """None selects the recorded latest Stable; a tag selects its release."""
    data = json.loads(path.read_text(encoding="utf-8"))
    releases = {
        release.tag: release for release in map(decode_release, data["releases"])
    }

    def lookup(tag: str | None) -> Release:
        tag = data["latest"] if tag is None else tag
        if tag not in releases:
            raise MetadataError("MISSING", f"no published release for {tag} in fixture")
        return releases[tag]

    return lookup


def live_lookup() -> Lookup:
    """Metadata GETs only; no retries or asset requests.

    Anonymous by default. When GH_TOKEN or GITHUB_TOKEN is set (GH_TOKEN first,
    as in the gh CLI), it authenticates the same read-only requests, because
    hosted CI runners share the anonymous rate limit. Messages never include it.
    """
    remaining = 4
    headers = {"Accept": "application/vnd.github+json"}
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
    malformed = bool(token) and not all("!" <= char <= "~" for char in token)
    if token and not malformed:
        headers["Authorization"] = f"Bearer {token}"

    def lookup(tag: str | None) -> Release:
        nonlocal remaining
        if malformed:
            raise MetadataError(
                "UNAVAILABLE", "GitHub token contains invalid characters"
            )
        if remaining == 0:
            raise MetadataError("UNAVAILABLE", "metadata request limit reached")
        remaining -= 1
        endpoint = API + ("/latest" if tag is None else "/tags/" + quote(tag, safe=""))
        request = Request(endpoint, headers=headers)
        try:
            with urlopen(request, timeout=8) as response:
                content = response.read(1_000_001)
            if len(content) > 1_000_000:
                raise MetadataError(
                    "UNAVAILABLE", "release metadata exceeds size limit"
                )
            return decode_release(json.loads(content))
        except HTTPError as exc:
            if exc.code == 404:
                raise MetadataError("MISSING", f"{endpoint}: HTTP 404") from exc
            rejected = " (token rejected)" if exc.code == 401 and token else ""
            raise MetadataError(
                "UNAVAILABLE", f"{endpoint}: HTTP {exc.code}{rejected}"
            ) from exc
        except (URLError, OSError, ValueError, HTTPException) as exc:
            raise MetadataError("UNAVAILABLE", f"{endpoint}: {exc}") from exc

    return lookup


@dataclass(frozen=True)
class Finding:
    status: str
    message: str


def asset_url(tag: str, name: str) -> str:
    return f"{RELEASES}/download/{tag}/{name}"


def installer_url(tag: str, platform: str) -> str:
    return asset_url(tag, INSTALLERS[platform].format(version=tag[1:]))


class ReleaseCheck:
    def __init__(self, lookup: Lookup) -> None:
        self.lookup = lookup
        self.metadata: dict[str | None, Release | None] = {}
        self.findings: list[Finding] = []
        self.link_count = 0

    def report(self, status: str, message: str) -> None:
        finding = Finding(status, message)
        if finding not in self.findings:
            self.findings.append(finding)

    def stable(self, tag: str | None = None) -> Release | None:
        if tag in self.metadata:
            return self.metadata[tag]
        label = tag or "latest Stable"
        self.metadata[tag] = None
        try:
            release = self.lookup(tag)
        except MetadataError as exc:
            self.report(exc.status, f"{label}: {exc}")
            return None
        if (
            tag is not None and tag != release.tag
        ) or release.url != f"{RELEASES}/tag/{release.tag}":
            self.report(
                "MISSING", f"{label}: metadata does not identify the requested release"
            )
        elif release.draft or not release.published_at:
            self.report("MISSING", f"{label}: {release.tag} is not published")
        elif release.prerelease:
            self.report(
                "WRONG_CHANNEL", f"{label}: {release.tag} is a pre-release, not Stable"
            )
        else:
            self.metadata[tag] = release
            if tag is None:
                self.metadata[release.tag] = release
            return release
        return None

    def check_asset(self, release: Release, name: str, url: str) -> None:
        if not any(
            asset.name == name and asset.url == url and asset.state == "uploaded"
            for asset in release.assets
        ):
            self.report("MISSING", f"{release.tag}: no uploaded asset with URL {url}")

    def check_link(self, page: str, link: str) -> None:
        parsed = urlsplit(link)
        base = urlsplit(RELEASES)
        if parsed.netloc != base.netloc or not (
            parsed.path == base.path or parsed.path.startswith(base.path + "/")
        ):
            return
        self.link_count += 1
        if parsed.scheme != "https" or parsed.query:
            self.report("INVALID_LINK", f"{page}: unexpected release URL {link}")
            return
        suffix = parsed.path[len(base.path) :].strip("/").split("/")
        if suffix in ([""], ["latest"]):
            # The catalog includes all channels; /latest selects only Stable.
            self.stable()
        elif len(suffix) == 2 and suffix[0] == "tag":
            self.stable(suffix[1])
        elif len(suffix) == 3 and suffix[0] == "download":
            release = self.stable(suffix[1])
            if release is not None:
                self.check_asset(release, suffix[2], link)
        else:
            self.report("INVALID_LINK", f"{page}: unsupported release URL {link}")

    def check_landing(
        self, installers: list[tuple[str, str]], fallbacks: list[str], notes: list[str]
    ) -> None:
        if len(fallbacks) != 2 or any(link != LATEST for link in fallbacks):
            self.report(
                "INVALID_LINK",
                "hero and footer downloads must fall back to latest Stable",
            )
        if notes != [LATEST]:
            self.report("INVALID_LINK", "release notes must link to latest Stable")
        release = self.stable()
        if release is not None:
            for platform, pattern in INSTALLERS.items():
                name = pattern.format(version=release.tag[1:])
                self.check_asset(release, name, installer_url(release.tag, platform))
        for platform in INSTALLERS:
            urls = [url for key, url in installers if key == platform]
            if len(urls) != 1:
                self.report(
                    "INVALID_LINK",
                    f"expected one {platform} installer link; found {len(urls)}",
                )
                continue
            link = urls[0]
            tag = link.removeprefix(RELEASES + "/download/").split("/", 1)[0]
            if (
                not tag.startswith("v")
                or len(tag) < 2
                or link != installer_url(tag, platform)
            ):
                self.report("INVALID_LINK", f"{platform}: invalid installer URL {link}")
            elif release is not None and tag != release.tag:
                self.report(
                    "STALE",
                    f"{platform}: expected {installer_url(release.tag, platform)}, got {link}",
                )
        for key, _ in installers:
            if key not in INSTALLERS:
                self.report("INVALID_LINK", f"unsupported platform {key}")

    def finish(self) -> int:
        for finding in self.findings:
            print(f"{finding.status}: {finding.message}")
        if any(finding.status != "UNAVAILABLE" for finding in self.findings):
            return 1
        if self.findings:
            return 2
        release = self.metadata[None]
        assert release is not None
        print(
            f"PASS: {self.link_count} release links; Stable {release.tag}, all {len(INSTALLERS)} platform installers uploaded."
        )
        return 0
