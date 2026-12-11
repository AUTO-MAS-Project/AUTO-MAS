"""按 Issue 表单选项追加现有标签，手动运行时只预览开放议题。"""

import json
import os
import re
import subprocess
from pathlib import Path

FIELD_LABELS = {
    "涉及的脚本类型": {
        "MAA": "专项: MAA",
        "M9A": "专项: M9A",
        "MaaEnd": "专项: MaaEnd",
        "HSR": "专项: HSR",
        "SRC": "专项: SRC",
        "OK-WW": "专项: ok-ww",
        "OK-NTE": "专项: ok-nte",
        "BetterGI": "专项: BetterGI",
        "通用脚本": "专项: 通用脚本",
    },
    "出问题的位置": {
        "首页": "模块: 主页",
        "模拟器": "模块: 模拟器",
        "队列": "模块: 调度",
        "调度中心": "模块: 调度",
        "工具": "模块: 工具",
        "设置": "模块: 设置",
        "通知推送": "模块: 通知",
        "软件更新": "模块: 更新",
    },
    "相关功能": {"桌面分身": "桌面分身", "FluxDown": "FluxDown"},
}

HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def suggested_labels(issue: dict) -> set[str]:
    if issue["state"] != "open" or "pull_request" in issue:
        return set()

    answers: dict[str, list[str] | None] = {}
    section: list[str] | None = None
    fence = ""
    for line in (issue.get("body") or "").splitlines():
        marker = FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            if section is not None:
                section.append(line)
            continue
        if heading := HEADING.match(line):
            section = None
            name = (heading[2] or "").strip()
            if heading[1] == "###" and name in FIELD_LABELS:
                # 同名字段出现多次时无法确认原表单选项。
                section = [] if name not in answers else None
                answers[name] = section
        elif section is not None:
            section.append(line)

    labels = set()
    for name, lines in answers.items():
        value = "\n".join(lines or ()).strip()
        if label := FIELD_LABELS[name].get(value):
            labels.add(label)
    return labels - {label["name"] for label in issue["labels"]}


def github_api(*args: str) -> str:
    return subprocess.check_output(["gh", "api", *args], encoding="utf-8")


def fetch_pages(endpoint: str) -> list[dict]:
    pages = json.loads(github_api(endpoint, "--paginate", "--slurp"))
    return [entry for page in pages for entry in page]


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    event_name = os.environ["GITHUB_EVENT_NAME"]
    if event_name == "issues":
        event = json.loads(
            Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
        )
        if event["action"] != "opened":
            return
        issues = [event["issue"]]
    elif event_name == "workflow_dispatch":
        issues = fetch_pages(f"repos/{repo}/issues?state=open&per_page=100")
    else:
        raise ValueError(f"不支持的工作流事件: {event_name}")

    suggestions = {
        issue["number"]: labels
        for issue in issues
        if (labels := suggested_labels(issue))
    }
    existing = (
        {label["name"] for label in fetch_pages(f"repos/{repo}/labels?per_page=100")}
        if suggestions
        else set()
    )
    lines = []
    for number, suggested in sorted(suggestions.items()):
        labels = sorted(suggested & existing)
        if not labels:
            continue
        if event_name == "issues":
            fields = [arg for label in labels for arg in ("-f", f"labels[]={label}")]
            github_api(
                f"repos/{repo}/issues/{number}/labels", "--method", "POST", *fields
            )
        lines.append(
            f"- [#{number}](https://github.com/{repo}/issues/{number})：{', '.join(labels)}"
        )

    summary = "\n".join(lines) if lines else "没有需要追加的标签。"
    print(summary)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        heading = (
            "开放 Issue 补标预览"
            if event_name == "workflow_dispatch"
            else "Issue 自动打标"
        )
        Path(path).write_text(f"## {heading}\n\n{summary}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
