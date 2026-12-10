import copy
import json
import os
import sys
import time
from pathlib import Path

BUILDING_LISTS = (
    "eggs",
    "breeding",
    "baking",
    "fuguing",
    "evolving",
    "attuning",
    "synthesizing",
)
BUILDING_REFS = (
    "structure",
    "user_structure",
    "user_structure_id",
    "breeding_structure_id",
    "nursery_id",
    "egg_structure_id",
)


def _int(value):
    try:
        return int(getattr(value, "value", value))
    except (TypeError, ValueError, OverflowError):
        return None


def _count(removed, kind, number):
    if number:
        removed[kind] = removed.get(kind, 0) + number


def drop_dangling(island, removed=None):
    removed = {} if removed is None else removed
    present = {
        _int(s.get("user_structure_id"))
        for s in island.get("structures") or []
        if isinstance(s, dict)
    }

    def fits(entry):
        if not isinstance(entry, dict):
            return False
        for key in BUILDING_REFS:
            ref = _int(entry.get(key)) if key in entry else None
            if ref is not None and ref > 0 and ref not in present:
                return False
        return True

    for slot in BUILDING_LISTS:
        entries = island.get(slot)
        if isinstance(entries, list):
            kept = [e for e in entries if fits(e)]
            _count(removed, slot, len(entries) - len(kept))
            island[slot] = kept
    return removed


def remap_buildings(island, new_ids):
    for slot, entries in island.items():
        if slot in ("monsters", "structures") or not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for key in BUILDING_REFS + ("user_baking_id",):
                ref = _int(entry.get(key)) if key in entry else None
                if ref in new_ids:
                    entry[key] = new_ids[ref]


class Known:

    def __init__(self):
        import msm_gamedata
        import msm_store

        self.monster = (
            lambda i: _int(i) is not None
            and msm_gamedata.get_monster_definition(_int(i)) is not None
        )
        self.structure = (
            lambda i: _int(i) is not None
            and msm_gamedata.get_structure_definition(_int(i)) is not None
        )
        self.island = (
            lambda i: _int(i) is not None
            and msm_gamedata.get_island_definition(_int(i)) is not None
        )

        chunks = getattr(msm_store, "load_db_chunks", None)
        parts = (
            chunks("db_costumes")
            if chunks
            else (
                msm_store.load_db_json(name) or {}
                for name in ["db_costumes"]
                + ["db_costumes_%d" % part for part in range(2, 20)]
            )
        )
        self.costumes = {
            c.get("id") for data in parts for c in data.get("costume_data") or []
        }

    def loaded(self):
        return (
            self.monster(1)
            and self.structure(1)
            and self.island(1)
            and bool(self.costumes)
        )


def _known_list(value, known):
    items = value
    if isinstance(value, str):
        try:
            items = json.loads(value)
        except ValueError:
            return value, 0
    if not isinstance(items, list):
        return value, 0
    kept = [i for i in items if not isinstance(i, int) or known.monster(i)]
    if len(kept) == len(items):
        return value, 0
    return (
        json.dumps(kept, separators=(",", ":")) if isinstance(value, str) else kept
    ), len(items) - len(kept)


def _clean_costume(monster, known, removed):
    costume = monster.get("costume")
    if not isinstance(costume, dict):
        return
    if (
        _int(costume.get("eq")) not in (None, 0, -1)
        and _int(costume.get("eq")) not in known.costumes
    ):
        costume["eq"] = 0
        _count(removed, "costumes", 1)
    owned = costume.get("p")
    if isinstance(owned, list):
        kept = [
            c for c in owned if _int(c) in (None, 0, -1) or _int(c) in known.costumes
        ]
        _count(removed, "costumes", len(owned) - len(kept))
        costume["p"] = kept


def clean_island(island, known, removed):
    def keep(slot, test):
        entries = island.get(slot)
        if isinstance(entries, list):
            kept = [e for e in entries if isinstance(e, dict) and test(e)]
            _count(removed, slot, len(entries) - len(kept))
            island[slot] = kept

    keep("monsters", lambda m: known.monster(m.get("monster")))
    keep("structures", lambda s: known.structure(s.get("structure")))
    keep("eggs", lambda e: known.monster(e.get("monster")))
    keep(
        "breeding",
        lambda b: known.monster(b.get("monster_1"))
        and known.monster(b.get("monster_2"))
        and (not b.get("new_monster") or known.monster(b.get("new_monster"))),
    )
    for monster in island.get("monsters") or []:
        _clean_costume(monster, known, removed)
        for key in ("box_requirements", "boxed_eggs"):
            if key in monster:
                monster[key], number = _known_list(monster[key], known)
                _count(removed, "boxed monsters", number)
    drop_dangling(island, removed)


def clean_player(player, known):
    removed = {}
    islands = player.get("islands")
    if not isinstance(islands, list):
        return removed
    kept = [
        i
        for i in islands
        if isinstance(i, dict) and known.island(i.get("island", i.get("type")))
    ]
    if not kept:
        return removed
    _count(removed, "islands", len(islands) - len(kept))
    player["islands"] = kept
    for island in kept:
        clean_island(island, known, removed)
    ids = [_int(i.get("user_island_id")) for i in kept]
    if "active_island" in player and _int(player.get("active_island")) not in ids:
        player["active_island"] = kept[0].get("user_island_id")
        _count(removed, "active island", 1)
    return removed


_visit_known = None


def clean_visit(island):
    global _visit_known
    if _visit_known is None:
        known = Known()
        if not known.loaded():
            drop_dangling(island)
            return
        _visit_known = known
    clean_island(island, _visit_known, {})


def _find_player(root):
    if isinstance(root, dict):
        if isinstance(root.get("islands"), list):
            return root
        for value in root.values():
            found = _find_player(value)
            if found is not None:
                return found
    return None


def repair_file(save_path, db_dir, base_dir, mode="auto"):
    try:
        import msm_store

        if msm_store.db_dir is None:
            msm_store.db_dir = Path(db_dir)
            msm_store.apply_mod_db_files(Path(base_dir))
        known = Known()
        if not known.loaded():
            raise ValueError(
                "the game data is not installed yet; start the server once first"
            )
        path = Path(save_path)
        with msm_store._lock_for_path(path):
            result = _repair_locked(path, known, mode)
    except Exception as error:
        result = {"ok": False, "error": str(error)}
    return json.dumps(result)


def _repair_locked(path, known, mode):
    original = path.read_bytes()
    root = json.loads(original.decode("utf-8-sig"))
    player = _find_player(root)
    if player is None:
        raise ValueError("this file is not a save")
    removed = {}
    for island in player["islands"]:
        if isinstance(island, dict):
            drop_dangling(island, removed)
    ask = {}
    if mode == "all":
        for kind, number in clean_player(player, known).items():
            _count(removed, kind, number)
    else:
        ask = clean_player(copy.deepcopy(player), known)
    result = {"ok": True, "removed": removed, "ask": ask, "backup": ""}
    if removed and mode != "check":
        backup = path.with_name("%s.before-repair-%d" % (path.name, int(time.time())))
        backup.write_bytes(original)
        temporary = path.with_name(path.name + ".repairing")
        temporary.write_text(
            json.dumps(root, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temporary, path)
        result["backup"] = backup.name
    return result


if __name__ == "__main__":

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    print(repair_file(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[1]))
