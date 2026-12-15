"""Bootstrap & push source code (main) + static site (gh-pages) via GitHub REST API."""

from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
from typing import Any

import requests

from src.report.github_publisher import API_BASE, GitHubPagesPublisher, git_blob_sha, load_dotenv

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("push_cloud_repo")

ROOT_DIR = Path(__file__).resolve().parent.parent.parent

# Strict allowlist of source paths safe to publish to the GitHub repository (NEVER .env or data/)
CODE_ALLOWLIST = [
    ".gitignore",
    "README.md",
    "requirements.txt",
    "config/settings.yaml",
    "config/sector_mapping.yaml",
    "config/watchlist.yaml",
    "config/macro_indicators.yaml",
]
CODE_DIRS = ["src", "tests"]
WORKFLOW_PATH = ".github/workflows/daily_screener.yml"


def ensure_branch(pub: GitHubPagesPublisher, branch_name: str, from_branch: str = "main") -> None:
    r = pub.session.get(f"{API_BASE}/repos/{pub.owner}/{pub.repo}/git/ref/heads/{branch_name}", timeout=20)
    if r.status_code == 200:
        return
    base_ref = pub.session.get(f"{API_BASE}/repos/{pub.owner}/{pub.repo}/git/ref/heads/{from_branch}", timeout=20)
    base_ref.raise_for_status()
    sha = base_ref.json()["object"]["sha"]
    create = pub.session.post(
        f"{API_BASE}/repos/{pub.owner}/{pub.repo}/git/refs",
        json={"ref": f"refs/heads/{branch_name}", "sha": sha},
        timeout=20,
    )
    if create.status_code not in (200, 201):
        raise RuntimeError(f"Failed creating branch {branch_name}: {create.status_code} {create.text}")
    logger.info("Created branch %s from %s", branch_name, from_branch)


def set_pages_branch(pub: GitHubPagesPublisher, branch_name: str = "gh-pages") -> str:
    url = f"{API_BASE}/repos/{pub.owner}/{pub.repo}/pages"
    r = pub.session.put(url, json={"source": {"branch": branch_name, "path": "/"}}, timeout=25)
    if r.status_code in (200, 201, 204):
        logger.info("GitHub Pages source switched to branch '%s'", branch_name)
        return pub.pages_url
    # Fallback POST if not enabled yet
    r2 = pub.session.post(url, json={"source": {"branch": branch_name, "path": "/"}}, timeout=25)
    if r2.status_code in (200, 201, 409):
        return pub.pages_url
    logger.warning("Could not switch Pages branch (%s): %s", r.status_code, r.text)
    return pub.pages_url


def collect_safe_code_files(root_dir: Path) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for rel in CODE_ALLOWLIST:
        p = root_dir / rel
        if p.is_file():
            files.append((rel, p))
    for d in CODE_DIRS:
        base = root_dir / d
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            if "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            files.append((p.relative_to(root_dir).as_posix(), p))
    return files


def push_all(root_dir: Path = ROOT_DIR, include_site: bool = False) -> dict[str, Any]:
    env_vals = load_dotenv(root_dir / ".env")
    token = os.environ.get("GITHUB_TOKEN") or env_vals.get("GITHUB_TOKEN", "")
    owner = os.environ.get("GITHUB_OWNER") or env_vals.get("GITHUB_OWNER", "")
    repo = os.environ.get("GITHUB_REPO") or env_vals.get("GITHUB_REPO", "stock-dashboard")
    if not token or not owner:
        raise RuntimeError("Missing GITHUB_TOKEN or GITHUB_OWNER in .env")

    # 1. Ensure gh-pages branch exists
    main_pub = GitHubPagesPublisher(token=token, owner=owner, repo=repo, branch="main")
    main_pub.ensure_repo()
    ensure_branch(main_pub, "gh-pages", from_branch="main")

    site_stats: dict[str, int] = {}
    live_url = main_pub.pages_url
    if include_site:
        pages_pub = GitHubPagesPublisher(token=token, owner=owner, repo=repo, branch="gh-pages")
        site_res = pages_pub.publish_directory(root_dir / "site", commit_label="Sync mobile dashboard to gh-pages")
        site_stats = site_res["stats"]
        live_url = set_pages_branch(pages_pub, "gh-pages")

    # 2. Push safe source code files to main branch
    code_stats = {"created": 0, "updated": 0, "unchanged": 0}
    for rel, path in collect_safe_code_files(root_dir):
        st = main_pub._upload_file_if_changed(rel, path.read_bytes(), f"chore: sync {rel}")
        code_stats[st] += 1

    # 3. Attempt pushing workflow file (.github/workflows/daily_screener.yml)
    wf_file = root_dir / WORKFLOW_PATH
    wf_status = "missing"
    wf_error = ""
    if wf_file.is_file():
        try:
            wf_status = main_pub._upload_file_if_changed(
                WORKFLOW_PATH,
                wf_file.read_bytes(),
                "ci: add weekday 08:15 Taipei cloud stock screener workflow",
            )
        except Exception as exc:
            wf_status = "needs_workflow_scope"
            wf_error = str(exc)
            logger.warning("Workflow push requires `workflow` scope on token: %s", exc)

    return {
        "repo": f"https://github.com/{owner}/{repo}",
        "pages_url": live_url,
        "gh_pages_stats": site_stats,
        "main_code_stats": code_stats,
        "workflow_status": wf_status,
        "workflow_error": wf_error,
    }


if __name__ == "__main__":
    print(json.dumps(push_all(), ensure_ascii=False, indent=2))
