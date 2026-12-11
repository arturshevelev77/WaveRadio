"""Цвета, интерполяция и палитра обложек. Зависит только от numpy."""
import colorsys
import numpy as np

# ------------------------------------------------------------------ цвета
def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def lerp(a, b, t):
    return a + (b - a) * t


def lerp_rgb(c1, c2, t):
    return tuple(lerp(x, y, t) for x, y in zip(c1, c2))


def hex2rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def heat_color(t, calm, hot):
    h1, s1, v1 = colorsys.rgb_to_hsv(*[c / 255 for c in calm])
    h2, s2, v2 = colorsys.rgb_to_hsv(*[c / 255 for c in hot])
    dh = (h2 - h1 + 0.5) % 1.0 - 0.5
    r, g, b = colorsys.hsv_to_rgb((h1 + dh * t) % 1.0, lerp(s1, s2, t), lerp(v1, v2, t))
    return (r * 255, g * 255, b * 255)


def palette_from_rgb(arr):
    px = arr.reshape(-1, 3).astype(np.float32) / 255.0
    mx, mn = px.max(1), px.min(1)
    d = mx - mn
    s = np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0.0)
    h = np.zeros_like(mx)
    r, g, b = px[:, 0], px[:, 1], px[:, 2]
    m = d > 1e-6
    rc = m & (mx == r)
    gc = m & (mx == g) & ~rc
    bc = m & ~rc & ~gc
    h[rc] = ((g - b)[rc] / d[rc]) % 6
    h[gc] = (b - r)[gc] / d[gc] + 2
    h[bc] = (r - g)[bc] / d[bc] + 4
    h = h / 6.0
    w = (s ** 1.2) * (mx ** 0.8) * (mx > 0.12)
    bins = np.minimum((h * 12).astype(int), 11)
    ws = np.bincount(bins, weights=w, minlength=12)
    sm = ws + 0.5 * np.roll(ws, 1) + 0.5 * np.roll(ws, -1)

    def boost(rgb):
        hh, ss, vv = colorsys.rgb_to_hsv(*rgb)
        ss = clamp(ss * 1.15, 0.45, 1.0)
        vv = clamp(vv * 1.1, 0.62, 1.0)
        return tuple(x * 255 for x in colorsys.hsv_to_rgb(hh, ss, vv))

    def around(i):
        mask = (bins == i) | (bins == (i + 1) % 12) | (bins == (i - 1) % 12)
        ww = w * mask
        if ww.sum() < 1e-6:
            return None
        return tuple((px * ww[:, None]).sum(0) / ww.sum())

    i = int(np.argmax(sm))
    if sm[i] < 0.5:
        mean = px.mean(0)
        v = clamp(float(mean.max()), 0.55, 0.85)
        dom = (v * 255,) * 3
        return {"dom": dom, "sec": lerp_rgb(dom, (255, 255, 255), 0.25)}
    dom = boost(around(i) or tuple(px.mean(0)))
    sm2 = sm.copy()
    for k in (i - 1, i, i + 1):
        sm2[k % 12] = 0
    j = int(np.argmax(sm2))
    col2 = around(j) if sm2[j] > 0.25 * sm[i] else None
    if col2:
        sec = boost(col2)
    else:
        hh, ss, vv = colorsys.rgb_to_hsv(*[c / 255 for c in dom])
        sec = tuple(x * 255 for x in colorsys.hsv_to_rgb((hh + 0.08) % 1.0, ss, vv))
    return {"dom": dom, "sec": sec}


def autocrop_square(arr):
    a = arr
    for _ in range(2):
        rows = a.mean(axis=(1, 2))
        cols = a.mean(axis=(0, 2))
        r = np.where(rows > 10)[0]
        c = np.where(cols > 10)[0]
        if len(r) < 20 or len(c) < 20:
            break
        a = a[r[0]:r[-1] + 1, c[0]:c[-1] + 1]
    h, w = a.shape[:2]
    s = min(h, w)
    y0, x0 = (h - s) // 2, (w - s) // 2
    return np.ascontiguousarray(a[y0:y0 + s, x0:x0 + s])

def ui_col(rgb):
    h, s, v = colorsys.rgb_to_hsv(*[c / 255 for c in rgb])
    return tuple(x * 255 for x in colorsys.hsv_to_rgb(h, max(s, 0.35), min(v, 0.82)))
