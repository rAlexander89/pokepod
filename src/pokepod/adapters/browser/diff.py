"""Compare two screenshots in the browser that took them: no image library to install.

A pixel has changed when any of its colour channels differs by more than the tolerance, which ignores anti-aliasing noise,
or when only one of the two images has it (the page grew or shrank). The diff image is the branch's page, faded, with
the changed pixels painted over.
"""

from __future__ import annotations

import base64

PIXEL_TOLERANCE = 24  # out of 255

_COMPARE = """async ([before, after, tolerance]) => {
  const load = async (data) => { const i = new Image(); i.src = 'data:image/png;base64,' + data; await i.decode(); return i; };
  const a = await load(before), b = await load(after);
  const width = Math.max(a.width, b.width), height = Math.max(a.height, b.height);
  const pixels = (img) => { const c = new OffscreenCanvas(width, height).getContext('2d', {willReadFrequently: true});
    c.drawImage(img, 0, 0); return c.getImageData(0, 0, width, height).data; };
  const x = pixels(a), y = pixels(b);
  const canvas = document.createElement('canvas'); canvas.width = width; canvas.height = height;
  const ctx = canvas.getContext('2d'); const out = ctx.createImageData(width, height); const o = out.data;
  let changed = 0;
  for (let p = 0, i = 0; p < width * height; p++, i += 4) {
    const col = p % width, row = (p / width) | 0;
    const outside = (col >= a.width || row >= a.height) !== (col >= b.width || row >= b.height);
    if (outside || Math.abs(x[i] - y[i]) > tolerance || Math.abs(x[i+1] - y[i+1]) > tolerance ||
        Math.abs(x[i+2] - y[i+2]) > tolerance || Math.abs(x[i+3] - y[i+3]) > tolerance) {
      changed++; o[i] = 214; o[i+1] = 36; o[i+2] = 110;
    } else {
      const grey = 0.3 * y[i] + 0.59 * y[i+1] + 0.11 * y[i+2];
      o[i] = o[i+1] = o[i+2] = 255 - (255 - grey) * 0.3;
    }
    o[i+3] = 255;
  }
  ctx.putImageData(out, 0, 0);
  return {changed, total: width * height, png: canvas.toDataURL('image/png').split(',')[1]};
}"""


class CanvasDiff:
    """`compare(before, after)` -> (percent of the area that changed, the diff image as PNG bytes)."""

    def __init__(self, browser, tolerance: int = PIXEL_TOLERANCE):
        self._browser = browser
        self._tolerance = tolerance

    def compare(self, before: bytes, after: bytes) -> tuple[float, bytes]:
        context = self._browser.new_context()
        try:
            page = context.new_page()
            encode = lambda data: base64.b64encode(data).decode()  # noqa: E731
            found = page.evaluate(_COMPARE, [encode(before), encode(after), self._tolerance])
        finally:
            context.close()
        return 100.0 * found["changed"] / max(found["total"], 1), base64.b64decode(found["png"])
