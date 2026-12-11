import json
import runpy
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / ".github/scripts/issue_auto_label.py"
REPO = "AUTO-MAS-Project/AUTO-MAS"


def test_opened_issue_adds_only_new_existing_labels(tmp_path, monkeypatch):
    payload = tmp_path / "event.json"
    payload.write_text(
        json.dumps(
            {
                "action": "opened",
                "issue": {
                    "number": 42,
                    "state": "open",
                    "labels": [{"name": "bug"}, {"name": "专项: MaaEnd"}],
                    "body": (
                        "### 涉及的脚本类型\r\n\r\nMaaEnd\r\n\r\n"
                        "### 出问题的位置\r\n\r\n软件更新\r\n\r\n"
                        "### 相关功能\r\n\r\nFluxDown\r\n"
                    ),
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issues")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(payload))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    writes = []

    def github_api(args, *, encoding):
        if args == [
            "gh",
            "api",
            f"repos/{REPO}/labels?per_page=100",
            "--paginate",
            "--slurp",
        ]:
            # 假设模块标签已经删除，只追加仓库仍有的专题标签。
            return json.dumps(
                [[{"name": "bug"}, {"name": "专项: MaaEnd"}, {"name": "FluxDown"}]]
            )
        writes.append(args)
        return "[]"

    monkeypatch.setattr("subprocess.check_output", github_api)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert writes == [
        [
            "gh",
            "api",
            f"repos/{REPO}/issues/42/labels",
            "--method",
            "POST",
            "-f",
            "labels[]=FluxDown",
        ]
    ]


def test_manual_preview_ignores_prs_free_text_and_fenced_fields(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    def github_api(args, *, encoding):
        issue_list = f"repos/{REPO}/issues?state=open&per_page=100"
        if args == ["gh", "api", issue_list, "--paginate", "--slurp"]:
            issues = [
                {
                    "number": 1,
                    "body": "### 出问题的位置\n\n首页\n\n### 相关功能\n\n桌面分身",
                },
                {
                    "number": 2,
                    "body": "提到 FluxDown\n\n```text\n### 相关功能\n\n桌面分身\n```",
                },
                {"number": 3, "body": "### 相关功能\n\nFluxDown", "pull_request": {}},
                {
                    "number": 4,
                    "body": "### 相关功能\n\nFluxDown\n\n### 相关功能\n\n桌面分身",
                },
            ]
            return json.dumps(
                [
                    [dict(state="open", labels=[], **issue) for issue in page]
                    for page in (issues[:2], issues[2:])
                ]
            )
        assert args == [
            "gh",
            "api",
            f"repos/{REPO}/labels?per_page=100",
            "--paginate",
            "--slurp",
        ]
        return json.dumps(
            [[{"name": "桌面分身"}, {"name": "FluxDown"}, {"name": "模块: 主页"}]]
        )

    monkeypatch.setattr("subprocess.check_output", github_api)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    assert summary.read_text(encoding="utf-8") == (
        f"## 开放 Issue 补标预览\n\n- [#1](https://github.com/{REPO}/issues/1)：桌面分身, 模块: 主页\n"
    )
