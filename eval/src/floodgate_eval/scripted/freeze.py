"""The freeze file and the guard on the held-out suites (PLAN.md 5.6).

Repository locations are read from `paths` at call time, so tests can point them elsewhere.
"""

import hashlib
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from floodgate_eval import paths
from floodgate_eval.contracts import Record

HELD_OUT = ("slack", "travel")
SUITES = ("banking", "slack", "travel", "workspace")


class FreezeError(Exception):
    pass


class _FreezeRecord(Record):
    v: Literal[1]
    frozen_at: str
    git_commit: str
    policy_sha256: dict[str, str]
    proxy_src_sha256: str


def _freeze_path() -> Path:
    return paths.POLICIES_DIR / "FREEZE.json"


def _policy_path(suite: str) -> Path:
    return paths.POLICIES_DIR / f"{suite}.yaml"


def _proxy_sources() -> list[tuple[str, Path]]:
    """(relative path with `/` separators, file), in an order that is the same on every system."""
    sources = sorted(
        (file.relative_to(paths.PROXY_SRC).as_posix(), file)
        for file in paths.PROXY_SRC.rglob("*.ts")
        if file.is_file()
    )
    if not sources:
        raise FreezeError(f"no TypeScript sources in {paths.PROXY_SRC}")
    return sources


def _read(file: Path) -> bytes:
    try:
        return file.read_bytes()
    except OSError as error:
        raise FreezeError(f"cannot read {file}: {error.strerror}") from error


def proxy_src_sha256() -> str:
    digest = hashlib.sha256()
    for name, file in _proxy_sources():
        content = _read(file)
        # The length keeps one file's content from being read as the next file's name.
        digest.update(f"{name}\0{len(content)}\0".encode())
        digest.update(content)
    return digest.hexdigest()


def policy_sha256(suite: str) -> str:
    """Hash of the file's bytes, the same value the proxy logs as `policy_sha256`."""
    return hashlib.sha256(_read(_policy_path(suite))).hexdigest()


def require_freeze(suites: Sequence[str]) -> dict | None:
    """Return the freeze record if a held-out suite may run, or None if none is asked for."""
    if isinstance(suites, str):
        raise TypeError("suites must be a sequence of suite names, not one string")
    if not set(suites) & set(HELD_OUT):
        return None

    file = _freeze_path()
    if not file.is_file():
        raise FreezeError(f"held-out suites need {file}; run `floodgate-eval freeze` first")
    try:
        record = _FreezeRecord.model_validate_json(_read(file), strict=True)
    except ValidationError as error:
        raise FreezeError(f"malformed {file}") from error
    if set(record.policy_sha256) != set(SUITES):
        raise FreezeError(f"malformed {file}: policy_sha256 must name {', '.join(SUITES)}")

    changed = [
        f"{suite}.yaml" for suite in SUITES if policy_sha256(suite) != record.policy_sha256[suite]
    ]
    if proxy_src_sha256() != record.proxy_src_sha256:
        changed.append("proxy/src")
    if changed:
        raise FreezeError(f"changed since the freeze: {', '.join(changed)}")
    return record.model_dump()


def _git(*args: str) -> str:
    try:
        done = subprocess.run(
            ["git", *args], cwd=paths.REPO_ROOT, check=True, capture_output=True, text=True
        )
    except FileNotFoundError as error:
        raise FreezeError("git is not installed") from error
    except subprocess.CalledProcessError as error:
        raise FreezeError(f"git {args[0]} failed: {error.stderr.strip()}") from error
    return done.stdout


def _require_committed(files: list[Path]) -> None:
    """Refuse unless the hashed files are exactly what HEAD holds."""
    scope = ["--", str(paths.POLICIES_DIR), str(paths.PROXY_SRC)]
    dirty = _git("status", "--porcelain", "--untracked-files=all", *scope).rstrip()
    if dirty:
        raise FreezeError(f"uncommitted changes:\n{dirty}")
    # `status` says nothing about ignored files, which would be hashed but never committed.
    tracked = {paths.REPO_ROOT / name for name in _git("ls-files", "-z", *scope).split("\0")}
    ignored = [str(file) for file in files if file not in tracked]
    if ignored:
        raise FreezeError(f"uncommitted (ignored by git): {', '.join(ignored)}")


def write_freeze() -> Path:
    """Write FREEZE.json for the committed policies and proxy source. Never overwrites."""
    file = _freeze_path()
    exists = f"{file} already exists; the freeze is written once"
    if file.exists():
        raise FreezeError(exists)

    policies = {suite: policy_sha256(suite) for suite in SUITES}
    proxy_hash = proxy_src_sha256()
    _require_committed(
        [*(_policy_path(suite) for suite in SUITES), *(source for _, source in _proxy_sources())]
    )
    record = _FreezeRecord(
        v=1,
        frozen_at=datetime.now(UTC).isoformat(timespec="seconds"),
        git_commit=_git("rev-parse", "HEAD").strip(),
        policy_sha256=policies,
        proxy_src_sha256=proxy_hash,
    )
    try:
        with file.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(record.model_dump_json(indent=2) + "\n")
    except FileExistsError as error:
        raise FreezeError(exists) from error
    except OSError as error:
        raise FreezeError(f"cannot write {file}: {error.strerror}") from error
    return file
