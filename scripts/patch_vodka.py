#!/usr/bin/env python3
"""Apply open Vodka Continued PR #798 and PR #799 if not already present on main."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = "rdna3-auto-builds/1.0 (curl-compatible)"
PR_API_URL = "https://git.gtahub.st/api/v1/repos/ClemEsBot1/vodka-continued/pulls/{number}"
COMMITS_API_URL = (
    "https://git.gtahub.st/api/v1/repos/ClemEsBot1/vodka-continued/commits?sha={sha}&limit=100&page={page}"
)
PR_DIFF_URL = "https://git.gtahub.st/ClemEsBot1/vodka-continued/pulls/{number}.diff"

OLD_RDNA3_IDS_LINE = (
    "                0x744C | 0x747E | 0x73F0 | 0x7480 | 0x7483 | 0x7499 | 0x749F => Self::Rdna3,"
)
NEW_RDNA3_IDS_LINE = (
    "                0x73F0 | 0x7440..=0x749F | 0x15BF | 0x15C8 | 0x1900 | 0x150E | 0x1586 | 0x1114 => Self::Rdna3,"
)
HOST_POLICY_FIELD_ANCHOR = "    pub plain_raster_cables: bool,\n"
HOST_POLICY_FIELD_INSERT = (
    "    /// Snapshot for reporting. The translator owns `LARP_REZ_DEPTH` (`larp-shader/src/emit/lower.rs`).\n"
    "    pub rez_depth: bool,\n"
)
HOST_POLICY_DETECT_ANCHOR = "            glass_setting,\n"
HOST_POLICY_DETECT_INSERT = (
    "            rez_depth: match setting(\"LARP_REZ_DEPTH\").as_deref().map(|v| v.trim().to_ascii_lowercase()).as_deref() {\n"
    "                None | Some(\"\") => amd && !wine && family == GpuFamily::Rdna3,\n"
    "                Some(\"0\" | \"off\" | \"false\" | \"no\" | \"none\") => false,\n"
    "                Some(_) => true,\n"
    "            },\n"
)
HOST_POLICY_LOG_ANCHOR = "            (self.skip_amd_glass_prepass, \"skip-glass\"),\n"
HOST_POLICY_LOG_INSERT = (
    "            (self.plain_raster_cables, \"plain-raster-cables\"),\n"
    "            (self.rez_depth, \"rez-depth\"),\n"
)


def http_get_json(url: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def obtain_pr_diff(repo: Path, pr_number: int, dest: Path) -> str:
    url = PR_DIFF_URL.format(number=pr_number)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    if data.startswith(b"diff --git "):
        dest.write_bytes(data)
        return "http-diff"

    # Forgejo returns HTTP 200 with 0 bytes once a PR head is merged into its base
    # branch (e.g. next-release) even while main has not received it yet.
    pr = http_get_json(PR_API_URL.format(number=pr_number))
    base_ref = ((pr or {}).get("base") or {}).get("ref") or "next-release"
    head_sha = ((pr or {}).get("head") or {}).get("sha") or ""
    merge_pat = re.compile(rf"^Merge #{pr_number}\b")

    match_entry: dict[str, Any] | None = None
    for page in range(1, 6):
        commits = http_get_json(COMMITS_API_URL.format(sha=base_ref, page=page))
        if not isinstance(commits, list) or not commits:
            break
        for entry in commits:
            parents = entry.get("parents") or []
            if len(parents) < 2:
                continue
            parent2_sha = parents[1].get("sha") or ""
            msg = ((entry.get("commit") or {}).get("message") or "").splitlines()
            first_line = msg[0] if msg else ""
            if (head_sha and parent2_sha == head_sha) or merge_pat.match(first_line):
                match_entry = entry
                break
        if match_entry is not None:
            break

    if match_entry is None:
        raise RuntimeError(
            f"PR #{pr_number} diff from {url} was empty/invalid ({len(data)} bytes) "
            f"and no merge commit was found on {base_ref!r} (head={head_sha or 'unknown'})."
        )

    parents = match_entry["parents"]
    parent1_sha = parents[0]["sha"]
    merge_sha = match_entry["sha"]

    fetch = subprocess.run(
        ["git", "-C", str(repo), "fetch", "--depth=1", "origin", parent1_sha, merge_sha],
        capture_output=True,
        text=True,
    )
    if fetch.returncode != 0:
        raise RuntimeError(
            f"Failed to fetch merge commit {merge_sha} (parent {parent1_sha}) for PR #{pr_number}:\n"
            f"{fetch.stderr}"
        )

    diff = subprocess.run(
        ["git", "-C", str(repo), "diff", parent1_sha, merge_sha],
        capture_output=True,
    )
    if diff.returncode != 0:
        err = diff.stderr.decode("utf-8", "replace")
        raise RuntimeError(
            f"git diff {parent1_sha} {merge_sha} failed for PR #{pr_number}:\n{err}"
        )
    if not diff.stdout.startswith(b"diff --git "):
        raise RuntimeError(
            f"Unexpected git merge diff for PR #{pr_number} ({merge_sha}, {len(diff.stdout)} bytes)."
        )
    dest.write_bytes(diff.stdout)
    return f"git-merge-diff ({merge_sha[:7]})"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def apply_diff(repo: Path, diff_path: Path, fallback_excludes: list[str]) -> str:
    check = subprocess.run(
        ["git", "-C", str(repo), "apply", "--check", str(diff_path)],
        capture_output=True,
        text=True,
    )
    if check.returncode == 0:
        res = subprocess.run(
            ["git", "-C", str(repo), "apply", str(diff_path)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"git apply failed unexpectedly:\n{res.stderr}")
        return "applied"

    exclude_args = [f"--exclude={pat}" for pat in fallback_excludes]
    check_fb = subprocess.run(
        ["git", "-C", str(repo), "apply", "--check", *exclude_args, str(diff_path)],
        capture_output=True,
        text=True,
    )
    if check_fb.returncode == 0:
        res_fb = subprocess.run(
            ["git", "-C", str(repo), "apply", *exclude_args, str(diff_path)],
            capture_output=True,
            text=True,
        )
        if res_fb.returncode != 0:
            raise RuntimeError(f"git apply (code-only fallback) failed:\n{res_fb.stderr}")
        return "applied (skipped drifted docs/tests)"

    raise RuntimeError(
        f"Failed to apply {diff_path.name}.\n"
        f"Full diff error:\n{check.stderr}\n"
        f"Code-only fallback error:\n{check_fb.stderr}"
    )


def verify_pr_798(repo: Path) -> None:
    key_rs = read_text(repo / "crates/larp-shader/src/emit/key.rs")
    mod_rs = read_text(repo / "crates/larp-shader/src/emit/mod.rs")
    lower_rs = read_text(repo / "crates/larp-shader/src/emit/lower.rs")
    if "LARP_REZ_DEPTH" not in key_rs and "LARP_REZ_DEPTH" not in mod_rs:
        raise RuntimeError("Post-condition failed for PR #798: LARP_REZ_DEPTH missing from emit/key.rs and emit/mod.rs")
    for token in ("LARP_REZ_DEPTH", "0xa565_0efa_ef27_41c6", "export_own_depth"):
        if token not in lower_rs:
            raise RuntimeError(f"Post-condition failed for PR #798: {token!r} missing from emit/lower.rs")


def verify_pr_799(repo: Path) -> None:
    vendor_rs = read_text(repo / "crates/larp-gpu/src/vendor.rs")
    host_rs = read_text(repo / "crates/larp-gpu/src/pipeline/host.rs")
    if "LARP_PLAIN_RASTER_CABLES" not in vendor_rs and "LARP_PLAIN_RASTER_CABLES" not in host_rs:
        raise RuntimeError("Post-condition failed for PR #799: LARP_PLAIN_RASTER_CABLES missing from vendor.rs/host.rs")
    if "38ad582f523fd7cf" not in vendor_rs and "38ad582f523fd7cf" not in host_rs:
        raise RuntimeError("Post-condition failed for PR #799: mesh hash 38ad582f523fd7cf missing from vendor.rs/host.rs")
    if "plain_raster" not in host_rs:
        raise RuntimeError("Post-condition failed for PR #799: plain_raster missing from pipeline/host.rs")


def patch_vendor_extras(repo: Path) -> str:
    vendor_path = repo / "crates/larp-gpu/src/vendor.rs"
    text = read_text(vendor_path)
    if not text:
        print("Warning: crates/larp-gpu/src/vendor.rs not found; skipping vendor extras.")
        return "skipped (vendor.rs missing)"

    original = text
    ids_status = ""
    log_status = ""
    notes: list[str] = []

    if "0x7440..=0x749F" in text:
        ids_status = "skipped"
    elif text.count(OLD_RDNA3_IDS_LINE) == 1:
        text = text.replace(OLD_RDNA3_IDS_LINE, NEW_RDNA3_IDS_LINE, 1)
        ids_status = "applied"
    else:
        print("Warning: GpuFamily::Rdna3 PCI ID line drifted in vendor.rs; skipping PCI ID broadening.")
        ids_status = "drifted"
        notes.append("pci-ids anchor missing")

    if '"plain-raster-cables"' in text:
        log_status = "skipped"
    elif (
        text.count(HOST_POLICY_FIELD_ANCHOR) == 1
        and text.count(HOST_POLICY_DETECT_ANCHOR) == 1
        and text.count(HOST_POLICY_LOG_ANCHOR) == 1
    ):
        text = text.replace(
            HOST_POLICY_FIELD_ANCHOR,
            HOST_POLICY_FIELD_ANCHOR + HOST_POLICY_FIELD_INSERT,
            1,
        )
        text = text.replace(
            HOST_POLICY_DETECT_ANCHOR,
            HOST_POLICY_DETECT_INSERT + HOST_POLICY_DETECT_ANCHOR,
            1,
        )
        text = text.replace(
            HOST_POLICY_LOG_ANCHOR,
            HOST_POLICY_LOG_ANCHOR + HOST_POLICY_LOG_INSERT,
            1,
        )
        log_status = "applied"
    else:
        print("Warning: HostPolicy logging anchors drifted in vendor.rs; skipping quirk logging.")
        log_status = "drifted"
        notes.append("logging anchors missing")

    if text != original:
        vendor_path.write_text(text, encoding="utf-8", newline="\n")

    if ids_status == "applied" and log_status == "applied":
        print("vendor.rs RDNA 3 PCI IDs & quirk logging: applied.")
        return "applied"
    if ids_status == "skipped" and log_status == "skipped":
        print("vendor.rs RDNA 3 PCI IDs & quirk logging: already present; skipping.")
        return "skipped (already present)"
    detail = f"ids={ids_status}, logging={log_status}"
    if notes:
        detail += f"; {', '.join(notes)}"
    print(f"vendor.rs RDNA 3 PCI IDs & quirk logging: partial/skipped ({detail}).")
    return f"partial/skipped ({detail})"


def verify_vendor_extras(repo: Path) -> None:
    vendor_rs = read_text(repo / "crates/larp-gpu/src/vendor.rs")
    for token in ("0x7440..=0x749F", "pub rez_depth: bool", '"plain-raster-cables"', '"rez-depth"'):
        if token not in vendor_rs:
            raise RuntimeError(f"Post-condition failed for vendor extras: {token!r} missing from vendor.rs")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo_dir", type=Path)
    parser.add_argument("--summary-out", type=Path)
    args = parser.parse_args()

    repo = args.repo_dir.resolve()
    if not (repo / "Cargo.toml").is_file():
        raise RuntimeError(f"{repo} does not look like a Vodka Continued checkout")

    summary: dict[str, str] = {}

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)

        lower_rs = read_text(repo / "crates/larp-shader/src/emit/lower.rs")
        if "LARP_REZ_DEPTH" in lower_rs and "fn rez_depth(" in lower_rs:
            print("PR #798 already present in upstream main; skipping.")
            summary["pr_798_rez_depth"] = "skipped (already upstream)"
        else:
            diff_798 = tmp_dir / "pr798.diff"
            source = obtain_pr_diff(repo, 798, diff_798)
            status = apply_diff(
                repo,
                diff_798,
                ["docs/*", "crates/larp-gpu/tests/*", "crates/larp-shader/tests/*"],
            )
            if source != "http-diff":
                status = f"{status} via {source}"
            print(f"PR #798: {status}.")
            summary["pr_798_rez_depth"] = status
        verify_pr_798(repo)

        vendor_rs = read_text(repo / "crates/larp-gpu/src/vendor.rs")
        host_rs = read_text(repo / "crates/larp-gpu/src/pipeline/host.rs")
        combined_799 = vendor_rs + "\n" + host_rs
        if "LARP_PLAIN_RASTER_CABLES" in combined_799 and "38ad582f523fd7cf" in combined_799:
            print("PR #799 already present in upstream main; skipping.")
            summary["pr_799_plain_raster_cables"] = "skipped (already upstream)"
        else:
            diff_799 = tmp_dir / "pr799.diff"
            source = obtain_pr_diff(repo, 799, diff_799)
            status = apply_diff(repo, diff_799, ["docs/*"])
            if source != "http-diff":
                status = f"{status} via {source}"
            print(f"PR #799: {status}.")
            summary["pr_799_plain_raster_cables"] = status
        verify_pr_799(repo)

        vendor_status = patch_vendor_extras(repo)
        summary["vendor_rdna3_ids_and_logging"] = vendor_status
        if vendor_status == "applied":
            verify_vendor_extras(repo)

    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
