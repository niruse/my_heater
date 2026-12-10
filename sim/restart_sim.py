"""my_heater: what a Home Assistant restart does to the heater's dial (no Home Assistant needed).

Usage: python restart_sim.py <path to climate.py>

Loads the real _restored_dial, _save_dial, _dial_sync_due, _dial_sync and _dial_reset from
climate.py and runs them on a fake heater with fake IR keys. Each scenario restarts with some
saved state, lets the heater heat for 20 minutes of monitor passes (30 s) and counts presses.

12-10 23:03 (the bug): Supervisor rebooted the box; the short uptime was taken for a house
power cut, the dial was set to "23, i.e. 12 below 35" and the parents heater, heating at 35
all along, got 12 more up presses (display 44).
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
WANT = {"_restored_dial", "_save_dial", "_dial_sync_due", "_dial_sync", "_dial_reset"}
added_src = ""
for n in tree.body:
    if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Constant, ast.Tuple)):
        exec(ast.get_source_segment(src, n), ns)
    if isinstance(n, ast.ClassDef) and n.name == "MyHeaterClimate":
        for f in n.body:
            if isinstance(f, (ast.AsyncFunctionDef, ast.FunctionDef)) and f.name in WANT:
                exec(textwrap.dedent("\n".join(lines[f.lineno - 1:f.end_lineno])), ns)
            if isinstance(f, ast.AsyncFunctionDef) and f.name == "async_added_to_hass":
                added_src = "\n".join(lines[f.lineno - 1:f.end_lineno])
missing = WANT - {k for k in ns if k in WANT}
assert not missing, f"not found in climate.py: {missing}"

CLOCK = {"now": datetime(2026, 12, 10, 21, 7, 42, tzinfo=timezone.utc)}


class FakeDT:
    @staticmethod
    def now(tz=None):
        return CLOCK["now"]


ns["datetime"] = FakeDT


class FakeStore:
    """homeassistant.helpers.storage.Store: what is on disk."""
    def __init__(self, data=None):
        self.data = data

    async def async_save(self, data):
        self.data = data


class FakeHass:
    def async_create_task(self, coro):
        return asyncio.ensure_future(coro)


class Heater:
    entity_id = "climate.shyrvtym_hvrym"
    _attr_min_temp, _attr_max_temp = 10.0, 50.0
    _temperature_up_scene, _temperature_down_scene = "up", "down"
    _pending_task = None
    _dial_synced_at = None

    def __init__(self, saved, store, mode=HVACMode.HEAT, keys_fail_after=None):
        self.hass = FakeHass()
        self._attr_hvac_mode = mode
        self._attr_target_temperature = 35.0
        self._dial_store = store
        self._dial_saved = None
        self.presses = 0
        self.keys_fail_after = keys_fail_after
        # what async_added_to_hass does with the saved dial (the store first, else the restore state)
        self._dial_extra, self._dial_reset_pending, self._dial_reset_origin = self._restored_dial(saved)

    def _is_heating(self, p): return p is not None and p >= 100
    def _is_fan(self, p): return p is not None and 10 <= p <= 60
    def _stepping_mode(self): return False

    def async_write_ha_state(self):
        self._save_dial()

    async def _press_temp_keys(self, scene, steps, why, on_press=None):
        done = 0
        for _ in range(steps):
            if self.keys_fail_after is not None and self.presses >= self.keys_fail_after:
                raise asyncio.CancelledError   # Home Assistant went down in the middle of the run
            self.presses += 1
            done += 1
            if on_press:
                on_press(done)
            await asyncio.sleep(0)            # let the store save run, as on the event loop
        return done


for name in WANT:
    setattr(Heater, name, ns[name])


async def heat_for(h, minutes=20, power=1900.0):
    for _ in range(minutes * 2):
        CLOCK["now"] += timedelta(seconds=30)
        if h._dial_sync_due(power):
            try:
                await h._dial_sync(power)
            except asyncio.CancelledError:
                await asyncio.sleep(0)
                return h
        await asyncio.sleep(0)
    return h


def start(saved_attrs, store_data=None, **kw):
    """A restart: the store wins when it has data, as in async_added_to_hass."""
    store = FakeStore(store_data)
    return Heater(store_data if store_data is not None else saved_attrs, store, **kw)


results = []


def check(name, ok, detail):
    results.append(ok)
    print(f"{'OK ' if ok else 'BAD'} {name}: {detail}")


async def main():
    # 1. Normal start: nothing saved, the heater heats
    h = await heat_for(start(None))
    check("normal start", h.presses == 0, f"{h.presses} presses, dial_extra {h._dial_extra}")

    # 2. 12-10 23:03 as it happened: clean reboot of the box, the saved dial was 0. The boot must
    #    not decide by itself that the dial fell to 23.
    guess = "_dial_extra = round(POWER_CUT_DIAL" in added_src
    h = await heat_for(start({"dial_extra": 0, "dial_reset_pending": False}))
    check("box rebooted, heater heating at 35", h.presses == 0 and not guess,
          f"{h.presses} presses; start still sets the dial from a guess: {guess}")

    # 3. Restart with a stale -12 while already heating (saved before origins existed, or guessed)
    for origin in (None, "boot"):
        h = await heat_for(start({"dial_extra": -12, "dial_reset_pending": True, "dial_reset_origin": origin}))
        check(f"stale -12 (origin {origin}) while heating", h.presses == 0,
              f"{h.presses} presses, dial_extra {h._dial_extra}, pending {h._dial_reset_pending}")

    # 4. A real plug cut was synced, then HA died before the 15-minute restore-state write:
    #    the restore state still says -12 (plug), but the store, written per press, says 0.
    h = await heat_for(start({"dial_extra": -12, "dial_reset_pending": True, "dial_reset_origin": "plug"},
                             store_data={"dial_extra": 0, "dial_reset_pending": False, "dial_reset_origin": None}))
    check("synced plug cut, abrupt restart", h.presses == 0, f"{h.presses} presses")

    # 5. A real plug cut still brings the dial up: 12 presses
    h = start(None)
    h._dial_reset("the plug was switched off", "plug")
    h = await heat_for(h)
    check("real plug cut", h.presses == 12 and h._dial_extra == 0, f"{h.presses} presses, dial_extra {h._dial_extra}")

    # 6. HA dies after 5 of the 12 presses: the store holds -7, the restart presses only 7 more
    h = start(None, keys_fail_after=5)
    h._dial_reset("the plug was switched off", "plug")
    h = await heat_for(h)
    saved = h._dial_store.data
    h2 = await heat_for(start({"dial_extra": -12, "dial_reset_pending": True, "dial_reset_origin": "plug"},
                              store_data=saved))
    check("restart in the middle of a sync", saved["dial_extra"] == -7 and h2.presses == 7,
          f"store {saved}, {h.presses} + {h2.presses} presses")

    # 7. The downstairs / bath heaters on 12-10 night: OFF, holding the boot guess -12 pending. Switched on later.
    h = start({"dial_extra": -12, "dial_reset_pending": True}, mode=HVACMode.OFF)
    h._attr_hvac_mode = HVACMode.HEAT
    h = await heat_for(h)
    check("OFF heater with the old guess, switched on", h.presses == 0, f"{h.presses} presses")

    # 8. Leaving fan only (seen on the heater) still counts after a restart
    h = await heat_for(start({"dial_extra": -12, "dial_reset_pending": True, "dial_reset_origin": "fan"}))
    check("pending fan reset survives a restart", h.presses == 12, f"{h.presses} presses")

    # 9. Maintenance lowered the dial on purpose (not pending): never pressed back
    h = await heat_for(start({"dial_extra": -2, "dial_reset_pending": False}))
    check("maintenance -2 kept", h.presses == 0 and h._dial_extra == -2, f"{h.presses} presses")

    print("RESULT", "OK" if all(results) else "FAILED")
    return all(results)


sys.exit(0 if asyncio.run(main()) else 1)
