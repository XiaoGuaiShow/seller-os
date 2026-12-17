"""常春藤工作台的样式契约。页面行为由 workbench-defaults.mjs 验证。"""

import re
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[2] / "client" / "src"
_STYLES = _SRC / "styles"


def _css(path: Path) -> str:
    return re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)


def _rules(path: Path):
    text = re.sub(r"@media[^{]*\{", "", _css(path))
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
        yield match.group(1).strip(), match.group(2)


def test_single_workbench_appearance():
    """旧偏好不得再次控制首屏、路由或智能体子树。"""
    for path in _SRC.rglob("*"):
        if path.suffix not in {".ts", ".tsx", ".js", ".jsx"}:
            continue
        source = path.read_text(encoding="utf-8")
        for key in ("seller-os.theme", "seller-os.shell", "seller-os:theme-changed", "seller-os.ui.logo"):
            assert key not in source, f"{path} 仍依赖 {key}"

    for path in _STYLES.glob("*.css"):
        css = _css(path)
        assert not re.search(r"\[data-(?:theme|skin|mode|logo)\b", css), path
        families = re.findall(r"""\[data-family=["']?([\w-]+)""", css)
        assert set(families) <= {"ivy"}, path


def test_palette_covers_workbench_and_agent_colors():
    """防止移除旧的基础色后，公共颜色或智能体灰阶引用空变量。"""
    css = "\n".join(_css(path) for path in _STYLES.glob("*.css"))
    defined = set(re.findall(r"(--lc-[\w-]+|--ag-n\d+)\s*:", css))
    used = set(re.findall(r"var\((--lc-[\w-]+)", css))
    used.update(f"--ag-n{n}" for n in (50, *range(100, 1000, 100), 950))
    assert not used - defined
    assert re.search(r"--lc-c-brand:\s*0\s+135\s+60\s*;", css)
    assert re.search(r"--ivy:\s*#3d5a2a;", css)
    assert re.search(r"color-scheme:\s*light\s*;", css)


@pytest.mark.parametrize("name", ["quota.css", "fab-accessories.css", "browser-tabs.css"])
def test_shared_components_do_not_read_family_private_tokens(name):
    assert not re.search(r"var\(--(?:rf|zm)-", _css(_STYLES / name))


def test_table_headers_are_never_transparent():
    """横向滚动时冻结表头必须遮住后方文字。"""
    for path in _STYLES.glob("*.css"):
        for selector, body in _rules(path):
            if re.search(r"thead[^,{]*\bth\b", selector):
                assert not re.search(r"background(?:-color)?\s*:\s*(?:transparent|none)\b", body), (
                    path, selector,
                )


def test_active_tab_has_visible_edges_without_tinting_header():
    """选中页签靠边线和阴影与同色页头区分。"""
    rules = list(_rules(_STYLES / "browser-tabs.css"))
    active = next(body for selector, body in rules if selector == ".dsx-head.has-tabs .dsx-tab.on")
    assert "border-color:" in active and "box-shadow:" in active
    for selector, body in rules:
        if selector.endswith(".dsx-head.has-tabs"):
            assert not re.search(r"background(?:-color)?\s*:\s*(?!none\b|transparent\b)\S", body)
