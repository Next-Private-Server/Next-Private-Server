import hashlib
import hmac
import http.client
import io
import urllib.parse
import json
import logging
import os
import ssl
import threading
import time
import urllib.error
import urllib.request

logger = logging.getLogger("msm.nps_online")

_SERVER_URL = ""
_ACCOUNT_ID = 0
_SESSION_TOKEN = ""
_DEVICE_ID = ""
_FRIEND_CODE = ""
_CERT_HASH = ""
_REFRESH_TOKEN = ""

_SSL_CONTEXT = None


_DESKTOP_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "nps_online.json"
)
_DESKTOP_CONFIG_MTIME = None


def set_nps_online_config(
    server_url,
    account_id,
    session_token,
    device_id,
    friend_code="",
    cert_hash="",
    refresh_token="",
):
    global _SERVER_URL, _ACCOUNT_ID, _SESSION_TOKEN, _DEVICE_ID, _FRIEND_CODE, _CERT_HASH, _REFRESH_TOKEN
    _SERVER_URL = (server_url or "").rstrip("/")
    _ACCOUNT_ID = int(account_id or 0)
    _SESSION_TOKEN = session_token or ""
    _DEVICE_ID = device_id or ""
    _FRIEND_CODE = friend_code or ""
    _CERT_HASH = cert_hash or ""
    _REFRESH_TOKEN = refresh_token or ""
    invalidate_list_cache()


def _load_desktop_config():
    global _DESKTOP_CONFIG_MTIME
    try:
        mtime = os.path.getmtime(_DESKTOP_CONFIG_PATH)
    except OSError:
        if _DESKTOP_CONFIG_MTIME is not None:
            _DESKTOP_CONFIG_MTIME = None
            set_nps_online_config("", 0, "", "")
        return
    if mtime == _DESKTOP_CONFIG_MTIME:
        return
    try:
        with open(_DESKTOP_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:

        logger.warning("nps_online: could not read %s: %s", _DESKTOP_CONFIG_PATH, e)
        return
    _DESKTOP_CONFIG_MTIME = mtime
    set_nps_online_config(
        cfg.get("server_url", ""),
        cfg.get("account_id", 0),
        cfg.get("session_token", ""),
        cfg.get("device_id", ""),
        cfg.get("friend_code", ""),
        cfg.get("cert_hash", ""),
        cfg.get("refresh_token", ""),
    )
    if is_configured():
        logger.info("nps_online: desktop online account %s loaded", _ACCOUNT_ID)


def _save_desktop_tokens():
    global _DESKTOP_CONFIG_MTIME
    if _DESKTOP_CONFIG_MTIME is None:
        return
    try:
        with open(_DESKTOP_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if int(cfg.get("account_id") or 0) != _ACCOUNT_ID:
            return
        cfg["session_token"] = _SESSION_TOKEN
        cfg["refresh_token"] = _REFRESH_TOKEN
        cfg["bridge_refreshed_at"] = int(time.time())
        tmp = _DESKTOP_CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        os.replace(tmp, _DESKTOP_CONFIG_PATH)
        _DESKTOP_CONFIG_MTIME = os.path.getmtime(_DESKTOP_CONFIG_PATH)
    except Exception as e:
        logger.warning("nps_online: could not save renewed tokens: %s", e)


def is_configured():
    _load_desktop_config()
    return bool(_SERVER_URL and _SESSION_TOKEN and _ACCOUNT_ID)


def active_account_id():
    return _ACCOUNT_ID


def active_friend_code():
    return _FRIEND_CODE


_OBF_KEY = bytes(
    (
        0x5A,
        0x91,
        0x3C,
        0xE7,
        0x22,
        0x8F,
        0x64,
        0x0D,
        0xB3,
        0x71,
        0x4E,
        0xA6,
        0x1F,
        0xC8,
        0x59,
        0x82,
    )
)
_OBF_SECRET = bytes(
    (
        0x3C,
        0xA0,
        0x0C,
        0xD0,
        0x1B,
        0xEE,
        0x06,
        0x6C,
        0x8B,
        0x42,
        0x7E,
        0x96,
        0x7E,
        0xAC,
        0x6C,
        0xB3,
        0x3F,
        0xA1,
        0x05,
        0xDF,
        0x41,
        0xBA,
        0x07,
        0x35,
        0xD0,
        0x46,
        0x77,
        0xC3,
        0x2D,
        0xF8,
        0x3F,
        0xB7,
        0x3B,
        0xA3,
        0x05,
        0xD4,
        0x1A,
        0xEE,
        0x05,
        0x3B,
        0x8A,
        0x46,
        0x2A,
        0xC3,
        0x7B,
        0xFD,
        0x6D,
        0xE4,
        0x6B,
        0xA0,
        0x5E,
        0xD5,
        0x47,
        0xBA,
        0x53,
        0x39,
        0x85,
        0x40,
        0x7B,
        0xC4,
        0x27,
        0xAC,
        0x60,
        0xB5,
    )
)


def _sign_py(method, path_with_query, body_bytes, ts):
    secret = bytes(b ^ _OBF_KEY[i % len(_OBF_KEY)] for i, b in enumerate(_OBF_SECRET))
    message = f"{method}|{path_with_query}|{_DEVICE_ID}|{ts}|{_CERT_HASH}|".encode(
        "utf-8"
    ) + (body_bytes or b"")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _sign(method, path_with_query, body_bytes, ts):
    try:
        from java import jclass
    except ImportError:
        return _sign_py(method, path_with_query, body_bytes, ts)
    native = jclass("com.nextstars.nps.NpsAuthNative")
    return str(
        native.sign(method, path_with_query, _DEVICE_ID, _CERT_HASH, ts, body_bytes)
    )


def _ssl_context():
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


def _refresh_session_py():
    global _SESSION_TOKEN, _REFRESH_TOKEN, _DESKTOP_CONFIG_MTIME

    before = _SESSION_TOKEN
    _load_desktop_config()
    if _SESSION_TOKEN and _SESSION_TOKEN != before:
        return True
    if not _REFRESH_TOKEN:
        return False
    old_token = _SESSION_TOKEN
    _SESSION_TOKEN = ""
    resp = _request(
        "POST", "/api/refresh", {"refresh_token": _REFRESH_TOKEN}, _retrying=True
    )
    token = str((resp or {}).get("session_token") or "")
    if not token:
        _SESSION_TOKEN = old_token
        return False
    _SESSION_TOKEN = token
    _REFRESH_TOKEN = str(resp.get("refresh_token") or _REFRESH_TOKEN)
    _save_desktop_tokens()
    logger.info("nps_online: session renewed")
    return True


def _refresh_session():
    global _SESSION_TOKEN
    try:
        from java import jclass
    except ImportError:
        return _refresh_session_py()
    try:
        token = str(jclass("com.nextstars.nps.NpsOnlineSession").refresh() or "")
    except Exception:
        return False
    if not token or token == _SESSION_TOKEN:
        return False
    _SESSION_TOKEN = token
    return True


_IDLE_CONNECTIONS = []
_IDLE_LOCK = threading.Lock()
_IDLE_LIMIT = 4

_IDLE_SECONDS = 15


def _urlopen(req):
    url = urllib.parse.urlsplit(req.full_url)
    if url.scheme in urllib.request.getproxies() and not urllib.request.proxy_bypass(
        url.netloc
    ):
        return urllib.request.urlopen(req, context=_ssl_context(), timeout=4)
    target = url.path + ("?" + url.query if url.query else "")
    key = (url.scheme, url.netloc)
    while True:
        conn = None
        with _IDLE_LOCK:
            fresh_since = time.monotonic() - _IDLE_SECONDS
            for entry in [e for e in _IDLE_CONNECTIONS if e[2] < fresh_since]:
                _IDLE_CONNECTIONS.remove(entry)
                entry[1].close()
            for index, (idle_key, idle, _used) in enumerate(_IDLE_CONNECTIONS):
                if idle_key == key:
                    conn = _IDLE_CONNECTIONS.pop(index)[1]
                    break
        reused = conn is not None
        if conn is None:
            if url.scheme == "https":
                conn = http.client.HTTPSConnection(
                    url.netloc, context=_ssl_context(), timeout=4
                )
            else:
                conn = http.client.HTTPConnection(url.netloc, timeout=4)
        try:
            conn.request(
                req.get_method(),
                target,
                body=req.data,
                headers=dict(req.header_items()),
            )
            resp = conn.getresponse()
            body = resp.read()
        except (ConnectionError, http.client.BadStatusLine):
            conn.close()

            if reused:
                continue
            raise
        except Exception:
            conn.close()
            raise
        if resp.will_close:
            conn.close()
        else:
            with _IDLE_LOCK:
                _IDLE_CONNECTIONS.append((key, conn, time.monotonic()))
                while len(_IDLE_CONNECTIONS) > _IDLE_LIMIT:
                    _IDLE_CONNECTIONS.pop(0)[1].close()
        if resp.status >= 300:
            raise urllib.error.HTTPError(
                req.full_url, resp.status, resp.reason, resp.headers, io.BytesIO(body)
            )
        return io.BytesIO(body)


_LAST_ERROR = threading.local()


def last_error():
    return getattr(_LAST_ERROR, "text", None)


def _request(method, path, body_obj=None, _retrying=False):
    _LAST_ERROR.text = None
    _load_desktop_config()
    if not _SERVER_URL:
        return None

    body_bytes = json.dumps(body_obj).encode("utf-8") if body_obj is not None else b""
    ts = int(time.time())
    try:
        signature = _sign(method, path, body_bytes, ts)
    except Exception:
        return None

    headers = {
        "Content-Type": "application/json",
        "X-Nps-Device": _DEVICE_ID,
        "X-Nps-Ts": str(ts),
        "X-Nps-Cert": _CERT_HASH,
        "X-Nps-Sig": signature,
    }
    if _SESSION_TOKEN:
        headers["Authorization"] = "Bearer " + _SESSION_TOKEN

    req = urllib.request.Request(
        _SERVER_URL + path,
        data=body_bytes if body_obj is not None else None,
        headers=headers,
        method=method,
    )
    try:
        with _urlopen(req) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401 and not _retrying and _refresh_session():
            return _request(method, path, body_obj, _retrying=True)
        try:
            body = e.read().decode("utf-8")
        except Exception:
            body = ""
        logger.warning(
            "nps_online %s %s -> HTTP %s: %s", method, path, e.code, body[:300]
        )
        try:
            return json.loads(body)
        except Exception:
            return None
    except Exception as e:
        logger.warning(
            "nps_online %s %s failed: %s: %s", method, path, e.__class__.__name__, e
        )
        _LAST_ERROR.text = str(getattr(e, "reason", None) or e) or e.__class__.__name__
        return None


_LIST_CACHE = {}
_LIST_CACHE_TTL = 3.0
_LIST_REFRESHING = set()
_SNAPSHOT_LOCK = threading.Lock()
_PENDING_SNAPSHOT = None
_SNAPSHOT_SENDING = False


def invalidate_list_cache():
    _LIST_CACHE.clear()


def _fetch_list(name, path, ok_code):
    result = _request("GET", path)
    if result and result.get("code") == ok_code:
        value = result.get("requests") or result.get("friends") or []
    else:
        value = _LIST_CACHE.get(name, (0, []))[1]
    _LIST_CACHE[name] = (time.time(), value)
    return value


def _refresh_list(name, path, ok_code):
    try:
        _fetch_list(name, path, ok_code)
    finally:
        _LIST_REFRESHING.discard(name)


def _cached_list(name, path, ok_code):

    hit = _LIST_CACHE.get(name)
    if hit is None:
        return _fetch_list(name, path, ok_code)
    if time.time() - hit[0] >= _LIST_CACHE_TTL and name not in _LIST_REFRESHING:
        _LIST_REFRESHING.add(name)
        threading.Thread(
            target=_refresh_list, args=(name, path, ok_code), daemon=True
        ).start()
    return hit[1]


def _send_snapshots():
    global _PENDING_SNAPSHOT, _SNAPSHOT_SENDING
    while True:
        with _SNAPSHOT_LOCK:
            body, _PENDING_SNAPSHOT = _PENDING_SNAPSHOT, None
            if body is None:
                _SNAPSHOT_SENDING = False
                return
        try:
            _request("POST", "/api/snapshot", {"snapshot": json.loads(body)})
        except Exception as e:
            logger.warning(
                "nps_online snapshot upload failed: %s", e.__class__.__name__
            )


def push_snapshot(snapshot):
    global _PENDING_SNAPSHOT, _SNAPSHOT_SENDING
    if not is_configured():
        return False
    body = json.dumps(snapshot)
    with _SNAPSHOT_LOCK:
        _PENDING_SNAPSHOT = body
        if _SNAPSHOT_SENDING:
            return True
        _SNAPSHOT_SENDING = True
    threading.Thread(target=_send_snapshots, daemon=True).start()
    return True


def list_friends():
    if not is_configured():
        return []
    return _cached_list("friends", "/api/friend/list", 73)


def fetch_friend_snapshot(account_id):
    if not is_configured():
        return None
    result = _request("GET", "/api/friend/snapshot?account_id=%d&v=2" % int(account_id))
    if not result or result.get("code") != 319:
        return None
    return result.get("snapshot")


def send_friend_request(code):
    if not is_configured() or not code:
        return 0
    invalidate_list_cache()
    result = _request("POST", "/api/friend/request", {"code": code})
    if not result:
        return 0
    return int(result.get("code") or 0)


def list_friend_requests():
    if not is_configured():
        return []
    return _cached_list("requests", "/api/friend/requests", 44)


def list_outgoing_requests():
    if not is_configured():
        return []
    return _cached_list("outgoing", "/api/friend/outgoing", 45)


def list_discoverable():
    if not is_configured():
        return []
    return _cached_list("discover", "/api/friend/discover", 61)


def check_discoverable():
    if not is_configured():
        return "login", []
    result = _request("GET", "/api/friend/discover")
    if result is None:
        return "offline", list(_LIST_CACHE.get("discover", (0, []))[1])
    if result.get("code") != 61:
        return "login", []
    value = result.get("requests") or result.get("friends") or []
    _LIST_CACHE["discover"] = (time.time(), value)
    return "ok", value


def accept_friend_request(account_id):
    if not is_configured():
        return False
    invalidate_list_cache()
    result = _request("POST", "/api/friend/accept", {"account_id": int(account_id)})
    return bool(result and result.get("code") == 388)


def remove_friend(account_id):
    if not is_configured():
        return False
    invalidate_list_cache()
    result = _request("POST", "/api/friend/remove", {"account_id": int(account_id)})
    return bool(result and result.get("code") in (202, 388))


def decline_friend_request(account_id):
    if not is_configured():
        return False
    invalidate_list_cache()
    result = _request("POST", "/api/friend/decline", {"account_id": int(account_id)})
    return bool(result and result.get("code") == 388)
