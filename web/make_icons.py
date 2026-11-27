"""Rigenera le icone della PWA in web/icons/ dal logo web/logo-source.png (serve Pillow: pip install pillow). Non serve sul Pi."""
from pathlib import Path
from PIL import Image, ImageChops, ImageDraw

OUT = Path(__file__).parent / "icons"
DARK = (5, 9, 18)
BLUE = (37, 99, 235, 255)


def plane(d, size, scale, fill):
    """Aeroplanino di carta, centrato, che occupa `scale` del lato."""
    c, u = size / 2, size * scale / 2
    pts = [(c - u, c + u * .15), (c + u, c - u), (c + u * .1, c + u), (c - u * .08, c + u * .2)]
    d.polygon(pts, fill=fill)
    d.polygon([(c - u * .08, c + u * .2), (c + u * .1, c + u), (c - u * .25, c + u * .55)], fill=(255, 255, 255, 190) if fill[:3] == (255, 255, 255) else fill)


def icon(size, rounded=True, scale=.52, bg=BLUE, fg=(255, 255, 255, 255)):
    big = size * 4
    im = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if bg:
        d.rounded_rectangle((0, 0, big - 1, big - 1), radius=big * .22 if rounded else 0, fill=bg)
    plane(d, big, scale, fg)
    return im.resize((size, size), Image.LANCZOS)


def logo_square():
    """Il logo ritagliato sul quadrato scuro (il file ha gli angoli bianchi) e con gli angoli riempiti di scuro."""
    im = Image.open(Path(__file__).parent / "logo-source.png").convert("RGB")
    nonwhite = ImageChops.difference(im, Image.new("RGB", im.size, (255, 255, 255))).convert("L").point(lambda v: 255 if v > 40 else 0)
    box = nonwhite.getbbox()
    inset = 16  # toglie il bordo chiaro lasciato dall'antialiasing sugli angoli arrotondati
    sq = im.crop((box[0] + inset, box[1] + inset, box[2] - inset, box[3] - inset)).resize((1024, 1024), Image.LANCZOS)
    mask = Image.new("L", sq.size, 0)  # angoli: i pixel chiari vicino ai bordi diventano scuri
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 1023, 1023), radius=200, fill=255)
    full = Image.new("RGB", sq.size, DARK)
    full.paste(sq, (0, 0), mask)
    return full, mask


OUT.mkdir(exist_ok=True)
full, mask = logo_square()


def rounded(size):
    out = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    out.paste(full, (0, 0), mask)
    return out.resize((size, size), Image.LANCZOS)


rounded(192).save(OUT / "icon-192.png")
rounded(512).save(OUT / "icon-512.png")
rounded(512).save(OUT / "logo.png")  # per intestazione e accesso
rounded(32).save(OUT / "favicon.png")
mk = Image.new("RGB", (512, 512), DARK)  # maschera sicura: il logo occupa l'80% al centro
mk.paste(full.resize((410, 410), Image.LANCZOS), (51, 51))
mk.save(OUT / "icon-maskable-512.png")
ap = Image.new("RGB", (180, 180), DARK)  # iOS arrotonda da solo: niente angoli trasparenti
ap.paste(full.resize((180, 180), Image.LANCZOS), (0, 0))
ap.save(OUT / "apple-touch-icon.png")
icon(96, bg=None, scale=.85).save(OUT / "badge.png")  # monocromatica per la barra di stato di Android
print("icone create in", OUT)
