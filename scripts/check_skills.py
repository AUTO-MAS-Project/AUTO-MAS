"""Check the repository's Agent Skills without running CI or loading an app."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / ".agents" / "skills"
MAX_SKILL_LINES = 120
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
LINK = re.compile(
    r"(?<!\\)\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s()]*(?:\([^()]*\)[^\s()]*)*))"
    r"(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^()]*\)))?\s*\)"
)
REFERENCE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(?:<([^>]+)>|(\S+))")
REPO_PATH = re.compile(
    r"(?:\.agents|\.github|app|changelog\.d|docs|examples|frontend|plugins|res|scripts|tests)"
    r"/(?:[\w.@+-]+/)*[\w.@+-]*/?"
)


def read_frontmatter(lines: list[str]) -> dict[str, str]:
    # shortcut: flat string fields only, extend if skill metadata needs other YAML types.
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("expected YAML frontmatter delimited by ---")
    fields: dict[str, str] = {}
    header = lines[1 : lines.index("---", 1)]
    for index, line in enumerate(header):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"([a-z][a-z0-9_-]*): +(.+)", line)
        if not match or match[1] in fields:
            raise ValueError(f"invalid or duplicate frontmatter field: {line}")
        key, value = match[1], match[2].strip()
        if re.fullmatch(r"[>|][+-]?", value):
            block = []
            for item in header[index + 1 :]:
                if item and not item.startswith(" "):
                    break
                block.append(item)
            first = next((item for item in block if item.strip()), "")
            if not first:
                raise ValueError(f"expected an indented string for {key}")
            indent = len(first) - len(first.lstrip(" "))
            if any(
                item.strip() and not item.startswith(" " * indent) for item in block
            ):
                raise ValueError(f"inconsistent indentation for {key}")
            fields[key] = "\n".join(item[indent:] for item in block)
            header[index + 1 : index + 1 + len(block)] = [""] * len(block)
            continue
        if value.startswith('"'):
            value = json.loads(value)
        elif re.fullmatch(r"'(?:[^']|'')*'", value):
            value = value[1:-1].replace("''", "'")
        elif (
            not value
            or value[0] in "'?:,[]{}#&*!|>%@`"
            or value == "-"
            or value.startswith("- ")
            or re.search(r":(?:\s|$)|\s#", value)
            or re.fullmatch(r"(?i)null|true|false|~|[+-]?\d+(?:\.\d+)?", value)
        ):
            raise ValueError(f"expected a plain or quoted string for {key}")
        fields[key] = value
    return fields


def markdown_lines(lines: list[str]) -> Iterator[tuple[int, str]]:
    fence = ""
    for number, line in enumerate(lines, 1):
        match = FENCE.match(line)
        if not fence:
            if match:
                fence = match[1]
            else:
                yield number, line
        elif match and match[1].startswith(fence) and not line[match.end() :].strip():
            fence = ""


def heading_anchors(path: Path) -> set[str]:
    anchors: set[str] = set()
    previous = ""
    for _, line in markdown_lines(path.read_text(encoding="utf-8").splitlines()):
        anchors.update(
            re.findall(r'<(?:a|h[1-6])\b[^>]*\b(?:id|name)=["\']([^"\']+)', line)
        )
        heading = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        title = heading[1] if heading else ""
        if re.fullmatch(r" {0,3}(?:=+|-+)\s*", line) and previous.strip(" -"):
            title = previous.strip()
        if title:
            title = LINK.sub(
                lambda match: match[0].split("](", 1)[0].lstrip("["), title
            )
            slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
            anchor = slug
            suffix = 1
            while anchor in anchors:
                anchor = f"{slug}-{suffix}"
                suffix += 1
            anchors.add(anchor)
        previous = line
    return anchors


def broken_link(source: Path, target: str) -> str | None:
    url = urlsplit(target)
    if url.scheme or url.netloc:
        return None
    path = unquote(url.path)
    if path.startswith("/"):
        return None
    destination = source.parent / path if path else source
    if not destination.exists():
        return f"missing link target: {target}"
    if (
        url.fragment
        and destination.suffix.lower() == ".md"
        and unquote(url.fragment) not in heading_anchors(destination)
    ):
        return f"missing heading anchor: {target}"
    return None


def check_file(path: Path) -> Iterator[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if path.name == "SKILL.md":
        if len(lines) > MAX_SKILL_LINES:
            yield f"{len(lines)} lines exceeds the {MAX_SKILL_LINES}-line limit"
        try:
            fields = read_frontmatter(lines)
        except ValueError as error:
            yield str(error)
        else:
            if fields.get("name") != path.parent.name:
                yield f"frontmatter name must match {path.parent.name}"
            if not fields.get("description", "").strip():
                yield "frontmatter description must be non-empty"

    for number, line in markdown_lines(lines):
        for code in CODE.finditer(line):
            value = code[2].strip()
            if (
                "..." not in value
                and REPO_PATH.fullmatch(value)
                and not (ROOT / value).exists()
            ):
                yield f"{number}: missing repository path: {value}"
        prose = CODE.sub("code", line)
        reference = REFERENCE.match(prose)
        links = [*LINK.finditer(prose)]
        if reference:
            links.append(reference)
        for link in links:
            problem = broken_link(path, link[1] or link[2] or "")
            if problem:
                yield f"{number}: {problem}"


def main() -> int:
    files = sorted(SKILLS.rglob("*.md"))
    skills = sorted(path for path in SKILLS.iterdir() if path.is_dir())
    problems = [
        f"{path.relative_to(ROOT)}: missing SKILL.md"
        for path in skills
        if not (path / "SKILL.md").is_file()
    ]
    for path in files:
        problems.extend(
            f"{path.relative_to(ROOT)}: {issue}" for issue in check_file(path)
        )
    if problems:
        print("\n".join(problems))
        return 1
    print(f"Checked {len(skills)} skills and {len(files)} Markdown files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
