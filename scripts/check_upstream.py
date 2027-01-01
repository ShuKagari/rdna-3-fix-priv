#!/usr/bin/env python3
"""Check upstream versions/commits for Vodka Continued, Tequila, and Suspect Native.

Compares upstream state against published GitHub Releases of the current repository
so the workflow only rebuilds ports that have updated upstream. Also tracks open
Vodka PR #798/#799 head SHAs, resolves upstream SHA256SUMS.txt URLs, queries only
selected ports, and isolates per-port check failures.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = "rdna3-auto-builds/1.0 (curl-compatible)"
STATE_MARKER_RE = re.compile(r"<!--\s*upstream-state:\s*(\{.*?\})\s*-->", re.DOTALL)

VODKA_REPO_URL = "https://git.gtahub.st/ClemEsBot1/vodka-continued.git"
VODKA_RELEASES_API = "https://git.gtahub.st/api/v1/repos/ClemEsBot1/vodka-continued/releases?limit=20"
VODKA_PR_API = "https://git.gtahub.st/api/v1/repos/ClemEsBot1/vodka-continued/pulls/{number}"
LEGACY_VODKA_PR798_SHA = "9d72467"
LEGACY_VODKA_PR799_SHA = "0054e48"

TEQUILA_REPO_URL = "https://github.com/recompdev/tequila.git"
TEQUILA_LATEST_API = "https://api.github.com/repos/recompdev/tequila/releases/latest"
TEQUILA_LATEST_URL = "https://github.com/recompdev/tequila/releases/latest"

SUSPECT_LATEST_API = "https://api.github.com/repos/DKSus17/Suspect/releases/latest"
SUSPECT_RELEASES_API = "https://api.github.com/repos/DKSus17/Suspect/releases?per_page=10"
SUSPECT_LATEST_URL = "https://github.com/DKSus17/Suspect/releases/latest"
SUSPECT_SOURCE_RE = re.compile(r"^Suspect-Native-(.+)-source\.zip$")


def http_get_json(url: str, *, github_auth: bool = False) -> tuple[Any, Any]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if github_auth:
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw), resp.headers


def http_get_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def resolve_redirect_tag(url: str) -> str:
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        resp = opener.open(req, timeout=30)
        location = resp.headers.get("Location", "")
    except urllib.error.HTTPError as err:
        if err.code in (301, 302, 303, 307, 308):
            location = err.headers.get("Location", "")
        else:
            raise
    if "/tag/" not in location:
        raise RuntimeError(f"Expected redirect to /tag/ from {url}, got {location!r}")
    return location.rstrip("/").rsplit("/tag/", 1)[-1]


def git_ls_remote_head(repo_url: str, ref: str = "refs/heads/main") -> str:
    proc = subprocess.run(
        ["git", "ls-remote", repo_url, ref],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-remote failed for {repo_url} ({ref}): {proc.stderr.strip()}")
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == ref and re.fullmatch(r"[0-9a-f]{40}", parts[0]):
            return parts[0]
    raise RuntimeError(f"Could not find 40-char SHA for {ref} in {repo_url}: {proc.stdout!r}")


def fetch_vodka_pr_sha(number: int) -> str:
    try:
        data, _ = http_get_json(VODKA_PR_API.format(number=number))
        head_sha = ((data or {}).get("head") or {}).get("sha") or ""
        if re.fullmatch(r"[0-9a-f]{7,40}", head_sha):
            return head_sha[:7]
    except Exception:
        pass
    return "unknown"


def _find_asset_url(assets: list[dict[str, Any]], filename: str) -> str:
    for asset in assets or []:
        if asset.get("name") == filename and asset.get("browser_download_url"):
            return str(asset["browser_download_url"])
    return ""


def resolve_vodka() -> dict[str, str]:
    commit_sha = git_ls_remote_head(VODKA_REPO_URL, "refs/heads/main")
    short_sha = commit_sha[:7]
    pr798_sha = fetch_vodka_pr_sha(798)
    pr799_sha = fetch_vodka_pr_sha(799)

    releases, _ = http_get_json(VODKA_RELEASES_API)
    if not isinstance(releases, list):
        raise RuntimeError(f"Unexpected Vodka releases API response: {type(releases).__name__}")

    def pick_release(allow_prerelease: bool) -> dict[str, str] | None:
        for rel in releases:
            if rel.get("draft"):
                continue
            if not allow_prerelease and rel.get("prerelease"):
                continue
            assets = rel.get("assets") or []
            zip_url = _find_asset_url(assets, "vodka-continued-win64.zip")
            if zip_url:
                return {
                    "tag_name": rel["tag_name"],
                    "zip_url": zip_url,
                    "sums_url": _find_asset_url(assets, "SHA256SUMS.txt"),
                }
        return None

    picked = pick_release(allow_prerelease=False) or pick_release(allow_prerelease=True)
    if not picked:
        raise RuntimeError("Could not find a Vodka Continued release with vodka-continued-win64.zip")

    official_tag = picked["tag_name"]
    version = official_tag.removeprefix("vodka-continued-").lstrip("v")
    release_tag = f"vodka-continued-{version}-{short_sha}"
    upstream_key = f"{commit_sha}|pr798:{pr798_sha}|pr799:{pr799_sha}"
    return {
        "port": "vodka",
        "commit": commit_sha,
        "upstream_key": upstream_key,
        "pr798_sha": pr798_sha,
        "pr799_sha": pr799_sha,
        "version": version,
        "official_tag": official_tag,
        "official_url": picked["zip_url"],
        "sums_url": picked["sums_url"],
        "launcher_url": "",
        "source_name": "",
        "release_tag": release_tag,
    }


def resolve_tequila() -> dict[str, str]:
    commit_sha = git_ls_remote_head(TEQUILA_REPO_URL, "refs/heads/main")
    short_sha = commit_sha[:7]

    official_tag = ""
    zip_url = ""
    sums_url = ""
    try:
        rel, _ = http_get_json(TEQUILA_LATEST_API, github_auth=True)
        official_tag = rel["tag_name"]
        assets = rel.get("assets") or []
        zip_url = _find_asset_url(assets, "tequila-win64.zip")
        sums_url = _find_asset_url(assets, "SHA256SUMS.txt")
        if not zip_url:
            raise RuntimeError(f"Tequila release {official_tag} is missing tequila-win64.zip")
    except urllib.error.HTTPError as err:
        if err.code not in (403, 429):
            raise
        # Fallback for unauthenticated rate-limited local checks.
        official_tag = resolve_redirect_tag(TEQUILA_LATEST_URL)
        base = f"https://github.com/recompdev/tequila/releases/download/{official_tag}"
        zip_url = f"{base}/tequila-win64.zip"
        sums_url = f"{base}/SHA256SUMS.txt"

    version = official_tag.lstrip("v")
    release_tag = f"tequila-{official_tag}-{short_sha}"
    return {
        "port": "tequila",
        "commit": commit_sha,
        "upstream_key": commit_sha,
        "pr798_sha": "",
        "pr799_sha": "",
        "version": version,
        "official_tag": official_tag,
        "official_url": zip_url,
        "sums_url": sums_url,
        "launcher_url": "",
        "source_name": "",
        "release_tag": release_tag,
    }


def _extract_suspect_from_assets(
    official_tag: str, assets: list[dict[str, Any]]
) -> tuple[str, str, str, str, str]:
    source_name = ""
    source_url = ""
    native_version = ""
    launcher_url = ""
    sums_url = ""
    for asset in assets:
        name = asset.get("name") or ""
        url = asset.get("browser_download_url") or ""
        if not url:
            continue
        match = SUSPECT_SOURCE_RE.match(name)
        if match and not source_url:
            source_name = name
            source_url = url
            native_version = match.group(1)
        elif name == "Suspect-Launcher.exe" and not launcher_url:
            launcher_url = url
        elif name == "SHA256SUMS.txt" and not sums_url:
            sums_url = url
    if not source_url:
        raise RuntimeError(f"Suspect release {official_tag} has no Suspect-Native-*-source.zip asset")
    return source_name, source_url, native_version, launcher_url, sums_url


def _scrape_expanded_assets(tag: str) -> list[dict[str, Any]]:
    html = http_get_text(f"https://github.com/DKSus17/Suspect/releases/expanded_assets/{tag}")
    paths = sorted(set(re.findall(r'/DKSus17/Suspect/releases/download/[^"]+', html)))
    return [
        {
            "name": path.rsplit("/", 1)[-1],
            "browser_download_url": f"https://github.com{path}",
        }
        for path in paths
    ]


def resolve_suspect() -> dict[str, str]:
    try:
        rel, _ = http_get_json(SUSPECT_LATEST_API, github_auth=True)
        official_tag = rel["tag_name"]
        source_name, source_url, native_version, launcher_url, sums_url = _extract_suspect_from_assets(
            official_tag, rel.get("assets") or []
        )
        if not launcher_url:
            recent, _ = http_get_json(SUSPECT_RELEASES_API, github_auth=True)
            for item in recent or []:
                if item.get("draft"):
                    continue
                launcher_url = _find_asset_url(item.get("assets") or [], "Suspect-Launcher.exe")
                if launcher_url:
                    break
    except urllib.error.HTTPError as err:
        if err.code not in (403, 429):
            raise
        # Fallback for unauthenticated rate-limited local checks.
        official_tag = resolve_redirect_tag(SUSPECT_LATEST_URL)
        assets = _scrape_expanded_assets(official_tag)
        source_name, source_url, native_version, launcher_url, sums_url = _extract_suspect_from_assets(
            official_tag, assets
        )

    if not launcher_url:
        raise RuntimeError(f"Could not locate Suspect-Launcher.exe for Suspect release {official_tag}")

    upstream_key = f"{official_tag}:{source_name}"
    if official_tag.lstrip("v") == native_version:
        release_tag = f"suspect-native-{official_tag}"
    else:
        release_tag = f"suspect-native-{native_version}-{official_tag}"
    return {
        "port": "suspect",
        "commit": upstream_key,
        "upstream_key": upstream_key,
        "pr798_sha": "",
        "pr799_sha": "",
        "version": native_version,
        "official_tag": official_tag,
        "official_url": source_url,
        "sums_url": sums_url,
        "launcher_url": launcher_url,
        "source_name": source_name,
        "release_tag": release_tag,
    }


def _next_link(headers: Any) -> str | None:
    if headers is None:
        return None
    link = headers.get("Link") or headers.get("link") or ""
    for part in link.split(","):
        if 'rel="next"' in part:
            match = re.search(r"<([^>]+)>", part)
            if match:
                return match.group(1)
    return None


def fetch_existing_releases(
    repo: str | None, existing_file: str | None, no_repo_state: bool
) -> list[dict[str, Any]]:
    if no_repo_state:
        return []
    if existing_file:
        data = json.loads(Path(existing_file).read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise RuntimeError(f"Expected JSON list in {existing_file}")
        return data
    if not repo:
        raise RuntimeError("Missing --repo / GITHUB_REPOSITORY (or pass --no-repo-state / --existing-releases-file)")

    releases: list[dict[str, Any]] = []
    url: str | None = f"https://api.github.com/repos/{repo}/releases?per_page=100"
    while url:
        page, headers = http_get_json(url, github_auth=True)
        if not isinstance(page, list):
            raise RuntimeError(f"Unexpected releases API response for {repo}: {type(page).__name__}")
        releases.extend(r for r in page if not r.get("draft"))
        url = _next_link(headers)
    return releases


def is_already_built(info: dict[str, str], existing: list[dict[str, Any]]) -> tuple[bool, str]:
    target_tag = info["release_tag"]
    target_port = info["port"]
    target_key = info["upstream_key"]

    tag_matched_without_marker = False
    for rel in existing:
        if rel.get("draft"):
            continue
        body = rel.get("body") or ""
        found_port_marker = False
        for match in STATE_MARKER_RE.finditer(body):
            try:
                state = json.loads(match.group(1))
            except json.JSONDecodeError:
                continue
            if state.get("port") != target_port:
                continue
            found_port_marker = True
            existing_key = str(state.get("upstream_key") or "")
            if existing_key == target_key:
                return True, f"matched upstream-state marker in release {rel.get('tag_name')}"
            # Backward compatibility for the initial vodka-continued-1.1.5-c978c88 release
            # published before PR #798/#799 head SHAs were appended to upstream_key.
            if (
                target_port == "vodka"
                and "|pr798:" not in existing_key
                and existing_key == info["commit"]
                and info.get("pr798_sha") == LEGACY_VODKA_PR798_SHA
                and info.get("pr799_sha") == LEGACY_VODKA_PR799_SHA
            ):
                return True, f"matched legacy upstream-state marker in release {rel.get('tag_name')} (PRs unchanged)"
        if rel.get("tag_name") == target_tag and not found_port_marker:
            tag_matched_without_marker = True

    if tag_matched_without_marker:
        return True, f"matched release tag {target_tag}"
    return False, "no matching release found"


def parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def empty_port_info(port: str, reason: str, *, error: str = "") -> dict[str, Any]:
    return {
        "port": port,
        "commit": "",
        "upstream_key": "",
        "pr798_sha": "",
        "pr799_sha": "",
        "version": "",
        "official_tag": "",
        "official_url": "",
        "sums_url": "",
        "launcher_url": "",
        "source_name": "",
        "release_tag": "",
        "needed": False,
        "reason": reason,
        "error": error,
    }


def sanitize_single_line(text: str) -> str:
    return " ".join(str(text).split())


def write_step_summary(path: Path, results: dict[str, dict[str, Any]], errors: list[str]) -> None:
    lines = [
        "## Upstream Check Summary",
        "",
        "| Port | Needed | Release Tag | Official Tag | Upstream Key | Reason |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for port in ("vodka", "tequila", "suspect"):
        p = results[port]
        tag = f"`{p['release_tag']}`" if p["release_tag"] else "—"
        off = f"`{p['official_tag']}`" if p["official_tag"] else "—"
        key = f"`{p['upstream_key']}`" if p["upstream_key"] else "—"
        reason = sanitize_single_line(p["reason"]).replace("|", "\\|")
        lines.append(f"| {port} | {p['needed']} | {tag} | {off} | {key} | {reason} |")
    if errors:
        lines.extend(["", "### Degraded / Failed Checks"])
        for err in errors:
            lines.append(f"- {sanitize_single_line(err)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ports", choices=["all", "vodka", "tequila", "suspect"], default="all")
    parser.add_argument("--force-rebuild", default="false")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--existing-releases-file")
    parser.add_argument("--no-repo-state", action="store_true")
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))
    parser.add_argument("--step-summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    parser.add_argument("--json", action="store_true", help="Print full JSON result to stdout")
    args = parser.parse_args()

    force = parse_bool(args.force_rebuild)
    selected = ["vodka", "tequila", "suspect"] if args.ports == "all" else [args.ports]

    existing = fetch_existing_releases(args.repo, args.existing_releases_file, args.no_repo_state)
    resolvers = {
        "vodka": resolve_vodka,
        "tequila": resolve_tequila,
        "suspect": resolve_suspect,
    }

    results: dict[str, dict[str, Any]] = {}
    outputs: list[tuple[str, str]] = []
    errors: list[str] = []
    any_needed = False
    selected_succeeded = 0

    for port in ("vodka", "tequila", "suspect"):
        if port not in selected:
            info = empty_port_info(port, f"not selected (ports={args.ports})")
        else:
            try:
                info = resolvers[port]()
                selected_succeeded += 1
                built, reason = is_already_built(info, existing)
                if force:
                    needed = True
                    reason = f"forced rebuild ({reason})"
                else:
                    needed = not built
                any_needed = any_needed or needed
                info["needed"] = needed
                info["reason"] = reason
                info["error"] = ""
            except Exception as exc:
                err_msg = f"{port}: {sanitize_single_line(str(exc))}"
                errors.append(err_msg)
                info = empty_port_info(port, f"check failed: {exc}", error=err_msg)
        results[port] = info

        outputs.extend([
            (f"{port}_needed", "true" if info["needed"] else "false"),
            (f"{port}_commit", sanitize_single_line(info["commit"])),
            (f"{port}_upstream_key", sanitize_single_line(info["upstream_key"])),
            (f"{port}_version", sanitize_single_line(info["version"])),
            (f"{port}_official_tag", sanitize_single_line(info["official_tag"])),
            (f"{port}_official_url", sanitize_single_line(info["official_url"])),
            (f"{port}_sums_url", sanitize_single_line(info["sums_url"])),
            (f"{port}_release_tag", sanitize_single_line(info["release_tag"])),
        ])
        if port == "vodka":
            outputs.extend([
                ("vodka_pr798_sha", sanitize_single_line(info["pr798_sha"])),
                ("vodka_pr799_sha", sanitize_single_line(info["pr799_sha"])),
            ])
        elif port == "suspect":
            outputs.extend([
                ("suspect_launcher_url", sanitize_single_line(info["launcher_url"])),
                ("suspect_source_name", sanitize_single_line(info["source_name"])),
            ])

    had_errors = bool(errors)
    outputs.extend([
        ("any_needed", "true" if any_needed else "false"),
        ("had_errors", "true" if had_errors else "false"),
        ("check_errors", "; ".join(errors)),
    ])

    if args.github_output:
        out_path = Path(args.github_output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("a", encoding="utf-8") as fh:
            for key, value in outputs:
                if "\n" in value or "\r" in value:
                    raise RuntimeError(f"Refusing multiline value for GITHUB_OUTPUT key {key}")
                fh.write(f"{key}={value}\n")

    if args.step_summary:
        write_step_summary(Path(args.step_summary), results, errors)

    if args.json:
        print(
            json.dumps(
                {
                    "any_needed": any_needed,
                    "had_errors": had_errors,
                    "errors": errors,
                    "ports": results,
                },
                indent=2,
            )
        )
    else:
        for port in ("vodka", "tequila", "suspect"):
            info = results[port]
            print(
                f"[{port}] needed={info['needed']} tag={info['release_tag']} "
                f"official={info['official_tag']} key={info['upstream_key']} ({info['reason']})"
            )

    if selected_succeeded == 0 and errors:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
