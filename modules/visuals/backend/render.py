"""
HTML in, PNG out, in Python, with no browser.

One renderer, not two. A candlestick chart and a risk card are both just markup,
so the moment this can turn HTML into an image the "chart engine" question stops
existing: `charts.py` writes HTML and so does the model, and neither needs any
code here to know which it is.

It used to drive Edge through Playwright, because Edge was already on the box for
the Exness login. That login is gone, and a browser kept around to draw pictures
was 200 MB and a second process on a small VPS. WeasyPrint lays out HTML and CSS
inside this process, with Pango for the text, and pdfium turns the page into
pixels. There is no JavaScript. About 1.5 s an image, the same warm or cold.

NO NETWORK AND NO FILES. WeasyPrint's default fetcher reads `file:` and `http:`
URLs, and this markup comes from a model and from an API body, so without this
`<img src="file:///etc/passwd">` or a cloud metadata URL would be a way in. Only
`data:` is allowed; anything else is refused and simply does not appear.

THREADING. pdfium is not thread-safe, so one thread does all the drawing and
everything else posts jobs to it, which also keeps the font state in one place.
"""
from __future__ import annotations

import io
import logging
import math
import queue
import re
import threading

import fonts

MAX_W, MAX_H = 4000, 8000     # a picture larger than this is a mistake
PX_TO_PT = 0.75               # the PDF is in points; CSS px are 1/96 in

# `user` origin in WeasyPrint: a document's own rules win, except the !important
# ones, which beat even an inline style. So Inter is only a default, while these
# two are enforced:
#   heights, because a tall page is how the content's height gets measured, and
#   `height:100%` on a body would simply report the page back;
#   shadows, which WeasyPrint draws in tiles that show hairline seams once
#   rasterised, and which carry nothing on a dark card.
_BASE_CSS = (
    f"html{{font-family:{fonts.STACK}}}"
    "html,body{height:auto!important;min-height:0!important}"
    "*{box-shadow:none!important;text-shadow:none!important}"
    # So the footer can take a row of its own under a body laid out with flex.
    "body{flex-wrap:wrap!important}"
)

_VH = re.compile(r"\b\d+(?:\.\d+)?vh\b", re.I)
# No em dashes in a picture either: a model writes them out of habit.
_DASH = re.compile(r"\s*(?:\u2014|&mdash;|&#8212;|&#x2014;)\s*", re.I)
_BODY_END = re.compile(r"</body\s*>", re.I)

_jobs: queue.Queue = queue.Queue()
_thread: threading.Thread | None = None
_lock = threading.Lock()
_engine = None


class RenderError(RuntimeError):
    pass


class _Engine:
    """The libraries, and Inter loaded once: decoding it per image is wasted work."""

    def __init__(self):
        try:
            import pypdfium2
            import weasyprint
            from weasyprint.text.fonts import FontConfiguration
            from weasyprint.urls import URLFetcher
        except ImportError as e:
            raise RenderError(
                "The image renderer is not installed. Run `pip install weasyprint pypdfium2` "
                f"in the app's environment ({e}).")
        except OSError as e:
            raise RenderError(
                "The image renderer needs the Pango library. On Debian or Ubuntu: "
                f"apt install libpango-1.0-0 libpangoft2-1.0-0 ({str(e)[:120]}).")
        # A document using a property it does not know, or an image it was refused,
        # is the normal case here, not a fault worth a line in the service log.
        logging.getLogger("weasyprint").setLevel(logging.CRITICAL)
        logging.getLogger("fontTools").setLevel(logging.ERROR)
        self.wp, self.pdfium = weasyprint, pypdfium2
        self.fetch = URLFetcher(allowed_protocols={"data"}, allow_redirects=False)
        self.fonts = FontConfiguration()
        self.face = weasyprint.CSS(string=fonts.FACE, font_config=self.fonts, url_fetcher=self.fetch)
        self.base = weasyprint.CSS(string=_BASE_CSS, font_config=self.fonts, url_fetcher=self.fetch)
        from weasyprint import formatting_structure
        self.boxes = formatting_structure.boxes

    def layout(self, html, w, h):
        page = self.wp.CSS(string=f"@page{{size:{w}px {h}px;margin:0}}", font_config=self.fonts,
                           url_fetcher=self.fetch)
        # presentational_hints: without it <img width="17"> is ignored and the
        # image comes out at its natural size.
        return self.wp.HTML(string=html, url_fetcher=self.fetch).render(
            stylesheets=[self.base, page], font_config=self.fonts, presentational_hints=True)

    def draw(self, doc, page_h, h, scale) -> bytes:
        """The first page as a PNG, `h` px tall, cut from a page `page_h` px tall."""
        pdf = doc.copy(doc.pages[:1]).write_pdf()
        d = self.pdfium.PdfDocument(pdf)
        try:
            bitmap = d[0].render(scale=scale / PX_TO_PT,
                                 crop=(0, max(0.0, (page_h - h) * PX_TO_PT), 0, 0))
            img = bitmap.to_pil().convert("RGB")
        finally:
            d.close()
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue()


def _edge(box, name) -> float:
    v = getattr(box, name, 0)
    return v if isinstance(v, (int, float)) else 0.0


def _measure(boxes, doc) -> tuple[float, float]:
    """How far right and how far down the content actually reaches, in CSS px.

    Right is the widest line, not the widest element: a div left at its default
    width is as wide as the page and says nothing about what is inside it. So a
    block that merely fills its parent is looked through, and a width someone
    actually set, an inline box, a picture or a run of text is what counts."""
    fills = (boxes.BlockBox, boxes.FlexBox, boxes.GridBox)
    bottom = 0.0

    def reach(box) -> float:
        nonlocal bottom
        try:
            bottom = max(bottom, box.position_y + box.margin_height())
        except Exception:
            pass
        kids = getattr(box, "children", None)
        if kids and isinstance(box, fills):
            width = box.style["width"]
            if getattr(width, "unit", None) != "px":
                r = max((reach(k) for k in kids), default=0.0)
                return r + (_edge(box, "padding_right") + _edge(box, "border_right_width")
                            + _edge(box, "margin_right") if r else 0.0)
        for k in kids or ():
            if isinstance(k, boxes.Box):
                reach(k)
        try:
            return box.position_x + box.margin_width()
        except Exception:
            return 0.0

    root = doc.pages[0]._page_box
    right = max((reach(k) for k in root.children if not isinstance(k, boxes.MarginBox)), default=0.0)
    return right, bottom


def _with_brand(html, brand) -> str:
    """The footer goes inside the body, so it is inside the picture, and always on a
    row of its own: a model that centres its card with a flex body would otherwise
    get the footer squeezed in beside the card."""
    if not brand:
        return html
    row = f'<div style="flex:0 0 auto;width:100%;grid-column:1/-1">{brand}</div>'
    ends = list(_BODY_END.finditer(html))
    if ends:
        at = ends[-1].start()
        return html[:at] + row + html[at:]
    return html + row


def _render(eng, html, width, height, scale, full, brand) -> bytes:
    width, height = int(width), int(height)
    if not full:
        return eng.draw(eng.layout(_with_brand(html, brand), width, height), height, height, scale)

    # The content decides the size, in both directions. Measured once without the
    # footer, because a footer pushes its site name to the right edge of whatever
    # it is given and so would hold the picture at full width; then laid out again
    # at that width with the footer in. The tall page is only there to be measured
    # and is cut to length at the end. `vh` means nothing on a page 8000 px tall.
    html = _VH.sub("auto", html)
    first = eng.layout(html, width, MAX_H)
    right, _ = _measure(eng.boxes, first)
    w = max(40, min(MAX_W, math.ceil(right))) if right >= 40 else width
    doc = first if (w == width and not brand) else eng.layout(_with_brand(html, brand), w, MAX_H)
    _, bottom = _measure(eng.boxes, doc)
    h = max(40, min(MAX_H, math.ceil(bottom)))
    return eng.draw(doc, MAX_H, h, scale)


def _worker(jobs):
    global _engine
    while True:
        job = jobs.get()
        if job is None:
            return
        html, width, height, scale, full, brand, out = job
        try:
            if _engine is None:
                _engine = _Engine()
            out.put(("ok", _render(_engine, html, width, height, scale, full, brand)))
        except Exception as e:
            out.put(("err", e))


def _ensure_thread():
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, args=(_jobs,), daemon=True,
                                       name="visuals-render")
            _thread.start()


def html_to_png(html: str, width=1000, height=560, scale=2, full_page=False,
                timeout=60, brand=None) -> bytes:
    """Render markup at `width`×`height` CSS pixels, `scale`× for a sharp image.

    `full_page` lets the CONTENT decide the size: right for a card, whose shape
    depends on what is in it, wrong for a chart, which should be the shape it was
    asked for. `brand` is a footer to add, so it is inside the picture rather than
    cropped off the end of it."""
    global _jobs, _thread
    html = _DASH.sub(", ", html or "")
    _ensure_thread()
    out: queue.Queue = queue.Queue(maxsize=1)
    jobs = _jobs
    jobs.put((html, width, height, scale, full_page, brand, out))
    try:
        status, payload = out.get(timeout=timeout)
    except queue.Empty:
        # A document that cannot be laid out must not take every later image down
        # with it: that thread is left to finish and then exit, and a new one starts.
        with _lock:
            jobs.put(None)
            _jobs, _thread = queue.Queue(), None
        raise RenderError("rendering timed out")
    if status == "err":
        raise payload if isinstance(payload, RenderError) else RenderError(str(payload))
    return payload


def available() -> tuple[bool, str]:
    """Whether anything can actually be drawn. Renders one real image rather than
    trusting that an import means a working renderer."""
    try:
        html_to_png("<html><body style='background:#000'></body></html>",
                    width=8, height=8, scale=1, timeout=90)
        return True, "ready"
    except Exception as e:
        return False, str(e)


def stop():
    _jobs.put(None)
