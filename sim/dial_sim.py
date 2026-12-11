"""my_heater: temperature maintenance vs dial sync, on a fake heater (no Home Assistant).

Usage: python dial_sim.py <path to climate.py>
Scenario A: heating, room 36.5, target 35, 20 minutes of monitor passes (30 s).
Scenario B: the same after a power-cut reset (dial_extra -12): the dial must still be pressed up.
"""
import ast, asyncio, enum, logging, sys, textwrap
from datetime import datetime, timedelta, timezone

SRC = sys.argv[1]
src = open(SRC, encoding="utf-8").read()
tree = ast.parse(src)
lines = src.splitlines()


class HVACMode(str, enum.Enum):
    OFF = "off"
    HEAT = "heat"
    FAN_ONLY = "fan_only"


ns = {"asyncio": asyncio, "HVACMode": HVACMode, "_LOGGER": logging.getLogger("sim"),
      "timedelta": timedelta, "datetime": None, "timezone": timezone}
WANT = {"_dial_sync_due", "_dial_sync", "_maintain_temperature", "_keys_just_pressed", "_booting", "_dial_reset", "_dial_catch_up_due"}
for n in tree.body:
    if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Constant, ast.Tuple)):
        exec(ast.get_source_segment(src, n), ns)
    if isinstance(n, ast.ClassDef) and n.name == "MyHeaterClimate":
        for f in n.body:
            if isinstance(f, (ast.AsyncFunctionDef, ast.FunctionDef)) and f.name in WANT:
                exec(textwrap.dedent("\n".join(lines[f.lineno - 1:f.end_lineno])), ns)

CLOCK = {"now": datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc)}


class FakeDT:
    @staticmethod
    def now(tz=None):
        return CLOCK["now"]


ns["datetime"] = FakeDT


class H:
    entity_id = "climate.test"
    _attr_hvac_mode = HVACMode.HEAT
    _attr_min_temp, _attr_max_temp = 10.0, 50.0
    _temp_maintenance_enabled = True
    _temperature_up_scene, _temperature_down_scene = "up", "down"
    _pending_task = None
    _last_maintenance_time = None
    _last_temp_key_time = None
    _dial_synced_at = None

    def __init__(self, target, room, extra=0, pending=False):
        self._attr_target_temperature, self.current_temperature = target, room
        self._dial_extra, self._dial_reset_pending = extra, pending
        self._dial_reset_origin = "plug" if pending else None
        self._boot_time = CLOCK["now"] - timedelta(hours=1)
        self._last_heating_seen = CLOCK["now"]
        self.presses = []

    def _is_heating(self, p): return p is not None and p >= 100
    def _is_fan(self, p): return p is not None and 10 <= p <= 60
    def _stepping_mode(self): return False
    def async_write_ha_state(self): pass
    def _in_settle_window(self, now=None): return False
    _heat_start_time = None
    _catch_up_presses = 0

    async def _press_temp_keys(self, scene, steps, why, on_press=None):
        self._last_temp_key_time = CLOCK["now"]
        self.presses.append((CLOCK["now"].strftime("%H:%M:%S"), scene, steps, why))
        for i in range(steps):
            if on_press:
                on_press(i + 1)
        return steps


for name in WANT:
    setattr(H, name, ns[name])


async def run(h, minutes=20, power=1900.0):
    for _ in range(minutes * 2):
        CLOCK["now"] += timedelta(seconds=30)
        h._last_heating_seen = CLOCK["now"]
        if h._dial_sync_due(power):
            await h._dial_sync(power)
        else:
            await h._maintain_temperature(CLOCK["now"], power)
    return h


def show(title, h):
    ups = sum(s for _, k, s, _ in h.presses if k == "up")
    downs = sum(s for _, k, s, _ in h.presses if k == "down")
    print(f"{title}: up {ups}, down {downs}, dial_extra {h._dial_extra}, pending {getattr(h, '_dial_reset_pending', '-')}")
    return ups, downs


a = asyncio.run(run(H(35.0, 36.5)))
ua, da = show("A too warm while heating", a)
b = asyncio.run(run(H(35.0, 30.0, extra=-12, pending=True)))
ub, db = show("B after a power cut     ", b)
c = asyncio.run(run(H(35.0, 36.5, extra=-12, pending=True)))
uc, dc = show("C power cut + too warm  ", c)
print("RESULT", "OK" if (ua == 0 and 1 <= da <= 5 and ub == 12 and db == 0 and uc == 12) else "PING-PONG / WRONG")
