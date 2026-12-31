#!/usr/bin/env python3
"""Apply open Vodka Continued PR #798 and PR #799 if not already present on main."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

USER_AGENT = "rdna3-auto-builds/1.0 (curl-compatible)"
PR_798_DIFF_URL = "https://git.gtahub.st/ClemEsBot1/vodka-continued/pulls/798.diff"
PR_799_DIFF_URL = "https://git.gtahub.st/ClemEsBot1/vodka-continued/pulls/799.diff"


def download_diff(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    if not data.startswith(b"diff --git "):
        raise RuntimeError(f"Unexpected diff content from {url} ({len(data)} bytes)")
    dest.write_bytes(data)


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
            download_diff(PR_798_DIFF_URL, diff_798)
            status = apply_diff(
                repo,
                diff_798,
                ["docs/*", "crates/larp-gpu/tests/*", "crates/larp-shader/tests/*"],
            )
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
            download_diff(PR_799_DIFF_URL, diff_799)
            status = apply_diff(repo, diff_799, ["docs/*"])
            print(f"PR #799: {status}.")
            summary["pr_799_plain_raster_cables"] = status
        verify_pr_799(repo)

    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    sys.exit(main())
