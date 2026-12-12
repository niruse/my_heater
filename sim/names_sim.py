"""my_heater: the temperature names Home Assistant reads, before and after 2026.11.

Home Assistant 2026.11 renamed the climate temperature members (temperature_unit,
current_temperature, target_temperature and their _attr_ forms) to native_* and stops
serving the old names in 2027.11. Older versions read only the old names. This checks
that climate.py provides both sets, that both give the same values, and that it no
longer stores the target in the deprecated _attr_target_temperature.

Usage: python names_sim.py <climate.py>     (no Home Assistant needed)

Run with a Python that has Home Assistant installed, it also loads the real class and
checks what Home Assistant itself reports (part 2). Without it, part 2 is skipped.
"""
import ast, importlib, importlib.util, logging, os, sys, textwrap

SRC = sys.argv[1]
src = open(SRC, encoding="utf-8").read()
tree, lines = ast.parse(src), src.splitlines()
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MyHeaterClimate")
ok = []


def check(name, good):
    ok.append(bool(good))
    print(f"{'ok  ' if good else 'FAIL'} {name}")


# --- Part 1: the source, on a fake heater --------------------------------------------
class_attrs = {t.id: n.value.value for n in cls.body if isinstance(n, ast.Assign)
               and isinstance(n.value, ast.Constant) for t in n.targets if isinstance(t, ast.Name)}
check("unit under the old name (_attr_temperature_unit)", class_attrs.get("_attr_temperature_unit") == "°C")
check("unit under the new name (_attr_native_temperature_unit)",
      class_attrs.get("_attr_native_temperature_unit") == "°C")

PROPS = ("target_temperature", "native_target_temperature", "current_temperature", "native_current_temperature")
ns = {"_LOGGER": logging.getLogger("sim")}
found = {}
for f in cls.body:
    if isinstance(f, ast.FunctionDef) and f.name in PROPS:
        exec(textwrap.dedent("\n".join(lines[f.lineno - 1:f.end_lineno])), ns)
        is_property = any(isinstance(d, ast.Name) and d.id == "property" for d in f.decorator_list)
        found[f.name] = property(ns[f.name]) if is_property else ns[f.name]
for name in PROPS:
    check(f"property {name} is defined", isinstance(found.get(name), property))

DEPRECATED_STORAGE = {"_attr_target_temperature", "_attr_current_temperature",
                      "_attr_target_temperature_high", "_attr_target_temperature_low"}
used = sorted({n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in DEPRECATED_STORAGE})
check(f"no deprecated _attr_ storage is used {used or ''}".rstrip(), not used)


class FakeState:
    def __init__(self, state): self.state = state


class FakeStates:
    def __init__(self): self.value = "21.5"
    def get(self, entity_id): return FakeState(self.value)


class FakeHass:
    def __init__(self): self.states = FakeStates()


if len(found) == len(PROPS):
    class H:
        entity_id = "climate.test"
        _temperature_sensor = "sensor.room"

        def __init__(self):
            self._hass = self.hass = FakeHass()
            self._target_temp = 35.0

    for name in PROPS:
        setattr(H, name, found[name])
    h = H()
    check("target: old and new name both give 35.0", h.target_temperature == h.native_target_temperature == 35.0)
    h._target_temp = 28.0
    check("target: a new value shows under both names", h.target_temperature == h.native_target_temperature == 28.0)
    check("room: old and new name both give 21.5", h.current_temperature == h.native_current_temperature == 21.5)
    h._hass.states.value = "unavailable"
    check("room: an unavailable sensor gives None under both names",
          h.current_temperature is None and h.native_current_temperature is None)

# --- Part 2: the real class, when this Python has Home Assistant ----------------------
if importlib.util.find_spec("homeassistant") is None:
    print("skip part 2: no Home Assistant in this Python")
else:
    from homeassistant.const import __version__ as HA_VERSION

    class Capture(logging.Handler):
        def __init__(self):
            super().__init__(logging.WARNING)
            self.messages = []

        def emit(self, record):
            self.messages.append(record.getMessage())

    capture = Capture()
    logging.getLogger().addHandler(capture)
    package_dir = os.path.dirname(os.path.abspath(SRC))
    sys.path.insert(0, os.path.dirname(package_dir))
    climate = importlib.import_module(os.path.basename(package_dir) + ".climate")
    from homeassistant.util.unit_system import METRIC_SYSTEM

    class Entry:
        entry_id = "test"
        options = {}
        data = {"heater_name": "Test", "temperature_sensor": "sensor.room", "power_usage": "sensor.watts",
                "min_temp": 10.0, "max_temp": 50.0, "default_temp": 35.0}

    class Config:
        units = METRIC_SYSTEM

    hass = FakeHass()
    hass.config = Config()
    heater = climate.MyHeaterClimate(hass, Entry())
    heater.hass = hass
    heater.entity_id = "climate.test"
    attrs = heater.state_attributes
    caps = heater.capability_attributes
    check(f"Home Assistant {HA_VERSION}: state shows target 35 and room 21.5",
          attrs.get("temperature") == 35 and attrs.get("current_temperature") == 21.5)
    check(f"Home Assistant {HA_VERSION}: limits 10 to 50", caps.get("min_temp") == 10 and caps.get("max_temp") == 50)
    # Read the way this Home Assistant reads it: the new name where it exists
    unit_name = "native_temperature_unit" if hasattr(climate.ClimateEntity, "native_temperature_unit") else "temperature_unit"
    check(f"Home Assistant {HA_VERSION}: unit is °C ({unit_name})", getattr(heater, unit_name) == "°C")
    heater._target_temp = 28.0
    check(f"Home Assistant {HA_VERSION}: a new target shows in the state",
          heater.state_attributes.get("temperature") == 28)
    deprecated = [m for m in capture.messages if "deprecated" in m]
    for m in deprecated:
        print("   log:", m)
    check(f"Home Assistant {HA_VERSION}: no deprecation warning in the log", not deprecated)

print("RESULT", "OK" if all(ok) else "FAILED")
sys.exit(0 if all(ok) else 1)
