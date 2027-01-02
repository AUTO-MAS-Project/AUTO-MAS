"""CI 以真实 Git 提交验证 SDK 修订分配、续办和发行版本同步。"""

import importlib
import json
import subprocess
import sys
from pathlib import Path
from shutil import copy2
from types import SimpleNamespace

import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("sdk_version")


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, encoding="utf-8"
    ).strip()


def init_repo(root):
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "dev")
    git(root, "config", "user.name", "SDK Test")
    git(root, "config", "user.email", "sdk@example.test")
    git(root, "config", "commit.gpgsign", "false")
    git(root, "commit", "--allow-empty", "-qm", "latest release")
    git(root, "-c", "tag.gpgSign=false", "tag", "v5.10.0-beta.1")


def commit(root, message):
    git(root, "add", ".")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def write_sdk(root, sdk, value, *, static=True):
    project = root / sdk.CORE_PROJECT
    project.parent.mkdir(parents=True, exist_ok=True)
    if static:
        project.write_text(f'[project]\nversion = "{value}"\n', encoding="utf-8")
    else:
        project.write_text(
            '[project]\ndynamic = ["version"]\n[tool.setuptools.dynamic]\n'
            'version = {attr = "auto_mas_core._version.__version__"}\n',
            encoding="utf-8",
        )
        legacy = root / "plugins/auto_mas_core/src/auto_mas_core/_version.py"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text(f'__version__ = "{value}"\n', encoding="utf-8")


def test_pr_label_preserves_sdk_and_only_declares_target(sdk, tmp_path):
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b2.dev8")
    commit(root, "baseline")
    git(root, "branch", "origin/dev")
    write_sdk(root, sdk, "5.10.0b2.dev1")
    head = commit(root, "contract change")
    with pytest.raises(ValueError, match="sdk-change"):
        sdk.check_pr(
            root, base="origin/dev", head=head, sdk_change=False, kind="normal"
        )
    sdk.check_pr(root, base="origin/dev", head=head, sdk_change=True, kind="normal")
    write_sdk(root, sdk, "5.10.0b3.dev1")
    skipped = commit(root, "skip next beta")
    with pytest.raises(ValueError, match="一次发版"):
        sdk.check_pr(
            root, base="origin/dev", head=skipped, sdk_change=True, kind="normal"
        )
    write_sdk(root, sdk, "5.10.0b2.dev8")
    (root / "api.py").write_text("def exported(): pass\n")
    head = commit(root, "retain current revision for local debugging")
    sdk.check_pr(root, base="origin/dev", head=head, sdk_change=True, kind="normal")
    assert sdk.read_core_version(root).value == "5.10.0b2.dev8"
    assert (
        sdk.next_revision(
            sdk.parse_version("5.10.0b2.dev8"), sdk.read_core_version(root)
        ).value
        == "5.10.0b2.dev9"
    )
    assert (
        sdk.next_revision(
            sdk.parse_version("5.10.0b1"), sdk.parse_version("5.10.0b2.dev1")
        ).value
        == "5.10.0b2.dev1"
    )
    with pytest.raises(ValueError, match="release"):
        sdk.check_pr(
            root, base="origin/dev", head=head, sdk_change=True, kind="release"
        )
    with pytest.raises(ValueError, match="devN"):
        sdk.next_revision(sdk.parse_version("5.10.0b2"), sdk.parse_version("5.10.0b2"))


def test_docs_only_sdk_label_is_rejected_before_merge(sdk, tmp_path):
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b2.dev8")
    commit(root, "baseline")
    git(root, "branch", "origin/dev")
    (root / "docs").mkdir()
    (root / "docs/example.json").write_text("{}")
    (root / "contract.md").write_text("SDK notes")
    docs = commit(root, "document SDK")
    sdk.check_pr(root, base="origin/dev", head=docs, sdk_change=False, kind="normal")
    with pytest.raises(ValueError, match="移除 sdk-change"):
        sdk.check_pr(root, base="origin/dev", head=docs, sdk_change=True, kind="normal")

    (root / "api.py").write_text("def exported(): pass\n")
    mixed = commit(root, "add SDK method")
    sdk.check_pr(root, base="origin/dev", head=mixed, sdk_change=True, kind="normal")
    git(root, "checkout", "-qb", "advanced", "origin/dev")
    git(root, "cherry-pick", mixed)
    git(root, "branch", "-f", "origin/dev")
    git(root, "merge", "--squash", mixed)
    candidate = commit(root, "only documentation remains")
    with pytest.raises(ValueError, match="移除 sdk-change"):
        sdk.check_pr(
            root,
            base="origin/dev",
            head=candidate,
            sdk_change=True,
            kind="normal",
        )


def test_rollback_restores_contract_without_reusing_allocated_revision(
    sdk, tmp_path, monkeypatch
):
    root = tmp_path / "source"
    init_repo(root)
    bot = "auto-mas-sdk-bot[bot]@users.noreply.github.com"

    def receipt(number, version, source):
        write_sdk(root, sdk, version)
        with monkeypatch.context() as context:
            context.setenv("GIT_COMMITTER_EMAIL", bot)
            sha = commit(
                root,
                f"ci(sdk): assign {version}\n\nSDK-Allocation: #{number} {source} {version}"
                f"\nSDK-Build-Source: {source}\nSDK-Version-Checkpoint: {version}",
            )
        git(root, "-c", "tag.gpgSign=false", "tag", f"sdk/v{version}")
        return sha

    old, new = "5.10.0b2.dev6", "5.10.0b2.dev7"
    first = receipt(1, old, git(root, "rev-parse", "HEAD"))
    public = root / "plugins/auto_mas_core/api.py"
    public.write_text("new_capability = True\n")
    previous = receipt(2, new, commit(root, "new capability"))
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-u", "origin", "dev", "--tags")
    git(root, "push", "origin", f"{previous}:{sdk.SCAN_REF}")
    args = dict(base="origin/dev", kind="normal", sdk_change=False)
    git(root, "checkout", "-qb", "version-only")
    write_sdk(root, sdk, old)
    version_only = commit(root, "change only version")
    with pytest.raises(ValueError, match="完整恢复"):
        sdk.check_pr(root, head=version_only, sdk_rollback=True, **args)
    git(root, "checkout", "-q", "dev")
    write_sdk(root, sdk, old)
    public.unlink()
    rollback = commit(root, "restore contract")
    with pytest.raises(ValueError, match="sdk-change"):
        sdk.check_pr(root, head=rollback, **args)
    for flags in ({"sdk_change": True}, {"kind": "release"}, {"base": "origin/main"}):
        with pytest.raises(ValueError, match="sdk-rollback"):
            sdk.check_pr(root, head=rollback, sdk_rollback=True, **(args | flags))
    sdk.check_pr(root, head=rollback, sdk_rollback=True, **args)

    prs = {
        rollback: {
            "title": "restore",
            "labels": [{"name": "sdk-rollback"}],
            "number": 3,
        },
    }
    monkeypatch.setattr(sdk, "merged_pull_request", lambda repo, sha: prs.get(sha))
    git(root, "push", "origin", "dev")
    assert sdk.assign(root, repo="fixture/repo", event=rollback) == rollback
    assert git(remote, "rev-parse", sdk.SCAN_REF) == rollback
    assert sdk.read_core_version(root, ref="origin/dev").value == old
    # 扫描指针已指向恢复后的 dev6，下一笔仍须跳过历史 dev7。
    public.write_text("different_capability = True\n")
    next_pr = commit(root, "different capability")
    prs[next_pr] = {"title": "new", "labels": [{"name": "sdk-change"}], "number": 4}
    git(root, "push", "origin", "dev")
    assigned = sdk.assign(root, repo="fixture/repo", event=next_pr)
    assert sdk.read_core_version(root, ref=assigned).value == "5.10.0b2.dev8"
    assert git(remote, "rev-parse", f"refs/tags/sdk/v{old}") == first
    assert git(remote, "rev-parse", f"refs/tags/sdk/v{new}") == previous
    git(root, "tag", "-d", f"sdk/v{old}")
    with pytest.raises(ValueError, match="历史标签"):
        sdk.check_rollback(root, base=previous, head=rollback)


def test_regression_cannot_reuse_a_released_or_previous_target(sdk):
    for current, proposed in (
        ("5.10.0b2", "5.10.0b2.dev1"),
        ("5.10.0b3.dev1", "5.10.0b2.dev99"),
    ):
        with pytest.raises(ValueError, match="不能回退"):
            sdk.next_revision(sdk.parse_version(current), sdk.parse_version(proposed))
    versions = [
        "5.10.0.dev1",
        "5.10.0a1.dev1",
        "5.10.0a1",
        "5.10.0b2.dev1",
        "5.10.0b2.dev8",
        "5.10.0b2",
        "5.10.0rc1",
        "5.10.0",
        "5.11.0b1.dev1",
    ]
    assert sorted(
        reversed(versions), key=lambda value: sdk.parse_version(value).order_key
    ) == sorted(versions, key=Version)


def test_queue_rechecks_pr_against_advanced_dev(sdk, tmp_path, monkeypatch):
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b2.dev1")
    base = commit(root, "baseline")
    git(root, "branch", "origin/dev")
    (root / "contract.txt").write_text("contract change")
    pr_head = commit(root, "contract")
    sdk.check_pr(root, base="origin/dev", head=pr_head, sdk_change=True, kind="normal")
    git(root, "checkout", "-qb", "advanced-dev", base)
    write_sdk(root, sdk, "5.10.0b2.dev2")
    commit(root, "another SDK change was allocated")
    git(root, "branch", "-f", "origin/dev")
    git(root, "merge", "--squash", pr_head)
    commit(root, "queue squash")
    git(root, "remote", "add", "origin", str(root))
    labels = [{"name": "sdk-change"}]
    execute = subprocess.check_output

    def query(command, *args, **kwargs):
        if command[0] == "gh":
            return json.dumps(
                {
                    "base": {"ref": "dev"},
                    "head": {"sha": "a" * 40},
                    "labels": labels,
                    "title": "contract",
                }
            )
        return execute(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", query)
    sdk.check_queue(
        root,
        base="origin/dev",
        head="HEAD",
        head_ref=f"refs/heads/gh-readonly-queue/dev/pr-20-{pr_head}",
        repo="fixture/repo",
    )

    # 发行 PR 也走队列复核，不能覆盖入队时分支上更高的 SDK。
    git(root, "checkout", "-qb", "release-pr", "origin/dev")
    write_sdk(root, sdk, "5.10.0b1")
    pr_head = commit(root, "release")
    labels = [{"name": "release"}]
    with pytest.raises(ValueError, match="发行 SDK 不能回退"):
        sdk.check_queue(
            root,
            base="origin/dev",
            head=pr_head,
            head_ref=f"refs/heads/gh-readonly-queue/dev/pr-21-{pr_head}",
            repo="fixture/repo",
        )


def test_queue_waits_for_previous_sdk_merge_and_requires_fresh_candidate(
    sdk, tmp_path, monkeypatch
):
    root = tmp_path / "queue"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b2.dev8")
    script = root / "scripts/sdk_version.py"
    script.parent.mkdir()
    script.write_text("# allocator")
    commit(root, "enable allocator")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-u", "origin", "dev")
    (root / "contract").write_text("new API")
    a = commit(root, "SDK change A")
    prs = {a: {"number": 20, "title": "A", "labels": [{"name": "sdk-change"}]}}
    monkeypatch.setattr(sdk, "merged_pull_request", lambda repo, sha: prs.get(sha))

    def check(candidate):
        sdk.check_queue_base(
            root, base="origin/dev", head=candidate, repo="fixture/repo"
        )

    check(a)  # 自己的候选不能等待自己合入。
    git(root, "push", "origin", "dev")
    git(root, "checkout", "-qb", "queue-b")
    (root / "ordinary").write_text("B")
    b = commit(root, "ordinary B")
    with monkeypatch.context() as clock:
        # 用虚拟时间走到超时，不用真实等待五分钟。
        times = iter([0, 0, 301])
        clock.setattr(
            sdk,
            "time",
            SimpleNamespace(monotonic=lambda: next(times), sleep=lambda _: None),
        )
        with pytest.raises(ValueError, match=f"超时.*#20 {a}"):
            check(b)

    with monkeypatch.context() as clock:
        clock.setattr(
            sdk,
            "time",
            SimpleNamespace(
                monotonic=lambda: 0,
                sleep=lambda _: sdk.assign(
                    root,
                    repo="fixture/repo",
                    event=git(root, "rev-parse", "origin/dev"),
                ),
            ),
        )
        with pytest.raises(ValueError, match=f"以新基线重新入队.*#20 {a}"):
            check(b)
    with pytest.raises(ValueError, match="基线.*不一致"):
        check(b)
    assert sdk.read_core_version(root, ref="origin/dev").value == "5.10.0b2.dev9"
    repaired = git(root, "rev-parse", "origin/dev")
    assert git(root, "rev-parse", f"{repaired}^") == a
    sdk.assign(root, repo="fixture/repo", event=repaired)
    assert git(root, "rev-parse", "origin/dev") == repaired
    git(root, "rebase", "--onto", "origin/dev", a)
    check("HEAD")
    assert git(root, "show", "HEAD:ordinary") == "B"


def test_first_revision_already_in_pr_keeps_allocation_receipt(
    sdk, tmp_path, monkeypatch
):
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b1")
    commit(root, "checkpoint\n\nSDK-Version-Checkpoint: 5.10.0b1")
    write_sdk(root, sdk, "5.10.0b2.dev1")
    event = commit(root, "contract #20")
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-u", "origin", "dev")
    monkeypatch.setattr(
        sdk,
        "merged_pull_request",
        lambda repo, sha: {
            "number": 20,
            "title": "contract",
            "labels": [{"name": "sdk-change"}],
        },
    )
    (root / "local-only").write_text("already staged")
    git(root, "add", "local-only")
    allocation = sdk.assign(root, repo="fixture/repo", event=event)
    assert git(root, "rev-parse", f"{allocation}^") == event
    assert git(root, "diff", "--name-only", event, allocation) == ""
    assert f"SDK-Allocation: #20 {event} 5.10.0b2.dev1" in git(
        root, "show", "-s", "--format=%B", allocation
    )
    assert sdk.assign(root, repo="fixture/repo", event=event) == allocation
    assert git(remote, "rev-parse", sdk.SCAN_REF) == allocation
    assert git(root, "diff", "--cached", "--name-only") == "local-only"


def test_sdk_tags_follow_receipts_and_published_releases(sdk, tmp_path, monkeypatch):
    tags = importlib.import_module("sdk_tags")
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b2", static=False)
    release = commit(root, "Release v5.10.0-beta.2")
    git(root, "-c", "tag.gpgSign=false", "tag", "v5.10.0-beta.2")
    write_sdk(root, sdk, "5.10.0b3.dev1")
    commit(root, "PR 声明开发版本")
    monkeypatch.setenv(
        "GIT_COMMITTER_EMAIL", "auto-mas-sdk-bot[bot]@users.noreply.github.com"
    )
    git(
        root,
        "commit",
        "--allow-empty",
        "-qm",
        "ci(sdk): assign 5.10.0b3.dev1\n\nSDK-Version-Checkpoint: 5.10.0b3.dev1",
    )
    receipt = git(root, "rev-parse", "HEAD")
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(root, "remote", "add", "origin", str(remote))
    targets = tags.sdk_targets(root, "dev", ["v5.10.0-beta.2", "v5.9.0"])
    expected = {
        "refs/tags/sdk/v5.10.0b2": release,
        "refs/tags/sdk/v5.10.0b3.dev1": receipt,
    }
    assert targets == expected
    tags.sync_tags(root, targets, push=False)
    assert not git(remote, "tag", "--list")
    tags.sync_tags(root, targets, push=True)
    tags.sync_tags(root, targets, push=True)
    for ref, sha in expected.items():
        assert git(remote, "rev-parse", ref) == sha
    with pytest.raises(ValueError, match="已指向"):
        tags.sync_tags(root, {"refs/tags/sdk/v5.10.0b2": receipt}, push=True)
    assert git(remote, "rev-parse", "refs/tags/sdk/v5.10.0b2") == release
    git(root, "-c", "tag.gpgSign=false", "tag", "v5.10.0-beta.3")
    with pytest.raises(ValueError, match="声明与 SDK"):
        tags.sdk_targets(root, "dev", ["v5.10.0-beta.3"])


def test_release_stops_unwritten_sdk_allocations(sdk, tmp_path, monkeypatch):
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b2.dev8")
    commit(root, "previous allocation\n\nSDK-Version-Checkpoint: 5.10.0b2.dev8")
    prs = {}
    for number in (20, 21):
        (root / "contract").write_text(str(number))
        sha = commit(root, f"contract #{number}")
        prs[sha] = {
            "number": number,
            "title": "contract",
            "labels": [{"name": "sdk-change"}],
        }
    write_sdk(root, sdk, "5.10.0b2")
    release = commit(root, "release")
    prs[release] = {"number": 22, "title": "Release v5.10.0-beta.2", "labels": []}
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-u", "origin", "dev")
    monkeypatch.setattr(sdk, "merged_pull_request", lambda repo, sha: prs.get(sha))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    # 手动补办以及打标签后重跑最早的 push 都必须指出同一发行阻断。
    for event in (release, next(iter(prs))):
        with pytest.raises(ValueError) as blocked:
            sdk.assign(root, repo="fixture/repo", event=event)
        report = summary.read_text(encoding="utf-8")
        for sha, pr in prs.items():
            assert sha in report and f"#{pr['number']}" in report
            assert sha in str(blocked.value)
        assert git(remote, "rev-parse", "refs/heads/dev") == release
        if event == release:
            git(root, "-c", "tag.gpgSign=false", "tag", "v5.10.0-beta.2")
            summary.unlink()


def test_assignment_replays_backlog_once_and_keeps_other_changes(
    sdk, tmp_path, monkeypatch
):
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b1", static=False)
    allocator = root / "scripts/sdk_version.py"
    allocator.parent.mkdir(parents=True)
    allocator.write_text("# fixture\n", encoding="utf-8")
    normal = commit(root, "enable CI")
    remote = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-u", "origin", "dev")
    prs = {}
    # 普通 push 只确认到自己的提交；即使后续 SDK PR 已经合入也不能跳过。
    (root / "ordinary").write_text("ordinary")
    scanned = commit(root, "ordinary PR")

    def merge(number, value):
        # 版本写回前多个合法 PR 可声明相同修订，按原合并顺序统一补办。
        write_sdk(root, sdk, value)
        (root / f"change-{number}.txt").write_text(str(number))
        head = commit(root, f"squash #{number}")
        prs[head] = {
            "number": number,
            "title": "contract",
            "labels": [{"name": "sdk-change"}],
            "head": {"sha": head},
        }
        return head

    covered = merge(20, "5.10.0b2.dev1")
    merge(21, "5.10.0b2.dev1")
    event = merge(22, "5.10.0b2.dev1")
    git(root, "push", "origin", "dev")
    queries = []

    def lookup(repo, sha):
        queries.append(sha)
        return prs.get(sha)

    monkeypatch.setattr(sdk, "merged_pull_request", lookup)
    assert sdk.assign(root, repo="fixture/repo", event=scanned) == scanned
    assert git(remote, "rev-parse", sdk.SCAN_REF) == scanned
    assert queries == [scanned]
    queries.clear()
    assert sdk.assign(root, repo="fixture/repo", event=normal) == normal
    assert not queries
    assert git(remote, "rev-parse", sdk.SCAN_REF) == scanned
    # 在首次真实推送前让远端前进，验证重算只追加版本，不覆盖并发合并。
    concurrent = tmp_path / "concurrent"
    subprocess.run(
        ["git", "clone", "-q", "-b", "dev", str(remote), str(concurrent)], check=True
    )
    git(concurrent, "config", "user.name", "Concurrent Test")
    git(concurrent, "config", "user.email", "concurrent@example.test")
    git(concurrent, "config", "commit.gpgsign", "false")
    execute = subprocess.run
    advanced = False

    def push_with_competing_commit(command, *args, **kwargs):
        nonlocal advanced
        if not advanced and command[-1].endswith(":refs/heads/dev"):
            advanced = True
            (concurrent / "parallel.txt").write_text("keep concurrent change")
            commit(concurrent, "concurrent change")
            git(concurrent, "push", "origin", "dev")
        return execute(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", push_with_competing_commit)
    allocation = sdk.assign(root, repo="fixture/repo", event=event)
    assert git(remote, "rev-parse", sdk.SCAN_REF) == allocation
    assert scanned not in queries
    assert sdk.read_core_version(root, ref="origin/dev").value == "5.10.0b2.dev3"
    message = git(root, "show", "-s", "--format=%B", allocation)
    assert "#20" in message and "5.10.0b2.dev1" in message
    assert "#21" in message and "5.10.0b2.dev2" in message
    assert "#22" in message and "5.10.0b2.dev3" in message
    assert git(root, "show", f"{allocation}:change-20.txt") == "20"
    assert git(root, "show", f"{allocation}:change-21.txt") == "21"
    assert git(root, "show", f"{allocation}:parallel.txt") == "keep concurrent change"
    assert sdk.assign(root, repo="fixture/repo", event=event) == allocation
    git(root, "merge", "--ff-only", "origin/dev")
    ordinary = git(root, "rev-parse", f"{allocation}^")
    assert sdk.assign(root, repo="fixture/repo", event=ordinary) is None
    next_event = merge(23, "5.10.0b2.dev1")
    git(root, "push", "origin", "dev")
    last = sdk.assign(root, repo="fixture/repo", event=next_event)
    assert sdk.read_core_version(root, ref=last).value == "5.10.0b2.dev4"
    assert "#20" not in git(root, "show", "-s", "--format=%B", last)
    git(root, "merge", "--ff-only", "origin/dev")
    # 模拟已 push 但作业未写出 SHA；第二次分配后重跑仍恢复第一次的提交。
    assert sdk.assign(root, repo="fixture/repo", event=event) == allocation
    assert sdk.assign(root, repo="fixture/repo", event=covered) is None
    assert sdk.assign(root, repo="fixture/repo", event=normal) == normal
    assert git(root, "rev-parse", "origin/dev") == last
    event = merge(24, "5.10.0b1.dev99")
    git(root, "push", "origin", "dev")
    with pytest.raises(ValueError, match="不能回退"):
        sdk.assign(root, repo="fixture/repo", event=event)
    assert git(remote, "rev-parse", sdk.SCAN_REF) == last
    # 即使发行 PR 已经合入，也不能把续办基线重置为较低的发行版本。
    git(root, "checkout", "-qb", "invalid-release", last)
    write_sdk(root, sdk, "5.10.0b1")
    release = commit(root, "release b2")
    prs[release] = {"title": "Release v5.10.0-beta.2", "labels": []}
    with pytest.raises(ValueError, match="发行 SDK 不能回退"):
        sdk.pending_allocations(root, repo="fixture/repo", tip=release)


@pytest.fixture
def release_repo(sdk, tmp_path):
    root = tmp_path / "source"
    init_repo(root)
    for name in (
        "scripts/changelog.py",
        "scripts/core_version.py",
        "scripts/version_tags.py",
        "CHANGELOG.md",
        "res/version.json",
        "res/version-plugins.json",
        "frontend/package.json",
        "pyproject.toml",
        "uv.lock",
        "plugins/auto_mas_core/host-dependencies.txt",
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        copy2(ROOT / name, path)
    write_sdk(root, sdk, "5.10.0b2.dev7")
    (root / "CHANGELOG.md").write_text(
        "# 更新日志\n\n## [v5.10.0-beta.1] - 2026-12-10\n", encoding="utf-8"
    )
    version_json = json.loads((root / "res/version.json").read_text(encoding="utf-8"))
    version_json["version"] = "v5.10.0-beta.1"
    (root / "res/version.json").write_text(
        json.dumps(version_json, ensure_ascii=False, indent=4) + "\n", encoding="utf-8"
    )
    # 与模拟的 beta.1 保持一致，下一版的补装节点此时仍待发布。
    manifest = root / "res/version-plugins.json"
    table = json.loads(manifest.read_text(encoding="utf-8"))
    current = version_json["version"]
    table.update(
        targetVersion=current,
        migrations={
            key: node
            for key, node in table["migrations"].items()
            if Version(key) <= Version(current)
        },
        pending=table["migrations"]["v5.10.0-beta.2"],
    )
    manifest.write_text(json.dumps(table), encoding="utf-8")
    fragments = root / "changelog.d"
    fragments.mkdir()
    (fragments / "fixture.dev.md").write_text("同步发行 SDK。\n", encoding="utf-8")
    commit(root, "fixture")

    def run(*args):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "scripts/changelog.py", *args],
            cwd=root,
            text=True,
            encoding="utf-8",
            capture_output=True,
        )

    return root, run


@pytest.mark.parametrize(
    "path,content,error",
    [
        ("res/version.json", "{}", "无法读取 res/version.json"),
        ("res/version.json", '{"version": "v5.10.0-beta.2"}', "CHANGELOG.md 顶部版本"),
        ("frontend/package.json", "{}", "frontend/package.json"),
    ],
)
def test_release_rejects_invalid_version_state_before_writing(
    release_repo, path, content, error
):
    root, run = release_repo
    (root / path).write_text(content, encoding="utf-8")
    commit(root, "invalid release version")

    result = run("release", "--kind", "beta", "--offline")

    assert result.returncode != 0 and error in result.stderr
    assert git(root, "status", "--porcelain", "--untracked-files=no") == ""


@pytest.mark.parametrize("kind,target", [("beta", "5.10.0b2"), ("stable", "5.10.0")])
def test_release_sync_and_guard_use_the_same_sdk(sdk, release_repo, kind, target):
    root, run = release_repo
    declaration = root / sdk.CORE_PROJECT
    original = declaration.read_bytes()
    assert run("sync").returncode == 0
    assert declaration.read_bytes() == original
    assert sdk.read_core_version(root).value == "5.10.0b2.dev7"
    if kind == "beta":
        sdk.update_core_version(root, "5.10.0b3.dev1")
        before = (root / "CHANGELOG.md").read_bytes()
        blocked = run("release", "--kind", kind, "--offline")
        assert blocked.returncode != 0 and "发行 SDK 不能回退" in blocked.stderr
        assert (root / "CHANGELOG.md").read_bytes() == before
        assert sdk.read_core_version(root).value == "5.10.0b3.dev1"
        sdk.update_core_version(root, "5.10.0b2.dev7")
    result = run("release", "--kind", kind, "--offline")
    assert result.returncode == 0, result.stderr
    assert sdk.read_core_version(root).value == target
    assert run("check", "--pr-kind", "release").returncode == 0
    assert run("guard").returncode == 0
    git(root, "branch", "origin/dev")
    release = commit(root, "prepared release")
    sdk.check_pr(
        root, base="origin/dev", head=release, sdk_change=False, kind="release"
    )
    sdk.update_core_version(root, "6.0.0")
    mismatch = commit(root, "mismatched Core")
    with pytest.raises(ValueError, match="与主程序目标"):
        sdk.check_pr(
            root, base="origin/dev", head=mismatch, sdk_change=False, kind="release"
        )
    sdk.update_core_version(root, "5.10.0b2.dev8")
    assert run("check", "--pr-kind", "release").returncode != 0
    assert run("guard").returncode != 0


def test_sdk_change_label_alone_auto_bumps_next_beta(
    sdk, tmp_path, monkeypatch, capsys
):
    root = tmp_path / "source"
    init_repo(root)
    write_sdk(root, sdk, "5.10.0b1")
    commit(root, "post-release baseline")
    git(root, "branch", "origin/dev")
    (root / "api.py").write_text("def exported(): pass\n", encoding="utf-8")
    head = commit(root, "contract change without touching pyproject")

    sdk.check_pr(root, base="origin/dev", head=head, sdk_change=True, kind="normal")
    assert "5.10.0b2.dev1" in capsys.readouterr().out

    monkeypatch.setattr(
        sdk,
        "merged_pull_request",
        lambda repo, sha: (
            {"number": 42, "title": "feat: sdk", "labels": [{"name": "sdk-change"}]}
            if sha == head
            else None
        ),
    )
    current, allocations = sdk.pending_allocations(
        root, tip=head, repo="owner/repo", cursor=git(root, "rev-parse", "origin/dev")
    )
    assert current.value == "5.10.0b2.dev1"
    assert allocations == [f"SDK-Allocation: #42 {head} 5.10.0b2.dev1"]
