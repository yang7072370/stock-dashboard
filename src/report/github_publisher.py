"""Pure-Python GitHub Pages static site publisher (no local `git` required)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

import requests
import yaml

logger = logging.getLogger("github_publisher")

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
API_BASE = "https://api.github.com"


def load_dotenv(env_path: Path) -> dict[str, str]:
    """Minimal .env parser (KEY=VALUE lines, ignores comments)."""
    vals: dict[str, str] = {}
    if not env_path.exists():
        return vals
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            vals[k] = v
    return vals


def git_blob_sha(content: bytes) -> str:
    """Compute the exact Git blob SHA-1 used by GitHub Contents API to skip unchanged files."""
    header = f"blob {len(content)}\0".encode("utf-8")
    return hashlib.sha1(header + content).hexdigest()


class GitHubPagesPublisher:
    def __init__(
        self,
        token: str,
        owner: str,
        repo: str = "stock-dashboard",
        branch: str = "main",
        session: requests.Session | None = None,
    ) -> None:
        self.token = token.strip()
        self.owner = owner.strip()
        self.repo = repo.strip()
        self.branch = branch.strip() or "main"
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "tw-us-stock-screener",
            }
        )

    @property
    def pages_url(self) -> str:
        return f"https://{self.owner}.github.io/{self.repo}/"

    def ensure_repo(self) -> dict[str, Any]:
        """Ensure target repository exists; create a public repo if missing."""
        r = self.session.get(f"{API_BASE}/repos/{self.owner}/{self.repo}", timeout=20)
        if r.status_code == 200:
            return r.json()
        if r.status_code != 404:
            raise RuntimeError(f"GitHub repo lookup failed ({r.status_code}): {r.text}")

        # Verify authenticated user matches owner (for /user/repos creation)
        create_resp = self.session.post(
            f"{API_BASE}/user/repos",
            json={
                "name": self.repo,
                "description": "AI TW/US Dual-Track Stock Screener Mobile Dashboard",
                "private": False,
                "auto_init": True,
            },
            timeout=25,
        )
        if create_resp.status_code not in (200, 201):
            raise RuntimeError(
                f"Failed to create repo {self.owner}/{self.repo} ({create_resp.status_code}): {create_resp.text}"
            )
        logger.info("Created GitHub repository: %s/%s", self.owner, self.repo)
        return create_resp.json()

    def _upload_file_if_changed(self, remote_path: str, content: bytes, message: str) -> str:
        url = f"{API_BASE}/repos/{self.owner}/{self.repo}/contents/{remote_path}"
        local_sha = git_blob_sha(content)
        existing_sha: str | None = None

        r = self.session.get(url, params={"ref": self.branch}, timeout=20)
        if r.status_code == 200:
            data = r.json()
            existing_sha = data.get("sha")
            if existing_sha == local_sha:
                return "unchanged"
        elif r.status_code not in (404,):
            raise RuntimeError(f"GitHub GET {remote_path} failed ({r.status_code}): {r.text}")

        payload: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": self.branch,
        }
        if existing_sha:
            payload["sha"] = existing_sha

        put_resp = self.session.put(url, json=payload, timeout=30)
        if put_resp.status_code not in (200, 201):
            raise RuntimeError(f"GitHub PUT {remote_path} failed ({put_resp.status_code}): {put_resp.text}")
        return "updated" if existing_sha else "created"

    def ensure_pages_enabled(self) -> str:
        url = f"{API_BASE}/repos/{self.owner}/{self.repo}/pages"
        r = self.session.get(url, timeout=20)
        if r.status_code == 200:
            return r.json().get("html_url") or self.pages_url

        enable = self.session.post(
            url,
            json={"source": {"branch": self.branch, "path": "/"}},
            timeout=25,
        )
        if enable.status_code in (200, 201, 409):
            try:
                return enable.json().get("html_url") or self.pages_url
            except Exception:
                return self.pages_url
        logger.warning("Could not auto-enable GitHub Pages (%s): %s", enable.status_code, enable.text)
        return self.pages_url

    def publish_directory(self, site_dir: Path, commit_label: str = "Update dashboard") -> dict[str, Any]:
        if not site_dir.exists():
            raise FileNotFoundError(f"Site directory not found: {site_dir}")

        self.ensure_repo()

        stats = {"created": 0, "updated": 0, "unchanged": 0}
        # Ensure .nojekyll exists so GitHub Pages serves raw static assets cleanly
        st = self._upload_file_if_changed(".nojekyll", b"", f"{commit_label}: ensure .nojekyll")
        stats[st] += 1

        for local_file in sorted(site_dir.rglob("*")):
            if not local_file.is_file():
                continue
            rel = local_file.relative_to(site_dir).as_posix()
            st = self._upload_file_if_changed(
                rel,
                local_file.read_bytes(),
                f"{commit_label}: {rel}",
            )
            stats[st] += 1

        live_url = self.ensure_pages_enabled()
        return {"url": live_url, "stats": stats}


def publish_from_env(
    root_dir: Path = ROOT_DIR, commit_label: str = "Daily stock dashboard update"
) -> dict[str, Any] | None:
    """Load credentials from .env or environment variables and publish `site/` to GitHub Pages."""
    env_vals = load_dotenv(root_dir / ".env")
    token = os.environ.get("GITHUB_TOKEN") or env_vals.get("GITHUB_TOKEN", "")
    owner = os.environ.get("GITHUB_OWNER") or env_vals.get("GITHUB_OWNER", "")
    repo = os.environ.get("GITHUB_REPO") or env_vals.get("GITHUB_REPO", "stock-dashboard")
    branch = os.environ.get("GITHUB_BRANCH") or env_vals.get("GITHUB_BRANCH", "main")

    if not token or not owner or token.startswith("YOUR_") or owner.startswith("YOUR_"):
        logger.warning("GitHub publish skipped: GITHUB_TOKEN or GITHUB_OWNER not configured in .env")
        return None

    pub = GitHubPagesPublisher(token=token, owner=owner, repo=repo, branch=branch)
    result = pub.publish_directory(root_dir / "site", commit_label=commit_label)

    # Persist mobile_dashboard_url into config/settings.yaml if changed
    settings_path = root_dir / "config" / "settings.yaml"
    if settings_path.exists():
        cfg = yaml.safe_load(settings_path.read_text(encoding="utf-8")) or {}
        if cfg.get("report", {}).get("mobile_dashboard_url") != result["url"]:
            cfg.setdefault("report", {})["mobile_dashboard_url"] = result["url"]
            settings_path.write_text(
                yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
    return result


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    res = publish_from_env()
    print(json.dumps(res or {"status": "not_configured"}, ensure_ascii=False, indent=2))
