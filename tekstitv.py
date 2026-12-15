#!/usr/bin/env python3
"""Yle Teksti-TV in the terminal. Standard library only, Python 3.9+.

    tekstitv              start at page 100
    tekstitv 201          start at page 201
    tekstitv 100/2        page 100, subpage 2
    tekstitv --help       all options
"""

# bash script to update gh user and repo in installation files and README:
# sed -i -E 's#githubusercontent\.com/[^/]+/[^/]+/#githubusercontent.com/otthe/teksti-tv/#g' README.md install.sh install.ps1

import argparse
import base64
import binascii
import contextlib
import html
import http.client
import json
import os
import re
import shutil
import signal
import ssl
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from collections import Counter, OrderedDict
from itertools import groupby

WINDOWS = os.name == "nt"

if WINDOWS:
    import ctypes
    import queue
    import threading
    from ctypes import wintypes
else:
    import select
    import termios
    import tty

COLS = 40  # a teletext page is 40 x 24 character cells
ROWS = 24

# The section list shown beside the page. Edit it to add your own favourites.
SECTIONS = [
    ("100", "Etusivu"),
    ("102", "Kotimaa"),
    ("130", "Ulkomaat"),
    ("160", "Talous"),
    ("189", "Sähkön hinta nyt"),
    ("190", "News in English"),
    ("199", "Hakemistot"),
    ("201", "Urheilu"),
    ("220", "Palloilulajit"),
    ("235", "NHL"),
    ("300", "TV-ohjelmat"),
    ("350", "Ohjelmaopas"),
    ("400", "Sää ja liikenne"),
    ("470", "Veikkaus"),
    ("500", "Alueuutiset"),
    ("600", "Urheilun suurtapahtumat"),
    ("670", "Eurojalkapallo"),
    ("700", "På svenska"),
    ("800", "Viikkomakasiini"),
    ("830", "Joulukalenterit"),
]


class TekstiTVError(Exception):
    pass


class NotFound(TekstiTVError):
    pass


def clamp(value, low, high):
    return max(low, min(value, high))


# --- pictures --------------------------------------------------------------


class Image:
    """A decoded picture. `rows` is a list of rows of 0xRRGGBB integers."""

    SIGNATURE = b"\x89PNG\r\n\x1a\n"
    CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}

    def __init__(self, rows):
        self.rows = rows
        self.height = len(rows)
        self.width = len(rows[0])

    def invert(self, rects):
        """Copy of the image with the colours inverted inside the rectangles."""
        rows = list(self.rows)
        for x1, y1, x2, y2 in rects:
            x1, x2 = clamp(x1, 0, self.width), clamp(x2, 0, self.width)
            for y in range(clamp(y1, 0, self.height), clamp(y2, 0, self.height)):
                row = list(rows[y])
                row[x1:x2] = [c ^ 0xFFFFFF for c in row[x1:x2]]
                rows[y] = row
        return Image(rows)

    def to_png(self):
        colors = {c: c.to_bytes(3, "big") for c in set().union(*self.rows)}
        raw = b"".join(b"\0" + b"".join([colors[c] for c in row]) for row in self.rows)
        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        return (self.SIGNATURE + self._chunk(b"IHDR", header)
                + self._chunk(b"IDAT", zlib.compress(raw, 1)) + self._chunk(b"IEND", b""))

    @staticmethod
    def _chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    @classmethod
    def from_png(cls, data):
        if not data.startswith(cls.SIGNATURE):
            raise TekstiTVError("The page image is not a PNG")
        try:
            return cls._decode(data)
        except (zlib.error, struct.error, IndexError, ValueError, TypeError):
            raise TekstiTVError("The page image is damaged") from None

    @classmethod
    def _decode(cls, data):
        pos = len(cls.SIGNATURE)
        header, palette, idat = None, [], b""
        while pos + 8 <= len(data):
            length, kind = struct.unpack_from(">I4s", data, pos)
            body = data[pos + 8:pos + 8 + length]
            if kind == b"IHDR":
                header = struct.unpack(">IIBBBBB", body)
            elif kind == b"PLTE":
                palette = [int.from_bytes(body[i:i + 3], "big") for i in range(0, len(body), 3)]
            elif kind == b"IDAT":
                idat += body
            elif kind == b"IEND":
                break
            pos += length + 12
        if not header:
            raise TekstiTVError("The page image has no header")

        width, height, depth, color, _, _, interlace = header
        channels = cls.CHANNELS.get(color)
        if interlace or not channels or (depth != 8 and not (channels == 1 and depth < 8)):
            raise TekstiTVError("Unsupported PNG format in the page image")

        palette += [0] * (256 - len(palette))
        stride = (width * channels * depth + 7) // 8
        lines = cls._unfilter(zlib.decompress(idat), height, stride, max(channels * depth // 8, 1))
        return cls([cls._to_rgb(line, width, depth, color, palette) for line in lines])

    @staticmethod
    def _unfilter(raw, height, stride, bpp):
        if len(raw) < height * (stride + 1):
            raise ValueError("short image")
        previous = bytearray(stride)
        lines = []
        for y in range(height):
            start = y * (stride + 1)
            kind = raw[start]
            line = bytearray(raw[start + 1:start + 1 + stride])
            if kind == 1:
                for i in range(bpp, stride):
                    line[i] = (line[i] + line[i - bpp]) & 255
            elif kind == 2:
                line = bytearray([(a + b) & 255 for a, b in zip(line, previous)])
            elif kind == 3:
                for i in range(stride):
                    left = line[i - bpp] if i >= bpp else 0
                    line[i] = (line[i] + (left + previous[i]) // 2) & 255
            elif kind == 4:
                for i in range(stride):
                    left, corner = (line[i - bpp], previous[i - bpp]) if i >= bpp else (0, 0)
                    up = previous[i]
                    guess = left + up - corner
                    dl, du, dc = abs(guess - left), abs(guess - up), abs(guess - corner)
                    best = left if dl <= du and dl <= dc else up if du <= dc else corner
                    line[i] = (line[i] + best) & 255
            elif kind != 0:
                raise ValueError("unknown filter")
            lines.append(line)
            previous = line
        return lines

    @staticmethod
    def _to_rgb(line, width, depth, color, palette):
        if depth < 8:
            per_byte, mask = 8 // depth, (1 << depth) - 1
            line = [(line[x // per_byte] >> (8 - depth * (x % per_byte + 1))) & mask for x in range(width)]
        if color == 3:
            return [palette[i] for i in line]
        if color == 0:
            top = (1 << depth) - 1
            return [v * 255 // top * 0x010101 for v in line]
        if color == 4:
            return [v * 0x010101 for v in line[::2]]
        step = 3 if color == 2 else 4
        return [(r << 16) | (g << 8) | b for r, g, b in zip(line[::step], line[1::step], line[2::step])]


# --- pages -----------------------------------------------------------------


class Link:
    def __init__(self, target, rect):
        self.target = target
        self.rects = [rect]

    def covers(self, x, y):
        return any(x1 <= x <= x2 and y1 <= y <= y2 for x1, y1, x2, y2 in self.rects)

    @property
    def label(self):
        page, sub = self.target.split("_")
        return f"{page}/{int(sub)}" if int(sub) > 1 else page


def first_match(pattern, text, default=None, flags=re.S):
    match = re.search(pattern, text, flags)
    return match.group(1) if match else default


class Page:
    """One subpage, built from an entry in Yle's JSON response."""

    TARGET = r'data-yle-ttv-page-name="([0-9]{3}_[0-9]{4})"'

    def __init__(self, data):
        try:
            content = data["content"]
            info = data["info"]["page"]
            self.name = info["name"]
            if not re.fullmatch(r"[0-9]{3}_[0-9]{4}", self.name):
                raise TekstiTVError("Yle returned an unexpected page name")
            self.number, sub = self.name.split("_")
            self.subpage = int(sub)
            count = info.get("subpages")
            self.subpage_count = int(count) if count else None
            encoded = first_match(r"base64,([A-Za-z0-9+/=\s]+)", content["image"])
            if not encoded:
                raise TekstiTVError("Yle returned a page without an image")
            self.png = base64.b64decode(encoded)
            self.lines = self._parse_text(content.get("text") or "")
            self.links = self._parse_links(content.get("image_map") or "")
            self._parse_pagination(content.get("pagination") or "")
        except (KeyError, TypeError, ValueError, AttributeError, binascii.Error):
            raise TekstiTVError("Yle's response has changed and can't be read") from None
        self._image = None

    @property
    def image(self):
        if self._image is None:
            self._image = Image.from_png(self.png)
        return self._image

    def to_text(self):
        return "\n".join(line.rstrip() for line in self.lines).rstrip()

    @staticmethod
    def _parse_text(source):
        # The heading (<h2>) is screen row 0. The <pre> block starts on row 1.
        heading = first_match(r"<h2[^>]*>(.*?)</h2>", source, "")
        body = first_match(r"<pre[^>]*>(.*?)</pre>", source, "")
        rows = []
        for line in [re.sub(r"[\r\n]", "", heading), *re.split(r"\r?\n", body)][:ROWS]:
            clean = html.unescape(re.sub(r"<[^>]*>", "", line))
            clean = re.sub(r"[\x00-\x1f\x7f-\xa0]", " ", clean)
            rows.append(clean[:COLS].ljust(COLS))
        return rows + [" " * COLS] * (ROWS - len(rows))

    def _parse_links(self, source):
        # Double-height rows have one area per row, so touching areas are merged.
        links = []
        for tag in re.findall(r"<area\b[^>]*>", source):
            target = first_match(self.TARGET, tag)
            rect = [int(n) for n in first_match(r'coords="([0-9,]+)"', tag, "").split(",") if n]
            if not target or len(rect) != 4:
                continue
            rect[2] += 1
            for link in links:
                last = link.rects[-1]
                if link.target == target and last[0] == rect[0] and last[3] == rect[1]:
                    link.rects.append(rect)
                    break
            else:
                links.append(Link(target, rect))
        return links

    def _parse_pagination(self, source):
        titles = {first_match(r'title="([^"]*)"', tag): first_match(self.TARGET, tag)
                  for tag in re.findall(r"<a\b[^>]*>", source)}
        self.previous_page = titles.get("Edellinen sivu")
        self.next_page = titles.get("Seuraava sivu")
        self.previous_subpage = titles.get("Edellinen alasivu")
        self.next_subpage = titles.get("Seuraava alasivu")


class Client:
    """Fetches pages from the endpoint that yle.fi/tekstitv itself uses."""

    URL = os.environ.get("TEKSTITV_URL", "https://yle.fi/aihe/yle-ttv/json")
    CACHE_SECONDS = 60
    CACHE_PAGES = 50

    def __init__(self):
        self._cache = OrderedDict()
        self._counts = {}

    def subpage_count(self, page):
        return self._counts.get(page.number)

    def fetch(self, name, refresh=False):
        page, fetched = self._cache.get(name, (None, 0))
        if page and not refresh and time.monotonic() - fetched < self.CACHE_SECONDS:
            return page
        page = Page(self._request(name))
        if page.subpage_count:
            self._counts[page.number] = page.subpage_count
        self._cache.pop(name, None)
        self._cache[name] = (page, time.monotonic())
        if len(self._cache) > self.CACHE_PAGES:
            self._cache.popitem(last=False)
        return page

    def _request(self, name):
        number, sub = name.split("_")
        missing = f"Page {number}{f'/{int(sub)}' if int(sub) > 1 else ''} is not on air"
        request = urllib.request.Request(f"{self.URL}?P={name}", headers={
            "User-Agent": "tekstitv-terminal/1.0 (Python)", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                body = response.read()
        except urllib.error.HTTPError as error:
            error.close()
            if error.code == 404:
                raise NotFound(missing) from None
            raise TekstiTVError(f"Yle answered with HTTP {error.code}") from None
        except (OSError, http.client.HTTPException) as error:
            reason = getattr(error, "reason", None) or error
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise TekstiTVError("Python can't verify Yle's certificate (see the README)") from None
            raise TekstiTVError(f"Can't reach Yle: {reason}") from None
        try:
            entries = json.loads(body.decode("utf-8"))["data"]
        except (ValueError, KeyError, TypeError):
            raise TekstiTVError("Yle's response has changed and can't be read") from None
        if not entries:
            raise NotFound(missing)
        return entries[0]


# --- drawing ---------------------------------------------------------------


class Layout:
    """Where a page sits on screen, in terminal cells. Positions are 0-based."""

    def __init__(self, left, top, width, height):
        self.left, self.top, self.width, self.height = left, top, width, height

    def to_image(self, x, y, image):
        """Terminal cell to pixel position in the page image."""
        x, y = x - self.left, y - self.top
        if not (0 <= x < self.width and 0 <= y < self.height):
            return None
        return int((x + 0.5) * image.width / self.width), int((y + 0.5) * image.height / self.height)


class CellRenderer:
    """Draws pages with ordinary characters: real text, with colours sampled
    from the image, and teletext graphics as Unicode 2x3 block characters."""

    clear = ""

    def __init__(self, wide=False):
        self.wide = wide
        self._page = self._grid = None

    def layout(self, _image, cols, rows):
        scale = 2 if self.wide and cols >= COLS * 2 else 1
        return Layout(max((cols - COLS * scale) // 2, 0), max((rows - ROWS) // 2, 0), COLS * scale, ROWS)

    def draw(self, page, layout, selected, max_rows, max_cols):
        return "".join(
            f"\x1b[{layout.top + y + 1};{layout.left + 1}H" + self._line(page, row, y, layout, selected, max_cols)
            for y, row in enumerate(self._cells(page)[:max_rows]))

    def print(self, page, cols, _rows):
        layout = self.layout(page.image, cols, ROWS)
        return "".join(self._line(page, row, y, layout, None, cols) + "\n"
                       for y, row in enumerate(self._cells(page)))

    def _cells(self, page):
        """Grid of (character or 6-bit block pattern, foreground, background, bold)."""
        if self._page is not page:
            self._page, self._grid = page, self._build(page)
        return self._grid

    def _line(self, page, row, y, layout, selected, max_cols):
        doubled = layout.width > COLS
        style, out = None, []
        for x, (glyph, fg, bg, bold) in enumerate(row[:max_cols // 2 if doubled else max_cols]):
            if selected and selected.covers((x + 0.5) * page.image.width / COLS,
                                            (y + 0.5) * page.image.height / ROWS):
                fg, bg = fg ^ 0xFFFFFF, bg ^ 0xFFFFFF
            if (fg, bg, bold) != style:
                style = (fg, bg, bold)
                out.append(self._sgr(*style))
            out.append(self._double(glyph) if doubled else self._single(glyph))
        return "".join(out) + "\x1b[0m"

    @staticmethod
    def _sgr(fg, bg, bold):
        return (f"\x1b[{1 if bold else 22};38;2;{fg >> 16};{(fg >> 8) & 255};{fg & 255};"
                f"48;2;{bg >> 16};{(bg >> 8) & 255};{bg & 255}m")

    def _single(self, glyph):
        return self._block(glyph) if isinstance(glyph, int) else glyph

    def _double(self, glyph):
        if not isinstance(glyph, int):
            return glyph + " "
        left, right = glyph & 0b010101, (glyph >> 1) & 0b010101
        return self._block(left | (left << 1)) + self._block(right | (right << 1))

    @staticmethod
    def _block(bits):
        # Bits run left to right, top to bottom, lowest bit first.
        special = {0: " ", 21: "▌", 42: "▐", 63: "█"}
        return special.get(bits) or chr(0x1FB00 + bits - 1 - (bits > 21) - (bits > 42))

    def _build(self, page):
        image = page.image
        width, height = image.width // COLS, image.height // ROWS
        tall_above = [False] * COLS
        grid = []
        for y in range(ROWS):
            strip = image.rows[y * height:(y + 1) * height]
            tall_row = [False] * COLS
            row = []
            for x in range(COLS):
                pixels = [r[x * width:(x + 1) * width] for r in strip]
                colors = Counter(c for line in pixels for c in line)
                bg = Counter(line[0] for line in pixels).most_common(1)[0][0]
                fg = next((c for c, _ in colors.most_common() if c != bg), bg)
                char = page.lines[y][x]
                if tall_above[x] and char == " ":
                    # The lower half of a double-height letter carries no text of its own.
                    row.append((" ", bg, bg, False))
                elif fg == bg:
                    row.append((" ", fg, bg, False))
                elif char != " ":
                    tall_row[x] = all(a == b for a, b in zip(pixels[::2], pixels[1::2]))
                    row.append((char, fg, bg, tall_row[x]))
                else:
                    row.append((self._pattern(pixels, bg, width, height), fg, bg, False))
            tall_above = tall_row
            grid.append(row)
        return grid

    @staticmethod
    def _pattern(pixels, bg, width, height):
        bits = 0
        for i in range(6):
            x, y = (i % 2) * width // 2, (i // 2) * height // 3
            part = [c for line in pixels[y:y + height // 3] for c in line[x:x + width // 2]]
            if sum(c != bg for c in part) * 2 >= len(part):
                bits |= 1 << i
        return bits


class PictureRenderer:
    """Shared sizing for the renderers that show the original picture."""

    clear = "\x1b[2J"

    def __init__(self, cell_width, cell_height):
        self.cell_width, self.cell_height = cell_width, cell_height

    def layout(self, image, cols, rows):
        """Largest area with the picture's proportions that fits."""
        ratio = image.width / image.height * self.cell_height / self.cell_width
        width = max(min(cols, int(rows * ratio)), 1)
        height = clamp(int(width / ratio + 0.5), 1, rows)
        return Layout((cols - width) // 2, (rows - height) // 2, width, height)

    def draw(self, page, layout, selected, max_rows, max_cols):
        return f"\x1b[{layout.top + 1};{layout.left + 1}H" + self._encode(page, layout, selected)

    def print(self, page, cols, rows):
        return self._encode(page, self.layout(page.image, cols, rows), None) + "\n"

    @staticmethod
    def _png(page, selected):
        return page.image.invert(selected.rects).to_png() if selected else page.png


class KittyRenderer(PictureRenderer):
    clear = "\x1b_Ga=d,d=A,q=2\x1b\\\x1b[2J"

    def _encode(self, page, layout, selected):
        data = base64.b64encode(self._png(page, selected)).decode("ascii")
        parts = [data[i:i + 4096] for i in range(0, len(data), 4096)]
        out = []
        for i, part in enumerate(parts):
            keys = f"a=T,f=100,q=2,c={layout.width},r={layout.height}," if i == 0 else ""
            out.append(f"\x1b_G{keys}m={0 if i == len(parts) - 1 else 1};{part}\x1b\\")
        return "".join(out)


class ITermRenderer(PictureRenderer):
    def _encode(self, page, layout, selected):
        data = self._png(page, selected)
        return (f"\x1b]1337;File=inline=1;size={len(data)};width={layout.width};height={layout.height};"
                f"preserveAspectRatio=0:{base64.b64encode(data).decode('ascii')}\a")


class SixelRenderer(PictureRenderer):
    def _encode(self, page, layout, selected):
        image = page.image.invert(selected.rects) if selected else page.image
        width = layout.width * self.cell_width
        height = max(layout.height * self.cell_height // 6 * 6, 6)
        columns = [x * image.width // width for x in range(width)]
        palette, bands = {}, []
        for top in range(0, height, 6):
            rows = [image.rows[(top + bit) * image.height // height] for bit in range(6)]
            scaled = [[row[x] for x in columns] for row in rows]
            # Neighbouring columns are mostly identical, so handle them as runs.
            runs = [(colors, sum(1 for _ in same)) for colors, same in groupby(zip(*scaled))]
            band = []
            for color in dict.fromkeys(c for colors, _ in runs for c in colors):
                index = palette.setdefault(color, len(palette))
                masks = [(sum(1 << i for i, c in enumerate(colors) if c == color), n) for colors, n in runs]
                band.append(f"#{index}" + self._run_lengths(masks))
            bands.append("$".join(band))
        colors = "".join(
            f"#{i};2;" + ";".join(str(int(v * 100 / 255 + 0.5)) for v in c.to_bytes(3, "big"))
            for c, i in palette.items())
        return f'\x1bP0;1;0q"1;1;{width};{height}{colors}{"-".join(bands)}\x1b\\'

    @staticmethod
    def _run_lengths(masks):
        out = []
        for mask, same in groupby(masks, key=lambda item: item[0]):
            count, char = sum(n for _, n in same), chr(63 + mask)
            out.append(f"!{count}{char}" if count > 3 else char * count)
        return "".join(out)


def pictures_folder():
    """The user's picture folder, or the home folder if there isn't one."""
    home = os.path.expanduser("~")
    folder = os.path.join(home, "Pictures")
    if sys.platform.startswith("linux"):
        # The folder has a translated name on many Linux systems, such as Kuvat.
        config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
        with contextlib.suppress(OSError, UnicodeDecodeError):
            with open(os.path.join(config, "user-dirs.dirs"), encoding="utf-8") as file:
                name = first_match(r'^\s*XDG_PICTURES_DIR="([^"]+)"', file.read(), flags=re.M)
            folder = name.replace("$HOME", home) if name else folder
    return folder if os.path.isdir(folder) else home


def save_picture(page):
    """Writes Yle's original image to a new file and returns its path."""
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    base = os.path.join(pictures_folder(), f"tekstitv-{page.number}-{page.subpage}-{stamp}")
    for suffix in ("", *(f"-{n}" for n in range(2, 100))):
        path = f"{base}{suffix}.png"
        try:
            with open(path, "xb") as file:  # "x" never overwrites an existing file
                file.write(page.png)
            return path
        except FileExistsError:
            continue
        except OSError as error:
            raise TekstiTVError(f"Can't save the picture: {error.strerror}") from None
    raise TekstiTVError("Can't save the picture: too many files with the same name")


class Panel:
    """The list of sections on the right-hand side."""

    GAP = 2
    HEADING = 2  # title and an empty row
    TEXT_WIDTH = max(len(title) for _, title in SECTIONS) + 7
    WIDTH = TEXT_WIDTH + GAP
    CODES = [code for code, _ in SECTIONS]

    def __init__(self):
        self.cursor = None
        self._left = None
        self._top = self._visible = self._first = 0

    def focus(self, number):
        self.cursor = max((i for i, code in enumerate(self.CODES) if code <= (number or "")), default=0)

    def blur(self):
        self.cursor = None

    def move(self, step):
        self.cursor = (self.cursor + step) % len(SECTIONS)

    @property
    def selected(self):
        return self.CODES[self.cursor]

    def draw(self, left, top, rows, current):
        self._left = left + self.GAP
        self._top = max(min(top, rows - self.HEADING - len(SECTIONS)), 0)
        self._visible = max(min(rows - self._top - self.HEADING, len(SECTIONS)), 0)
        keep = self.cursor
        if keep is None:
            keep = self.CODES.index(current) if current in self.CODES else 0
        self._first = max(keep - self._visible + 1, 0)

        out = [f"\x1b[{self._top + 1};{self._left + 1}H\x1b[0;1m{' Hakemistot'.ljust(self.TEXT_WIDTH)}\x1b[0m"]
        for i, (code, title) in enumerate(SECTIONS[self._first:self._first + self._visible]):
            style = "\x1b[7m" if self.cursor == self._first + i else "\x1b[1;33m" if code == current else ""
            text = f"{'▸' if code == current else ' '}{code}  {title}".ljust(self.TEXT_WIDTH)
            out.append(f"\x1b[{self._top + self.HEADING + i + 1};{self._left + 1}H{style}{text}\x1b[0m")
        return "".join(out)

    def at(self, x, y):
        """Page number of the section at a terminal cell, if there is one."""
        if self._left is None or not self._left <= x < self._left + self.TEXT_WIDTH:
            return None
        row = y - self._top - self.HEADING
        return self.CODES[self._first + row] if 0 <= row < self._visible else None


# --- the terminal ----------------------------------------------------------


def write(text):
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def terminal_size():
    """Rows and columns of the terminal."""
    try:
        cols, rows = os.get_terminal_size(sys.stdout.fileno())
    except (OSError, ValueError):
        cols, rows = 0, 0
    return (rows, cols) if rows and cols else (24, 80)


class UnixKeyboard:
    def __init__(self):
        self.resized = False
        self._fd = sys.stdin.fileno()
        self._pipe, self._pipe_in = os.pipe()
        os.set_blocking(self._pipe_in, False)

    @contextlib.contextmanager
    def raw(self):
        saved = termios.tcgetattr(self._fd)
        old_handler = signal.signal(signal.SIGWINCH, self._on_resize)
        try:
            tty.setraw(self._fd)
            yield
        finally:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, saved)
            signal.signal(signal.SIGWINCH, old_handler)

    def _on_resize(self, *_):
        with contextlib.suppress(BlockingIOError):
            os.write(self._pipe_in, b".")

    def read(self, timeout=None):
        """Typed text, "" after a timeout or a resize, None when input has ended."""
        ready, _, _ = select.select([self._fd, self._pipe], [], [], timeout)
        if self._pipe in ready:
            os.read(self._pipe, 1024)
            self.resized = True
        if self._fd not in ready:
            return ""
        try:
            return os.read(self._fd, 1024).decode("utf-8", "ignore") or None
        except OSError:
            return None


class WindowsKeyboard:
    STDIN, STDOUT = -10, -11
    EXTENDED_FLAGS, VT_INPUT = 0x0080, 0x0200  # everything else off: raw input, no quick edit
    PROCESSED_OUTPUT, VT_OUTPUT = 0x0001, 0x0004

    def __init__(self):
        self.resized = False
        self._queue = queue.Queue()
        self._reader = None
        self._size = terminal_size()
        self._kernel = kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.ReadConsoleW.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        self._in = kernel.GetStdHandle(self.STDIN & 0xFFFFFFFF)
        self._out = kernel.GetStdHandle(self.STDOUT & 0xFFFFFFFF)

    def _mode(self, handle):
        mode = wintypes.DWORD()
        if not self._kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            raise TekstiTVError("This isn't a Windows console. Try Windows Terminal or PowerShell")
        return mode.value

    @contextlib.contextmanager
    def raw(self):
        old_in, old_out = self._mode(self._in), self._mode(self._out)
        try:
            if not (self._kernel.SetConsoleMode(self._out, old_out | self.PROCESSED_OUTPUT | self.VT_OUTPUT)
                    and self._kernel.SetConsoleMode(self._in, self.EXTENDED_FLAGS | self.VT_INPUT)):
                raise TekstiTVError("This console is too old. Windows 10 or newer is needed")
            # Waiting for a key can't be given a time limit, so a thread does it.
            if not self._reader:
                self._reader = threading.Thread(target=self._pump, daemon=True)
                self._reader.start()
            yield
        finally:
            self._kernel.SetConsoleMode(self._in, old_in)
            self._kernel.SetConsoleMode(self._out, old_out)

    def _pump(self):
        buffer = ctypes.create_unicode_buffer(1024)
        count = wintypes.DWORD()
        while self._kernel.ReadConsoleW(self._in, buffer, 1023, ctypes.byref(count), None):
            if count.value:
                self._queue.put(buffer[:count.value])
        self._queue.put(None)

    def read(self, timeout=None):
        """Typed text, "" after a timeout or a resize, None when input has ended."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            left = 0.2 if deadline is None else clamp(deadline - time.monotonic(), 0, 0.2)
            try:
                return self._queue.get(timeout=left) if left else self._queue.get_nowait()
            except queue.Empty:
                pass
            # Windows doesn't announce size changes as a signal, so look for them.
            size = terminal_size()
            if size != self._size:
                self._size = size
                self.resized = True
                return ""
            if deadline is not None and time.monotonic() >= deadline:
                return ""


Keyboard = WindowsKeyboard if WINDOWS else UnixKeyboard

# Asks for Kitty graphics, the size of a character cell, and the terminal's features.
QUERY = "\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[16t\x1b[c"


def choose_renderer(choice, keyboard, wide):
    """Finds out what the terminal can show, by asking it. Needs raw mode."""
    if choice == "text" or keyboard is None:
        return CellRenderer(wide)
    write(QUERY)
    reply, deadline = "", time.monotonic() + 1
    while not re.search(r"\x1b\[\?[0-9;]*c", reply) and time.monotonic() < deadline:
        text = keyboard.read(max(deadline - time.monotonic(), 0))
        if text is None:
            break
        reply += text

    match = re.search(r"\x1b\[6;([0-9]+);([0-9]+)t", reply)
    height, width = (int(match[1]), int(match[2])) if match else (0, 0)
    if not (width and height):
        width, height = 10, 20
    if choice == "auto":
        features = first_match(r"\x1b\[\?([0-9;]*)c", reply, "").split(";")[1:]
        if os.environ.get("TERM_PROGRAM") == "iTerm.app" and not os.environ.get("TMUX"):
            choice = "iterm"
        elif "\x1b_Gi=31;OK" in reply:
            choice = "kitty"
        elif "4" in features:
            choice = "sixel"
    pictures = {"kitty": KittyRenderer, "iterm": ITermRenderer, "sixel": SixelRenderer}
    return pictures[choice](width, height) if choice in pictures else CellRenderer(wide)


# --- the app ---------------------------------------------------------------


class App:
    KEYS = {
        "\x1b[A": "previous_subpage", "\x1b[B": "next_subpage", "\x1b[C": "next_page", "\x1b[D": "previous_page",
        "\x1bOA": "previous_subpage", "\x1bOB": "next_subpage", "\x1bOC": "next_page", "\x1bOD": "previous_page",
        "k": "previous_subpage", "j": "next_subpage", "l": "next_page", "h": "previous_page",
        "\t": "next_link", "\x1b[Z": "previous_link", "\r": "open_link", "\n": "open_link",
        "\x7f": "erase", "\b": "erase", "b": "back", "f": "forward", "\x1b": "cancel",
        "r": "refresh", "a": "toggle_auto", "m": "toggle_renderer", "w": "toggle_wide",
        "s": "toggle_focus", "p": "toggle_panel", "i": "front_page", "d": "save_picture",
        "?": "toggle_help", "q": "quit", "\x03": "quit", "\x04": "quit",
    }

    HELP = [
        "Yle Teksti-TV",
        "",
        "0-9        type a page number",
        "← →        previous / next page",
        "↑ ↓        previous / next subpage",
        "Tab        select a link (Shift-Tab: back)",
        "Enter      open the selected link",
        "s          choose a section: ↑ ↓, then Enter",
        "Mouse      click a page number or section",
        "b  f       back / forward in history",
        "i          front page (100)",
        "r          reload",
        "d          save the page as a picture",
        "a          rotate subpages automatically",
        "m          picture / text mode",
        "w          wide text mode",
        "p          show / hide the section list",
        "q          quit",
        "",
        "Press any key to close",
    ]

    ROTATE_SECONDS = 10

    def __init__(self, client, renderer, wide, panel):
        self.client = client
        self.choice = renderer
        self.wide = wide
        self.show_panel = panel
        self.panel = Panel()
        self.keyboard = Keyboard()
        self.page = self.link = self.layout = self.picture = None
        self.history, self.future = [], []
        self.digits = self.message = ""
        self.help = self.auto = self.done = False
        self.rotate_at = 0

    def run(self, start):
        with self.keyboard.raw():
            try:
                write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[2J")
                self.renderer = choose_renderer(self.choice, self.keyboard, self.wide)
                self.picture = None if isinstance(self.renderer, CellRenderer) else self.renderer
                self.cells = CellRenderer(self.wide) if self.picture else self.renderer
                write("\x1b[2J\x1b[?1000h\x1b[?1006h")
                self.show(start, history=False)
                if not self.page and start != "100_0001":
                    self.show("100_0001", history=False, keep_message=True)
                self.loop()
            finally:
                write((self.picture.clear if self.picture else "")
                      + "\x1b[?1006l\x1b[?1000l\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")

    def loop(self):
        while not self.done:
            wait = max(self.rotate_at - time.monotonic(), 0) if self.auto else None
            text = self.keyboard.read(wait)
            if self.keyboard.resized:
                self.keyboard.resized = False
                self.redraw(clear=True)
            if text is None:
                return
            if text:
                self.handle_text(text)
            elif self.auto and time.monotonic() >= self.rotate_at:
                self.rotate()

    def handle_text(self, text):
        # A lone escape may be the start of a sequence that is still arriving.
        while re.search(r"\x1b(?:[\[O][0-9;<]*)?\Z", text):
            more = self.keyboard.read(0.03)
            if not more:
                break
            text += more
        for key in re.findall(r"\x1b\[[0-9;<?]*[A-Za-z~]|\x1bO[A-Z]|\x1b|[^\x1b]", text):
            if self.done:
                return
            self.handle(key)

    def handle(self, key):
        mouse = re.fullmatch(r"\x1b\[<([0-9]+);([0-9]+);([0-9]+)([Mm])", key)
        if mouse:
            if mouse[1] == "0" and mouse[4] == "M":
                self.click(int(mouse[2]) - 1, int(mouse[3]) - 1)
            return
        action = self.KEYS.get(key)
        if self.help and action != "quit":
            self.toggle_help()
            return

        self.message = ""
        if self.panel.cursor is not None and self.panel_action(action):
            return
        if key in tuple("0123456789"):
            self.type_digit(key)
        elif action:
            if action != "erase":
                self.digits = ""
            getattr(self, action)()

    def panel_action(self, action):
        """Keys that work differently while the section list is active."""
        if action == "open_link":
            target = f"{self.panel.selected}_0001"
            self.panel.blur()
            if not self.show(target):
                self.redraw()
            return True
        if action == "previous_subpage":
            self.panel.move(-1)
        elif action == "next_subpage":
            self.panel.move(1)
        else:
            self.panel.blur()
        self.redraw()
        return action in ("previous_subpage", "next_subpage", "cancel", "toggle_focus")

    # Actions

    def type_digit(self, digit):
        if not self.digits and digit in "09":
            self.say("Pages run from 100 to 899")
            return
        self.digits += digit
        if len(self.digits) < 3:
            self.status()
            return
        target, self.digits = f"{self.digits}_0001", ""
        self.show(target)

    def erase(self):
        if not self.digits:
            self.back()
            return
        self.digits = self.digits[:-1]
        self.status()

    def cancel(self):
        if self.link:
            self.link = None
            self.redraw()
        else:
            self.status()

    def front_page(self):
        self.show("100_0001")

    def previous_page(self):
        self.step("previous_page", "This is the first page")

    def next_page(self):
        self.step("next_page", "This is the last page")

    def previous_subpage(self):
        self.step("previous_subpage", "No subpages here")

    def next_subpage(self):
        self.step("next_subpage", "No subpages here")

    def step(self, direction, otherwise):
        target = getattr(self.page, direction, None)
        if target:
            self.show(target)
        else:
            self.say(otherwise)

    def next_link(self):
        self.move_link(1)

    def previous_link(self):
        self.move_link(-1)

    def move_link(self, direction):
        links = self.page.links if self.page else []
        if not links:
            self.say("No links on this page")
            return
        if self.link in links:
            self.link = links[(links.index(self.link) + direction) % len(links)]
        else:
            self.link = links[0 if direction > 0 else -1]
        self.redraw()

    def open_link(self):
        if self.link:
            self.show(self.link.target)
        else:
            self.say("Press Tab to select a link first")

    def click(self, x, y):
        if self.help:
            self.toggle_help()
            return
        section = self.panel.at(x, y) if self.panel_visible() else None
        if section:
            self.panel.blur()
            self.digits = self.message = ""
            if not self.show(f"{section}_0001"):
                self.redraw()
            return
        position = self.layout.to_image(x, y, self.page.image) if self.page and self.layout else None
        link = next((item for item in self.page.links if item.covers(*position)), None) if position else None
        if link:
            self.digits = self.message = ""
            self.show(link.target)

    def back(self):
        self.travel(self.history, self.future, "Nothing to go back to")

    def forward(self):
        self.travel(self.future, self.history, "Nothing to go forward to")

    def travel(self, source, destination, otherwise):
        if not source:
            self.say(otherwise)
            return
        current = self.page.name if self.page else None
        if self.show(source[-1], history=False):
            source.pop()
            if current:
                destination.append(current)

    def refresh(self):
        self.show(self.page.name if self.page else "100_0001", history=False, refresh=True)

    def save_picture(self):
        if not self.page:
            self.say("There is no page to save")
            return
        try:
            path = save_picture(self.page)
        except TekstiTVError as error:
            self.say(str(error))
            return
        home = os.path.expanduser("~") + os.sep
        self.say("Saved " + (f"~{os.sep}{path[len(home):]}" if path.startswith(home) else path))

    def toggle_auto(self):
        self.auto = not self.auto
        self.rotate_at = time.monotonic() + self.ROTATE_SECONDS
        self.say("Automatic subpages on" if self.auto else "Automatic subpages off")

    def rotate(self):
        self.rotate_at = time.monotonic() + self.ROTATE_SECONDS
        if self.page and self.page.next_subpage and not self.help:
            self.show(self.page.next_subpage, history=False)

    def toggle_renderer(self):
        if not self.picture:
            self.say("This terminal has no picture support, so text mode is used")
            return
        write(self.renderer.clear)
        self.renderer = self.cells if self.renderer is self.picture else self.picture
        self.redraw(clear=True)

    def toggle_wide(self):
        if self.renderer is not self.cells:
            self.say("Wide mode is for text mode: press m first")
            return
        if not self.cells.wide and self.page_columns() < COLS * 2:
            fits = terminal_size()[1] >= COLS * 2
            self.say("Press p to hide the sections, then w for wide" if fits else "Wide mode needs 80 columns")
            return
        self.cells.wide = not self.cells.wide
        self.redraw(clear=True)

    def toggle_panel(self):
        if not self.panel_fits():
            self.say(f"The section list needs {COLS + Panel.WIDTH} columns")
            return
        self.show_panel = not self.show_panel
        self.redraw(clear=True)

    def toggle_focus(self):
        if not self.panel_fits():
            self.say(f"The section list needs {COLS + Panel.WIDTH} columns")
            return
        newly_shown = not self.show_panel
        self.show_panel = True
        self.link = None
        self.panel.focus(self.page.number if self.page else None)
        self.redraw(clear=newly_shown)

    def toggle_help(self):
        self.help = not self.help
        self.redraw(clear=True)

    def quit(self):
        self.done = True

    # Showing pages

    def show(self, name, history=True, refresh=False, keep_message=False):
        self.status(f"Loading {name[:3]}…")
        try:
            page = self.client.fetch(name, refresh)
            page.image  # decode now, so that a bad image leaves the current page in place
        except TekstiTVError as error:
            self.say(str(error))
            return False
        if history and self.page and self.page.name != page.name:
            self.history = [*self.history, self.page.name][-200:]
            self.future = []
        self.page = page
        self.link = None
        self.rotate_at = time.monotonic() + self.ROTATE_SECONDS
        if not keep_message:
            self.message = ""
        self.redraw()
        return True

    def panel_fits(self):
        return terminal_size()[1] >= COLS + Panel.WIDTH

    def panel_visible(self):
        return self.show_panel and self.panel_fits()

    def page_columns(self):
        """Columns left for the page itself."""
        return terminal_size()[1] - (Panel.WIDTH if self.panel_visible() else 0)

    def redraw(self, clear=False):
        rows, cols = terminal_size()
        if not self.panel_visible():
            self.panel.blur()
        area = max(rows - 1, 1)  # the last row is the status line
        out = ["\x1b[?2026h", self.renderer.clear, "\x1b[2J" if clear else ""]
        if self.help:
            out.append(self.help_text(area, cols))
        elif self.page:
            width = self.page_columns()
            self.layout = self.renderer.layout(self.page.image, width, area)
            out.append(self.renderer.draw(self.page, self.layout, self.link, area, width))
        if self.panel_visible() and not self.help:
            if self.page:
                left, top = self.layout.left + self.layout.width, self.layout.top
            else:
                left, top = self.page_columns(), 0
            out.append(self.panel.draw(left, top, area, self.page.number if self.page else None))
        out += [self.status_line(rows, cols), "\x1b[?2026l"]
        write("".join(out))

    def help_text(self, rows, cols):
        top = max((rows - len(self.HELP)) // 2, 0)
        left = max((cols - max(map(len, self.HELP))) // 2, 0)
        return "".join(f"\x1b[{top + i + 1};{left + 1}H{'' if i else chr(27) + '[1m'}{text[:cols]}\x1b[0m"
                       for i, text in enumerate(self.HELP[:rows]))

    def say(self, message):
        self.message = message
        self.status()

    def status(self, message=None):
        write(self.status_line(*terminal_size(), message))

    def status_line(self, rows, cols, message=None):
        left = " " + self.position()
        right = (message or self.message or self.hint(cols))[:max(cols - len(left) - 2, 0)]
        text = left + " " * max(cols - len(left) - len(right) - 1, 1) + right
        return f"\x1b[{rows};1H\x1b[0;7m{text[:cols].ljust(cols)}\x1b[0m"

    def position(self):
        if self.digits:
            return f"Go to {self.digits.ljust(3, '_')}"
        if not self.page:
            return "---"
        count = self.client.subpage_count(self.page)
        return (f"{self.page.number}/{self.page.subpage}{f'({count})' if count else ''}"
                f"{' auto' if self.auto else ''}")

    def hint(self, cols):
        if self.panel.cursor is not None:
            return f"↑↓ choose  Enter: open {self.panel.selected}  Esc close"
        if self.link:
            return f"Enter: open {self.link.label}"
        return "? help" if cols < 72 else "←→ page  ↑↓ subpage  s sections  Tab links  ? help"


# --- command line ----------------------------------------------------------


def print_page(page, renderer, wide):
    cols, rows = shutil.get_terminal_size((80, 25))
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        write(CellRenderer(wide).print(page, cols, max(rows - 2, 1)))
        return
    keyboard = Keyboard()
    with keyboard.raw():
        chosen = choose_renderer(renderer, keyboard, wide)
        # Raw mode doesn't return to the first column on a plain newline.
        write(chosen.print(page, cols, max(rows - 2, 1)).replace("\n", "\r\n"))


def main():
    parser = argparse.ArgumentParser(prog="tekstitv", description="Yle Teksti-TV in the terminal.")
    parser.add_argument("page", nargs="?", default="100", metavar="PAGE[/SUBPAGE]",
                        help="page to open, for example 201 or 100/2 (default: 100)")
    parser.add_argument("-r", "--renderer", choices=["auto", "kitty", "iterm", "sixel", "text"], default="auto",
                        help="how to draw the page (default: auto)")
    parser.add_argument("-w", "--wide", action="store_true",
                        help="wide text mode (needs 80 columns, 112 with sections)")
    parser.add_argument("--no-panel", action="store_true", help="start without the section list")
    parser.add_argument("-p", "--print", action="store_true", help="print one page and exit")
    parser.add_argument("-t", "--plain", action="store_true", help="print one page as plain text and exit")
    options = parser.parse_args()
    match = re.fullmatch(r"([1-8][0-9]{2})(?:[/.]([0-9]{1,2}))?", options.page)
    if not match:
        parser.error("page must be 100-899, for example 201 or 100/2")

    name = f"{match[1]}_{max(int(match[2] or 1), 1):04d}"
    client = Client()
    if not WINDOWS:
        # Leave the terminal tidy when the program is told to stop.
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, lambda received, _: sys.exit(128 + received))
    try:
        if options.plain or not (options.print or sys.stdout.isatty()):
            write(client.fetch(name).to_text() + "\n")
        elif options.print:
            print_page(client.fetch(name), options.renderer, options.wide)
        elif not sys.stdin.isatty():
            raise TekstiTVError("Interactive mode needs a terminal. Use --print or --plain instead")
        else:
            App(client, options.renderer, options.wide, not options.no_panel).run(name)
    except TekstiTVError as error:
        sys.exit(f"tekstitv: {error}")
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        # The reader, such as `head`, has gone. Keep Python from complaining at exit.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


if __name__ == "__main__":
    main()
