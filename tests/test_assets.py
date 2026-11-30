"""The app icon: the one asset a judge sees before any screen.

The icon shipped as an RGB PNG, so the host painted its background as a black square in the sidebar row and the
store card, next to app icons that float on the dashboard's own surface. Colour type 6 is RGBA and colour type 2
is RGB, so the header alone catches the regression without Pillow, which the project's venv does not have.
"""
import struct
from pathlib import Path

ICON = Path(__file__).resolve().parent.parent / "assets" / "icon.png"


def _ihdr(path: Path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    length, kind = struct.unpack(">I4s", data[8:16])
    assert kind == b"IHDR", f"first chunk is {kind!r}, not IHDR"
    return struct.unpack(">IIBBBBB", data[16:16 + length])


def test_the_icon_has_an_alpha_channel_so_it_does_not_paint_a_black_square():
    width, height, depth, colour, compression, filtering, interlace = _ihdr(ICON)
    assert colour == 6, "colour type 6 is RGBA; 2 is RGB, which draws a black background in the dashboard"
    assert depth == 8
    assert compression == 0 and filtering == 0 and interlace == 0


def test_the_icon_is_square_and_big_enough_for_a_store_card():
    width, height, *_ = _ihdr(ICON)
    assert width == height >= 256, f"{width}x{height} is too small or not square"
