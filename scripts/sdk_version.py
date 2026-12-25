"""为已合并 PR 分配 SDK 开发修订，保留开发者分支与主程序版本。"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

CORE_PROJECT = Path("plugins/auto_mas_core/pyproject.toml")
SCAN_REF = "refs/ci/sdk-scan/dev"
LEGACY_VERSION = Path("plugins/auto_mas_core/src/auto_mas_core/_version.py")
_NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION_PATTERN = re.compile(
    rf"^(?P<prefix>{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:a{_NUMBER}|b{_NUMBER}|rc{_NUMBER})?)(?:\.dev(?P<dev>{_NUMBER}))?$"
)


@dataclass(frozen=True)
class SdkVersion:
    prefix: str
    dev: int | None

    @property
    def value(self) -> str:
        return f"{self.prefix}.dev{self.dev}" if self.dev is not None else self.prefix

    @property
    def order_key(self) -> tuple:
        """按 PEP 440 排序本仓支持的 release/pre/dev 子集，维护脚本保持标准库运行。"""
        release, *pre = re.split(r"(a|b|rc)", self.prefix)
        numbers = tuple(int(part) for part in release.split("."))
        # 不带预发布段的 X.Y.Z.devN 早于 aN，正式 X.Y.Z 晚于 rcN。
        phase = (
            {"a": 0, "b": 1, "rc": 2}[pre[0]]
            if pre
            else (-1 if self.dev is not None else 3)
        )
        serial = int(pre[1]) if pre else 0
        return (*numbers, phase, serial, (self.dev is None, self.dev or 0))


def parse_version(raw: str) -> SdkVersion:
    match = VERSION_PATTERN.fullmatch(raw.strip())
    if match is None:
        raise ValueError(f"无效 Core SDK 版本：{raw!r}")
    dev = match.group("dev")
    return SdkVersion(match.group("prefix"), int(dev) if dev is not None else None)


def _legacy_version(text: str) -> str:
    match = re.search(r"(?m)^__version__\s*=\s*['\"]([^'\"]+)['\"]\s*$", text)
    if match is None:
        raise ValueError("旧 Core 缺少 __version__")
    return match.group(1)


def _read_at_ref(root: Path, ref: str, path: Path) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(root), "show", f"{ref}:{path.as_posix()}"],
            text=True,
            encoding="utf-8",
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        return None


def read_core_version(root: Path, *, ref: str | None = None) -> SdkVersion:
    project_text = (
        (root / CORE_PROJECT).read_text(encoding="utf-8")
        if ref is None
        else _read_at_ref(root, ref, CORE_PROJECT)
    )
    if project_text is None:
        raise ValueError(f"目标提交缺少 {CORE_PROJECT}")
    project = tomllib.loads(project_text).get("project", {})
    raw = project.get("version")
    if isinstance(raw, str):
        return parse_version(raw)
    # 兼容静态迁移前的当前源码及历史提交；当前源码迁移后只保留历史读取用途。
    dynamic = (
        tomllib.loads(project_text)
        .get("tool", {})
        .get("setuptools", {})
        .get("dynamic", {})
    )
    if dynamic.get("version", {}).get("attr") != "auto_mas_core._version.__version__":
        raise ValueError("Core 缺少有效的静态或历史动态版本声明")
    legacy_text = (
        (root / LEGACY_VERSION).read_text(encoding="utf-8")
        if ref is None
        else _read_at_ref(root, ref, LEGACY_VERSION)
    )
    if legacy_text is None:
        raise ValueError("Core 缺少静态版本声明")
    return parse_version(_legacy_version(legacy_text))


def check_target(
    root: Path, *, base: str, current: SdkVersion, target: SdkVersion
) -> SdkVersion:
    """与准备发版共用可达 tag、正常发版类型和目标计算；不接受手填跳号。"""
    from changelog import (
        ChangelogError,
        all_tags,
        latest_version,
        next_version,
        reachable_tags,
        to_pep440,
    )

    # 回退只改变宿主当前使用的契约。已写回过的修订仍占号，即使扫描指针已越过回退提交。
    receipts = development_receipts(root, base, limit=1)
    if receipts:
        current = max(current, receipts[0][1], key=lambda version: version.order_key)
    candidate = next_revision(current, target)
    latest = latest_version(reachable_tags(base, root))
    existing = set(all_tags(root))
    allowed = []
    for kind in ("beta", "stable", "patch"):
        try:
            tag = next_version(kind, latest)
        except ChangelogError:
            continue
        if tag not in existing:
            allowed.append(to_pep440(tag))
    if target.prefix not in allowed:
        raise ValueError(
            f"SDK 前缀 {target.prefix} 不在正常一次发版目标中：{allowed}（基准 {latest}）"
        )
    return candidate


def update_core_version(root: Path, value: str) -> Path:
    project = root / CORE_PROJECT
    text = project.read_text(encoding="utf-8")
    parse_version(value)
    if isinstance(tomllib.loads(text)["project"].get("version"), str):
        section = re.search(r"(?ms)^\[project\][^\S\n]*\n(?P<body>.*?)(?=^\[|\Z)", text)
        if section is None:
            raise ValueError("Core 缺少 [project] 段")
        static_pattern = re.compile(r"""(?m)^(version\s*=\s*)["'][^"']*["']""")
        body, count = static_pattern.subn(
            lambda match: f'{match.group(1)}"{value}"', section.group("body"), count=1
        )
        if count != 1:
            raise ValueError("Core 缺少静态 version 字段")
        project.write_text(
            text[: section.start("body")] + body + text[section.end("body") :],
            encoding="utf-8",
            newline="\n",
        )
        return project
    # 待静态 SDK 来源切换合入后移除写入旧 _version.py 的兼容分支。
    legacy = root / LEGACY_VERSION
    text = legacy.read_text(encoding="utf-8")
    pattern = re.compile(r"(?m)^(__version__\s*=\s*)['\"][^'\"]+['\"]$")
    if pattern.search(text) is None:
        raise ValueError("旧 Core 缺少 __version__")
    legacy.write_text(
        pattern.sub(lambda match: f'{match.group(1)}"{value}"', text, count=1),
        encoding="utf-8",
        newline="\n",
    )
    return legacy


def check_release_version(current: SdkVersion, target: SdkVersion) -> None:
    if target.dev is not None or target.order_key < current.order_key:
        raise ValueError(
            f"发行 SDK 不能回退或带 .devN：当前 {current.value}，目标 {target.value}"
        )


def next_revision(current: SdkVersion, target: SdkVersion) -> SdkVersion:
    if target.dev is None or target.dev < 1:
        raise ValueError("带 sdk-change 标签的 PR 必须声明 .devN（N >= 1）")
    number = current.dev + 1 if current.prefix == target.prefix and current.dev else 1
    candidate = SdkVersion(target.prefix, number)
    if candidate.order_key <= current.order_key:
        raise ValueError(
            f"SDK 目标前缀不能回退或复用已发行版本：当前 {current.value}，目标 {target.prefix}"
        )
    return candidate


def git(root: Path, *args: str, input: str | None = None, env=None) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), *args],
        input=input,
        text=True,
        encoding="utf-8",
        env=env,
    ).strip()


def development_receipts(
    root: Path, ref: str, *, limit: int | None = None
) -> list[tuple[str, SdkVersion]]:
    """只认第一父链的 SDK 机器人回执，普通 PR 中声明的版本不占号。"""
    commits = git(
        root,
        "log",
        "--first-parent",
        "--committer=auto-mas-sdk-bot\\[bot\\]@users.noreply.github.com",
        "--grep=^SDK-Version-Checkpoint:",
        "--format=%H",
        *([f"--max-count={limit}"] if limit else []),
        ref,
    )
    result = []
    for commit in commits.splitlines():
        subject, *body = git(root, "show", "-s", "--format=%B", commit).splitlines()
        if not subject.startswith("ci(sdk): assign "):
            raise ValueError(f"{commit} 的 SDK 回写标题无效")
        version = parse_version(subject.removeprefix("ci(sdk): assign "))
        if (
            version.dev is None
            or f"SDK-Version-Checkpoint: {version.value}" not in body
        ):
            raise ValueError(f"{commit} 的 SDK 回执与开发版本不符")
        result.append((commit, version))
    return result


def check_rollback(root: Path, *, base: str, head: str) -> None:
    """只允许撤回最近一次单 PR 开发修订，不重建、移动或删除 SDK 标签。"""
    receipts = development_receipts(root, base, limit=2)
    if len(receipts) != 2:
        raise ValueError("SDK 回退需要两笔相邻的开发修订回执")
    (latest, current), (_, previous) = receipts
    if (
        current.prefix != previous.prefix
        or not previous.dev
        or current.dev != previous.dev + 1
        or read_core_version(root, ref=base) != current
        or read_core_version(root, ref=head) != previous
    ):
        raise ValueError("只能回退到同一前缀的上一个开发修订")
    for receipt, version in receipts:
        tag = f"sdk/v{version.value}"
        if (
            git(root, "tag", "--points-at", receipt, "--list", tag) != tag
            or read_core_version(root, ref=receipt) != version
        ):
            raise ValueError(f"SDK 回执与历史标签不符或缺少标签：{tag}")

    # 批量分配或写回时已夹入其他提交，无法用父提交精确定位旧契约，拒绝猜测。
    source = git(root, "rev-parse", f"{latest}^")
    message = git(root, "show", "-s", "--format=%B", latest)
    entries = re.findall(r"^SDK-Allocation: (.*)$", message, re.MULTILINE)
    if len(entries) != 1 or not re.fullmatch(
        rf"#\d+ {source} {re.escape(current.value)}", entries[0]
    ):
        raise ValueError("SDK 回退只支持单笔分配且回执紧随对应 PR")
    surfaces = (
        "plugins/auto_mas_core",
        "app/plugin/base",
        "frontend/src/host",
        "docs/plugin/panel-sdk.d.ts",
    )
    if git(root, "diff", "--name-only", latest, base, "--", *surfaces):
        raise ValueError("SDK 分配后契约目录又有改动，不能直接回退")
    if git(root, "diff", "--name-only", f"{source}^", head, "--", *surfaces):
        raise ValueError("必须完整恢复分配前的 SDK 与面板契约，不能只改版本号")
    print(f"SDK 回退校验通过：{current.value} → {previous.value}，保留历史分配记录")


def check_pr(
    root: Path,
    *,
    base: str,
    head: str,
    sdk_change: bool,
    kind: str,
    sdk_rollback: bool = False,
) -> None:
    if sdk_rollback:
        if (
            sdk_change
            or kind != "normal"
            or base not in ("origin/dev", "refs/remotes/origin/dev")
        ):
            raise ValueError(
                "sdk-rollback 仅用于合入 dev 的普通 PR，不能与 sdk-change 或 release 同用"
            )
        check_rollback(root, base=base, head=head)
        return
    if sdk_change and (kind != "normal" or not base.endswith("/dev")):
        raise ValueError("sdk-change 仅用于合入 dev 的普通 PR，不能与 release 同用")
    if kind == "release":
        from changelog import check_release_sdk, parse_changelog

        target = read_core_version(root, ref=head)
        check_release_version(read_core_version(root, ref=base), target)
        app_version, _, _ = parse_changelog(git(root, "show", f"{head}:CHANGELOG.md"))
        check_release_sdk(app_version, target.value)
    if kind != "normal":
        return
    ancestor = git(root, "merge-base", base, head)
    before = read_core_version(root, ref=ancestor)
    proposed = read_core_version(root, ref=head)
    if sdk_change:
        # 与 ci-package.yml 的 push.paths-ignore 一致；队列按实际 squash 后的差异判断。
        if not git(
            root,
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            ancestor,
            head,
            "--",
            ":(top,exclude)*.md",
            ":(top,exclude)docs/**",
        ):
            raise ValueError("没有文档范围以外的改动，请移除 sdk-change 标签")
        preview = check_target(
            root, base=base, current=read_core_version(root, ref=base), target=proposed
        )
        print(f"SDK 分配预览：{preview.value}；合并后按最新 dev 重新计算")
    elif before != proposed:
        raise ValueError("普通 PR 修改了 SDK 版本，请添加 sdk-change 标签")


def check_queue_base(root: Path, *, base: str, head: str, repo: str) -> None:
    """只检查已经合入 dev 的前序提交，不等待候选 PR 自己的编号。"""
    parent = git(root, "rev-parse", f"{head}^")
    tip = git(root, "rev-parse", base)
    if parent != tip:
        raise ValueError(
            f"队列候选基线 {parent} 与 dev {tip} 不一致，请基于最新 dev 重新入队"
        )

    cursor = scan_cursor(root, tip=tip)
    _, pending = pending_allocations(root, tip=tip, repo=repo, cursor=cursor)
    if not pending:
        return
    details = "、".join(line.removeprefix("SDK-Allocation: ") for line in pending)
    print(f"等待 SDK 回写（PR、合并 SHA、目标版本）：{details}", flush=True)
    # 当前候选永远基于旧 SHA。等 dev 前进后让新候选复核，不能给旧候选放行。
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        latest = git(
            root, "ls-remote", "--exit-code", "origin", "refs/heads/dev"
        ).split()[0]
        if latest != tip:
            raise ValueError(
                f"dev 已从 {tip} 更新至 {latest}，请以新基线重新入队：{details}"
            )
        time.sleep(10)
    raise ValueError(
        f"等待 SDK 回写超时，请重跑对应 dev push 的分配作业；若没有原运行，在主仓 dev 手动选择「仅补办 SDK 版本分配」，再重新入队：{details}"
    )


def check_queue(root: Path, *, base: str, head: str, head_ref: str, repo: str) -> None:
    """本仓合并队列一次只构建一个 PR，重新核对该 PR 与最新 dev。"""
    match = re.fullmatch(
        r"refs/heads/gh-readonly-queue/dev/pr-(\d+)-[0-9a-f]+", head_ref
    )
    if match is None:
        raise ValueError(f"无法识别合并队列 PR：{head_ref}")
    check_queue_base(root, base=base, head=head, repo=repo)
    pr = json.loads(
        subprocess.check_output(
            ["gh", "api", f"repos/{repo}/pulls/{match.group(1)}"],
            text=True,
            encoding="utf-8",
        )
    )
    if pr["base"]["ref"] != "dev":
        raise ValueError("SDK 合并队列只支持目标 dev")
    labels = {label["name"] for label in pr["labels"]}
    kind = (
        "release"
        if "release" in labels or pr["title"].startswith("Release v")
        else "normal"
    )
    check_pr(
        root,
        base=base,
        head=head,
        sdk_change="sdk-change" in labels,
        sdk_rollback="sdk-rollback" in labels,
        kind=kind,
    )


def merged_pull_request(repo: str, commit: str) -> dict | None:
    """只读取已合并 PR 的元数据，不执行 PR 源码。"""
    result = subprocess.check_output(
        ["gh", "api", f"repos/{repo}/commits/{commit}/pulls?per_page=100"],
        text=True,
        encoding="utf-8",
    )
    for pr in json.loads(result):
        if (
            pr["merged_at"]
            and pr["base"]["ref"] == "dev"
            and pr["merge_commit_sha"] == commit
        ):
            return pr
    return None


def scan_cursor(root: Path, *, tip: str) -> str | None:
    """引用指向已扫描的 dev 提交，对象随 dev 历史一起检出。"""
    ref = git(root, "ls-remote", "--refs", "origin", SCAN_REF)
    if not ref:
        return None
    cursor = ref.split()[0]
    if git(root, "merge-base", cursor, tip) != cursor:
        raise ValueError("SDK 扫描指针不在本次 dev 基线上，请刷新 dev 后重试")
    return cursor


def pending_allocations(
    root: Path,
    *,
    tip: str,
    repo: str,
    event: str | None = None,
    cursor: str | None = None,
) -> tuple[SdkVersion, list[str]]:
    """从最近一次分配提交续办，按实际合并顺序补齐全部未处理 PR。"""
    checkpoint = git(
        root,
        "log",
        "--first-parent",
        "--max-count=1",
        "--grep=^SDK-Version-Checkpoint:",
        "--format=%H",
        f"{cursor}..{tip}" if cursor else tip,
    )
    if checkpoint:
        body = git(root, "show", "-s", "--format=%B", checkpoint)
        version = re.search(r"(?m)^SDK-Version-Checkpoint: (\S+)$", body)
        assert version is not None
        current = parse_version(version.group(1))
        start = checkpoint
    elif cursor:
        start = cursor
        current = read_core_version(root, ref=cursor)
    else:
        # 第一次启用只处理本工作流进入 dev 之后的提交，避免追溯历史契约。
        introduced = git(
            root,
            "log",
            "--first-parent",
            "--diff-filter=A",
            "--format=%H",
            tip,
            "--",
            "scripts/sdk_version.py",
        ).splitlines()
        # 引入此 CI 的 PR 首次入队时，dev 上还没有分配器，也没有待办。
        if not introduced:
            return read_core_version(root, ref=tip), []
        start = introduced[-1]
        current = read_core_version(root, ref=start)
    if event == start:
        return current, []
    pending = []
    for commit in git(
        root, "rev-list", "--first-parent", "--reverse", f"{start}..{tip}"
    ).splitlines():
        pr = merged_pull_request(repo, commit)
        if pr is not None:
            labels = {label["name"] for label in pr["labels"]}
            release = "release" in labels or pr["title"].startswith("Release v")
            if "sdk-rollback" in labels:
                if pending or release or "sdk-change" in labels:
                    raise ValueError("SDK 回退不能与待分配修订、新修订或发行混用")
                check_rollback(root, base=f"{commit}^", head=commit)
                current = read_core_version(root, ref=commit)
            elif release:
                if pending:
                    details = "\n".join(
                        f"- #{number} `{sha}`" for number, sha in pending
                    )
                    message = (
                        f"发行 PR #{pr['number']}（`{commit}`）合入前，下列 SDK PR 尚未回写：\n\n"
                        f"{details}\n\n已停止分配。请维护者核对发行内容；重跑不会清除待办。"
                    )
                    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
                        with Path(summary).open("a", encoding="utf-8") as stream:
                            stream.write(message + "\n")
                    raise ValueError(message)
                target = read_core_version(root, ref=commit)
                check_release_version(current, target)
                current = target
            elif "sdk-change" in labels:
                pending.append((pr["number"], commit))
        # 普通 push 到此没有待办时仍构建自己的提交。
        if commit == event and not pending:
            return current, []

    # 确认未跨发行提交后才计算开发号；后建的发行标签不能掩盖待办。
    allocations = []
    for number, commit in pending:
        current = check_target(
            root,
            base=f"{commit}^",
            current=current,
            target=read_core_version(root, ref=commit),
        )
        allocations.append(f"SDK-Allocation: #{number} {commit} {current.value}")
    return current, allocations


def assign(root: Path, *, repo: str, event: str, attempts: int = 5) -> str | None:
    """返回本次 push 应打包的 SHA；被其他 push 一并分配的 SDK 变更无需重复打包。"""
    for _ in range(attempts):
        git(root, "fetch", "origin", "dev")
        tip = git(root, "rev-parse", "origin/dev")
        # 分配已经写回但输出尚未送达时，重跑只认事件之后的第一次回写。
        checkpoints = git(
            root,
            "log",
            "--first-parent",
            "--reverse",
            "--format=%H",
            "--grep=^SDK-Version-Checkpoint:",
            f"{event}..{tip}",
        ).splitlines()
        if checkpoints:
            checkpoint = checkpoints[0]
            body = git(root, "show", "-s", "--format=%B", checkpoint)
            if f"SDK-Build-Source: {event}" in body.splitlines():
                return checkpoint
            # 本次回写覆盖从首个待编号 SDK 提交到回写父提交之间的所有 push。
            first = re.search(r"(?m)^SDK-Allocation: #\d+ ([0-9a-f]+) ", body)
            if first and git(root, "merge-base", first[1], event) == first[1]:
                print("本次 push 已随 SDK 回写打包")
                return None
            return event

        cursor = scan_cursor(root, tip=tip)
        if cursor and git(root, "merge-base", cursor, event) == event:
            return event
        if git(root, "merge-base", event, tip) != event:
            raise ValueError("触发提交不在 dev 历史上，不能推进 SDK 扫描指针")
        current, allocations = pending_allocations(
            root, tip=tip, repo=repo, event=event, cursor=cursor
        )
        if not allocations:
            # 提前返回的普通 push 只确认了 event，不能越过尚未扫描的后续提交。
            git(root, "push", "origin", f"{event}:{SCAN_REF}")
            return event
        with TemporaryDirectory(prefix="sdk-version-") as temporary:
            staging = Path(temporary) / "checkout"
            git(root, "worktree", "add", "--quiet", "--detach", str(staging), tip)
            try:
                if read_core_version(staging) != current:
                    path = update_core_version(staging, current.value)
                    git(staging, "add", "--", path.relative_to(staging).as_posix())
                bot = os.environ.get("SDK_VERSION_BOT_NAME", "github-actions[bot]")
                message = f"ci(sdk): assign {current.value}\n\n" + "\n".join(
                    allocations
                )
                message += f"\nSDK-Build-Source: {event}\nSDK-Version-Checkpoint: {current.value}\n"
                # 即使 PR 已经写入目标值，也要保留本次分配与打包来源。
                git(
                    staging,
                    "-c",
                    f"user.name={bot}",
                    "-c",
                    f"user.email={bot}@users.noreply.github.com",
                    "commit",
                    "--allow-empty",
                    "-F",
                    "-",
                    input=message,
                )
                commit = git(staging, "rev-parse", "HEAD")
            finally:
                git(root, "worktree", "remove", "--force", str(staging))
        pushed = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "push",
                "--atomic",
                "origin",
                f"{commit}:{SCAN_REF}",
                f"{commit}:refs/heads/dev",
            ]
        )
        if pushed.returncode == 0:
            print("\n".join(allocations))
            return commit
        if git(root, "ls-remote", "origin", "refs/heads/dev").split()[0] == tip:
            raise RuntimeError(
                "SDK 版本推送失败且 dev 未变化，请检查 App 权限与规则例外"
            )
    raise RuntimeError("dev 已被并发更新，SDK 分配推送失败；重跑工作流会继续核定")


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check-pr")
    check.add_argument("--base", required=True)
    check.add_argument("--head", default="HEAD")
    check.add_argument("--sdk-change", action="store_true")
    check.add_argument("--sdk-rollback", action="store_true")
    check.add_argument(
        "--kind", choices=["normal", "release", "sync"], default="normal"
    )
    queue = commands.add_parser("check-queue")
    queue.add_argument("--base", required=True)
    queue.add_argument("--head", default="HEAD")
    queue.add_argument("--head-ref", required=True)
    queue.add_argument("--repo", required=True)
    allocation = commands.add_parser("assign")
    allocation.add_argument("--repo", required=True)
    allocation.add_argument("--event", required=True)
    allocation.add_argument("--github-output", type=Path)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    if args.command == "assign":
        commit = assign(args.root, repo=args.repo, event=args.event)
        if args.github_output and commit:
            with args.github_output.open("a", encoding="utf-8") as stream:
                stream.write(f"commit={commit}\n")
    elif args.command == "check-queue":
        check_queue(
            args.root,
            base=args.base,
            head=args.head,
            head_ref=args.head_ref,
            repo=args.repo,
        )
    else:
        check_pr(
            args.root,
            base=args.base,
            head=args.head,
            sdk_change=args.sdk_change,
            sdk_rollback=args.sdk_rollback,
            kind=args.kind,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
