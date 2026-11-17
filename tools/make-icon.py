"""Erzeugt das Programmsymbol (assets/icon.ico) ohne externe Werkzeuge."""

from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 512
BG = (37, 99, 235, 255)      # Blau
FRAME = (255, 255, 255, 255)
PHOTO = (219, 234, 254, 255)
SUN = (253, 224, 71, 255)
MOUNTAIN = (30, 64, 175, 255)
MOUNTAIN_2 = (59, 130, 246, 255)


def render(size: int) -> Image.Image:
    scale = size / SIZE
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Abgerundetes Quadrat
    draw.rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=int(96 * scale), fill=BG
    )

    # Bilderrahmen
    m = int(96 * scale)
    draw.rounded_rectangle(
        (m, m, size - m, size - m),
        radius=int(34 * scale),
        fill=FRAME,
    )

    # Fotofläche
    inner = int(136 * scale)
    draw.rounded_rectangle(
        (inner, inner, size - inner, size - inner),
        radius=int(18 * scale),
        fill=PHOTO,
    )

    # Sonne
    r = int(30 * scale)
    cx, cy = int(196 * scale), int(204 * scale)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=SUN)

    # Berge
    left = int(136 * scale)
    right = int(376 * scale)
    bottom = int(376 * scale)
    draw.polygon(
        [
            (left, bottom),
            (int(236 * scale), int(232 * scale)),
            (int(316 * scale), bottom),
        ],
        fill=MOUNTAIN_2,
    )
    draw.polygon(
        [
            (int(232 * scale), bottom),
            (int(306 * scale), int(196 * scale)),
            (right, bottom),
        ],
        fill=MOUNTAIN,
    )
    return img


def main() -> None:
    target = Path(__file__).resolve().parents[1] / "assets" / "icon.ico"
    target.parent.mkdir(parents=True, exist_ok=True)
    base = render(SIZE)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    base.save(target, format="ICO", sizes=sizes)
    base.resize((256, 256), Image.Resampling.LANCZOS).save(
        target.with_suffix(".png")
    )
    print(f"geschrieben: {target}")


if __name__ == "__main__":
    main()
