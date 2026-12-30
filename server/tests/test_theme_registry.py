"""统一工作台的样式契约。页面行为由 workbench-defaults.mjs 验证。"""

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
    defined = set(re.findall(r"(--lc-[\w-]+|--ag-[nb]\d+)\s*:", css))
    used = set(re.findall(r"var\((--lc-[\w-]+)", css))
    tailwind = (_SRC.parent / "tailwind.config.js").read_text(encoding="utf-8")
    used.update(re.findall(r"var\((--(?:ag-[nb]\d+|lc-[\w-]+))", tailwind))
    used.update(f"--ag-n{n}" for n in (50, *range(100, 1000, 100), 950))
    assert not used - defined
    assert re.search(r"--lc-c-brand:\s*0\s+102\s+204\s*;", css)
    assert re.search(r"--ivy:\s*var\(--lc-brand-text\);", css)
    assert re.search(r"color-scheme:\s*light\s*;", css)


def test_workbench_palette_text_contrast():
    """只用基础色板中的实际颜色，检查按钮、辅助文字和状态标签。"""
    css = _css(_STYLES / "lucent-tokens.css")
    colors = dict(re.findall(r"--lc-([\w-]+):\s*([^;]+);", css))

    def luminance(key):
        value = colors[key]
        rgb = bytes.fromhex(value[1:]) if value.startswith("#") else map(int, value.split())
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
                  for v in (channel / 255 for channel in rgb)]
        r, g, b = linear
        return .2126 * r + .7152 * g + .0722 * b

    for foreground, background in [
        ("c-paper", "c-brand"), ("c-brand-text", "c-brand-soft"),
        ("c-faint", "c-canvas"), ("c-faint", "c-hair"),
        ("c-ok", "c-ok-bg"), ("c-warn", "c-warn-bg"),
        ("c-accent", "c-bad-bg"), ("c-info", "info-bg"),
    ]:
        dark, light = sorted((luminance(foreground), luminance(background)))
        assert (light + .05) / (dark + .05) >= 4.5, (foreground, background)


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
    """页签保留边线和阴影，页头底色由主题统一提供。"""
    rules = list(_rules(_STYLES / "browser-tabs.css"))
    active = next(body for selector, body in rules if selector == ".dsx-head.has-tabs .dsx-tab.on")
    assert "border-color:" in active and "box-shadow:" in active
    for selector, body in rules:
        if selector.endswith(".dsx-head.has-tabs"):
            assert not re.search(r"background(?:-color)?\s*:\s*(?!none\b|transparent\b)\S", body)


def test_agent_status_channels():
    css = _css(_STYLES / "lucent-tokens.css")
    for key in ("ok", "warn", "bad"):
        for part in ("bg", "line"):
            assert f"--lc-{key}-{part}: rgb(var(--lc-c-{key}-{part}));" in css
    for key in ("brand", "brand-text", "brand-pressed", "ok", "warn", "accent"):
        assert re.search(rf"--lc-c-{key}:\s*\d+\s+\d+\s+\d+;", css)
