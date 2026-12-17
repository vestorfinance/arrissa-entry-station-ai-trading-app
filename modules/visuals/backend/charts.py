"""
A price chart, written as markup.

No charting library. Candlesticks are rectangles and lines, which SVG does
natively, so the whole chart is a string, and the renderer has no network: an
image of your account's positions should not require a CDN to be up.

The style is the app's: dark ground, the same greens and reds, price on the right
where the platforms put it.
"""
from __future__ import annotations

import html as _html
from datetime import datetime

import brand
import fonts

# The app's own palette, so an image posted to Telegram looks like it came from
# the same product as the screen it was made on.
INK = "#e7e7e7"
MUTED = "#8b8b8b"
BG = "#111111"
PANEL = "#181818"
GRID = "#242424"
UP = "#22c55e"
DOWN = "#ef4444"
ENTRY = "#3b82f6"
STOP = "#ef4444"
TARGET = "#22c55e"
# Indicator lines, handed out in order; never the candles' own green and red.
PALETTE = ("#f59e0b", "#3b82f6", "#a855f7", "#06b6d4", "#ec4899", "#eab308", "#14b8a6",
           "#f97316", "#8b5cf6", "#84cc16")
LEVEL = "#3a3a3a"
PANE_H = 112          # each indicator with its own scale gets a strip this tall
MAX_PANES = 5


def _num(v, dp):
    try:
        return f"{float(v):,.{dp}f}"
    except Exception:
        return str(v)


def _dp(price) -> int:
    """Decimals to quote in, from the size of the number.

    Counting the digits in the data seems more honest and is not: a float that
    arrived as 2371.6844550900002 is noise, not precision, and quoting it turned
    a gold chart's axis into eleven meaningless digits that ran off the edge.
    Magnitude gives every instrument the convention its traders actually use,
    gold and indices 2, the yen crosses 3, the majors 5."""
    p = abs(float(price or 0))
    if p >= 1000:
        return 2
    if p >= 100:
        return 3
    if p >= 10:
        return 4
    return 5


def _rows(candles) -> list:
    """Accept whatever the market API gave us, dicts with o/h/l/c or open/high/…"""
    out = []
    for c in candles or []:
        if not isinstance(c, dict):
            continue
        g = lambda *k: next((c[x] for x in k if c.get(x) is not None), None)  # noqa: E731
        o, h, low, cl = g("o", "open"), g("h", "high"), g("l", "low"), g("c", "close")
        if None in (o, h, low, cl):
            continue
        out.append({"t": g("t", "time", "timestamp", "date"),
                    "o": float(o), "h": float(h), "l": float(low), "c": float(cl),
                    "v": float(g("v", "volume", "tick_volume") or 0)})
    return out


def _time_label(t) -> str:
    if t is None:
        return ""
    try:
        if isinstance(t, (int, float)):
            return datetime.utcfromtimestamp(t if t < 1e11 else t / 1000).strftime("%d %b %H:%M")
        s = str(t).replace("Z", "").replace("T", " ")
        return datetime.fromisoformat(s[:19]).strftime("%d %b %H:%M")
    except Exception:
        return str(t)[:16]


# ── indicators drawn on a chart ────────────────────────────────────────────────
# The chart knows shapes, not indicators: whoever computed them (the Indicators
# module) says which shape each one is. So a new indicator never needs this file.
def chart_height(height, layers) -> int:
    """The canvas a chart needs: its own height plus a strip per lower pane."""
    return int(height + len(((layers or {}).get("panes") or [])[:MAX_PANES]) * PANE_H)


def _align(vals, n) -> list:
    vals = list(vals or [])[-n:]
    return [None] * (n - len(vals)) + vals


def _last_of(vals):
    return next((v for v in reversed(vals or []) if v is not None), None)


def _fmtv(v) -> str:
    """An indicator value on a strip: as many digits as its size needs."""
    if v is None:
        return ""
    a = abs(v)
    if a >= 10000:
        return f"{v:,.0f}"
    if a >= 1:
        return f"{v:,.2f}"
    return f"{v:.4g}"


def _path(vals, xf, yf) -> str:
    d, pen = [], False
    for i, v in enumerate(vals):
        if v is None:
            pen = False
            continue
        d.append(f"{'L' if pen else 'M'}{xf(i):.1f} {yf(v):.1f}")
        pen = True
    return " ".join(d)


def _runs(n, ok):
    """Index runs [start, end] where ok(i) holds."""
    out, start = [], None
    for i in range(n):
        if ok(i):
            start = i if start is None else start
        elif start is not None:
            out.append((start, i - 1))
            start = None
    if start is not None:
        out.append((start, n - 1))
    return out


def _colour(items, taken=()):
    """A colour for each item without one, never one a fixed line already wears."""
    free = [c for c in PALETTE if c not in set(taken)] or list(PALETTE)
    k = 0
    for it in items:
        if not it.get("color"):
            it["color"] = free[k % len(free)]
            k += 1


def _overlay_values(o) -> list:
    """The prices an overlay reaches, so the scale makes room for it."""
    kind = o.get("kind")
    if kind == "band":
        return [v for k in ("upper", "lower") for v in o.get(k) or [] if v is not None]
    if kind == "cloud":
        return [v for k in ("a", "b") for v in o.get(k) or [] if v is not None]
    if kind in ("line", "dots", "trend"):
        return [v for v in o.get("values") or [] if v is not None]
    return []                     # level steps and markers never stretch the scale


def _draw_overlay(o, n, x, y, lo, hi, step, body) -> list:
    kind, col, parts = o.get("kind"), o.get("color") or PALETTE[0], []
    if kind == "line":
        vals = _align(o.get("values"), n)
        dash = ' stroke-dasharray="5 4"' if o.get("dash") else ""
        parts.append(f'<path d="{_path(vals, x, y)}" fill="none" stroke="{col}" stroke-width="1.5"'
                     f'{dash} opacity="{0.7 if o.get("dash") else 0.95}"/>')
    elif kind == "band":
        up, low, mid = (_align(o.get(k), n) for k in ("upper", "lower", "middle"))
        for a, b in _runs(n, lambda i: up[i] is not None and low[i] is not None):
            pts = [f"{x(i):.1f},{y(up[i]):.1f}" for i in range(a, b + 1)]
            pts += [f"{x(i):.1f},{y(low[i]):.1f}" for i in range(b, a - 1, -1)]
            parts.append(f'<polygon points="{" ".join(pts)}" fill="{col}" opacity="0.07"/>')
        for vals, extra in ((up, ""), (low, ""), (mid, ' stroke-dasharray="5 4"')):
            parts.append(f'<path d="{_path(vals, x, y)}" fill="none" stroke="{col}" '
                         f'stroke-width="1.2"{extra} opacity="0.9"/>')
    elif kind == "cloud":
        a_, b_ = _align(o.get("a"), n), _align(o.get("b"), n)
        for i in range(n - 1):
            if None in (a_[i], b_[i], a_[i + 1], b_[i + 1]):
                continue
            fill = UP if a_[i] >= b_[i] else DOWN
            parts.append(f'<polygon points="{x(i):.1f},{y(a_[i]):.1f} {x(i + 1):.1f},{y(a_[i + 1]):.1f} '
                         f'{x(i + 1):.1f},{y(b_[i + 1]):.1f} {x(i):.1f},{y(b_[i]):.1f}" '
                         f'fill="{fill}" opacity="0.13"/>')
        parts.append(f'<path d="{_path(a_, x, y)}" fill="none" stroke="{UP}" stroke-width="1" opacity="0.6"/>')
        parts.append(f'<path d="{_path(b_, x, y)}" fill="none" stroke="{DOWN}" stroke-width="1" opacity="0.6"/>')
    elif kind == "dots":
        r = max(1.2, min(2.2, body / 3))
        for i, v in enumerate(_align(o.get("values"), n)):
            if v is not None:
                parts.append(f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="{r:.1f}" fill="{col}"/>')
    elif kind == "trend":
        vals, dirs = _align(o.get("values"), n), _align(o.get("direction"), n)
        for a, b in _runs(n, lambda i: vals[i] is not None and dirs[i] is not None):
            start = a
            for i in range(a + 1, b + 2):
                if i > b or dirs[i] != dirs[start]:
                    seg = [None] * start + vals[start:i] + [None] * (n - i)
                    parts.append(f'<path d="{_path(seg, x, y)}" fill="none" '
                                 f'stroke="{UP if dirs[start] > 0 else DOWN}" stroke-width="1.6"/>')
                    start = i
    elif kind == "markers":
        for side, sign in (("up", -1), ("down", 1)):
            for i, v in enumerate(_align(o.get(side), n)):
                if v is None:
                    continue
                cx, cy = x(i), y(v)
                tip, base = cy + sign * 4, cy + sign * 10
                parts.append(f'<polygon points="{cx - 4:.1f},{base:.1f} {cx + 4:.1f},{base:.1f} '
                             f'{cx:.1f},{tip:.1f}" fill="#cbd5e1" opacity="0.8"/>')
    elif kind == "steps":
        for key, vals in (o.get("levels") or {}).items():
            vals = _align(vals, n)
            runs = _runs(n, lambda i: vals[i] is not None)
            end_x = end_y = None
            for a, b in runs:
                i = a
                while i <= b:
                    j = i
                    while j + 1 <= b and vals[j + 1] == vals[i]:
                        j += 1
                    v = vals[i]
                    if lo <= v <= hi:
                        x0, x1 = x(i) - step / 2, x(j) + step / 2
                        parts.append(f'<line x1="{x0:.1f}" y1="{y(v):.1f}" x2="{x1:.1f}" y2="{y(v):.1f}" '
                                     f'stroke="#9ca3af" stroke-width="1" stroke-dasharray="4 3" opacity="0.7"/>')
                        end_x, end_y = x1, y(v)
                    i = j + 1
            if end_x is not None:
                parts.append(f'<text x="{end_x - 2:.1f}" y="{end_y - 3:.1f}" fill="#9ca3af" font-size="10" '
                             f'text-anchor="end" font-family="Inter">{_html.escape(str(key).upper())}</text>')
    return parts


def _legend_text(o, dp) -> str:
    v = _last_of(o.get("values")) if o.get("kind") in ("line", "dots", "trend") else None
    return o.get("label", "") + (f" {_num(v, dp)}" if v is not None else "")


def _draw_pane(p, top, n, x, body, pad_l, plot_w, width) -> list:
    """One strip under the price: an indicator on its own scale, with its levels."""
    layers = [dict(l) for l in p.get("layers") or []]
    _colour([l for l in layers if l.get("kind") == "line"],
            taken=[l["color"] for l in layers if l.get("color")])
    inner_t, inner_b = top + 22, top + PANE_H - 8
    vals = [v for l in layers for v in _align(l.get("values"), n) if v is not None]
    levels = [float(v) for v in p.get("levels") or []]
    if any(l.get("kind") == "hist" for l in layers):
        vals.append(0.0)
    if not vals:
        return []
    lo_, hi_ = min(vals + levels), max(vals + levels)
    if hi_ == lo_:
        hi_, lo_ = hi_ + 1, lo_ - 1
    pad = (hi_ - lo_) * 0.06
    lo_, hi_ = lo_ - pad, hi_ + pad

    def y(v):
        return inner_t + (hi_ - v) / (hi_ - lo_) * (inner_b - inner_t)

    parts = [f'<line x1="{pad_l}" y1="{top:.1f}" x2="{pad_l + plot_w}" y2="{top:.1f}" '
             f'stroke="{GRID}" stroke-width="1"/>']
    for lv in levels:
        parts.append(f'<line x1="{pad_l}" y1="{y(lv):.1f}" x2="{pad_l + plot_w}" y2="{y(lv):.1f}" '
                     f'stroke="{LEVEL}" stroke-width="1" stroke-dasharray="4 3"/>')
        parts.append(f'<text x="{width - 8}" y="{y(lv) + 4:.1f}" fill="{MUTED}" font-size="11" '
                     f'text-anchor="end" font-family="Inter" font-variant-numeric="tabular-nums">'
                     f'{_html.escape(_fmtv(lv))}</text>')
    if not levels:
        for v in (hi_ - pad, lo_ + pad):
            parts.append(f'<text x="{width - 8}" y="{y(v) + 4:.1f}" fill="{MUTED}" font-size="11" '
                         f'text-anchor="end" font-family="Inter" font-variant-numeric="tabular-nums">'
                         f'{_html.escape(_fmtv(v))}</text>')
    zero = y(min(max(0.0, lo_), hi_))
    for l in layers:
        series = _align(l.get("values"), n)
        if l.get("kind") == "hist":
            w = max(1.0, min(body, 14))
            prev = None
            for i, v in enumerate(series):
                if v is None:
                    prev = None
                    continue
                by = l.get("color_by")
                rising = prev is None or (abs(v) >= abs(prev) if by == "slope_abs" else v >= prev)
                col = (UP if v >= 0 else DOWN) if by == "sign" else (UP if rising else DOWN)
                top_y, bot_y = sorted((y(v), zero))
                parts.append(f'<rect x="{x(i) - w / 2:.1f}" y="{top_y:.1f}" width="{w:.1f}" '
                             f'height="{max(0.8, bot_y - top_y):.1f}" fill="{col}" opacity="0.55"/>')
                prev = v
        else:
            parts.append(f'<path d="{_path(series, x, y)}" fill="none" stroke="{l["color"]}" '
                         f'stroke-width="1.4"/>')
    # The strip's name and every line's newest value, in that line's colour.
    tx = pad_l
    title = str(p.get("title") or "")
    parts.append(f'<text x="{tx}" y="{top + 15:.1f}" fill="{INK}" font-size="11.5" font-weight="600" '
                 f'font-family="Inter">{_html.escape(title)}</text>')
    tx += len(title) * 6.6 + 12
    for l in layers:
        v = _last_of(l.get("values"))
        if v is None:
            continue
        name = l.get("label", "")
        name = name[len(title) + 1:] if name.startswith(title + ".") else ("" if name == title else name)
        txt = (f"{name} " if name else "") + _fmtv(v)
        col = l.get("color") or ((UP if v >= 0 else DOWN) if l.get("kind") == "hist" else MUTED)
        parts.append(f'<text x="{tx:.1f}" y="{top + 15:.1f}" fill="{col}" font-size="11.5" '
                     f'font-family="Inter" font-variant-numeric="tabular-nums">{_html.escape(txt)}</text>')
        tx += len(txt) * 6.6 + 12
    return parts


def candles_html(candles, *, symbol="", timeframe="", title=None, note=None,
                 levels=None, width=1000, height=560, layers=None) -> str:
    """A candlestick chart, optionally with entry / stop / target lines drawn on.

    `levels` is {label: price}, the point of the picture is usually the trade,
    not the candles, so the levels are labelled ON the price axis where a trader
    reads them. `layers` is indicators to draw, {overlays, panes} as
    chart_layers in the Indicators module gives them; `height` then already
    includes the panes (chart_height)."""
    rows = _rows(candles)
    if not rows:
        return card_html("Nothing to chart",
                         "No candles came back for this instrument and timeframe.")

    levels = {k: float(v) for k, v in (levels or {}).items() if v not in (None, "")}
    dp = _dp(rows[-1]["c"])
    overlays = [dict(o) for o in ((layers or {}).get("overlays") or [])]
    panes = list((layers or {}).get("panes") or [])[:MAX_PANES]
    _colour([o for o in overlays if o.get("kind") in ("line", "dots", "band")],
            taken=[o["color"] for o in overlays if o.get("color")])
    for o in overlays:                        # what the legend swatch shows
        if o.get("kind") == "cloud":
            o["swatch"] = UP
        elif o.get("kind") == "trend":
            o["swatch"] = UP if (_last_of(o.get("direction")) or 1) > 0 else DOWN

    # The right margin has to FIT the widest thing that goes in it, an axis
    # price, or a level badge like "ENTRY 2,412.00". Guessing a constant is how
    # the first version clipped every label on a four-figure instrument.
    CH = 6.6                                      # Inter tabular digit at 11.5px
    axis_w = max(len(_num(r, dp)) for r in
                 (max(r["h"] for r in rows), min(r["l"] for r in rows))) * CH
    badge_w = max((len(f"{k.upper()[:5]} {_num(v, dp)}") * CH + 14
                   for k, v in (levels or {}).items()), default=0)
    pad_l, pad_t, pad_b = 14, 54, 58        # pad_b carries the brand strip
    pad_r = int(max(axis_w + 18, badge_w + 8)) + 8
    vol_h = 62
    plot_w = width - pad_l - pad_r
    # The overlays' legend sits under the title, as many rows as it takes.
    legend, row, used = [], [], 0
    for o in overlays:
        txt = _legend_text(o, dp)
        w = 14 + len(txt) * 6.6 + 14
        if row and used + w > width - pad_l * 2:
            legend.append(row)
            row, used = [], 0
        row.append((txt, o.get("swatch") or o.get("color") or MUTED, w))
        used += w
    if row:
        legend.append(row)
    pad_t += 16 * len(legend) + (4 if legend else 0)
    pane_block = len(panes) * PANE_H
    plot_h = max(60, height - pad_t - pad_b - vol_h - 10 - pane_block)

    lo = min(r["l"] for r in rows)
    hi = max(r["h"] for r in rows)
    for p in levels.values():                 # a target off-screen is a useless chart
        lo, hi = min(lo, p), max(hi, p)
    for o in overlays:                        # so is a moving average drawn off the edge
        reach = _overlay_values(o)
        if reach:
            lo, hi = min(lo, min(reach)), max(hi, max(reach))
    span = (hi - lo) or (hi * 0.001 or 1)
    lo -= span * 0.06
    hi += span * 0.06
    span = hi - lo

    n = len(rows)
    step = plot_w / n
    body = max(1.0, min(step * 0.68, 26))

    def y(price):
        return pad_t + (hi - float(price)) / span * plot_h

    parts = []

    # horizontal grid + the price axis on the right
    for i in range(5):
        gy = pad_t + plot_h * i / 4
        price = hi - span * i / 4
        parts.append(f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" '
                     f'stroke="{GRID}" stroke-width="1"/>')
        parts.append(f'<text x="{width - 8}" y="{gy + 4:.1f}" fill="{MUTED}" font-size="12" '
                     f'text-anchor="end" font-family="Inter" font-variant-numeric="tabular-nums">'
                     f'{_num(price, dp)}</text>')

    vmax = max((r["v"] for r in rows), default=0) or 1
    vol_top = pad_t + plot_h + 10

    for i, r in enumerate(rows):
        cx = pad_l + step * (i + 0.5)
        up = r["c"] >= r["o"]
        col = UP if up else DOWN
        parts.append(f'<line x1="{cx:.1f}" y1="{y(r["h"]):.1f}" x2="{cx:.1f}" '
                     f'y2="{y(r["l"]):.1f}" stroke="{col}" stroke-width="1.1"/>')
        top, bot = y(max(r["o"], r["c"])), y(min(r["o"], r["c"]))
        parts.append(f'<rect x="{cx - body / 2:.1f}" y="{top:.1f}" width="{body:.1f}" '
                     f'height="{max(1.0, bot - top):.1f}" fill="{col}" rx="0.5"/>')
        if r["v"]:
            vh = r["v"] / vmax * vol_h
            parts.append(f'<rect x="{cx - body / 2:.1f}" y="{vol_top + vol_h - vh:.1f}" '
                         f'width="{body:.1f}" height="{vh:.1f}" fill="{col}" opacity="0.28"/>')

    # indicators on the price, over the candles and under the trade
    def x_of(i):
        return pad_l + step * (i + 0.5)

    for o in overlays:
        parts += _draw_overlay(o, n, x_of, y, lo, hi, step, body)
    ly0 = 62
    for r_ in legend:
        lx = pad_l
        for txt, col, w in r_:
            parts.append(f'<rect x="{lx:.1f}" y="{ly0 - 5:.1f}" width="10" height="3" rx="1.5" fill="{col}"/>')
            parts.append(f'<text x="{lx + 14:.1f}" y="{ly0:.1f}" fill="{INK}" font-size="11.5" '
                         f'font-family="Inter" font-variant-numeric="tabular-nums">{_html.escape(txt)}</text>')
            lx += w
        ly0 += 16
    pane_top = vol_top + vol_h + 6
    for k, pn in enumerate(panes):
        parts += _draw_pane(pn, pane_top + k * PANE_H, n, x_of, body, pad_l, plot_w, width)

    # the trade, drawn over the candles
    for label, price in levels.items():
        key = label.lower()
        col = STOP if key.startswith(("sl", "stop")) else \
            TARGET if key.startswith(("tp", "target", "take")) else ENTRY
        ly = y(price)
        parts.append(f'<line x1="{pad_l}" y1="{ly:.1f}" x2="{pad_l + plot_w}" y2="{ly:.1f}" '
                     f'stroke="{col}" stroke-width="1.4" stroke-dasharray="6 4" opacity="0.95"/>')
        txt = f"{label.upper()[:5]} {_num(price, dp)}"
        bw = len(txt) * CH + 12
        bx = width - bw - 4
        parts.append(f'<rect x="{bx:.1f}" y="{ly - 9:.1f}" width="{bw:.1f}" height="18" '
                     f'rx="4" fill="{col}"/>')
        parts.append(f'<text x="{bx + 6:.1f}" y="{ly + 4:.1f}" fill="#0b0b0b" '
                     f'font-size="11.5" font-weight="700" '
                     f'font-family="Inter" font-variant-numeric="tabular-nums">{_html.escape(txt)}</text>')

    last = rows[-1]
    ly = y(last["c"])
    last_col = UP if last["c"] >= last["o"] else DOWN
    parts.append(f'<line x1="{pad_l}" y1="{ly:.1f}" x2="{pad_l + plot_w}" y2="{ly:.1f}" '
                 f'stroke="{last_col}" stroke-width="1" opacity="0.5"/>')

    for i, anchor in ((0, "start"), (n // 2, "middle"), (n - 1, "end")):
        x = pad_l + step * (i + 0.5)
        x = pad_l if anchor == "start" else (pad_l + plot_w if anchor == "end" else x)
        parts.append(f'<text x="{x:.1f}" y="{height - 32}" fill="{MUTED}" font-size="11" '
                     f'text-anchor="{anchor}" font-family="Inter" font-variant-numeric="tabular-nums">'
                     f'{_html.escape(_time_label(rows[i]["t"]))}</text>')

    change = (last["c"] - rows[0]["o"]) / (rows[0]["o"] or 1) * 100
    head = title or f"{symbol.upper()} · {timeframe.upper()}"
    sub = f'{_num(last["c"], dp)}  <tspan fill="{UP if change >= 0 else DOWN}">' \
          f'{change:+.2f}%</tspan>  <tspan fill="{MUTED}">· {n} candles</tspan>'

    brand_y = height - 13
    parts.append(
        f'<image href="{brand.MARK}" x="{pad_l}" y="{brand_y - 12:.0f}" width="16" height="16" '
        f'opacity="0.95"/>'
        f'<text x="{pad_l + 22}" y="{brand_y:.0f}" fill="{brand.INK}" font-size="13" '
        f'font-weight="500">{brand.WORDS}</text>'
        # A solid colour, not `opacity`: the renderer drops right-anchored SVG text
        # that carries an opacity, and the site name simply vanished.
        f'<text x="{width - 8}" y="{brand_y:.0f}" fill="{brand.SOFT}" font-size="13" '
        f'text-anchor="end">{brand.SITE}</text>')

    return f"""<!doctype html><html><head></head>
<body style="margin:0;background:{BG};font-family:{fonts.STACK}">
<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}"
     xmlns="http://www.w3.org/2000/svg" style="display:block">
  <rect width="{width}" height="{height}" fill="{BG}"/>
  <text x="{pad_l}" y="26" fill="{INK}" font-size="17" font-weight="650"
        font-family="Inter">{_html.escape(head)}</text>
  <text x="{pad_l}" y="45" font-size="13"
        font-family="Inter" font-variant-numeric="tabular-nums" fill="{INK}">{sub}</text>
  {''.join(parts)}
  {f'<text x="{width - 14}" y="26" fill="{MUTED}" font-size="12" text-anchor="end" font-family="Inter">{_html.escape(note)}</text>' if note else ''}
</svg></body></html>"""


def card_html(title, body="", rows=None, tone="neutral", width=760) -> str:
    """A plain information card, the fallback shape when there is something to
    say and no series to draw it from."""
    accent = {"good": UP, "bad": DOWN, "neutral": ENTRY}.get(tone, ENTRY)
    line = "".join(
        f'<div style="display:flex;justify-content:space-between;gap:20px;padding:9px 0;'
        f'border-top:1px solid {GRID}"><span style="color:{MUTED}">{_html.escape(str(k))}</span>'
        f'<span style="font-family:{fonts.STACK};{fonts.TABULAR}">{_html.escape(str(v))}</span></div>'
        for k, v in (rows or {}).items())
    return f"""<!doctype html><html><head></head>
<body style="margin:0;background:{BG};font-family:{fonts.STACK};color:{INK}">
<div style="width:{width}px;box-sizing:border-box;background:{PANEL};padding:26px 28px;
     border-left:4px solid {accent}">
  <h1 style="margin:0 0 6px;font-size:21px;font-weight:650">{_html.escape(str(title))}</h1>
  {f'<p style="margin:0 0 14px;color:{MUTED};font-size:14px;line-height:1.6">{_html.escape(str(body))}</p>' if body else ''}
  {line}
  {brand.footer_html(tone=MUTED)}
</div></body></html>"""


# What the model is told when it writes its own markup. Constraints first, because
# the ones that matter are the ones that make a card come out wrong. It is laid out by
# a Python engine rather than a browser, so what does not exist there is named.
HTML_RULES = (
    "Write a complete standalone HTML document. It is laid out by a Python HTML and CSS "
    "engine, NOT a browser, with NO NETWORK: no JavaScript, no external stylesheets, fonts "
    "or images (they are refused and simply do not appear), and images only as data: URIs. "
    "Use block layout, flexbox, CSS grid with fixed tracks, tables, inline SVG, gradients, "
    "border-radius and opacity: they all work. box-shadow, filter, backdrop-filter, "
    "animations and position:sticky do nothing, so do not rely on them. "
    f"Inter is built in and is the default, all weights: font-family {fonts.STACK}. "
    f"Match the app: dark ground {BG}, panels {PANEL}, text {INK}, muted {MUTED}, "
    f"hairlines {GRID}, up/positive {UP}, down/negative {DOWN}, accent {ENTRY}. "
    "Set an explicit pixel width on the outer element and let the height follow the "
    "content. Numbers line up with font-variant-numeric:tabular-nums; do NOT reach for a "
    "monospace family, the whole app is set in Inter. "
    "It will be read on a phone: big type, few words, no decoration that carries no "
    "information."
)
