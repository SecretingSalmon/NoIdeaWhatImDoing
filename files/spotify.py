"""Spotify for Cockpit Deck: Web API with PKCE login (no client secret needed).
Setup: put your app's Client ID in spotify.json, add the redirect URI http://127.0.0.1:8765/spotify/callback
to your app in the Spotify dashboard, then open http://127.0.0.1:8765/spotify/login once on this PC.
"""
import base64, hashlib, json, os, secrets, threading, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "spotify.json")
TOK = os.path.join(HERE, "spotify_token.json")
REDIRECT = "http://127.0.0.1:8765/spotify/callback"
SCOPES = "user-read-playback-state user-modify-playback-state user-read-currently-playing"
ACCOUNTS = "https://accounts.spotify.com"
API = "https://api.spotify.com/v1"
_pending, _cache, _lock = {}, {"t": 0, "v": None}, threading.Lock()

def _client_id():
    try:
        with open(CFG, encoding="utf-8") as f:
            cid = str(json.load(f).get("client_id", "")).strip()
    except Exception:
        return None
    return None if (not cid or cid.startswith("PASTE")) else cid

def _form(url, data):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.load(r)

def login_url():
    cid = _client_id()
    if not cid:
        return None
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(12)
    _pending[state] = verifier
    return ACCOUNTS + "/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": cid, "scope": SCOPES, "redirect_uri": REDIRECT,
        "code_challenge_method": "S256", "code_challenge": challenge, "state": state})

def _load():
    try:
        with open(TOK, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def _save(t):
    old = _load()
    with open(TOK, "w", encoding="utf-8") as f:
        json.dump({"access_token": t["access_token"], "expires_at": time.time() + t.get("expires_in", 3600) - 30,
                   "refresh_token": t.get("refresh_token") or old.get("refresh_token")}, f)

def callback(query):
    q = urllib.parse.parse_qs(query)
    verifier = _pending.pop(q.get("state", [""])[0], None)
    code = q.get("code", [""])[0]
    if not code or not verifier:
        return False, "Login failed or expired (%s). Open /spotify/login again." % q.get("error", ["no code"])[0]
    try:
        _save(_form(ACCOUNTS + "/api/token", {"grant_type": "authorization_code", "code": code,
              "redirect_uri": REDIRECT, "client_id": _client_id(), "code_verifier": verifier}))
        with _lock:
            _cache["t"] = 0
        return True, "Connected to Spotify."
    except urllib.error.HTTPError as e:
        return False, "Token request failed: " + e.read().decode("utf-8", "replace")[:200]
    except Exception as e:
        return False, "Token request failed: %s" % e

def _token():
    t = _load()
    if not t.get("refresh_token"):
        return None
    if time.time() < t.get("expires_at", 0):
        return t["access_token"]
    try:
        n = _form(ACCOUNTS + "/api/token", {"grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                                            "client_id": _client_id()})
        _save(n)
        return n["access_token"]
    except Exception:
        return None

def _api(method, path, query=None):
    tok = _token()
    if not tok:
        return 0, "Not connected. On your PC open http://127.0.0.1:8765/spotify/login"
    url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(url, method=method, data=b"" if method in ("PUT", "POST") else None,
                                 headers={"Authorization": "Bearer " + tok})
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            body = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(body) if body.strip() else None)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(body)["error"]["message"]
        except Exception:
            return e.code, body[:120]
    except Exception as e:
        return -1, str(e)

def _explain(code, d):
    return {0: str(d), 401: "Spotify login expired: open /spotify/login again",
            403: "Spotify refused (403): the app owner needs Premium, and your account must be added under User Management",
            404: "No active Spotify device: start playing in the Spotify app", 429: "Spotify rate limit: slow down"
            }.get(code, "Spotify error %s: %s" % (code, d))

def now():
    with _lock:
        if _cache["v"] is not None and time.time() - _cache["t"] < 1.2:
            return _cache["v"]
    code, d = _api("GET", "/me/player")
    if code in (200, 204) and not d:
        v = {"ok": True, "msg": "Nothing playing. Start Spotify on your PC.", "t": None}
    elif code == 200:
        it = d.get("item") or {}
        alb = it.get("album") or {}
        imgs = alb.get("images") or []
        dev = d.get("device") or {}
        v = {"ok": True, "msg": "", "t": {
            "title": it.get("name", ""), "artist": ", ".join(a.get("name", "") for a in it.get("artists", [])),
            "album": alb.get("name", ""), "art": (imgs[1] if len(imgs) > 1 else imgs[0])["url"] if imgs else "",
            "dur": it.get("duration_ms", 0), "pos": d.get("progress_ms") or 0, "playing": bool(d.get("is_playing")),
            "shuffle": bool(d.get("shuffle_state")), "repeat": d.get("repeat_state", "off"),
            "vol": dev.get("volume_percent"), "device": dev.get("name", "")}}
    else:
        v = {"ok": False, "msg": _explain(code, d), "t": None}
    with _lock:
        _cache.update(t=time.time(), v=v)
    return v

_OPS = {"play": ("PUT", "/me/player/play"), "pause": ("PUT", "/me/player/pause"),
        "next": ("POST", "/me/player/next"), "prev": ("POST", "/me/player/previous")}

def control(op, val=None):
    q = None
    if op in _OPS:
        m, p = _OPS[op]
    elif op == "seek":
        m, p, q = "PUT", "/me/player/seek", {"position_ms": max(0, int(val))}
    elif op == "volume":
        m, p, q = "PUT", "/me/player/volume", {"volume_percent": max(0, min(100, int(val)))}
    elif op == "shuffle":
        m, p, q = "PUT", "/me/player/shuffle", {"state": "true" if val else "false"}
    elif op == "repeat":
        m, p, q = "PUT", "/me/player/repeat", {"state": val if val in ("off", "context", "track") else "off"}
    else:
        return False, "Unknown Spotify command"
    code, d = _api(m, p, q)
    with _lock:
        _cache["t"] = 0
    return (True, "") if code in (200, 202, 204) else (False, _explain(code, d))
