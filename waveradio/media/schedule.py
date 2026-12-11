"""Расписание эфира станции и разбор названий треков."""
import bisect
import hashlib
import random
import re

# ------------------------------------------------------------------ расписание станции
_JUNK = re.compile(r"\s*[\(\[]\s*(official|lyrics?|audio|video|music video|hd|hq|4k|visuali[sz]er|"
                   r"remaster(ed)?|clip|clean|explicit|full)[^\)\]]*[\)\]]", re.I)


def clean_title(t):
    return _JUNK.sub("", t or "").strip(" -–—")


def split_meta(title, uploader):
    t = clean_title(title or "")
    a = re.sub(r"\s*-\s*Topic$", "", uploader or "").strip()
    if " - " in t:
        left, right = t.split(" - ", 1)
        if left.strip() and right.strip():
            return left.strip(), right.strip()
    return a, t


class Schedule:
    """Плейлист станции, перемешанный одинаково при каждом запуске (если shuffle=True), и «часы эфира»."""

    def __init__(self, tracks, key, shuffle=True):
        self.tracks = list(tracks)
        if shuffle:
            rnd = random.Random(int(hashlib.md5(key.encode("utf-8")).hexdigest()[:12], 16))
            rnd.shuffle(self.tracks)
        self.cum, t = [], 0.0
        for tr in self.tracks:
            self.cum.append(t)
            t += float(tr["dur"])
        self.total = max(t, 1.0)

    def locate(self, now):
        x = now % self.total
        i = bisect.bisect_right(self.cum, x) - 1
        return max(i, 0), x - self.cum[max(i, 0)]

    def pick(self, now, bad=()):
        i, off = self.locate(now)
        n = len(self.tracks)
        for _ in range(n):
            if self.tracks[i]["id"] not in bad:
                return self.tracks[i], off
            i, off = (i + 1) % n, 0.0
        return self.tracks[i], off

    def next_of(self, vid):
        for i, tr in enumerate(self.tracks):
            if tr["id"] == vid:
                return self.tracks[(i + 1) % len(self.tracks)]
        return self.tracks[0]
