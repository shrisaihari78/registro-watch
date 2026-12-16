"""Keep the (encrypted) database on a `data` branch of the GitHub repo, so it survives between Actions runs.

Only ciphertext is ever committed. The branch holds a single commit that is rewritten on each save.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

BRANCH, FILE = "data", "registro.db.enc"


def _remote() -> str:
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if tok and repo:
        return f"https://x-access-token:{tok}@github.com/{repo}.git"
    return subprocess.check_output(["git", "remote", "get-url", "origin"], text=True).strip()


class Persist:
    def __init__(self, remote: Optional[str] = None, workdir: Optional[Path] = None):
        self.remote = remote or _remote()
        self.dir = Path(workdir or tempfile.mkdtemp(prefix="data-"))
        self.exists = False

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        # token-bearing URLs must never reach logs, so capture all output
        return subprocess.run(["git", "-c", "user.name=bot", "-c", "user.email=bot@users.noreply.github.com", *args],
                              cwd=self.dir, check=check, capture_output=True, text=True)

    def pull(self) -> Optional[bytes]:
        r = subprocess.run(["git", "clone", "--quiet", "--depth", "1", "--branch", BRANCH, self.remote, str(self.dir)],
                           capture_output=True, text=True)
        if r.returncode == 0 and (self.dir / FILE).exists():
            self.exists = True
            return (self.dir / FILE).read_bytes()
        subprocess.run(["rm", "-rf", str(self.dir)])
        self.dir.mkdir(parents=True)
        self._git("init", "--quiet", "-b", BRANCH)
        self._git("remote", "add", "origin", self.remote)
        return None

    def save(self, blob: bytes) -> None:
        (self.dir / FILE).write_bytes(blob)
        self._git("add", FILE)
        self._git("commit", "--quiet", "--amend" if self.exists else "-m", *(["--no-edit"] if self.exists else ["data"]))
        self._git("push", "--quiet", "--force", "origin", f"HEAD:{BRANCH}")
        self.exists = True
