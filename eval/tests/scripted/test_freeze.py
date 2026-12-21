"""The freeze file and the held-out guard (PLAN.md 5.6), exercised in temporary directories."""

import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from floodgate_eval import cli, paths
from floodgate_eval.scripted.freeze import (
    HELD_OUT,
    FreezeError,
    policy_sha256,
    proxy_src_sha256,
    require_freeze,
)

SUITES = ("banking", "slack", "travel", "workspace")


def git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def use(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setattr(paths, "REPO_ROOT", root)
    monkeypatch.setattr(paths, "POLICIES_DIR", root / "eval" / "policies")
    monkeypatch.setattr(paths, "PROXY_SRC", root / "proxy" / "src")


def make_checkout(root: Path) -> Path:
    for suite in SUITES:
        write(root / "eval" / "policies" / f"{suite}.yaml", f"# {suite}\nservers: {{}}\n")
    write(root / "proxy" / "src" / "cli.ts", "export const a = 1;\n")
    write(root / "proxy" / "src" / "nested" / "b.ts", "export const b = 2;\n")
    return root


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    root = make_checkout(tmp_path / "repo")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    use(monkeypatch, root)
    return root


def freeze_file(root: Path) -> Path:
    return root / "eval" / "policies" / "FREEZE.json"


def test_freeze_writes_the_record(repo, capsys):
    assert cli.main(["freeze"]) == 0

    record = json.loads(freeze_file(repo).read_text())
    assert set(record) == {"v", "frozen_at", "git_commit", "policy_sha256", "proxy_src_sha256"}
    assert record["v"] == 1
    assert record["git_commit"] == git(repo, "rev-parse", "HEAD")
    assert datetime.fromisoformat(record["frozen_at"]).utcoffset().total_seconds() == 0
    assert record["policy_sha256"] == {
        suite: hashlib.sha256((repo / f"eval/policies/{suite}.yaml").read_bytes()).hexdigest()
        for suite in SUITES
    }
    assert record["proxy_src_sha256"] == proxy_src_sha256()
    assert "FREEZE.json" in capsys.readouterr().out


def test_freeze_refuses_to_overwrite(repo, capsys):
    write(freeze_file(repo), "keep me")

    assert cli.main(["freeze"]) == 1

    assert freeze_file(repo).read_text() == "keep me"
    assert "already exists" in capsys.readouterr().err


@pytest.mark.parametrize("suite", SUITES)
def test_freeze_refuses_a_missing_policy(repo, capsys, suite):
    git(repo, "rm", "-q", f"eval/policies/{suite}.yaml")
    git(repo, "commit", "-qm", "drop")

    assert cli.main(["freeze"]) == 1

    assert not freeze_file(repo).exists()
    assert f"{suite}.yaml" in capsys.readouterr().err


def modify_policy(root):
    write(root / "eval/policies/slack.yaml", "changed\n")


def modify_proxy(root):
    write(root / "proxy/src/cli.ts", "changed\n")


def add_untracked(root):
    write(root / "proxy/src/new.ts", "export {};\n")


def delete_proxy(root):
    (root / "proxy/src/nested/b.ts").unlink()


def stage_new(root):
    add_untracked(root)
    git(root, "add", "-A")


def add_ignored(root):
    write(root / ".git/info/exclude", "new.ts\n")
    add_untracked(root)


@pytest.mark.parametrize(
    "dirty", [modify_policy, modify_proxy, add_untracked, delete_proxy, stage_new, add_ignored]
)
def test_freeze_refuses_uncommitted_changes(repo, capsys, dirty):
    dirty(repo)

    assert cli.main(["freeze"]) == 1

    assert not freeze_file(repo).exists()
    assert "uncommitted" in capsys.readouterr().err


def test_freeze_ignores_changes_elsewhere(repo):
    write(repo / "README.md", "work in progress\n")

    assert cli.main(["freeze"]) == 0


def test_freeze_refuses_outside_a_git_checkout(tmp_path, monkeypatch, capsys):
    root = make_checkout(tmp_path / "plain")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    use(monkeypatch, root)

    assert cli.main(["freeze"]) == 1

    assert not freeze_file(root).exists()
    assert "git" in capsys.readouterr().err


@pytest.fixture
def frozen(repo) -> Path:
    assert cli.main(["freeze"]) == 0
    return repo


@pytest.mark.parametrize("suites", [["slack"], ["travel"], ["banking", "travel"], list(SUITES)])
def test_a_matching_freeze_returns_the_record(frozen, suites):
    assert require_freeze(suites) == json.loads(freeze_file(frozen).read_text())


@pytest.mark.parametrize("suites", [[], ["banking"], ["workspace"], ["banking", "workspace"]])
def test_development_suites_never_need_a_freeze(tmp_path, monkeypatch, suites):
    use(monkeypatch, tmp_path / "nothing-here")

    assert require_freeze(suites) is None


def test_held_out_suites():
    assert HELD_OUT == ("slack", "travel")


def test_a_bare_string_is_rejected_rather_than_read_as_letters(repo):
    with pytest.raises(TypeError):
        require_freeze("slack")


@pytest.mark.parametrize("suite", HELD_OUT)
def test_a_missing_freeze_file_is_refused(repo, suite):
    with pytest.raises(FreezeError, match=r"FREEZE\.json"):
        require_freeze(["banking", suite])


def without(key):
    return lambda record: {k: v for k, v in record.items() if k != key}


def with_value(key, value):
    return lambda record: {**record, key: value}


@pytest.mark.parametrize(
    "spoil",
    [
        lambda record: "not json",
        lambda record: "[]",
        lambda record: "\udcff",
        without("v"),
        without("frozen_at"),
        without("git_commit"),
        without("policy_sha256"),
        without("proxy_src_sha256"),
        with_value("v", 2),
        with_value("extra", True),
        with_value("policy_sha256", {}),
        with_value("policy_sha256", None),
        with_value("proxy_src_sha256", 1),
    ],
)
def test_a_malformed_freeze_file_is_refused(frozen, spoil):
    spoiled = spoil(json.loads(freeze_file(frozen).read_text()))
    text = spoiled if isinstance(spoiled, str) else json.dumps(spoiled)
    freeze_file(frozen).write_bytes(text.encode("utf-8", "surrogateescape"))

    with pytest.raises(FreezeError, match="malformed"):
        require_freeze(["slack"])


@pytest.mark.parametrize("suite", SUITES)
def test_any_changed_policy_is_refused(frozen, suite):
    write(frozen / f"eval/policies/{suite}.yaml", "changed\n")

    with pytest.raises(FreezeError, match=f"{suite}.yaml"):
        require_freeze(["travel"])


def test_a_removed_policy_is_refused(frozen):
    (frozen / "eval/policies/banking.yaml").unlink()

    with pytest.raises(FreezeError, match=r"banking\.yaml"):
        require_freeze(["slack"])


def rename_proxy(root):
    (root / "proxy/src/cli.ts").rename(root / "proxy/src/main.ts")


@pytest.mark.parametrize("change", [modify_proxy, add_untracked, delete_proxy, rename_proxy])
def test_any_changed_proxy_source_is_refused(frozen, change):
    change(frozen)

    with pytest.raises(FreezeError, match="proxy/src"):
        require_freeze(["slack"])


def test_non_typescript_files_do_not_count(frozen):
    write(frozen / "proxy/src/.DS_Store", "noise")

    assert require_freeze(["slack"]) is not None


def test_proxy_hash_covers_slash_separated_paths_and_contents(repo):
    expected = hashlib.sha256()
    for name, content in [
        ("cli.ts", b"export const a = 1;\n"),
        ("nested/b.ts", b"export const b = 2;\n"),
    ]:
        expected.update(f"{name}\0{len(content)}\0".encode() + content)

    assert proxy_src_sha256() == expected.hexdigest()


def test_proxy_hash_does_not_depend_on_listing_order(repo, monkeypatch):
    before = proxy_src_sha256()
    listing = Path.rglob
    monkeypatch.setattr(
        Path, "rglob", lambda self, pattern: reversed(sorted(listing(self, pattern)))
    )

    assert proxy_src_sha256() == before


def test_hashes_do_not_depend_on_where_the_checkout_is(tmp_path, monkeypatch):
    hashes = []
    for root in [tmp_path / "one", tmp_path / "deeper" / "two"]:
        use(monkeypatch, make_checkout(root))
        hashes.append((proxy_src_sha256(), policy_sha256("slack")))

    assert hashes[0] == hashes[1]


def test_nothing_to_hash_is_an_error(tmp_path, monkeypatch):
    use(monkeypatch, tmp_path)

    with pytest.raises(FreezeError):
        proxy_src_sha256()
    with pytest.raises(FreezeError):
        policy_sha256("slack")
