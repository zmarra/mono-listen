"""Draw the Mono-Listen app icon (1024x1024 PNG).

A white audio waveform on a deep blue-violet gradient, with one stretch of the
waveform cut out and marked by a coral dashed line: the ads, removed.
Run with any Python that has Pillow:  python3 tools/make_icon.py <out.png>
"""
import math
import sys

from PIL import Image, ImageDraw

S = 4 * 1024  # draw large, then shrink, for smooth edges
TOP, BOTTOM = (24, 28, 60), (70, 48, 140)
WHITE = (255, 255, 255)
CORAL = (255, 120, 100)

img = Image.new("RGB", (S, S))
px = ImageDraw.Draw(img)
for y in range(S):
    t = y / (S - 1)
    px.line([(0, y), (S, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(TOP, BOTTOM)))

d = ImageDraw.Draw(img)
n = 17                      # bars
gap = {7, 8, 9}             # the cut-out stretch
bar_w = S * 0.034
pitch = S * 0.048
x0 = S / 2 - pitch * (n - 1) / 2
cy = S / 2
for i in range(n):
    if i in gap:
        continue
    # smooth, slightly uneven envelope so it reads as speech
    env = 0.25 + 0.75 * math.sin(math.pi * (i + 0.5) / n) ** 1.3
    wobble = 0.78 + 0.22 * math.sin(i * 2.3 + 0.7)
    h = S * 0.52 * env * wobble
    x = x0 + i * pitch
    d.rounded_rectangle([x - bar_w / 2, cy - h / 2, x + bar_w / 2, cy + h / 2],
                        radius=bar_w / 2, fill=WHITE)

# coral dashed line where the ad was
x = x0 + 8 * pitch
dash, space, w = S * 0.035, S * 0.025, S * 0.012
y = cy - S * 0.2
while y < cy + S * 0.2:
    d.rounded_rectangle([x - w / 2, y, x + w / 2, min(y + dash, cy + S * 0.2)], radius=w / 2, fill=CORAL)
    y += dash + space

img.resize((1024, 1024), Image.LANCZOS).save(sys.argv[1] if len(sys.argv) > 1 else "icon.png")
