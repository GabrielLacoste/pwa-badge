"""The icon of a PWA with a letter in its bottom-right corner (Pillow, optional)."""

from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

ICON_SIZE = 512
FONTS = ("DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "FreeSansBold.ttf")
WHITE = (255, 255, 255, 255)


def resolve_icon(icons_dir: Path, icon: str) -> Path | None:
    """The PNG of an icon: an absolute path, or the largest hicolor icon of that name."""
    if not icon:
        return None
    if Path(icon).is_absolute():
        return Path(icon) if Path(icon).is_file() else None
    return max(icons_dir.glob(f"hicolor/*/apps/{icon}.png"), key=_hicolor_size, default=None)


def _hicolor_size(path: Path) -> int:
    """.../hicolor/<size>x<size>/apps/<icon>.png"""
    match = re.match(r"\d+", path.parts[-3])
    return int(match.group()) if match else 0


class LabelIconPainter:
    """Makes the icons with a letter, once per icon, letter and color."""

    def __init__(self, icons_dir: Path, output_dir: Path) -> None:
        self._icons_dir = icons_dir
        self._output_dir = output_dir

    def is_painted(self, icon: str) -> bool:
        return icon.startswith(str(self._output_dir))

    def paint(self, stem: str, source: str, letter: str, color: str) -> Path | None:
        """The icon of the PWA `stem` with the letter, or None when it cannot be made."""
        try:
            from PIL import ImageColor
        except ImportError:
            log.error("Pillow is missing (python3-pil): no letter on the icon of %s", stem)
            return None
        source_path = resolve_icon(self._icons_dir, source)
        if source_path is None:
            log.error("Icon %r of %s not found: no letter on it", source, stem)
            return None
        try:
            rgb = ImageColor.getrgb(color)[:3]
        except ValueError:
            log.error("Color %r of %s is not a color name or #rrggbb", color, stem)
            return None
        output = self._output_path(stem, letter, color)
        if not _is_up_to_date(output, source_path):
            self._output_dir.mkdir(parents=True, exist_ok=True)
            _draw_letter(source_path, output, letter, rgb)
        return output

    def remove(self, stem: str) -> None:
        for icon in self._output_dir.glob(f"{stem}-*.png"):
            icon.unlink()

    def _output_path(self, stem: str, letter: str, color: str) -> Path:
        safe_color = re.sub(r"[^0-9A-Za-z]", "", color)
        return self._output_dir / f"{stem}-{letter.encode().hex()}-{safe_color}.png"


def _is_up_to_date(output: Path, source: Path) -> bool:
    return output.is_file() and output.stat().st_mtime >= source.stat().st_mtime


def _draw_letter(source: Path, output: Path, letter: str, rgb: tuple[int, int, int]) -> None:
    from PIL import Image, ImageDraw, ImageFont

    size = ICON_SIZE
    with Image.open(source) as source_image:
        image = source_image.convert("RGBA").resize((size, size))
    draw = ImageDraw.Draw(image)
    # bottom-right: the dock shows the notification badge in the top-right corner
    box = (size * 0.51, size * 0.51, size * 0.99, size * 0.99)
    draw.rounded_rectangle(box, radius=size // 10, fill=rgb + (255,), outline=WHITE, width=size // 36)
    font = _bold_font(ImageFont, int(size * (0.45 if len(letter) == 1 else 0.3)))
    center = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2 + size // 80)
    draw.text(center, letter, font=font, fill="white", anchor="mm")
    image.save(output)


def _bold_font(image_font, size: int):
    for name in FONTS:
        try:
            return image_font.truetype(name, size)
        except OSError:
            pass
    try:
        path = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold"],
                              capture_output=True, text=True, check=False).stdout
        return image_font.truetype(path, size)
    except (OSError, ValueError):
        return image_font.load_default(size)
