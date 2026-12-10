import copy
import logging
import time

import msm_friends
import msm_repair
from msm_protocol import SFSLong

logger = logging.getLogger("msm.island_social")


_PUBLIC_ID_SLOT = 500
_TOP10_LIFETIME_MS = 60 * 1000


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_FAILED_TEXT = {
    "en": "Something went wrong: {error}",
    "de": "Etwas ist schiefgelaufen: {error}",
    "es": "Algo salió mal: {error}",
    "fr": "Une erreur s'est produite : {error}",
    "pt": "Algo deu errado: {error}",
    "ru": "Что-то пошло не так: {error}",
}


def _call(method, path, ok_code, body=None):
    try:
        import nps_online

        if not nps_online.is_configured():
            return None, "not signed in to nextps.lol"
        result = nps_online._request(method, path, body)
        if result and result.get("code") == ok_code:
            return result, None
        error = (
            (result or {}).get("error")
            or nps_online.last_error()
            or "no answer from nextps.lol"
        )
    except Exception as e:
        error = "%s: %s" % (e.__class__.__name__, e)
    logger.warning("island request %s failed: %s", path.split("?")[0], error)
    return None, str(error)[:160]


def _failed(username, command, reply, error):
    import msm_handlers

    try:
        lang = msm_handlers.get_client_lang(username)
    except Exception:
        lang = "en"
    message = _FAILED_TEXT.get(lang, _FAILED_TEXT["en"]).format(error=error)
    return [
        (command, reply),
        ("gs_display_generic_message", {"force_logout": False, "msg": message}),
    ]


def _public_island_id(account_id, island_type):
    return 1000000000 + (account_id % 10000) * 100000 + _PUBLIC_ID_SLOT + island_type


def _island_type_from_id(island_id):
    island_type = island_id % 100000 - _PUBLIC_ID_SLOT
    return island_type if 0 < island_type < 500 else 0


def _account_id(wire_user_id):
    if not msm_friends.is_real_friend_wire_id(wire_user_id):
        return 0
    return wire_user_id - msm_friends.REAL_FRIEND_ID_OFFSET


def _visit_object(owner, snapshot, only_type=None):
    account_id = _int(owner.get("account_id"))
    wire_user_id = account_id + msm_friends.REAL_FRIEND_ID_OFFSET
    islands = []
    for island in snapshot.get("islands") or []:
        if island is None or not msm_friends._known_island_type(island.get("island")):
            continue
        if only_type is not None and island.get("island") != only_type:
            continue
        island = copy.deepcopy(island)
        msm_friends._apply_island_backfills(island)
        islands.append(
            msm_friends._coerce_snapshot_island(
                msm_friends._sanitize_friend_island(island)
            )
        )
    if not account_id or not islands:
        return None
    msm_friends._remap_snapshot_ids(islands, account_id, wire_user_id)
    for island in islands:
        island_id = _public_island_id(account_id, _int(island.get("island")))
        island["user_island_id"] = island_id
        for slot in ("monsters", "structures") + msm_repair.BUILDING_LISTS:
            for entry in island.get(slot) or []:
                entry["island"] = island_id
    return {
        "user_id": wire_user_id,
        "bbb_id": wire_user_id,
        "user": wire_user_id,
        "display_name": owner.get("display_name") or "",
        "level": _int(owner.get("level"), 1),
        "islands": islands,
        "tracks": snapshot.get("tracks") or [],
        "songs": snapshot.get("songs") or [],
        "active_island": islands[0]["user_island_id"],
        "owned_island_themes": snapshot.get("owned_island_themes") or [],
        "active_island_themes": snapshot.get("active_island_themes") or [],
        "keys": 0,
        "starpower": 0,
        "friend_gift": 0,
        "total_starpower_collected": 0,
    }


_TRIBE_ID_BASE = 800000000
_TRIBAL_ID_BASE = 700000000
_TRIBE_LIST_SECONDS = 5 * 60
_top_tribes_cache = [0.0, []]
_NO_JOINING = {
    "en": "Joining tribes is not available yet.",
    "de": "Stämmen beizutreten ist noch nicht möglich.",
    "es": "Todavía no se puede entrar en tribus.",
    "fr": "Il n'est pas encore possible de rejoindre une tribu.",
    "pt": "Ainda não é possível entrar em tribos.",
    "ru": "Вступать в племена пока нельзя.",
}


def _tribe_rows(result):
    rows = []
    for tribe in (result or {}).get("tribes") or []:
        account_id = _int(tribe.get("account_id"))
        wire_user_id = account_id + msm_friends.REAL_FRIEND_ID_OFFSET
        rows.append(
            {
                "user_island_id": SFSLong(_TRIBE_ID_BASE + account_id),
                "chief": SFSLong(wire_user_id),
                "user_monster_id": SFSLong(wire_user_id),
                "name": str(tribe.get("name") or ""),
                "rank": SFSLong(0),
                "members": SFSLong(_int(tribe.get("members"))),
                "monster": SFSLong(_int(tribe.get("monster")) or 1),
            }
        )
    return rows


def top_tribes():
    if time.time() - _top_tribes_cache[0] > _TRIBE_LIST_SECONDS:
        result, _error = _call("GET", "/api/tribe/top", 325)
        if result:
            _top_tribes_cache[0] = time.time()
            _top_tribes_cache[1] = _tribe_rows(result)
    return list(_top_tribes_cache[1])


def random_tribes(username, params):
    result, error = _call("GET", "/api/tribe/random", 326)
    reply = {"success": True, "random_tribes": _tribe_rows(result)}
    return _failed(username, "gs_get_random_tribes", reply, error) if error else reply


def tribal_island(username, params):
    tribe_id = _int(params.get("tribe"))
    account_id = tribe_id - _TRIBE_ID_BASE
    result, error = (
        _call("GET", "/api/tribe/visit?account_id=%d" % account_id, 327)
        if 0 < account_id < 99000000
        else (None, "unknown tribe")
    )
    friend_object = result and _visit_object(
        result.get("owner") or {},
        result.get("snapshot") or {},
        msm_friends.TRIBAL_ISLAND_TYPE,
    )
    if not friend_object:
        return _failed(
            username,
            "gs_get_tribal_island_data",
            {"success": False},
            error or "that tribe could not be loaded",
        )
    island = friend_object["islands"][0]
    island["user_island_id"] = tribe_id

    tribal_id = _TRIBAL_ID_BASE + account_id
    island["tribal_id"] = SFSLong(tribal_id)
    for slot in ("monsters", "structures") + msm_repair.BUILDING_LISTS:
        for entry in island.get(slot) or []:
            entry["island"] = tribal_id if slot == "monsters" else tribe_id
    friend_object["islands"] = [island]
    friend_object["active_island"] = tribe_id
    friend_object.setdefault("clubboxes", [])
    import msm_handlers

    return {
        "success": True,
        "tribe_name": str(result.get("name") or ""),
        "tribal_island_id": SFSLong(tribe_id),
        "friend_object": msm_handlers._visit_reply(friend_object)["friend_object"],
    }


def join_tribe_request(username, params):
    import msm_handlers

    try:
        lang = msm_handlers.get_client_lang(username)
    except Exception:
        lang = "en"
    return [
        ("gs_send_tribe_request", {"success": False}),
        (
            "gs_display_generic_message",
            {"force_logout": False, "msg": _NO_JOINING.get(lang, _NO_JOINING["en"])},
        ),
    ]


def random_visit(username, params):
    kind = msm_friends.random_island_kind(params)
    result, error = _call("GET", "/api/island/random?type=%d" % kind, 320)
    if result:
        friend_object = _visit_object(
            result.get("owner") or {}, result.get("snapshot") or {}
        )
        island = (
            msm_friends.pick_visit_island(friend_object["islands"], kind)
            if friend_object
            else None
        )
        if island:
            rated = _int(island.get("island")) in set(result.get("rated") or [])
            return msm_friends.random_visit_reply(friend_object, island, rated)
        error = "that player's island could not be loaded"

    import msm_handlers

    _root, player_object = msm_handlers.load_player(username)
    reply = msm_friends.random_visit_data(player_object, kind)
    if reply.get("success"):
        return reply
    return _failed(username, "gs_get_random_visit_data", reply, error)


def top10(username, params):
    composer = bool(params.get("composer"))
    result, error = _call("GET", "/api/island/top?composer=%d" % composer, 322)
    islands = []
    for row in (result or {}).get("islands") or []:
        account_id = _int(row.get("account_id"))
        island_type = _int(row.get("island_type"))
        rank = _int(row.get("rank"), len(islands) + 1)
        islands.append(
            {
                "user_island_id": SFSLong(_public_island_id(account_id, island_type)),
                "user_name": row.get("display_name") or "",
                "rank": rank,
                "previous_rank": rank,
                "likes": _int(row.get("likes")),
                "dislikes": _int(row.get("dislikes")),
                "island_type_id": island_type,
                "user": SFSLong(account_id + msm_friends.REAL_FRIEND_ID_OFFSET),
            }
        )
    reply = {
        "success": True,
        "composer": composer,
        "islands": islands,
        "expiry": SFSLong(int(time.time() * 1000) + _TOP10_LIFETIME_MS),
    }
    return (
        _failed(username, "gs_get_top10_island_data", reply, error) if error else reply
    )


def ranked_island(username, params):
    composer = bool(params.get("composer"))
    rank = max(_int(params.get("weekly_rank"), 1), 1)
    result, error = _call(
        "GET", "/api/island/ranked?rank=%d&composer=%d" % (rank, composer), 323
    )
    if not result:
        return _failed(username, "gs_get_ranked_island_data", {"success": False}, error)
    island_type = _int(result.get("island_type"))
    friend_object = _visit_object(
        result.get("owner") or {}, result.get("snapshot") or {}, island_type
    )
    if not friend_object:
        return _failed(
            username,
            "gs_get_ranked_island_data",
            {"success": False},
            "that player's island could not be loaded",
        )
    rated = set(result.get("rated") or [])
    import msm_handlers

    reply = msm_handlers._visit_reply(friend_object)
    reply.pop("ratings", None)
    reply.update(
        {
            "weekly_rank": _int(result.get("rank"), rank),
            "num_ranked_islands": _int(result.get("total"), 1),
            "ranked_island_id": SFSLong(friend_object["islands"][0]["user_island_id"]),
            "island_rated": island_type in rated,
        }
    )
    return reply


def rate_island(username, params):
    account_id = _account_id(_int(params.get("friend_id")))
    if not account_id:
        return {"success": True}
    island_type = _int(params.get("island_type")) or _island_type_from_id(
        _int(params.get("friend_island_id"))
    )
    result, error = _call(
        "POST",
        "/api/island/rate",
        321,
        {
            "account_id": account_id,
            "island_type": island_type,
            "liked": bool(params.get("liked")),
        },
    )
    return (
        {"success": True}
        if result
        else _failed(username, "gs_rate_island", {"success": False}, error)
    )


def report_user(username, params):
    account_id = _account_id(_int(params.get("reported_id")))
    if not account_id:
        return {"success": True}
    result, error = _call(
        "POST",
        "/api/user/report",
        324,
        {
            "account_id": account_id,
            "island_type": _island_type_from_id(_int(params.get("reported_island_id"))),
            "reason": str(params.get("reason", ""))[:500],
        },
    )
    return (
        {"success": True}
        if result
        else _failed(username, "gs_report_user", {"success": False}, error)
    )
