"""Cockpit Deck helper (Windows, Python 3.8+, no extra packages).
Serves a touch button page on your LAN and presses keys on this PC when a button is tapped.
Edit config.json to change pages, buttons and keys. Refresh the tablet page to apply.
"""
import ctypes, json, os, socket, ssl, subprocess, threading, time, urllib.parse, urllib.request
from ctypes import wintypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

try:
    import spotify
except Exception as _e:
    print("Spotify module not loaded:", _e)
    spotify = None

try:
    import telemetry
except Exception as _e:
    print("Telemetry module not loaded:", _e)
    telemetry = None

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
PORT = 8765

# ---- key sending: hardware scan codes, which games read more reliably than virtual keys ----
user32 = ctypes.WinDLL("user32", use_last_error=True)

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", wintypes.WPARAM)]

class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", wintypes.WPARAM)]

class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]

SC = {}
for i, c in enumerate("qwertyuiop"): SC[c] = 0x10 + i
for i, c in enumerate("asdfghjkl"): SC[c] = 0x1E + i
for i, c in enumerate("zxcvbnm"): SC[c] = 0x2C + i
for i, c in enumerate("1234567890"): SC[c] = 0x02 + i
for i in range(10): SC["f%d" % (i + 1)] = 0x3B + i
SC.update({"f11": 0x57, "f12": 0x58, "esc": 0x01, "tab": 0x0F, "space": 0x39, "enter": 0x1C,
           "backspace": 0x0E, "shift": 0x2A, "lshift": 0x2A, "rshift": 0x36, "ctrl": 0x1D, "alt": 0x38, "lalt": 0x38, "-": 0x0C, "=": 0x0D,
           "[": 0x1A, "]": 0x1B, ";": 0x27, "'": 0x28, ",": 0x33, ".": 0x34, "/": 0x35,
           "\\": 0x2B, "`": 0x29})
EXT = {"up": 0x48, "down": 0x50, "left": 0x4B, "right": 0x4D, "home": 0x47, "end": 0x4F,
       "pageup": 0x49, "pagedown": 0x51, "insert": 0x52, "delete": 0x53, "ralt": 0x38, "rctrl": 0x1D}

def _send(name, up):
    ext = name in EXT
    flags = 0x8 | (0x1 if ext else 0) | (0x2 if up else 0)
    inp = INPUT(type=1, ki=KEYBDINPUT(0, EXT[name] if ext else SC[name], flags, 0, 0))
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

MB = {"mouse1": (0x2, 0x4), "mouse2": (0x8, 0x10), "mouse3": (0x20, 0x40)}

_err = {"m": ""}

def _fail(msg):
    print(msg)
    _err["m"] = msg

# ---- SteelSeries Sonar (classic mode) via GG's local interface (unofficial; may change with GG updates) ----
SONAR_CH = {"master": "master", "game": "game", "chat": "chatRender", "media": "media",
            "aux": "aux", "mic": "chatCapture"}
_sonar = {"web": None}
_vol, _mute = {}, {}

def _sonar_base():
    if _sonar["web"]:
        return _sonar["web"]
    for path in (r"C:\ProgramData\SteelSeries\SteelSeries Engine 3\coreProps.json",
                 r"C:\ProgramData\SteelSeries\GG\coreProps.json"):
        try:
            with open(path, encoding="utf-8") as f:
                addr = json.load(f)["ggEncryptedAddress"]
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with urllib.request.urlopen("https://%s/subApps" % addr, context=ctx, timeout=3) as r:
                web = json.load(r)["subApps"]["sonar"]["metadata"]["webServerAddress"]
            _sonar["web"] = web.rstrip("/")
            return _sonar["web"]
        except Exception:
            continue
    raise RuntimeError("Can't find SteelSeries GG/Sonar (is GG running with Sonar enabled?)")

def _sonar_call(method, path):
    req = urllib.request.Request(_sonar_base() + path, method=method, data=b"" if method == "PUT" else None)
    with urllib.request.urlopen(req, timeout=3) as r:
        body = r.read().decode("utf-8", "replace")
    return json.loads(body) if body.strip() else None

def _pick(data, ch):
    names = {ch.lower(), ch.lower() + "s"}
    def walk(x, path):
        if isinstance(x, dict):
            low = [q.lower() for q in path]
            if isinstance(x.get("volume"), (int, float)) and names & set(low) and "stream" not in low:
                return x
            for k, v in x.items():
                r = walk(v, path + [k])
                if r is not None:
                    return r
    return walk(data, [])

def sonar(action):
    try:
        _, chan, op = action.split(":")
        ch = SONAR_CH[chan]
        data = _sonar_call("GET", "/volumeSettings/classic")
        d = _pick(data, ch)
        if d is None:
            print("Couldn't read Sonar levels; reply was:", json.dumps(data)[:600])
        if op == "mute":
            cur = d.get("muted", d.get("isMuted")) if d else None
            if cur is None:
                cur = _mute.get(ch, False)
            _mute[ch] = not cur
            _sonar_call("PUT", "/volumeSettings/classic/%s/Mute/%s" % (ch, str(not cur).lower()))
        else:
            cur = d["volume"] if d else _vol.get(ch, 0.5)
            new = round(min(1.0, max(0.0, cur + (0.05 if op == "up" else -0.05))), 2)
            _vol[ch] = new
            _sonar_call("PUT", "/volumeSettings/classic/%s/Volume/%s" % (ch, new))
    except Exception as e:
        _sonar["web"] = None
        _fail("Sonar: %s" % e)

def sonar_levels(chans):
    try:
        data = _sonar_call("GET", "/volumeSettings/classic")
        out = []
        for c in chans:
            d = _pick(data, SONAR_CH[c]) if c in SONAR_CH else None
            if d is None:
                out.append("%s ?" % c.title())
                continue
            m = d.get("muted", d.get("isMuted"))
            out.append("%s %d%%%s" % (c.title(), round(d["volume"] * 100), " (muted)" if m else ""))
        return "   ".join(out)
    except Exception:
        _sonar["web"] = None
        return "Sonar not found"

# ---- Spotify-only volume (needs: pip install pycaw) ----
def spotify(action):
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities
    except ImportError:
        _fail("Spotify volume needs pycaw (python -m pip install pycaw)")
        return
    comtypes.CoInitialize()
    try:
        for sess in AudioUtilities.GetAllSessions():
            if sess.Process and sess.Process.name().lower() == "spotify.exe":
                v = sess.SimpleAudioVolume
                if action == "spotmute":
                    v.SetMute(0 if v.GetMute() else 1, None)
                else:
                    step = 0.05 if action == "spotvolup" else -0.05
                    v.SetMasterVolume(min(1.0, max(0.0, v.GetMasterVolume() + step)), None)
                return
        _fail("Spotify audio session not found")
    except Exception as e:
        _fail("Spotify volume failed: %s" % e)
    finally:
        comtypes.CoUninitialize()

MEDIA = {"playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
         "volup": 0xAF, "voldown": 0xAE, "mute": 0xAD}

def _do(n, up):
    if n.startswith("sonar:"):
        if not up: sonar(n)
        return
    if n in ("spotvolup", "spotvoldown", "spotmute"):
        if not up: spotify(n)
        return
    if n in MEDIA:
        k = INPUT(type=1, ki=KEYBDINPUT(MEDIA[n], 0, 2 if up else 0, 0, 0))
        user32.SendInput(1, ctypes.byref(k), ctypes.sizeof(INPUT))
        return
    if n in MB:
        inp = INPUT(type=0, mi=MOUSEINPUT(0, 0, 0, MB[n][1 if up else 0], 0, 0))
    elif n in ("wheelup", "wheeldown"):
        if up: return
        inp = INPUT(type=0, mi=MOUSEINPUT(0, 0, (120 if n == "wheelup" else -120) & 0xFFFFFFFF, 0x800, 0, 0))
    else:
        return _send(n, up)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

def press(combo, hold=0.05):
    names = [k.strip().lower() for k in combo.split("+")]
    for n in names:
        _do(n, False); time.sleep(0.02)
    time.sleep(hold)
    for n in reversed(names):
        _do(n, True); time.sleep(0.02)

_np = {"t": 0, "v": ""}

def now_playing():
    if time.time() - _np["t"] < 2:
        return _np["v"]
    title = ""
    try:
        cmd = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
               "(Get-Process spotify -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowTitle} "
               "| Select-Object -First 1).MainWindowTitle")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=4, creationflags=0x08000000)
        title = out.stdout.strip()
    except Exception:
        pass
    if title.lower().startswith("spotify"):
        title = ""
    _np["t"], _np["v"] = time.time(), title
    return title

# ---- web page ----
PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="theme-color" content="#0d1218"><meta name="mobile-web-app-capable" content="yes"><link rel="manifest" href="/manifest.json">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>Cockpit Deck</title>
<style>
:root{--bg:#0e1319;--panel:#171e27;--line:#2a3441;--text:#dfe6ee;--dim:#7f8c9b;--acc:#f2a33a;--lit:#243040;--cols:4}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent;user-select:none}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font:600 20px "Roboto Condensed","Arial Narrow",Roboto,sans-serif}
#app{display:flex;height:100%}
nav{width:150px;display:flex;flex-direction:column;border-right:1px solid var(--line);background:var(--panel)}
nav button{flex:1;border:0;border-left:6px solid transparent;background:none;color:var(--dim);font:inherit;font-size:22px;text-align:left;padding:0 14px}
nav button.on{color:var(--text);border-left-color:var(--acc);background:var(--bg)}
section{flex:1;display:flex;flex-direction:column;min-width:0}
#np{display:none;padding:10px 18px 0;font-size:26px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--acc)}
main{flex:1;display:grid;gap:10px;padding:10px;grid-template-columns:repeat(var(--cols),1fr);grid-auto-rows:1fr;touch-action:pan-y}
main button{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;touch-action:pan-y;border:2px solid var(--line);border-bottom:6px solid var(--acc);border-radius:6px;background:var(--panel);color:var(--text);font:inherit;padding:8px;overflow:hidden}
main button.lit{background-color:var(--lit);border-color:var(--acc)}
main button.lit::after{content:"ON";position:absolute;top:6px;right:8px;font-size:13px;color:var(--acc)}
.ic{width:min(44px,6vw);height:min(44px,6vw);fill:none;stroke:var(--acc);stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round;flex:none}
body main button:active{background:var(--acc);color:var(--bg)}
body main button:active .ic{stroke:var(--bg)}
#tm{position:fixed;left:14px;bottom:6px;font-size:12px;color:var(--dim)}
#hud{display:flex;align-items:center;gap:16px;height:46px;padding:0 12px 0 16px;border-bottom:1px solid var(--line);background:linear-gradient(90deg,var(--panel),transparent);font-size:15px;letter-spacing:2px;text-transform:uppercase;white-space:nowrap;overflow:hidden}
#pt{color:var(--acc);font-size:20px;letter-spacing:3px}
#hs{flex:1;color:var(--dim);overflow:hidden;text-overflow:ellipsis}
#fs{width:40px;height:32px;border:1px solid var(--line);background:none;color:var(--acc);font-size:18px;border-radius:2px}
nav button{text-transform:uppercase;letter-spacing:2px;font-size:18px}
nav .brand{padding:14px;color:var(--acc);font-size:14px;letter-spacing:5px;line-height:1.5;border-bottom:1px solid var(--line)}
main{background-image:linear-gradient(rgba(255,255,255,.03) 1px,transparent 1px),linear-gradient(90deg,rgba(255,255,255,.03) 1px,transparent 1px);background-size:32px 32px}
main button{border:1px solid var(--line);border-radius:2px;letter-spacing:1px;text-transform:uppercase;font-size:17px;background:linear-gradient(var(--acc),var(--acc)) left top/16px 2px no-repeat,linear-gradient(var(--acc),var(--acc)) left top/2px 16px no-repeat,linear-gradient(var(--acc),var(--acc)) right bottom/16px 2px no-repeat,linear-gradient(var(--acc),var(--acc)) right bottom/2px 16px no-repeat,var(--panel)}
#mu{display:flex;gap:26px;height:100%;padding:22px;align-items:center}
#mu .art{flex:none;width:min(52vh,430px);height:min(52vh,430px);border:1px solid var(--line);background:var(--panel) center/cover no-repeat}
#mu .mi{flex:1;min-width:0}
#mt{font-size:34px;font-weight:800;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#mr{font-size:24px;color:var(--acc);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-height:30px}
#mb{font-size:17px;color:var(--dim);margin-bottom:18px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-height:22px}
#mp{height:20px;background:var(--line);margin:8px 0 4px}
#mpi{display:block;height:100%;width:0;background:var(--acc)}
#mu .tm{display:flex;justify-content:space-between;font-size:15px;color:var(--dim);margin-bottom:14px}
#mu .ct{display:flex;gap:12px;margin-bottom:18px}
#mu .ct button{flex:1;height:72px;border:1px solid var(--line);background:var(--panel);color:var(--acc);border-radius:3px;display:flex;align-items:center;justify-content:center;padding:0}
#mu .ct button.big{flex:1.6;border-color:var(--acc)}
#mu .ct button.lit{border-color:var(--acc);background:var(--lit)}
#mu .ct button.lit::after{content:none}
#mu .ct .ic{width:34px;height:34px}
#mu .vol{display:flex;align-items:center;gap:14px;color:var(--dim);font-size:16px;letter-spacing:2px}
#mu input[type=range]{flex:1;height:44px;accent-color:var(--acc)}
#st{position:fixed;right:14px;bottom:4px;font-size:14px;color:var(--dim)}
.t-ice{--bg:#0d1218;--panel:#141c26;--line:#2b3b4c;--text:#eef6ff;--dim:#8aa0b6;--acc:#dff1ff;--lit:#1f3246}
.t-ice main button{border-radius:3px}
.t-combat{--bg:#110808;--panel:#1d0f0f;--line:#3d1a1a;--text:#ffe9e6;--dim:#a27a76;--acc:#ff3b3b;--lit:#3b1414}
.t-combat main button{text-transform:uppercase;letter-spacing:1px;border-radius:2px}
.t-media{--bg:#09100c;--panel:#111b15;--line:#1f3a2a;--text:#e9fff0;--dim:#6f9a80;--acc:#3ec46d;--lit:#14301f}
.t-media main button{border-radius:6px}
.t-audio{--bg:#120d09;--panel:#1c140e;--line:#3a2a1c;--text:#fff1e6;--dim:#a8896e;--acc:#ff8a3d;--lit:#33200f}
.t-audio main button{border-radius:3px}
.t-mining{--bg:#0a0a0a;--panel:#161616;--line:#333;--text:#fff6d6;--dim:#a39a74;--acc:#ffc400;--lit:#2b2500}
.t-mining main button{padding-top:18px;text-transform:uppercase;font-weight:800;border-radius:2px;border-bottom-width:2px}
.t-mining main button::before{content:"";position:absolute;left:0;right:0;top:0;height:9px;background:repeating-linear-gradient(-45deg,#ffc400 0 9px,#111 9px 18px)}
.t-mining nav{border-right:8px solid;border-image:repeating-linear-gradient(-45deg,#ffc400 0 9px,#111 9px 18px) 8}
.t-haul{--bg:#0b1114;--panel:#121b20;--line:#26363f;--text:#e7f3f7;--dim:#7f9aa6;--acc:#3dd6c6;--lit:#10302d}
.t-haul main button{border-radius:3px}
.t-nav{--bg:#080d16;--panel:#0f1727;--line:#22304d;--text:#e6efff;--dim:#7d8fb3;--acc:#59a8ff;--lit:#12315a}
.t-salvage{--bg:#12081f;--panel:#22103a;--line:#19f0d0;--text:#fdeeff;--dim:#b894d6;--acc:#ff2fd6;--lit:#4a1250;background:linear-gradient(135deg,#12081f,#08202b)}
.t-salvage main button{border:2px dashed #19f0d0;border-bottom:6px solid var(--acc);border-radius:22px 4px 22px 4px;font-style:italic;background:linear-gradient(160deg,#2c1250,#12253a)}
.t-salvage .ic{stroke:#19f0d0}
</style></head><body><div id="app"><nav id="nav"></nav><section><header id="hud"><b id="pt"></b><span id="hs"></span><button id="fs">&#x26F6;</button></header><div id="np"></div><main id="grid"></main></section></div><div id="st"></div><div id="tm"></div>
<script>
const IC={"play":"<path d='M7 4l13 8-13 8z'/>","pause":"<path d='M7 4v16M17 4v16'/>","shuffle":"<path d='M3 7h4l10 10h4M3 17h4l3-3M14 10l3-3h4M18 4l3 3-3 3M18 14l3 3-3 3'/>","repeat":"<path d='M4 11V9a3 3 0 0 1 3-3h13M16 3l4 3-4 3M20 13v2a3 3 0 0 1-3 3H4M8 21l-4-3 4-3'/>","door":"<rect x='6' y='3' width='12' height='18' rx='1'/><path d='M14 12h.01M18 21H6'/>","lock":"<rect x='5' y='11' width='14' height='9' rx='2'/><path d='M8 11V8a4 4 0 0 1 8 0v3'/>","cargo":"<path d='M3 8l9-5 9 5v8l-9 5-9-5zM3 8l9 5 9-5M12 13v8'/>","tractor":"<path d='M12 3v10M7 8l5 5 5-5M5 20h14M8 17h8'/>","dock":"<path d='M4 18h16M8 18V9l4-5 4 5v9'/>","landing": "<path d='M12 2v10M7 12h10'/><circle cx='8' cy='18' r='3'/><circle cx='16' cy='18' r='3'/>", "land": "<path d='M12 3v12M7 11l5 5 5-5M4 21h16'/>", "autoland": "<path d='M12 3v9M8 9l4 4 4-4'/><circle cx='12' cy='18' r='3'/>", "hail": "<circle cx='12' cy='15' r='2'/><path d='M7 15a5 5 0 0 1 10 0M4 15a8 8 0 0 1 16 0M12 17v4'/>", "lamp": "<path d='M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10c1 1 1 3 1 3h6s0-2 1-3a6 6 0 0 0-4-10z'/>", "quantum": "<circle cx='12' cy='12' r='2'/><ellipse cx='12' cy='12' rx='10' ry='4' transform='rotate(-30 12 12)'/><ellipse cx='12' cy='12' rx='10' ry='4' transform='rotate(30 12 12)'/>", "vtol": "<path d='M12 3v9M8 7l4-4 4 4M5 16h14M7 20h10'/>", "decouple": "<path d='M4 12h6M14 12h6M7 9l-3 3 3 3M17 9l3 3-3 3'/>", "ready": "<circle cx='12' cy='12' r='9'/><path d='M8 12l3 3 5-6'/>", "power": "<path d='M12 3v9M6.5 6.5a8 8 0 1 0 11 0'/>", "thruster": "<path d='M12 3c3 4 5 6 5 10a5 5 0 0 1-10 0c0-4 2-6 5-10z'/>", "night": "<path d='M20 14A8 8 0 0 1 10 4a8 8 0 1 0 10 10z'/>", "target": "<circle cx='12' cy='12' r='8'/><circle cx='12' cy='12' r='3'/><path d='M12 2v4M12 18v4M2 12h4M18 12h4'/>", "cycle": "<path d='M20 11a8 8 0 0 0-14-4M4 5v3h3M4 13a8 8 0 0 0 14 4M20 19v-3h-3'/>", "unlock": "<rect x='5' y='11' width='14' height='9' rx='2'/><path d='M8 11V8a4 4 0 0 1 7-2'/>", "decoy": "<path d='M12 3v5M12 16v5M3 12h5M16 12h5M6 6l3 3M15 15l3 3M18 6l-3 3M9 15l-3 3'/>", "noise": "<path d='M3 12h3l2-6 3 12 3-9 2 3h5'/>", "gimbal": "<ellipse cx='12' cy='12' rx='9' ry='4'/><ellipse cx='12' cy='12' rx='4' ry='9'/>", "weapon": "<path d='M5 19l4-4M9 15l8-8 3-1-1 3-8 8z'/>", "shield": "<path d='M12 3l8 3v6c0 5-4 8-8 9-4-1-8-4-8-9V6z'/>", "reset": "<path d='M4 12a8 8 0 1 0 3-6M4 4v4h4'/>", "pick": "<path d='M4 20l9-9M13 11l5-5M14 4l6 6M10 8l6 6'/>", "scan": "<circle cx='12' cy='12' r='9'/><circle cx='12' cy='12' r='4'/><path d='M12 12l6-4'/>", "ping": "<circle cx='12' cy='12' r='2'/><circle cx='12' cy='12' r='6'/><circle cx='12' cy='12' r='10'/>", "beam": "<path d='M3 12h13M16 8l5 4-5 4'/>", "module": "<rect x='5' y='5' width='14' height='14' rx='2'/><path d='M9 12h6'/>", "sliders": "<path d='M5 4v16M12 4v16M19 4v16M3 9h4M10 15h4M17 7h4'/>", "plus": "<path d='M12 5v14M5 12h14'/>", "minus": "<path d='M5 12h14'/>", "jettison": "<path d='M4 7h16v5H4zM12 12v9M8 18l4 3 4-3'/>", "wrench": "<path d='M14 6a4 4 0 0 0 5 5l-9 9-3-3 9-9a4 4 0 0 0-2-2z'/>", "left": "<path d='M15 5l-7 7 7 7'/>", "right": "<path d='M9 5l7 7-7 7'/>", "bolt": "<path d='M13 2L5 14h6l-1 8 8-12h-6z'/>", "burst": "<path d='M12 3l2 6 6 1-5 4 2 6-5-3-5 3 2-6-5-4 6-1z'/>", "focus": "<path d='M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5'/>", "axis": "<path d='M12 3v18M3 12h18M9 6l3-3 3 3M18 9l3 3-3 3'/>", "prev": "<path d='M19 5l-10 7 10 7zM5 5v14'/>", "playpause": "<path d='M4 5l8 7-8 7zM15 5v14M20 5v14'/>", "next": "<path d='M5 5l10 7-10 7zM19 5v14'/>", "mute": "<path d='M4 9h4l5-4v14l-5-4H4zM17 9l5 6M22 9l-5 6'/>", "voldown": "<path d='M4 9h4l5-4v14l-5-4H4zM17 12h4'/>", "volup": "<path d='M4 9h4l5-4v14l-5-4H4zM17 9a4 4 0 0 1 0 6M20 6a8 8 0 0 1 0 12'/>"};
const fuelp=x=>x==null?'--':(x<=1.5?Math.round(x*100):Math.round(x))+'%';
const ico=n=>"<svg class='ic' viewBox='0 0 24 24'>"+IC[n]+"</svg>";
const MUHTML="<div id='mu'><div class='art' id='ma'></div><div class='mi'><div id='mt'>Spotify</div><div id='mr'></div><div id='mb'></div><div id='mp' class='nosw'><i id='mpi'></i></div><div class='tm'><span id='mc'>0:00</span><span id='md'>0:00</span></div><div class='ct'><button id='msh'></button><button id='mpv'></button><button id='mpl' class='big'></button><button id='mnx'></button><button id='mrp'></button></div><div class='vol nosw'><span>VOL</span><input type='range' id='mv' min='0' max='100' value='50'></div></div></div>";
let MU=null;
const fmt=ms=>{const s=Math.max(0,Math.floor(ms/1000));return Math.floor(s/60)+":"+String(s%60).padStart(2,"0")};
function act(op,val){fetch("/spotify/do",{method:"POST",body:JSON.stringify({op:op,value:val})}).then(r=>r.json()).then(j=>{if(!j.ok)document.getElementById("st").textContent=j.msg;setTimeout(mpoll,400)}).catch(()=>{})}
function mpoll(){fetch("/spotify/now").then(r=>r.json()).then(j=>{const q=id=>document.getElementById(id);
 if(!q("mt"))return;
 if(!j.ok||!j.t){MU=null;q("mt").textContent=j.ok?"Nothing playing":"Spotify";q("mr").textContent=j.msg||"";q("mb").textContent="";return}
 MU=j.t;MU.t0=Date.now();
 q("mt").textContent=MU.title;q("mr").textContent=MU.artist;q("mb").textContent=MU.album;
 q("ma").style.backgroundImage=MU.art?"url("+MU.art+")":"";
 q("mpl").innerHTML=ico(MU.playing?"pause":"play");
 q("msh").classList.toggle("lit",MU.shuffle);q("mrp").classList.toggle("lit",MU.repeat!="off");
 if(MU.vol!=null&&document.activeElement!==q("mv"))q("mv").value=MU.vol}).catch(()=>{})}
function musicInit(){
 const q=id=>document.getElementById(id);
 q("grid").innerHTML=MUHTML;
 q("msh").innerHTML=ico("shuffle");q("mpv").innerHTML=ico("prev");q("mpl").innerHTML=ico("play");q("mnx").innerHTML=ico("next");q("mrp").innerHTML=ico("repeat");
 q("mpv").onclick=()=>act("prev");q("mnx").onclick=()=>act("next");
 q("mpl").onclick=()=>act(MU&&MU.playing?"pause":"play");
 q("msh").onclick=()=>act("shuffle",!(MU&&MU.shuffle));
 q("mrp").onclick=()=>act("repeat",{off:"context",context:"track",track:"off"}[MU?MU.repeat:"off"]);
 q("mv").onchange=e=>act("volume",+e.target.value);
 q("mp").onclick=e=>{if(!MU)return;const r=e.currentTarget.getBoundingClientRect();act("seek",Math.round((e.clientX-r.left)/r.width*MU.dur))};
 mpoll();muT=setInterval(mpoll,2500);
 muK=setInterval(()=>{if(!MU)return;let p=MU.pos+(MU.playing?Date.now()-MU.t0:0);p=Math.min(p,MU.dur);
  q("mpi").style.width=(MU.dur?p/MU.dur*100:0)+"%";q("mc").textContent=fmt(p);q("md").textContent=fmt(MU.dur)},500)}
let muT,muK,cfg,pg=0,S={},npT,ST={ok:false,s:{}},els=[];try{S=JSON.parse(localStorage.getItem("deck")||"{}")}catch(e){}
function save(){try{localStorage.setItem("deck",JSON.stringify(S))}catch(e){}}
const $=id=>document.getElementById(id), root=document.documentElement.style;
function show(){
 const p=cfg.pages[pg];
 document.body.className="t-"+(p.theme||"");root.setProperty("--acc",p.color||"#f2a33a");
 root.setProperty("--cols",p.cols||4);
 clearInterval(npT);clearInterval(muT);clearInterval(muK);MU=null;els=[];$("nav").innerHTML="<div class='brand'>COCKPIT<br>DECK</div>";$("pt").textContent="// "+p.name;$("grid").innerHTML="";
 const src=p.nowplaying?"/nowplaying":p.levels?"/levels?c="+p.levels.join(","):p.info?"/info?c="+p.info.join(","):null;$("np").style.whiteSpace=p.info?"pre-line":"nowrap";$("np").style.fontSize=p.info?"20px":"";$("np").style.display=src?"block":"none";
 if(src){const u=()=>fetch(src).then(r=>r.json()).then(j=>{$("np").textContent=j.title||(p.nowplaying?"Nothing playing":"")}).catch(()=>{});u();npT=setInterval(u,3000)}
 cfg.pages.forEach((q,i)=>{const b=document.createElement("button");b.textContent=q.name;if(i==pg)b.className="on";b.onclick=()=>{pg=i;show()};$("nav").appendChild(b)});
 p.buttons.forEach((x,i)=>{
  const b=document.createElement("button"),k=pg+":"+i;let t,lp;
  b.innerHTML=(IC[x.icon]?"<svg class='ic' viewBox='0 0 24 24'>"+IC[x.icon]+"</svg>":"")+"<span></span>";b.lastChild.textContent=x.label;
  if(x.toggle&&S[k])b.classList.add("lit");els.push([b,x]);
  const flip=()=>{S[k]=!S[k];b.classList.toggle("lit",!!S[k]);save()};
  b.onpointerdown=e=>{b._x=e.clientX;lp=false;if(x.toggle)t=setTimeout(()=>{lp=true;flip();$("st").textContent=x.label+" lamp resynced"},600)};
  b.onpointerup=e=>{clearTimeout(t);if(!lp&&Math.abs(e.clientX-b._x)<25){fire(i,x.label);if(x.toggle&&!live(x))flip()}};
  b.onpointerleave=()=>clearTimeout(t);
  b.oncontextmenu=e=>e.preventDefault();
  $("grid").appendChild(b)});
 $("grid").style.display=p.type=="music"?"block":"";if(p.type=="music")musicInit();
}
async function fire(b,l){
 if(navigator.vibrate)navigator.vibrate(15);
 try{const r=await fetch("/press",{method:"POST",body:JSON.stringify({p:pg,b})});const j=await r.json();$("st").textContent=r.ok&&j.ok!==false?l:(j.msg||"Error: "+l)}
 catch(e){$("st").textContent="Can't reach PC"}
}
function live(x){return !!(x.state&&ST.ok&&ST.s[x.state]!==undefined)}
function paint(){
 $("tm").textContent="Telemetry: "+(ST.msg||"offline");
 const t=ST.ok?ST.s:{};
 $("hs").textContent=ST.ok?[t.ship||"NO SHIP","SPD "+(t.speed!=null?t.speed:"--"),"SHLD "+(t.shield_pct||"--"),"H2 "+fuelp(t.h2),"QT "+fuelp(t.qfuel),"HULL "+fuelp(t.hull)].join("   |   "):"NO TELEMETRY";
 els.forEach(([b,x])=>{
  if(live(x))b.classList.toggle("lit",!!ST.s[x.state]);
  if(x.show){const v=ST.ok?ST.s[x.show]:undefined;b.lastChild.textContent=x.label+(v!=null?"  "+v:"")}
 })}
function poll(){fetch("/state").then(r=>r.json()).then(j=>{ST=j;paint()}).catch(()=>{ST={ok:false,s:{},msg:"helper unreachable"};paint()})}
setInterval(poll,1000);
$("fs").onclick=()=>{const d=document.documentElement;(d.requestFullscreen||d.webkitRequestFullscreen).call(d)};
let sx,sy;const gr=$("grid");
gr.addEventListener("touchstart",e=>{sx=e.target.closest&&e.target.closest(".nosw")?null:e.touches[0].clientX;sy=e.touches[0].clientY},{passive:true});
gr.addEventListener("touchend",e=>{if(sx==null)return;const dx=e.changedTouches[0].clientX-sx,dy=e.changedTouches[0].clientY-sy;
 if(cfg&&Math.abs(dx)>90&&Math.abs(dy)<70){pg=(pg+(dx<0?1:cfg.pages.length-1))%cfg.pages.length;show()}},{passive:true});
fetch("/config").then(r=>r.json()).then(c=>{cfg=c;show()}).catch(()=>$("st").textContent="Can't load config");
</script></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _out(self, code, body, ctype="application/json"):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/config":
            with open(CONFIG, encoding="utf-8") as f:
                self._out(200, f.read())
        elif self.path == "/spotify/login":
            u = spotify.login_url() if spotify else None
            if u:
                self.send_response(302); self.send_header("Location", u); self.send_header("Content-Length", "0"); self.end_headers()
            else:
                self._out(200, "Put your Client ID in spotify.json first, then reload this page.", "text/plain; charset=utf-8")
        elif self.path.startswith("/spotify/callback"):
            ok, msg = spotify.callback(urllib.parse.urlparse(self.path).query) if spotify else (False, "spotify.py missing")
            self._out(200, "<body style='font-family:sans-serif;background:#111;color:#eee;padding:40px'><h2>%s</h2><p>You can close this tab.</p>" % msg.replace("<", "&lt;"), "text/html; charset=utf-8")
        elif self.path == "/spotify/now":
            self._out(200, json.dumps(spotify.now() if spotify else {"ok": False, "msg": "spotify.py missing", "t": None}))
        elif self.path == "/manifest.json":
            self._out(200, json.dumps({"name": "Cockpit Deck", "short_name": "Deck", "display": "fullscreen", "orientation": "landscape", "start_url": "/", "background_color": "#0d1218", "theme_color": "#0d1218"}), "application/manifest+json")
        elif self.path == "/actions":
            self._out(200, telemetry.list_actions() if telemetry else "telemetry.py missing", "text/plain; charset=utf-8")
        elif self.path.startswith("/info"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._out(200, json.dumps({"title": telemetry.info(q.get("c", [""])[0].split(",")) if telemetry else ""}))
        elif self.path == "/state":
            self._out(200, json.dumps(telemetry.snapshot() if telemetry else {"ok": False, "msg": "telemetry.py missing", "s": {}}))
        elif self.path.startswith("/levels"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._out(200, json.dumps({"title": sonar_levels(q.get("c", [""])[0].split(","))}))
        elif self.path == "/sonardebug":
            try:
                self._out(200, json.dumps(_sonar_call("GET", "/volumeSettings/classic")))
            except Exception as e:
                self._out(200, json.dumps({"error": str(e)}))
        elif self.path == "/nowplaying":
            self._out(200, json.dumps({"title": now_playing()}))
        else:
            self._out(200, PAGE, "text/html; charset=utf-8")

    def do_POST(self):
        if self.path == "/spotify/do":
            try:
                d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                ok, msg = spotify.control(d.get("op"), d.get("value")) if spotify else (False, "spotify.py missing")
            except Exception as e:
                ok, msg = False, str(e)
            self._out(200, json.dumps({"ok": ok, "msg": msg}))
            return
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            with open(CONFIG, encoding="utf-8") as f:
                btn = json.load(f)["pages"][d["p"]]["buttons"][d["b"]]
            if btn.get("action") and telemetry:
                ok, msg = telemetry.trigger(btn["action"], btn.get("hold_ms"))
                if ok or not btn.get("keys"):
                    self._out(200, json.dumps({"ok": ok, "msg": msg}))
                    return
            if btn["keys"].lower().startswith(("sonar:", "spot")):
                _err["m"] = ""
                press(btn["keys"], 0.0)
                self._out(200, json.dumps({"ok": not _err["m"], "msg": _err["m"]}))
            else:
                threading.Thread(target=press, args=(btn["keys"], float(btn.get("hold", 0.05)))).start()
                self._out(200, '{"ok":true}')
        except Exception as e:
            print("Press failed:", e)
            self._out(400, json.dumps({"error": str(e)}))

def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80)); return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()

if __name__ == "__main__":
    print("Cockpit Deck running. Open this on your tablet:  http://%s:%d" % (lan_ip(), PORT))
    print("Leave this window open. Press Ctrl+C to stop.")
    if telemetry:
        telemetry.start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
