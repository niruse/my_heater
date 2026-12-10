"""my_heater: the timer extension (Nir, 12-10) on a fake heater. Usage: python extend_sim.py <climate.py>"""
import ast, asyncio, enum, logging, sys, textwrap
from datetime import datetime, timedelta, timezone

src = open(sys.argv[1], encoding="utf-8").read()
tree, lines = ast.parse(src), src.splitlines()


class HVACMode(str, enum.Enum):
    OFF = "off"
    HEAT = "heat"


ns = {"HVACMode": HVACMode, "_LOGGER": logging.getLogger("sim"), "timedelta": timedelta}
for n in tree.body:
    if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Constant, ast.Tuple)):
        exec(ast.get_source_segment(src, n), ns)
    if isinstance(n, ast.ClassDef) and n.name == "MyHeaterClimate":
        for f in n.body:
            if isinstance(f, (ast.AsyncFunctionDef, ast.FunctionDef)) and f.name in ("async_extend_timer", "_timer_limit_minutes"):
                body = "\n".join(lines[f.lineno - 1:f.end_lineno])
                exec(textwrap.dedent(body), ns)


class H:
    entity_id = "climate.test"
    _timer_duration_minutes = 30
    _timer_extra = 0
    _attr_hvac_mode = HVACMode.HEAT
    _heat_start_time = datetime(2026, 12, 11, tzinfo=timezone.utc)
    def async_write_ha_state(self): pass


H.async_extend_timer = ns["async_extend_timer"]
H._timer_limit_minutes = property(ns["_timer_limit_minutes"])
ok = []
h = H()
asyncio.run(h.async_extend_timer(15)); ok.append(h._timer_limit_minutes == 45)
asyncio.run(h.async_extend_timer(15)); ok.append(h._timer_limit_minutes == 60)
for _ in range(10):
    asyncio.run(h.async_extend_timer(15))
ok.append(h._timer_extra == ns["TIMER_EXTEND_MAX_MINUTES"])
off = H(); off._attr_hvac_mode = HVACMode.OFF; off._heat_start_time = None
asyncio.run(off.async_extend_timer(15)); ok.append(off._timer_extra == 0)
notimer = H(); notimer._timer_duration_minutes = 0
asyncio.run(notimer.async_extend_timer(15)); ok.append(notimer._timer_limit_minutes == 0)
print(ok, "RESULT", "OK" if all(ok) else "FAILED")
