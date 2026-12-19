"""Live Star Citizen telemetry for Cockpit Deck.
Connects to the game's local gRPC telemetry service (CIG's official API, Star Citizen 5.0+)
and keeps a small dictionary of ship/character state that the tablet page uses for its lamps.
Setup: python -m pip install -U grpcio protobuf   and put your passphrase in telemetry.json
"""
import json, os, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "telemetry.json")
_lock = threading.Lock()
_state = {"ok": False, "msg": "Telemetry not started", "s": {}, "t": 0}

def _set(ok, msg, s=None):
    with _lock:
        _state.update(ok=ok, msg=msg, t=time.time())
        if s is not None:
            _state["s"] = s

def snapshot():
    with _lock:
        d = dict(_state)
    if d["ok"] and time.time() - d["t"] > 3:
        d["ok"], d["msg"] = False, "Game stopped sending data"
    return {"ok": d["ok"], "msg": d["msg"], "s": d["s"] if d["ok"] else {}}

_c = {"d": None}   # tracked-contract details arrive once per revision, so keep the last ones

def _pct(g):
    return round(g.current / g.max * 100) if g.max else None

def convert(r):
    """One TelemetryStreamResponse -> flat dict. A missing key means 'unknown', not 'off'."""
    s = {}
    if r.HasField("vehicle"):
        v = r.vehicle.state
        s["lights"] = v.lights_enabled
        s["ship"] = v.name
        if v.HasField("flight"):
            f = v.flight
            if f.state.HasField("gear"): s["gear"] = f.state.gear in (2, 3)    # deploying or deployed
            if f.state.HasField("vtol"): s["vtol"] = f.state.vtol in (2, 3)
            c = f.settings.ifcs_coupled
            if c.enabled: s["decoupled"] = not c.active
            s["nightvision"] = f.settings.flight_light_amplification
            s["speed"] = round(f.instruments.speed)
        if v.HasField("power"):
            p = v.power
            s.update(p_power=p.powerplants, p_engines=p.engines, p_weapons=p.weapons, p_shields=p.shield_generators)
        if v.HasField("shields"):
            lv = v.shields.level
            s["shield_pct"] = "%d%%" % round(lv * 100 if lv <= 1.5 else lv)
        if v.HasField("master_mode"):
            m = v.master_mode.mode
            s["nav"], s["scm"] = (m == 1), (m == 2)
        if v.HasField("quantum_travel"):
            q = v.quantum_travel
            s["qt"] = q.state in (3, 4)                                        # aligning or travelling
            if q.HasField("destination"): s["qt_dest"] = q.destination.display_name
            if q.HasField("eta_seconds"): s["qt_eta"] = q.eta_seconds
            if q.HasField("remaining_distance_m"): s["qt_dist"] = q.remaining_distance_m
        if v.HasField("doors"):
            s["doors_open"], s["doors_locked"] = (v.doors.open_state == 1), (v.doors.lock_state == 2)
        if v.HasField("health"): s["hull"] = v.health
        if v.HasField("flight"):
            s["h2"] = v.flight.instruments.hydrogen_fuel
            if v.flight.instruments.HasField("quantum_fuel"): s["qfuel"] = v.flight.instruments.quantum_fuel
    if r.HasField("actor"):
        a = r.actor.state
        if a.HasField("operator_mode"):
            o = a.operator_mode
            s["mining"], s["scanning"], s["salvage"] = (o == 7), (o == 6), (o == 11)
        s["uec"], s["crime"] = a.uec_balance, a.crime_stat
        if a.HasField("location"):
            s["loc"] = " > ".join(h.display_name for h in a.location.hierarchy[-3:])
            s["armistice"] = a.location.armistice_zone
        if a.HasField("tracked_contract"):
            if a.tracked_contract.HasField("details"): _c["d"] = a.tracked_contract.details
        else:
            _c["d"] = None
        v2 = r.actor.vitals
        s["hunger"], s["thirst"] = _pct(v2.hunger), _pct(v2.thirst)
    d = _c["d"]
    if d is not None:
        s["contract"] = d.title
        s["objective"] = d.current_objective.text if d.HasField("current_objective") else ""
        s["obj"] = "%d/%d" % (d.objectives_completed, d.objectives_total)
        if d.HasField("ends_at_unix_ms"): s["ends_ms"] = d.ends_at_unix_ms
    return s

def _dur(sec):
    sec = max(0, int(sec)); h, m = divmod(sec // 60, 60)
    return "%dh %02dm" % (h, m) if h else "%dm %02ds" % (m, sec % 60)

def _fuel(x):
    return "%d%%" % round(x * 100 if x <= 1.5 else x)

def info(chans):
    d = snapshot()
    if not d["ok"]:
        return d["msg"]
    s, out = d["s"], []
    for c in chans:
        if c == "contract" and s.get("contract"):
            line = "%s  [%s]" % (s["contract"], s.get("obj", ""))
            if s.get("objective"): line += "  -  " + s["objective"]
            if s.get("ends_ms"): line += "  -  " + _dur(s["ends_ms"] / 1000 - time.time()) + " left"
            out.append(line)
        elif c == "qt" and s.get("qt_dest"):
            line = "Quantum: " + s["qt_dest"]
            if s.get("qt_eta") is not None: line += "  ETA " + _dur(s["qt_eta"])
            if s.get("qt_dist") is not None: line += "  " + ("%.0f km" % (s["qt_dist"] / 1000))
            out.append(line)
        elif c == "loc" and s.get("loc"):
            out.append(s["loc"] + ("   [ARMISTICE ZONE]" if s.get("armistice") else "") +
                       ("   CrimeStat %d" % s["crime"] if s.get("crime") else ""))
        elif c == "uec" and s.get("uec") is not None:
            out.append("%s aUEC" % format(s["uec"], ","))
        elif c == "fuel" and s.get("h2") is not None:
            out.append("H2 %s" % _fuel(s["h2"]) + ("   QT fuel %s" % _fuel(s["qfuel"]) if s.get("qfuel") is not None else "") +
                       ("   Hull %s" % _fuel(s["hull"]) if s.get("hull") is not None else ""))
        elif c == "vitals" and s.get("hunger") is not None:
            out.append("Hunger %s%%   Thirst %s%%" % (s["hunger"], s["thirst"]))
    return "\n".join(out) or "No data yet"

def _conn():
    with open(CFG, encoding="utf-8") as f:
        cfg = json.load(f)
    import grpc
    from sc.game.telemetry.v1 import api_pb2, api_pb2_grpc
    ch = grpc.insecure_channel(cfg.get("address", "127.0.0.1:2942"))
    return ch, api_pb2, api_pb2_grpc.GameTelemetryServiceStub(ch), (("authorization", "Bearer " + str(cfg.get("passphrase", "")).strip()),)

def _err(e):
    name = getattr(getattr(e, "code", lambda: None)(), "name", "")
    return {"UNAUTHENTICATED": "Wrong passphrase", "UNAVAILABLE": "Game not reachable"}.get(name, "%s %s" % (name or "Error", getattr(e, "details", lambda: e)()))

def trigger(action, hold_ms=None):
    """Press a game action by name through the API (needs 'Game Telemetry Trigger Actions' = Yes)."""
    try:
        ch, pb, stub, md = _conn()
        with ch:
            req = pb.TriggerGameActionRequest(action_name=action)
            if hold_ms: req.hold_ms = int(hold_ms)
            r = stub.TriggerGameAction(req, metadata=md, timeout=3)
        if r.status == 1:
            return True, ""
        name = pb.TriggerGameActionStatus.Name(r.status).replace("TRIGGER_GAME_ACTION_STATUS_", "").replace("_", " ").title()
        return False, ("%s: %s" % (name, r.message)).strip(": ")
    except Exception as e:
        return False, "Trigger: " + _err(e)

def list_actions():
    try:
        ch, pb, stub, md = _conn()
        with ch:
            r = stub.ListTriggerableActions(pb.ListTriggerableActionsRequest(), metadata=md, timeout=3)
        rows = sorted((a.category, a.action_name, a.holdable) for a in r.actions)
        return "\n".join("%s | %s%s" % (c, n, " (holdable)" if h else "") for c, n, h in rows) or "No actions (is Trigger Actions on?)"
    except Exception as e:
        return "Could not list actions: " + _err(e)

def _run():
    while True:
        try:
            with open(CFG, encoding="utf-8") as f:
                cfg = json.load(f)
            pw = str(cfg.get("passphrase", "")).strip()
            if not pw or pw.startswith("PASTE"):
                _set(False, "Add your passphrase to telemetry.json"); time.sleep(5); continue
            import grpc
            from sc.game.telemetry.v1 import api_pb2, api_pb2_grpc
            with grpc.insecure_channel(cfg.get("address", "127.0.0.1:2942")) as ch:
                _set(False, "Connecting to the game...")
                stub = api_pb2_grpc.GameTelemetryServiceStub(ch)
                for r in stub.TelemetryStream(api_pb2.TelemetryStreamRequest(),
                                              metadata=(("authorization", "Bearer " + pw),)):
                    _set(True, "Live", convert(r))
        except ImportError:
            _set(False, "Run: python -m pip install -U grpcio protobuf"); time.sleep(10)
        except FileNotFoundError:
            _set(False, "telemetry.json missing"); time.sleep(10)
        except Exception as e:
            code = getattr(e, "code", lambda: None)()
            name = getattr(code, "name", "")
            msg = {"UNAUTHENTICATED": "Wrong passphrase in telemetry.json",
                   "UNAVAILABLE": "Game not running, or Game Telemetry is off"}.get(name, "Telemetry error: %s" % (name or e))
            _set(False, msg)
        time.sleep(3)

def start():
    threading.Thread(target=_run, daemon=True).start()
