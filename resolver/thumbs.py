"""Picker tiles: a YouTube thumbnail with its title drawn under it. Needs Pillow."""
import io

from PIL import Image, ImageDraw, ImageFont

import ytcore

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
W, H, PH = 640, 480, 360   # 4:3 overall: the Show draws a gallery's pictures in squarer frames than 16:9
BG = (16, 24, 32)


def _font(size):
    try:
        return ImageFont.truetype(FONT, size)
    except Exception:
        return ImageFont.load_default()


def _wrap(d, text, font, maxw, maxlines):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if d.textlength(t, font=font) > maxw and cur:
            lines.append(cur)
            cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    if len(lines) > maxlines:
        lines = lines[:maxlines]
        while lines[-1] and d.textlength(lines[-1] + "...", font=font) > maxw:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "..."
    # One word wider than the tile: cut it too.
    out = []
    for line in lines:
        while line and d.textlength(line, font=font) > maxw:
            line = line[:-4] + "..."
        out.append(line)
    return out


def _badge(d, xy, text, font, fg, anchor_right=False):
    x, y = xy
    tw = d.textlength(text, font=font)
    if anchor_right:
        x -= tw + 24
    d.rounded_rectangle([x, y, x + tw + 24, y + 46], radius=10, fill=(0, 0, 0))
    d.text((x + 12, y + 5), text, font=font, fill=fg)


def make_tile(n, title, picture=None, date="", duration=""):
    """A 640x480 JPEG: the thumbnail (JPEG bytes, or None for a plain tile) in the top 360, the title
    in two lines under it, the tile's number at the top right, its age at the top left and its length
    at the bottom right. Side margins survive the Show cropping the frame."""
    im = Image.new("RGB", (W, H), BG)
    if picture:
        try:
            im.paste(Image.open(io.BytesIO(picture)).convert("RGB").resize((W, PH)), (0, 0))
        except Exception:
            pass
    d = ImageDraw.Draw(im)
    tf, bf = _font(40), _font(30)
    x0, maxw = 40, W - 80
    for i, line in enumerate(_wrap(d, ytcore.tile_title(title), tf, maxw, 2)):
        d.text((x0, PH + 10 + 52 * i), line, font=tf, fill=(255, 255, 255))
    _badge(d, (W - 30, 16), str(n), bf, (255, 255, 255), anchor_right=True)
    if date:
        _badge(d, (30, 16), date, bf, (255, 214, 10))
    if duration:
        _badge(d, (W - 30, PH - 62), duration, bf, (255, 255, 255), anchor_right=True)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def make_blank(n):
    """An empty tile for a slot the search had no result for."""
    return make_tile(n, "No result", None)
