"""Plot geometry in observation time. Supersample only the active chart."""

import itertools

from PIL import Image, ImageChops, ImageColor, ImageDraw

from .metrics import intervals
from .series import PHASE


def runs(points, step):
    group = []
    for t, v in points:
        if v is None or group and t - group[-1][0] > step:
            if group:
                yield group
            group = []
        if v is not None:
            group.append((t, v))
    if group:
        yield group


def rate_lines(rates):
    line = []
    end = None
    for a, b, v in rates:
        if line and a != end:
            yield line + [(end, line[-1][1])]
            line = []
        if not line:
            line.append((a, float(v)))
        line.append(((a + b) / 2, float(v)))
        end = b
    if line:
        yield line + [(end, line[-1][1])]


def phase_lines(line, events):
    """Split at exact interpolated boundaries without a seam to zero."""
    i = 0
    for (x, y), (t, z) in itertools.pairwise(line):
        while i + 1 < len(events) and events[i + 1]["at_s"] <= x:
            i += 1
        start = x
        while start < t:
            stop = min(t, events[i + 1]["at_s"]) if i + 1 < len(events) else t

            def at(u, x=x, y=y, t=t, z=z):
                return y + (z - y) * ((u - x) / (t - x))

            yield events[i]["phase"], (start, at(start)), (stop, at(stop))
            if stop < t:
                i += 1
            start = stop


def extrema(points, duration, width):
    """Keep first, last, min and max in time order per pixel, never average spikes away."""
    for _, bucket in itertools.groupby(points, lambda p: int(p[0] * width / duration)):
        q = list(bucket)
        yield from sorted(
            {q[0], q[-1], min(q, key=lambda p: p[1]), max(q, key=lambda p: p[1])}
        )


def gradient(height):
    result = Image.new("RGB", (1, height))
    colors = [(255, 0, 0), (255, 128, 0), (65, 255, 128)]
    for y in range(height):
        t = y / (height - 1)
        i = 0 if t < 0.2 else 1
        f = t / 0.2 if i == 0 else min(1, (t - 0.2) / 0.6)
        result.putpixel(
            (0, y),
            tuple(round(a + (b - a) * f) for a, b in zip(colors[i], colors[i + 1])),
        )
    return result


class Plot:
    def __init__(self, im, box, duration, lo, hi, divisions=60, horizontal=0):
        self.im = im
        x, y, w, h = box
        self.xy = x, y
        self.w, self.h = w, h
        self.duration = duration
        self.lo, self.hi = lo, hi if hi > lo else lo + 1
        self.scale = 3 if w < 600 else 2
        self.size = (w * self.scale, h * self.scale)
        self.canvas = Image.new("RGB", self.size, "#1B191B")
        self.draw = ImageDraw.Draw(self.canvas)
        for i in range(divisions + 1):
            a = round((self.size[0] - 1) * i / divisions)
            self.draw.line(
                (a, 0, a, self.size[1]),
                "#38363B" if i % 10 == 0 or divisions < 60 else "#252325",
                self.scale,
            )
        if horizontal:
            for i in range(horizontal + 1):
                b = round((self.size[1] - 1) * i / horizontal)
                self.draw.line((0, b, self.size[0], b), "#323034", self.scale)

    def xy_at(self, t, n):
        return (
            round((self.size[0] - 1) * t / self.duration),
            round(
                (self.size[1] - 1) * (1 - float((n - self.lo) / (self.hi - self.lo)))
            ),
        )

    def finish(self):
        self.im.paste(
            self.canvas.resize((self.w, self.h), Image.Resampling.LANCZOS), self.xy
        )

    def balance(self, lines, events=None):
        base = self.xy_at(0, max(self.lo, 0))[1]
        for points in lines:
            if len(points) < 2:
                continue
            groups = (
                itertools.groupby(phase_lines(points, events), lambda x: x[0])
                if events
                else [(None, None)]
            )
            for phase, chunks in groups:
                if phase:
                    if phase == "unknown":
                        continue
                    rows = list(chunks)
                    pts = [rows[0][1]] + [row[2] for row in rows]
                else:
                    pts = points
                c = PHASE[phase] if phase else "#0E8BF0"
                poly = [self.xy_at(t, n) for t, n in pts]
                layer = ImageDraw.Draw(self.canvas, "RGBA")
                layer.polygon(
                    [(poly[0][0], base), *poly, (poly[-1][0], base)],
                    ImageColor.getrgb(c) + (127,),
                )
                self.draw.line(poly, c, max(2, round(self.scale * 1.9)), joint="curve")
        if self.lo < 0 < self.hi:
            self.draw.line((0, base, self.size[0], base), "#C5C5C5", self.scale)

    def curve(self, points, color=None):
        bag = color is None
        mask = Image.new("L", self.size)
        pen = ImageDraw.Draw(mask)
        outlines = []
        for seq in runs(points, 1 if bag else 6):
            if bag:
                seq = list(extrema(seq, self.duration, self.w))
            if not bag and not any(v for t, v in seq):
                continue
            coords = [self.xy_at(t, v) for t, v in seq]
            t, n = seq[-1]
            coords.append(
                self.xy_at(
                    min(
                        self.duration, (t // (1 if bag else 6) + 1) * (1 if bag else 6)
                    ),
                    n,
                )
            )
            pen.polygon(
                [(coords[0][0], self.size[1]), *coords, (coords[-1][0], self.size[1])],
                255,
            )
            outlines.append(coords)
        if not outlines:
            return
        if bag:
            ink = gradient(self.size[1]).resize(self.size)
            self.canvas.paste(ink, (0, 0), mask.point(lambda n: n // 2))
        else:
            fade = (
                Image.linear_gradient("L")
                .resize(self.size)
                .point(lambda n: round(85 * (1 - n / 255) ** 1.5))
            )
            self.canvas.paste(
                color, (0, 0, *self.size), ImageChops.multiply(mask, fade)
            )
        mask.paste(0, (0, 0, *self.size))
        for coords in outlines:
            pen.line(coords, 255, self.scale if bag else round(1.3 * self.scale))
        self.canvas.paste(ink if bag else color, (0, 0, *self.size), mask)

    def bars(self, points, color, kind):
        from .series import height

        layer = ImageDraw.Draw(self.canvas, "RGBA")
        for t, end, n in intervals(points, 6, self.duration):
            if n:
                x, y = self.xy_at(t, height(kind, n))
                right = self.xy_at(end, 0)[0]
                layer.rectangle(
                    (x, y, max(x, right - 1), self.size[1]),
                    ImageColor.getrgb(color) + (174,),
                )
