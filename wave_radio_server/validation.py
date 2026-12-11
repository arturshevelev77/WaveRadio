"""Проверка и нормализация данных, приходящих от клиента."""
from .config import BAND_MAX, BAND_MIN, MAX_TRACKS, VID_RE


class ApiErr(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def clean_tracks(raw):
    if not isinstance(raw, list) or not raw:
        raise ApiErr(400, "Нужен непустой список треков")
    out, seen = [], set()
    for t in raw[:MAX_TRACKS]:
        if not isinstance(t, dict):
            continue
        vid = str(t.get("id", ""))
        try:
            dur = float(t.get("dur"))
        except (TypeError, ValueError):
            continue
        if not VID_RE.match(vid) or vid in seen or not (30 <= dur <= 3600):
            continue
        seen.add(vid)
        out.append({"id": vid, "title": str(t.get("title", ""))[:120],
                    "artist": str(t.get("artist", ""))[:80], "dur": round(dur, 1)})
    if not out:
        raise ApiErr(400, "В списке нет подходящих треков")
    return out


def clean_station(d, creating):
    if not isinstance(d, dict):
        raise ApiErr(400, "Неверный формат")
    out = {}
    if creating or "name" in d:
        name = str(d.get("name", "")).strip()
        if not (1 <= len(name) <= 40):
            raise ApiErr(400, "Название от 1 до 40 символов")
        out["name"] = name
    if "desc" in d or creating:
        out["desc"] = str(d.get("desc", "")).strip()[:200]
    if creating or "freq" in d:
        try:
            f = round(float(d.get("freq")), 1)
        except (TypeError, ValueError):
            raise ApiErr(400, "Неверная частота")
        if not (BAND_MIN <= f <= BAND_MAX):
            raise ApiErr(400, f"Частота должна быть от {BAND_MIN} до {BAND_MAX} МГц")
        out["freq"] = f
    if creating or "public" in d:
        out["public"] = 1 if d.get("public", True) else 0
    if creating or "settings" in d:
        s = d.get("settings") if isinstance(d.get("settings"), dict) else {}
        try:
            maxlen = int(min(30, max(3, float(s.get("maxlen", 12)))))
            minlen = int(min(10, max(0, float(s.get("minlen", 1)))))
        except (TypeError, ValueError):
            maxlen, minlen = 12, 1
        out["settings"] = {"shuffle": bool(s.get("shuffle", True)),
                           "maxlen": maxlen, "minlen": minlen}
    if creating or "sources" in d:
        src = d.get("sources")
        src = [str(x).strip()[:300] for x in src if str(x).strip()][:8] if isinstance(src, list) else []
        if creating and not src:
            raise ApiErr(400, "Добавьте хотя бы один источник")
        out["sources"] = src
    if creating or "tracks" in d:
        out["tracks"] = clean_tracks(d.get("tracks"))
    return out
