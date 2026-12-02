"""Generate the application icon (PNG + multi-size ICO) – no design assets needed."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "barcode_redactor" / "resources"


def draw(size: int = 256) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    s = size / 256
    d.rounded_rectangle([8 * s, 8 * s, 248 * s, 248 * s], radius=48 * s, fill=(37, 99, 235, 255))
    d.rounded_rectangle([40 * s, 56 * s, 216 * s, 200 * s], radius=14 * s, fill=(255, 255, 255, 255))
    x = 58
    for w in (6, 3, 9, 3, 6, 12, 3, 6, 3, 9, 6, 3):  # bars on the left half
        if x > 128:
            break
        d.rectangle([x * s, 76 * s, (x + w) * s, 180 * s], fill=(17, 24, 39, 255))
        x += w + 5
    d.rectangle([132 * s, 70 * s, 200 * s, 186 * s], fill=(17, 24, 39, 255))  # redaction block
    return im


def draw_batch(size: int = 256) -> Image.Image:
    """Batch Redactor: a stack of pages with redacted lines."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    s = size / 256
    d.rounded_rectangle([8 * s, 8 * s, 248 * s, 248 * s], radius=48 * s, fill=(124, 58, 237, 255))
    for k, off in enumerate((28, 14, 0)):
        x0, y0 = (62 + off) * s, (44 - off) * s
        d.rounded_rectangle([x0, y0, x0 + 120 * s, y0 + 160 * s], radius=10 * s,
                            fill=(255, 255, 255, 255 if k == 2 else 170), outline=(90, 40, 180, 255), width=max(1, int(3 * s)))
    x0, y0 = 62 * s, 44 * s
    for i, (w, red) in enumerate(((80, False), (60, True), (90, False), (50, True), (70, False))):
        y = y0 + (30 + i * 24) * s
        d.rectangle([x0 + 18 * s, y, x0 + (18 + w) * s, y + (12 if red else 6) * s],
                    fill=(17, 24, 39, 255) if red else (120, 120, 140, 255))
    return im


def draw_area(size: int = 256) -> Image.Image:
    """Area Redactor: a page with a dashed selection box filled black."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    s = size / 256
    d.rounded_rectangle([8 * s, 8 * s, 248 * s, 248 * s], radius=48 * s, fill=(220, 38, 38, 255))
    d.rounded_rectangle([58 * s, 36 * s, 198 * s, 220 * s], radius=12 * s, fill=(255, 255, 255, 255))
    for i in range(6):
        y = (62 + i * 24) * s
        d.rectangle([76 * s, y, (76 + (90 if i % 2 else 104)) * s, y + 7 * s], fill=(150, 150, 160, 255))
    d.rectangle([92 * s, 104 * s, 214 * s, 156 * s], fill=(17, 24, 39, 255))
    for x in range(84, 222, 14):  # dashed selection outline
        d.rectangle([x * s, 96 * s, (x + 7) * s, 99 * s], fill=(17, 24, 39, 255))
        d.rectangle([x * s, 161 * s, (x + 7) * s, 164 * s], fill=(17, 24, 39, 255))
    return im


if __name__ == "__main__":
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    OUT.mkdir(parents=True, exist_ok=True)
    big = draw(256)
    big.save(OUT / "icon.png")
    big.save(OUT / "icon.ico", sizes=sizes)
    bout = OUT.parent.parent / "batch_redactor" / "resources"
    bout.mkdir(parents=True, exist_ok=True)
    b = draw_batch(256)
    b.save(bout / "icon.png")
    b.save(bout / "icon.ico", sizes=sizes)
    aout = OUT.parent.parent / "area_redactor" / "resources"
    aout.mkdir(parents=True, exist_ok=True)
    a = draw_area(256)
    a.save(aout / "icon.png")
    a.save(aout / "icon.ico", sizes=sizes)
    print("icons written to", OUT, bout, aout)
