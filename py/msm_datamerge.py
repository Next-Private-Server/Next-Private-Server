import json
import os
import shutil
from pathlib import Path

_MISSING = object()
_ID_KEYS = ("entity_id", "costume_id", "theme_id", "island_id", "id", "key", "name")


def _list_id(*lists):
    for field in _ID_KEYS:
        for rows in lists:
            if not all(
                isinstance(r, dict) and isinstance(r.get(field), (int, str))
                for r in rows
            ):
                break
            if len({r[field] for r in rows}) != len(rows):
                break
        else:
            return field
    return None


def merge(base, mine, new):
    if mine == base:
        return new
    if new == base or mine == new:
        return mine
    if isinstance(base, dict) and isinstance(mine, dict) and isinstance(new, dict):
        out = {}
        for key in list(new) + [k for k in mine if k not in new]:
            value = merge(
                base.get(key, _MISSING), mine.get(key, _MISSING), new.get(key, _MISSING)
            )
            if value is not _MISSING:
                out[key] = value
        return out
    if isinstance(base, list) and isinstance(mine, list) and isinstance(new, list):
        field = _list_id(base, mine, new)
        if field:
            was, own, now = ({r[field]: r for r in rows} for rows in (base, mine, new))
            order = [r[field] for r in new] + [
                r[field] for r in mine if r[field] not in now
            ]
            merged = (
                merge(was.get(i, _MISSING), own.get(i, _MISSING), now.get(i, _MISSING))
                for i in order
            )
            return [row for row in merged if row is not _MISSING]
        if len(base) == len(mine) == len(new):
            return [merge(a, b, c) for a, b, c in zip(base, mine, new)]

    return mine


def overlay(mine, new):
    if isinstance(mine, dict) and isinstance(new, dict):
        out = {
            key: overlay(mine[key], value) if key in mine else value
            for key, value in new.items()
        }
        out.update((key, value) for key, value in mine.items() if key not in new)
        return out
    if isinstance(mine, list) and isinstance(new, list):
        field = _list_id(mine, new)
        if field:
            own = {r[field]: r for r in mine}
            shipped = {r[field] for r in new}
            return [
                overlay(own[r[field]], r) if r[field] in own else r for r in new
            ] + [r for r in mine if r[field] not in shipped]
        if len(mine) == len(new):
            return [overlay(a, b) for a, b in zip(mine, new)]
    return new


def _read(path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def _replace(path, data_path=None, value=_MISSING):
    temp = Path(str(path) + ".merge")
    if value is _MISSING:
        shutil.copyfile(data_path, temp)
    else:
        with open(temp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(value, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(temp, path)


def update(live_dir, new_dir, base_dir, previous_dir=None, only_known_edits=None):
    live_dir, new_dir, base_dir = Path(live_dir), Path(new_dir), Path(base_dir)
    live_dir.mkdir(parents=True, exist_ok=True)
    base_dir.mkdir(parents=True, exist_ok=True)
    kept = []
    for new_file in sorted(new_dir.glob("*.json")):
        name = new_file.name
        live, base = live_dir / name, base_dir / name
        try:
            if not live.exists():
                _replace(live, new_file)
            else:
                if not base.exists():
                    if only_known_edits is not None and name not in only_known_edits:
                        mine, now = _read(live), _read(new_file)
                        result = overlay(mine, now)
                        if result == now:
                            _replace(live, new_file)
                        else:
                            _replace(live, value=result)
                            kept.append(name)
                        _replace(base, new_file)
                        continue
                    previous = Path(previous_dir) / name if previous_dir else None
                    base_file = previous if previous and previous.exists() else new_file
                else:
                    base_file = base
                was, mine, now = _read(base_file), _read(live), _read(new_file)
                if mine == was:
                    if mine != now:
                        _replace(live, new_file)
                else:
                    result = merge(was, mine, now)
                    if result != mine:
                        _replace(live, value=result)
                    kept.append(name)
            _replace(base, new_file)
        except (OSError, ValueError):

            if live.exists():
                shutil.copyfile(live, str(live) + ".unreadable")
            _replace(live, new_file)
            _replace(base, new_file)
    return kept
