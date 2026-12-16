"""Keep the obsolete favicon.svg out of the build. The verified PNG comes from selleros.svg."""
from __future__ import annotations

from pathlib import Path

CLIENT = Path(__file__).resolve().parents[2] / "client"


def test_no_hand_drawn_favicon_svg() -> None:
    if not CLIENT.exists():  # 只装了后端的环境
        return
    assert not (CLIENT / "public" / "favicon.svg").exists(), "favicon.svg 是错图标，用 favicon.png"
    html = (CLIENT / "index.html").read_text(encoding="utf-8")
    assert "image/svg+xml" not in html, "index.html 不要声明 SVG 图标，浏览器会优先用它"
    assert 'href="/favicon.png"' in html
    assert (CLIENT / "public/selleros.svg").is_file()
