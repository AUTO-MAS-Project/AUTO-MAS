"""宿主插件预检共用的 PEP 508 约束转换。"""

from packaging.specifiers import SpecifierSet


def without_yanked_pin_exemption(specifiers: SpecifierSet) -> SpecifierSet:
    """保留等值约束，避免 uv 把精确 pin 当作允许选择已撤回版本。"""
    clauses: list[str] = []
    for specifier in specifiers:
        if specifier.operator == "==" and not specifier.version.endswith(".*"):
            clauses.extend((f">={specifier.version}", f"<={specifier.version}"))
        else:
            clauses.append(str(specifier))
    return SpecifierSet(",".join(clauses), prereleases=specifiers.prereleases)
