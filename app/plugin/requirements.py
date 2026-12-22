"""宿主插件预检共用的 PEP 508 约束转换。"""

from collections.abc import Iterable, Mapping

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet


def active_requirements(
    requires: Iterable[str],
    marker_env: Mapping[str, str] | None = None,
) -> list[Requirement]:
    """返回指定 marker 环境下生效的 PEP 508 依赖列表。"""
    env = dict(marker_env) if marker_env is not None else {"extra": ""}
    active: list[Requirement] = []
    for raw in requires:
        try:
            req = Requirement(raw)
        except InvalidRequirement:
            continue
        if req.marker is None or req.marker.evaluate(env):
            active.append(req)
    return active


def without_yanked_pin_exemption(specifiers: SpecifierSet) -> SpecifierSet:
    """保留等值约束，避免 uv 把精确 pin 当作允许选择已撤回版本。"""
    clauses: list[str] = []
    for specifier in specifiers:
        if specifier.operator == "==" and not specifier.version.endswith(".*"):
            clauses.extend((f">={specifier.version}", f"<={specifier.version}"))
        else:
            clauses.append(str(specifier))
    return SpecifierSet(",".join(clauses), prereleases=specifiers.prereleases)
