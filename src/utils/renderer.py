"""Playwright Chromium renderer converting editorial HTML/SVG visuals to crisp PNGs."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Tuple

from src.utils.config import load_visual_defaults
from src.utils.logger import get_logger

logger = get_logger(__name__)


def render_html_to_png(
    html_content: str,
    output_png_path: str | Path,
    width: int | None = None,
    height: int | None = None,
    device_scale_factor: int | None = None,
) -> Path:
    """Render a standalone HTML/SVG string to a high-DPI PNG image using Playwright.

    Args:
        html_content: Complete HTML document string.
        output_png_path: Destination ``.png`` path.
        width: Viewport width in CSS pixels (defaults to ``config/strategy.json``).
        height: Viewport height in CSS pixels (defaults to ``config/strategy.json``).
        device_scale_factor: Pixel density multiplier (2 = retina crispness for X).

    Returns:
        Path to the saved PNG file.
    """
    return render_batch_html_to_png(
        items=[(html_content, output_png_path)],
        width=width,
        height=height,
        device_scale_factor=device_scale_factor,
    )[0]


def render_batch_html_to_png(
    items: Iterable[Tuple[str, str | Path]],
    width: int | None = None,
    height: int | None = None,
    device_scale_factor: int | None = None,
) -> list[Path]:
    """Render multiple HTML documents to PNGs reusing a single Chromium browser session.

    Args:
        items: Sequence of ``(html_content, output_png_path)`` pairs.
        width: Optional viewport width override.
        height: Optional viewport height override.
        device_scale_factor: Optional pixel ratio override.

    Returns:
        List of Paths to the generated PNG images.
    """
    from playwright.sync_api import sync_playwright

    defaults = load_visual_defaults()
    vw = width or defaults.width
    vh = height or defaults.height
    scale = device_scale_factor or defaults.device_scale_factor

    pairs = [(html_str, Path(path)) for html_str, path in items]
    if not pairs:
        return []

    rendered_paths: list[Path] = []
    launch_args = ["--disable-gpu", "--disable-dev-shm-usage"]
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True, args=launch_args)
        except Exception as exc:
            logger.warning(
                "Bundled Playwright Chromium unavailable (%s); retrying with system Chrome channel.",
                exc,
            )
            browser = playwright.chromium.launch(
                headless=True,
                channel="chrome",
                args=launch_args,
            )
        try:
            context = browser.new_context(
                viewport={"width": vw, "height": vh},
                device_scale_factor=scale,
            )
            page = context.new_page()
            for html_str, out_path in pairs:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                page.set_content(html_str, wait_until="load")
                page.screenshot(path=str(out_path), type="png", full_page=False)
                rendered_paths.append(out_path)
                logger.info("Rendered high-DPI PNG (%dx%d @%dx) -> %s", vw, vh, scale, out_path)
            context.close()
        finally:
            browser.close()

    return rendered_paths
