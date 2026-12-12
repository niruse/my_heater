"""my_heater: a heater whose real dial is lower than Home Assistant believes (12-11, kids heater).

Usage: python catchup_sim.py <path to climate.py>

Loads the real _maintain_temperature, _dial_catch_up_due, _keys_just_pressed and _booting and
runs them every 30 s on a simple heater model for 30 minutes (one timer session):
- the heater heats while its own sensor (room + SENSOR_BIAS) is below its real dial, else rests (0 W);
- the room warms HEAT_RATE per minute while heating and cools COOL_RATE while resting.
"""
import ast, asyncio, enum, logging, sys, textwrap
from datetime import datetime, timedelta, timezone

src = open(sys.argv[1], encoding="utf-8").read()
tree, lines = ast.parse(src), src.splitlines()


class HVACMode(str, enum.Enum):
    OFF = "off"
    HEAT = "heat"


ns = {"asyncio": asyncio, "HVACMode": HVACMode, "_LOGGER": logging.getLogger("sim"),
      "timedelta": timedelta, "datetime": None, "timezone": timezone}
WANT = {"_maintain_temperature", "_dial_catch_up_due", "_keys_just_pressed", "_booting"}
for n in tree.body:
    if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Constant, ast.Tuple)):
        exec(ast.get_source_segment(src, n), ns)
    if isinstance(n, ast.ClassDef) and n.name == "MyHeaterClimate":
        for f in n.body:
            if isinstance(f, (ast.AsyncFunctionDef, ast.FunctionDef)) and f.name in WANT:
                exec(textwrap.dedent("\n".join(lines[f.lineno - 1:f.end_lineno])), ns)
assert WANT <= set(ns), WANT - set(ns)

CLOCK = {"now": datetime(2026, 12, 11, 20, 5, tzinfo=timezone.utc)}


class FakeDT:
    @staticmethod
    def now(tz=None):
        return CLOCK["now"]


ns["datetime"] = FakeDT
SENSOR_BIAS, HEAT_RATE, COOL_RATE = 2.0, 0.6, 0.05


class Heater:
    entity_id = "climate.sim"
    _attr_min_temp, _attr_max_temp = 10.0, 50.0
    _temperature_up_scene, _temperature_down_scene = "up", "down"
    _pending_task = None
    _temp_maintenance_enabled = True

    def __init__(self, target, believed_extra, real_dial, room, on=True):
        self._attr_hvac_mode = HVACMode.HEAT
        self._target_temp = target
        self._dial_extra = believed_extra
        self._dial_reset_pending = False
        self.real_dial, self.room, self.on = real_dial, room, on
        self._boot_time = CLOCK["now"] - timedelta(hours=2)
        self._heat_start_time = CLOCK["now"]
        self._last_heating_seen = None
        self._last_maintenance_time = None
        self._last_temp_key_time = None
        self._catch_up_presses = 0
        self.ups = self.downs = 0

    native_current_temperature = property(lambda self: self.room)
    current_temperature = native_current_temperature
    def _is_heating(self, p): return p is not None and p >= 100
    def _is_fan(self, p): return p is not None and 10 <= p <= 60
    def _stepping_mode(self): return False
    def _in_settle_window(self, now=None): return False
    def async_write_ha_state(self): pass

    def power(self):
        return 1900.0 if self.on and self.room + SENSOR_BIAS < self.real_dial else 0.0

    async def _press_temp_keys(self, scene, steps, why):
        self._last_temp_key_time = CLOCK["now"]
        if not self.on:
            return steps
        if scene == "up":
            self.ups += steps
            self.real_dial = min(50, self.real_dial + steps)
        else:
            self.downs += steps
            self.real_dial = max(10, self.real_dial - steps)
        return steps


for name in WANT:
    setattr(Heater, name, ns[name])


async def run(h, minutes=30):
    for _ in range(minutes * 2):
        CLOCK["now"] += timedelta(seconds=30)
        p = h.power()
        h.room += (HEAT_RATE if p else -COOL_RATE) / 2
        if h._is_heating(p):
            h._last_heating_seen = CLOCK["now"]
        await h._maintain_temperature(CLOCK["now"], p)
    return h


results = []


def check(name, ok, h):
    results.append(ok)
    print(f"{'OK ' if ok else 'BAD'} {name}: up {h.ups}, down {h.downs}, catch-up {h._catch_up_presses}, "
          f"real dial {h.real_dial}, believed {h._target_temp + h._dial_extra:.0f}, room {h.room:.1f}")


async def main():
    # kids heater 12-11 22:05: HA believes 35, the heater really sits at 23, room 19.6
    h = await run(Heater(35.0, 0, 23, 19.6))
    check("real dial 23, believed 35", h.real_dial >= 33 and h._catch_up_presses <= ns["DIAL_CATCH_UP_MAX"]
          and h.ups <= 5 + ns["DIAL_CATCH_UP_MAX"], h)

    # parents heater 12-11 18:16: dial and belief agree (38), room 19.9: no catch-up at all
    h = await run(Heater(38.0, 0, 38, 19.9))
    check("dial right (parents)", h._catch_up_presses == 0, h)

    # resting at the target (bath 10-28: rests at 32 with 35 chosen): the gap is small, no catch-up
    h = await run(Heater(35.0, 0, 35, 32.0))
    check("rest near the target", h._catch_up_presses == 0, h)

    # switched off on the heater itself while HA still shows HEAT: it never heated, no catch-up
    h = await run(Heater(35.0, 0, 35, 20.0, on=False))
    check("heater off, HA in HEAT", h._catch_up_presses == 0 and h.ups <= 5, h)

    print("RESULT", "OK" if all(results) else "FAILED")
    return all(results)


sys.exit(0 if asyncio.run(main()) else 1)
