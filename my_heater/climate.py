# climate.py

import asyncio
from datetime import datetime, timedelta, timezone
import logging

# Core Home Assistant components
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature
from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant, callback, Event, State # Added State for type hinting
from homeassistant.helpers.entity_platform import AddEntitiesCallback
# Event helpers
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers import entity_registry as er
# State restoration helper
from homeassistant.helpers.restore_state import RestoreEntity # Use RestoreEntity for state restoration capabilities
from homeassistant.helpers.storage import Store

# Local constants
from .const import (
    DOMAIN,
    CONF_POWER_THRESHOLD,
    CONF_IDLE_OFF_MINUTES,
    CONF_TEMP_MAINTENANCE,
    CONF_MODE_BUTTON,
    DEFAULT_POWER_THRESHOLD,
    DEFAULT_IDLE_OFF_MINUTES,
)

_LOGGER = logging.getLogger(__name__)

# --- Configuration Constants ---
MONITORING_INTERVAL_SECONDS = 30   # How often to check timer / idle / temp in HEAT mode
# Off or just resting? The heater stops on its own thermostat once the room is warm,
# and the plug reads 0 W then, exactly as when it is off. The room temperature tells
# them apart (bathroom, 2026-10-28): resting, it reheats once the room falls only
# 0.1-0.4 deg below its peak; switched off, the room kept falling (32.2 -> 28.2 in
# 2.5 h). So: no heating and the room ROOM_DROP_OFF below its peak since the last
# heating = off. With a room reading, the time-only idle-off waits this long instead.
# 2026-11-04/05 (parents, on all night): rests of 57-151 min, the room fell up to 1.2
# below the peak before each reheat, and 1.0 showed OFF for most of them.
ROOM_DROP_OFF = 2.0
# On/off requests within this many seconds of our last IR command are folded into
# one: the plug shows the result 20-30 s late, so taps arrive before anyone can
# see the first one worked, and every extra toggle flips the heater the other way
# (2026-11-01 21:33-21:39: 11 presses, 3 toggles in 4 s).
COALESCE_SECONDS = 40
# A house power cut: the HA box booted this recently before the entity started (the HA
# container shares the host kernel, so /proc/uptime is the host's). After a cut the
# heater comes back in fan only and ignores the bars key until a temperature key is
# pressed (Nir, 11-04 and again 11-12), so the first HEAT after one presses that key first.
POWER_CUT_UPTIME_SECONDS = 900
POWER_CUT_UNKNOWN_HOURS = 6        # last heating unknown: a boot this recent still counts
IDLE_OFF_WITH_ROOM_TEMP_MINUTES = 180
TEMP_MAINTENANCE_INTERVAL_SECONDS = 120  # Min gap between temp-maintenance IR presses
SCENE_ACTIVATION_DELAY = 1.0     # Short delay after activating some scenes
# After WE send an IR command the heater needs time to react and the plug needs time
# to report it. Real capture (2026-10-27): after "off" the heater draws ~21 W for
# 20-35 s while it winds down, and the plug reports the drop up to ~36 s later.
# Power readings inside this window are never used to guess the heater's state.
COMMAND_SETTLE_SECONDS = 90
# Auto-ON double check: a high reading must still be high this long after it was seen.
AUTO_ON_CONFIRM_SECONDS = 20
# OFF double check: after the OFF toggle, power must be below the threshold by then.
OFF_VERIFY_SECONDS = 90
OFF_VERIFY_RETRIES = 1           # Extra OFF toggles if the heater is still drawing power
# A toggle the IR blaster did not take (unpowered, off the network) never reached the
# heater, so it does not use up the one retry above: it is sent again once the blaster
# is back. 2026-11-25: the timer's OFF did not land, the retry 90 s later met a blaster
# whose USB had just been switched off for 3 minutes, and the heater ran 55 minutes more.
OFF_SEND_FAIL_RETRIES = 10
OFF_SEND_FAIL_WAIT_SECONDS = 60
# The timer's OFF failed for good (heater shown as on again): the timer comes back this
# soon instead of granting a whole new period.
TIMER_OFF_FAILED_RETRY_MINUTES = 10
# After a timer OFF pressed while the plug read ~0 W: a resting heater goes off and stays
# quiet, an already-off one turns ON and heats. Its first burst can be over in ~65 s and
# the plug reports ~20-30 s late, so watch the whole time rather than look once.
TIMER_OFF_WATCH_SECONDS = 120
TIMER_OFF_WATCH_POLL_SECONDS = 5
# Fan-only mode (parents heater, 2026-10-30): the remote's bars button cycles
# low heat (~950 W) -> high heat (~1860 W) -> fan only (~22 W) -> low heat, and the
# plug shows each press 18-30 s later. The fan alone draws about what the wind-down
# tail after OFF does (~21 W), but it holds: the tail lasted 11-41 s in every
# capture (10-27/10-28), so a fan-band reading held FAN_CONFIRM_SECONDS is fan mode.
FAN_MIN_WATTS = 10
FAN_MAX_WATTS = 60
FAN_CONFIRM_SECONDS = 60
MODE_STEP_SECONDS = 45           # wait after each mode press before reading the plug
# A 0 W reading right after our IR is the plug not having reported yet, not proof
# of heat: after a power cut the plug is still reconnecting and reports late, and
# the heater itself comes back in fan only (Nir, 2026-11-04). Wait this much longer
# for a reading that arrived after the press.
MODE_FRESH_WAIT_SECONDS = 90
MODE_FRESH_POLL_SECONDS = 15
# A press sometimes moves the heater two levels (the IR lands twice: 10-30, high ->
# fan -> low within ~15 s on both bathroom heaters), so allow two full turns.
MODE_MAX_PRESSES = 6
# The bars key is the HOTBOX KPT-2000B power level: 1 = fan only, 2 = half heat
# (~1 kW), 3 = full heat (~2 kW). Watts at or above this read as level 3.
FULL_HEAT_WATTS = 1500
FAN_STOPPED_PASSES = 2           # monitor passes at ~0 W before FAN_ONLY shows OFF
# Switched to HEAT while the heater's own dial is below the temperature it senses (Nir,
# 2026-11-17: room 25, dial 23): it blows once and stops, nothing heats. Parents heater
# that evening: 904 W 19:38:08-19:39:14, then 0 W. So during the warm-up, press
# temperature up once every WAKE_NUDGE_INTERVAL_SECONDS while it does not heat.
# A heater that works heats longer than that first blow (10-28 bathroom: runs of 131 and
# 156 s before each rest), or heats a second time. Either ends the warm-up for this
# session: later rests are the thermostat at its target and must never push the dial up
# (the old temperature maintenance pressed UP ~35 times in a row, 2026-10-27).
WAKE_NUDGE_IDLE_SECONDS = 120     # no heating for this long before a press
WAKE_NUDGE_INTERVAL_SECONDS = 120 # one press per 2 minutes (Nir)
WAKE_NUDGE_MAX_PRESSES = 10
WAKE_NUDGE_STEPS = 1              # dial steps per nudge. Nir 12-04 evening: only 2 quick presses (the wake press + one degree); it was 2
# Nir 12-04: the auto-off timer started from zero again and again. The integration decided by itself that the
# heater was off (room cooled while it rested, or a Home Assistant restart found it resting) and then saw it
# heat again, which started a new timer. Now a heater seen heating again within this long of such a guess
# was never off: the old timer goes on. A real OFF command or the timer's own OFF do not carry anything.
TIMER_CARRY_MINUTES = 20
TIMER_CARRY_REASONS = ("room_cooling", "no_heating", "fan_stopped", "already_off")
STARTUP_GRACE_SECONDS = 300       # no temperature-up press this soon after Home Assistant starts: the plug has not reported yet,
                                  # so a heater that heats looked idle and got +2 at 18:53 on 12-04 (Nir: never raise while it works)
# The heater's display sleeps: the first temperature key after a pause only wakes it and
# shows the setting; only the next presses change it (proven live 2026-11-19 on the
# parents heater: 10 single presses 2 min apart did nothing, 3 presses 1.5 s apart heated
# at once; the old cloud scene did nothing alone either). So a run of temperature presses
# starts with one wake press unless a temperature key went out within DISPLAY_AWAKE_SECONDS.
DISPLAY_AWAKE_SECONDS = 4
# After a house power cut the heater's own dial comes back at this (Nir, 12-02), whatever
# it was before. The integration then presses the keys to bring it to the chosen target.
POWER_CUT_DIAL = 23
# Temperature key presses for one degree on the heater's dial (after the wake press).
PRESSES_PER_DEGREE = 1
TEMP_KEY_GAP_SECONDS = 1.0      # 1.5 was proven live 11-19; 12-04 one press of nine was lost (display asleep again?), Nir chose 1.0
WAKE_NUDGE_WINDOW_MINUTES = 30    # only this soon after HEAT started
# The dial is never pushed more than this above the chosen target (Nir, 12-04: the parents
# heater was pushed 16 above a target of 30 and heated for 26 minutes without a rest).
MAX_DIAL_ABOVE_TARGET = 5
# Temperature maintenance lowers the dial while the room is too warm, at most this far
# below the chosen target (12-10).
MAX_DIAL_BELOW_TARGET = 5
# Why the heater's dial is taken to be back at POWER_CUT_DIAL. Only these are seen on the
# heater itself; a reset pending for any other reason (or none saved) is dropped, never pressed.
# 12-10 23:03: Supervisor rebooted the box on purpose (Core stopped cleanly); the short uptime
# was taken for a house power cut, all three heaters got "dial at 23", and the parents heater,
# heating at 35 all along, was pressed up 12 more (display 44).
DIAL_RESET_SEEN = ("plug", "fan")
# The dial is also kept in its own file, written after every press: Home Assistant writes
# the restore state only every 15 minutes and at a clean stop.
DIAL_STORE_VERSION = 1
WARMED_UP_SECONDS = 90           # 11-17 blow was 66 s
# Extending the auto-off timer (Nir, 12-10): the extension button adds this much, and all
# extensions of one session together go no further than TIMER_EXTEND_MAX_MINUTES.
TIMER_EXTEND_MINUTES = 15
# The dial is lower than Home Assistant believes (12-11 22:05, kids heater: HA said 35, the
# heater stopped by itself at a room of 20.9 and again at 23.1). Nothing on the plug showed
# why. A heater that rests (no heating for 2 min) with the room DIAL_LOW_GAP or more below the
# believed dial and below the target, after heating this session, gets temperature-up presses
# that do not move the believed dial: up to DIAL_CATCH_UP_BURST at once, one burst per
# maintenance interval, at most DIAL_CATCH_UP_MAX per session.
# The parents heater at dial 38 never fully stopped below a room of 32.6 (12-11 18:16-18:46).
DIAL_LOW_GAP = 6
DIAL_CATCH_UP_MAX = 12
DIAL_CATCH_UP_BURST = 6
TIMER_EXTEND_MAX_MINUTES = 30   # Nir 12-11: at most 2 presses (2 x 15 min) per session

async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback
):
    """Set up climate entities for My Heater from config entry."""
    _LOGGER.debug(
        "Setting up My Heater climate entity. Config Data: %s, Options: %s",
        config_entry.data,
        config_entry.options,
    )
    # Check for essential keys before proceeding
    if "power_usage" not in config_entry.data:
         _LOGGER.error(
             "Configuration data is missing 'power_usage' key/value. "
             "This is required for power monitoring and auto-on features. "
             "Please remove and re-add the integration."
         )
         return False # Indicate setup failure

    entity = MyHeaterClimate(hass=hass, config_entry=config_entry)
    # the extension button (button.py) finds its heater here
    hass.data.setdefault(DOMAIN, {}).setdefault("entities", {})[config_entry.entry_id] = entity
    async_add_entities([entity])


# Inherit from RestoreEntity to enable state restoration
def _host_uptime():
    """Seconds since the host booted, or None (the HA container shares the host kernel)."""
    try:
        with open("/proc/uptime", encoding="ascii") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


class MyHeaterClimate(ClimateEntity, RestoreEntity):
    """Representation of My Heater as a climate entity with state restoration."""

    # Home Assistant 2026.11 renamed the climate temperature members to native_* and
    # stops serving the old names in 2027.11. Both names are provided, so the entity
    # works before and after 2026.11 (README, 12-12).
    _attr_temperature_unit = "°C"
    _attr_native_temperature_unit = "°C"
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_has_entity_name = True

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
    ):
        """Initialize the My Heater climate entity."""
        self._hass = hass
        self.config_entry = config_entry

        # --- Extract configuration from config_entry ---
        # Use .get for safer access, though name is usually set
        self._attr_name = self.config_entry.data.get("heater_name", "My Heater")
        self._temperature_sensor = self.config_entry.data["temperature_sensor"]

        # Options can replace it (10-30: the downstairs entry pointed at a localtuya
        # sensor reading 10x the real watts)
        self._power_usage_sensor = self._option("power_usage", None)
        # Basic validation (more robust check happens in async_setup_entry)
        if not self._power_usage_sensor:
             _LOGGER.warning("%s: Power sensor ID is missing in config data.", self._attr_name)

        # Store min/max/default temps from config
        self._attr_min_temp = self.config_entry.data["min_temp"]
        self._attr_max_temp = self.config_entry.data["max_temp"]
        # Optional mode button: with it the heater also offers fan only
        self._mode_button = self._option(CONF_MODE_BUTTON, None)
        self._attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT] + ([HVACMode.FAN_ONLY] if self._mode_button else [])
        self._default_temp = self.config_entry.data["default_temp"] # Store default separately

        # --- Entity State (initialized here, potentially overridden by restoration) ---
        self._attr_hvac_mode = HVACMode.OFF
        self._target_temp = self._default_temp # Initialize with default

        # --- Internal State Management ---
        self._monitoring_task = None        # Holds the asyncio task for monitoring
        self._verify_task = None            # OFF double-check after an OFF toggle
        self._confirm_task = None           # Auto-ON double-check after a high reading
        self._mode_task = None              # Presses the mode button until the plug agrees
        self._fan_confirm_task = None       # Fan-mode double-check after a fan-band reading
        self._fan_zero_passes = 0           # Monitor passes at ~0 W while in FAN_ONLY
        self._heat_start_time = None        # When heating started (for timer)
        self._timer_extra = 0               # minutes added to the timer this session (async_extend_timer)
        self._options_listener_remove = None # To unsubscribe from options updates
        self.last_mode_change_time = None   # Track last mode change for cooldowns
        self._last_command_time = None      # Last time WE sent the on/off IR toggle
        self._last_heating_seen = None      # Last time the plug showed real heating
        self._last_running_seen = None      # Last time the PLUG showed heat or fan (never set by a command)
        self._last_power_event = None       # Last time the plug reported any reading
        self._heat_unverified = False       # HEAT stepping ended before the plug showed the result
        self._pending_mode = None           # Latest on/off request held back (see COALESCE_SECONDS)
        self._pending_task = None           # Applies _pending_mode once the heater has settled
        self._applying_pending = False
        self._rest_peak_temp = None         # Warmest room reading since heating last stopped
        self._power_cut_suspected = False   # Box booted with the entity (house power cut); cleared by real heating
        self._last_maintenance_time = None  # Last temp-maintenance IR press
        self._last_temp_key_time = None     # Last temperature key sent (the display stays awake briefly)
        self._wake_presses = 0              # Temperature-up presses of this warm-up (see WAKE_NUDGE_*)
        self._boot_time = datetime.now(timezone.utc)   # see STARTUP_GRACE_SECONDS
        self._carry_start = None            # timer start of the run we guessed was over (see TIMER_CARRY_MINUTES)
        self._carry_off_time = None         # when we guessed it
        self._last_wake_time = None
        # How far the heater's own dial is from the target the user chose (degrees, + above).
        # The shown target is the user's choice and the integration never changes it (Nir,
        # 12-02): a wake nudge leaves the dial above it, a power cut leaves the dial at
        # POWER_CUT_DIAL, and _dial_sync presses the keys until the two agree again.
        self._dial_extra = 0
        # True when a negative _dial_extra means "the heater's dial fell back to
        # POWER_CUT_DIAL" (to be pressed back up by _dial_sync). False when temperature
        # maintenance lowered the dial on purpose: that is never pressed back (12-10: the
        # two undid each other every 2.5 minutes, down then up, while the heater worked).
        self._dial_reset_pending = False
        self._dial_reset_origin = None      # one of DIAL_RESET_SEEN while a reset is pending
        self._dial_store = None             # see DIAL_STORE_VERSION
        self._catch_up_presses = 0          # this session, see DIAL_LOW_GAP
        self._dial_saved = None             # what the store holds (saves only on a change)
        self._dial_synced_at = None         # when _dial_sync last finished (see _step_mode_to)
        self._warmed_up = False             # A heating run of WARMED_UP_SECONDS seen this session
        self._heat_run_start = None         # Start of the current unbroken heating run
        self._heat_runs = 0                 # Heating runs finished this session
        self._last_sync_reason = None       # Why the mode last changed without a user command
        self._power_sensor_listener_remove = None # To unsubscribe from power sensor updates
        self._plug_switch_listener_remove = None  # To unsubscribe from the plug's own switch

        # --- Unique ID ---
        # Ensure a unique ID based on the config entry for persistence
        self._attr_unique_id = f"{config_entry.entry_id}_climate"


    # --- Helper Properties for Options ---
    def _option(self, key, default):
        """Return an option value: options -> data -> default."""
        return self.config_entry.options.get(key, self.config_entry.data.get(key, default))

    # The IR keys: a scene (Tuya cloud) or a button (e.g. tuya_local_ir, sent on the
    # LAN). Options can replace the ones chosen at setup.
    @property
    def _scene_turn_on_off(self):
        return self._option("scene_turn_on_off", None)

    @property
    def _temperature_up_scene(self):
        return self._option("temperature_up_scene", None)

    @property
    def _temperature_down_scene(self):
        return self._option("temperature_down_scene", None)

    @property
    def _timer_duration_minutes(self) -> int:
        """Return the configured timer duration in minutes."""
        return self._option("timer", 0)

    @property
    def _timer_limit_minutes(self) -> int:
        """When the timer presses OFF, counted from heat_started: the option plus any extension."""
        return self._timer_duration_minutes + self._timer_extra if self._timer_duration_minutes > 0 else 0

    async def async_extend_timer(self, minutes=TIMER_EXTEND_MINUTES):
        """Give the running heater more time before the auto-off timer (Nir, 12-10). No IR is sent."""
        if (self._attr_hvac_mode == HVACMode.OFF or self._heat_start_time is None
                or self._timer_duration_minutes <= 0):
            _LOGGER.info("%s: extension asked while %s with no running timer: nothing to extend.",
                         self.entity_id, self._attr_hvac_mode)
            return
        added = max(0, min(int(minutes), TIMER_EXTEND_MAX_MINUTES - self._timer_extra))
        self._timer_extra += added
        _LOGGER.info("%s: timer extended by %d min (%d in all this session).", self.entity_id, added,
                     self._timer_extra)
        self.async_write_ha_state()

    @property
    def _power_threshold(self) -> float:
        """Watts above which the heater is really heating (not winding down)."""
        return float(self._option(CONF_POWER_THRESHOLD, DEFAULT_POWER_THRESHOLD))

    @property
    def _idle_off_minutes(self) -> int:
        """Minutes in HEAT without any heating before the heater is treated as off."""
        return int(self._option(CONF_IDLE_OFF_MINUTES, DEFAULT_IDLE_OFF_MINUTES))

    @property
    def _temp_maintenance_enabled(self) -> bool:
        """Whether the monitor may press the UP/DOWN scenes on its own."""
        return bool(self._option(CONF_TEMP_MAINTENANCE, False))

    # --- Standard Properties ---
    @property
    def target_temperature(self):
        """The chosen target, under the name Home Assistant reads before 2026.11."""
        return self._target_temp

    @property
    def native_target_temperature(self):
        """The chosen target, under the name Home Assistant reads from 2026.11."""
        return self._target_temp

    @property
    def current_temperature(self):
        """The room temperature, under the name Home Assistant reads before 2026.11."""
        return self.native_current_temperature

    @property
    def native_current_temperature(self):
        """Get the current temperature from the sensor."""
        if not self._temperature_sensor: return None
        sensor_state = self._hass.states.get(self._temperature_sensor)
        if sensor_state and sensor_state.state not in (None, "unknown", "unavailable"):
            try:
                return float(sensor_state.state)
            except (ValueError, TypeError):
                _LOGGER.warning(
                    "%s: Sensor %s returned invalid temperature: %s",
                    self.entity_id, self._temperature_sensor, sensor_state.state,
                )
        return None

    @property
    def current_power_usage(self):
        """Get the current power usage from the sensor, in watts."""
        if not self._power_usage_sensor: return None
        return self._power_watts(self._hass.states.get(self._power_usage_sensor))

    def _power_watts(self, sensor_state: State | None):
        """Convert a power sensor state to watts (kW sensors are scaled up)."""
        if sensor_state and sensor_state.state not in (None, "unknown", "unavailable"):
            try:
                value = float(sensor_state.state)
            except (ValueError, TypeError):
                _LOGGER.warning(
                    "%s: Power usage sensor %s returned invalid value: %s",
                    self.entity_id, self._power_usage_sensor, sensor_state.state,
                )
                return None
            if sensor_state.attributes.get("unit_of_measurement") == "kW":
                value *= 1000
            return value
        return None

    def _is_heating(self, power) -> bool:
        """True only for a reading that proves the heating element is on."""
        return power is not None and power >= self._power_threshold

    def _is_fan(self, power) -> bool:
        """True for a reading in the fan-only band (only with a mode button)."""
        return bool(self._mode_button) and power is not None and FAN_MIN_WATTS <= power <= FAN_MAX_WATTS

    def _stepping_mode(self) -> bool:
        """True while we are pressing the mode button towards a target mode."""
        return self._mode_task is not None and not self._mode_task.done()

    def _in_settle_window(self, now=None) -> bool:
        """True while the heater may still be reacting to our last IR toggle."""
        if self._last_command_time is None:
            return False
        now = now or datetime.now(timezone.utc)
        return (now - self._last_command_time).total_seconds() < COMMAND_SETTLE_SECONDS

    @property
    def hvac_action(self):
        """What the heater is doing now, read from the plug."""
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        power = self.current_power_usage
        if self._is_heating(power):
            return HVACAction.HEATING
        if self._attr_hvac_mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        return HVACAction.IDLE

    @property
    def target_temperature_step(self):
        """Return the supported step for temperature adjustment."""
        return 1.0

    @property
    def extra_state_attributes(self):
        """Expose what the integration believes and why, for troubleshooting."""
        return {
            "power_threshold": self._power_threshold,
            "last_heating_seen": self._last_heating_seen.isoformat() if self._last_heating_seen else None,
            "rest_peak_temperature": self._rest_peak_temp,
            # Saved with the state, so a restart resumes the timer instead of restarting it
            "heat_started": self._heat_start_time.isoformat() if self._heat_start_time else None,
            # For the dashboard: when the auto-off timer will press OFF
            "timer_ends": ((self._heat_start_time + timedelta(minutes=self._timer_limit_minutes)).isoformat()
                           if self._heat_start_time and self._timer_duration_minutes > 0
                           and self._attr_hvac_mode != HVACMode.OFF else None),
            "timer_minutes": self._timer_duration_minutes,
            # Saved with the state: minutes the extension button added this session
            "timer_extra_minutes": self._timer_extra,
            # Saved with the state: see TIMER_CARRY_MINUTES
            "timer_carry_start": self._carry_start.isoformat() if self._carry_start else None,
            "timer_carry_off": self._carry_off_time.isoformat() if self._carry_off_time else None,
            "last_command": self._last_command_time.isoformat() if self._last_command_time else None,
            "last_sync_reason": self._last_sync_reason,
            "pending_mode": self._pending_mode,
            "power_level": self._power_level(self.current_power_usage),
            # Saved with the state: survives more restarts until the heater is seen heating
            "power_cut_suspected": self._power_cut_suspected,
            # Saved with the state: a restart mid-session must not nudge a resting heater
            "warmed_up": self._warmed_up,
            "wake_presses": self._wake_presses,
            # Saved with the state: how far the heater's dial is above the shown target
            "dial_extra": self._dial_extra,
            "dial_reset_pending": self._dial_reset_pending,
            "dial_reset_origin": self._dial_reset_origin,
        }

    def async_write_ha_state(self) -> None:
        """Write the state, and the dial to its own store when it changed (see DIAL_STORE_VERSION)."""
        super().async_write_ha_state()
        self._save_dial()

    def _save_dial(self) -> None:
        if self._dial_store is None:
            return
        data = {"dial_extra": self._dial_extra, "dial_reset_pending": self._dial_reset_pending,
                "dial_reset_origin": self._dial_reset_origin}
        if data == self._dial_saved:
            return
        self._dial_saved = data
        self.hass.async_create_task(self._dial_store.async_save(dict(data)))

    def _restored_dial(self, saved):
        """The dial state to start with, from what was saved (the store, else the restore state).

        A pending reset comes back only when it was seen on the heater (DIAL_RESET_SEEN): a guess,
        or a state saved before origins existed, is dropped and costs no presses.
        """
        try:
            extra = int((saved or {}).get("dial_extra") or 0)
        except (TypeError, ValueError):
            extra = 0
        pending = bool((saved or {}).get("dial_reset_pending")) and extra < 0
        origin = (saved or {}).get("dial_reset_origin") if pending else None
        if pending and origin not in DIAL_RESET_SEEN:
            _LOGGER.info("%s: a dial reset of %d was saved without being seen on the heater (%s): dropped, "
                         "no presses.", self.entity_id, extra, origin)
            return 0, False, None
        return extra, pending, origin

    def _power_level(self, power):
        """Bars level read from the plug: 1 fan, 2 half heat, 3 full heat (None at rest/off)."""
        if not self._mode_button or power is None:
            return None
        if self._is_fan(power):
            return 1
        if self._is_heating(power):
            return 3 if power >= FULL_HEAT_WATTS else 2
        return None


    # --- Core Methods ---
    async def async_set_hvac_mode(self, hvac_mode):
        """Set the HVAC mode via Home Assistant service call."""
        now = datetime.now(timezone.utc)
        current_mode = self._attr_hvac_mode

        _LOGGER.debug("%s: async_set_hvac_mode called: requested=%s, current=%s", self.entity_id, hvac_mode, current_mode)

        # Taps right after our own IR command: keep only the latest and apply it once
        # the plug can show what the heater really did (see COALESCE_SECONDS).
        if not self._applying_pending and self._last_command_time is not None:
            since = (now - self._last_command_time).total_seconds()
            if since < COALESCE_SECONDS:
                self._pending_mode = hvac_mode
                if self._pending_task is None or self._pending_task.done():
                    self._pending_task = self.hass.async_create_task(self._apply_pending())
                _LOGGER.info("%s: %s requested %.0f s after the last IR command; held until the heater settles.",
                             self.entity_id, hvac_mode, since)
                self.async_write_ha_state()
                return

        if hvac_mode == current_mode:
             _LOGGER.debug("%s: Requested HVAC mode %s is already active.", self.entity_id, hvac_mode)
             return

        # Stop any existing monitoring / double-check tasks before changing mode
        await self._stop_monitoring_task()
        self._cancel_task("_verify_task")
        self._cancel_task("_confirm_task")
        self._cancel_task("_mode_task")
        self._cancel_task("_fan_confirm_task")
        scene_activated = False

        if hvac_mode == HVACMode.HEAT:
            _LOGGER.debug("%s: Attempting to switch to HEAT mode.", self.entity_id)
            # Simple cooldown to prevent rapid toggling via UI/automation
            if (
                self.last_mode_change_time is not None
                and self.last_mode_change_time > now - timedelta(seconds=10)
            ):
                _LOGGER.debug("%s: Mode changed recently, delaying 10s before switching to HEAT.", self.entity_id)
                await asyncio.sleep(10)

            power = self.current_power_usage
            _LOGGER.debug("%s: Checking power usage for HEAT mode switch: value=%s, threshold=%s", self.entity_id, power, self._power_threshold)

            # Already on in fan only: the toggle would switch it OFF, step the mode instead
            if current_mode == HVACMode.FAN_ONLY:
                 _LOGGER.debug("%s: In FAN_ONLY. Stepping the mode to heat, no toggle.", self.entity_id)
            # Send the toggle unless the plug proves the heater is already heating
            elif self._is_heating(power):
                 _LOGGER.debug("%s: Power usage (%.2f) >= threshold (%s). Assuming ON. Skipping scene activation.", self.entity_id, power, self._power_threshold)
            else:
                 _LOGGER.debug("%s: Power usage low/unknown. Activating ON/OFF scene for HEAT.", self.entity_id)
                 scene_activated = await self._send_toggle("turn ON for HEAT")
                 if scene_activated: await asyncio.sleep(SCENE_ACTIVATION_DELAY)

            # Set internal state and start monitoring
            now = datetime.now(timezone.utc)
            self._attr_hvac_mode = HVACMode.HEAT
            if current_mode != HVACMode.FAN_ONLY or self._heat_start_time is None:
                self._heat_start_time = now # Record start time for timer (fan -> heat keeps it)
                self._timer_extra = 0
                self._reset_warm_up()
            self._rest_peak_temp = None  # a peak from an earlier session must not count
            self._last_heating_seen = now # Idle-off counts from here
            self.last_mode_change_time = now # Record mode change time
            self._last_sync_reason = None
            if self._mode_button and (current_mode == HVACMode.FAN_ONLY or scene_activated):
                # Switched on, the heater resumes its last mode, which may be fan only
                self._mode_task = self.hass.async_create_task(
                    self._step_mode_to(HVACMode.HEAT, wait_first=scene_activated))
            # After the mode task (Nir 12-07): the monitor starts eagerly, and its first pass ran
            # _dial_sync before the step existed; its wake press met the step's press in the same
            # millisecond and one degree was lost (35 asked, 34 on the heater).
            await self._start_monitoring_task()
            _LOGGER.info("%s: Set HVAC mode to HEAT. Monitoring task started. Scene activated: %s", self.entity_id, scene_activated)

        elif hvac_mode == HVACMode.OFF:
            _LOGGER.debug("%s: Attempting to switch to OFF mode.", self.entity_id)
            scene_activated = await self._send_toggle("turn OFF")
            self._attr_hvac_mode = HVACMode.OFF
            self._heat_start_time = None # Clear timer start time
            self._timer_extra = 0
            self.last_mode_change_time = datetime.now(timezone.utc) # Record mode change time
            self._last_sync_reason = None
            # Double check in the background that the heater really stopped
            self._verify_task = self.hass.async_create_task(self._verify_off("manual OFF"))
            _LOGGER.info("%s: Set HVAC mode to OFF. OFF verification scheduled. Scene activated: %s", self.entity_id, scene_activated)

        elif hvac_mode == HVACMode.FAN_ONLY and self._mode_button:
            power = self.current_power_usage
            switched_on = False
            if current_mode == HVACMode.OFF and not self._is_heating(power) and not self._is_fan(power):
                switched_on = await self._send_toggle("turn ON for FAN")
            now = datetime.now(timezone.utc)
            self._attr_hvac_mode = HVACMode.FAN_ONLY
            if self._heat_start_time is None:
                self._heat_start_time = now # The timer covers fan only too
                self._timer_extra = 0
            self.last_mode_change_time = now
            self._last_sync_reason = None
            self._fan_zero_passes = 0
            self._mode_task = self.hass.async_create_task(
                self._step_mode_to(HVACMode.FAN_ONLY, wait_first=switched_on))
            await self._start_monitoring_task()
            _LOGGER.info("%s: Set HVAC mode to FAN_ONLY. Toggle sent: %s", self.entity_id, switched_on)

        else:
             _LOGGER.warning("%s: Unsupported HVAC mode requested: %s.", self.entity_id, hvac_mode)
             return

        # Update state in Home Assistant
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs):
        """Set the target temperature by activating scenes."""
        target_temp = kwargs.get(ATTR_TEMPERATURE)
        if target_temp is None: return

        # Validate temperature range
        if not (self._attr_min_temp <= target_temp <= self._attr_max_temp):
            _LOGGER.warning("%s: Target temp %.1f out of range (%.1f-%.1f)", self.entity_id, target_temp, self._attr_min_temp, self._attr_max_temp)
            return

        # Where the heater's dial is: the shown target plus what the wake nudge pressed
        current_target = max(self._attr_min_temp,
                             min(self._target_temp + self._dial_extra, self._attr_max_temp))
        # Calculate difference in whole steps
        difference = round(target_temp - current_target)

        if difference == 0:
            _LOGGER.debug("%s: Target temp %.1f already set.", self.entity_id, target_temp)
            # The dial is there already: show what was asked
            if self._target_temp != target_temp or self._dial_extra:
                 self._target_temp = target_temp
                 self._dial_extra = 0
                 self._dial_reset_pending = False
                 self._dial_reset_origin = None
                 self.async_write_ha_state()
            return

        # Determine scene and number of steps
        if difference > 0:
            scene, action, steps = self._temperature_up_scene, "increase", difference
        else: # difference < 0
            scene, action, steps = self._temperature_down_scene, "decrease", abs(difference)

        _LOGGER.debug("%s: Need to %s temperature by %d steps.", self.entity_id, action, steps)
        success_count = await self._press_temp_keys(scene, steps, f"{action} temp")

        # Update internal target temperature based on successful steps
        # This makes the UI reflect the change even if not all steps completed
        new_calculated_temp = current_target + success_count * (1 if difference > 0 else -1)
        # Clamp calculated temp to min/max just in case
        new_calculated_temp = max(self._attr_min_temp, min(self._attr_max_temp, new_calculated_temp))

        self._dial_extra = 0   # the dial and the shown target are the same again
        self._dial_reset_pending = False
        self._dial_reset_origin = None
        if success_count == steps:
            # If all steps succeeded, ensure it's exactly the requested target_temp
            self._target_temp = target_temp
            _LOGGER.debug("%s: Finished setting target temperature to: %.1f", self.entity_id, self._target_temp)
        else:
             # If steps failed, update to the partially achieved temperature
             self._target_temp = new_calculated_temp
             _LOGGER.warning(
                  "%s: Target temperature may not be %.1f due to scene activation errors (%d/%d steps succeeded). Set to %.1f.",
                  self.entity_id, target_temp, success_count, steps, self._target_temp
             )

        self.async_write_ha_state() # Update HA state with the final temperature


    # --- Task Management ---
    def _cancel_task(self, attr):
        """Cancel a helper task stored on self.<attr> (if it is not the caller)."""
        task = getattr(self, attr)
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
        setattr(self, attr, None)

    async def _start_monitoring_task(self):
        """Start the background monitoring task if not already running."""
        if self._monitoring_task is None or self._monitoring_task.done():
            _LOGGER.debug("%s: Creating and starting monitoring task.", self.entity_id)
            # A background task: start-up must not wait for a loop that runs while the heater is on
            # (2026-11-09: a plain task held HA's start-up ~20 min).
            self._monitoring_task = self.hass.async_create_background_task(
                self._monitor_power_and_temperature(), f"my_heater monitor {self.entity_id}")
        else:
             _LOGGER.debug("%s: Monitoring task already running or starting.", self.entity_id)

    async def _stop_monitoring_task(self):
        """Stop the background monitoring task gracefully."""
        if self._monitoring_task and not self._monitoring_task.done():
            if self._monitoring_task is asyncio.current_task():
                # Called from inside the monitor (timer/idle-off): it exits on its own
                self._monitoring_task = None
                return
            _LOGGER.debug("%s: Attempting to cancel monitoring task.", self.entity_id)
            self._monitoring_task.cancel()
            try:
                await asyncio.wait_for(self._monitoring_task, timeout=2)
            except asyncio.CancelledError:
                _LOGGER.debug("%s: Monitoring task cancelled successfully.", self.entity_id)
            except asyncio.TimeoutError:
                 _LOGGER.warning("%s: Monitoring task did not cancel within timeout.", self.entity_id)
            except Exception as e:
                 _LOGGER.error("%s: Error awaiting monitoring task cancellation: %s", self.entity_id, e)
            finally:
                 self._monitoring_task = None
        else:
             _LOGGER.debug("%s: No active monitoring task to stop.", self.entity_id)


    # --- OFF Double Check ---
    async def _verify_off(self, reason, pressed_at_rest=False):
        """After an OFF toggle, confirm with the plug that heating stopped.

        Only a reading at or above the threshold counts as "still on": the ~21 W
        wind-down tail and a heater idling on its own thermostat both read low.
        A missed IR command leaves the element drawing 1-2 kW, so a high reading
        after OFF_VERIFY_SECONDS proves the toggle did not land and is safe to resend.
        """
        try:
            if pressed_at_rest:
                waited = 0
                while waited < TIMER_OFF_WATCH_SECONDS:
                    await asyncio.sleep(TIMER_OFF_WATCH_POLL_SECONDS)
                    waited += TIMER_OFF_WATCH_POLL_SECONDS
                    if self._attr_hvac_mode != HVACMode.OFF:
                        return
                    if self._is_heating(self.current_power_usage):
                        _LOGGER.warning("%s: Heating started right after %s: the heater was already off "
                                        "and the toggle turned it on. Toggling again.", self.entity_id, reason)
                        await self._send_toggle(f"{reason} undo")
                        break
            for attempt in range(OFF_VERIFY_RETRIES + 1):
                await asyncio.sleep(OFF_VERIFY_SECONDS)
                if self._attr_hvac_mode != HVACMode.OFF:
                    return
                power = self.current_power_usage
                if not self._is_heating(power) and not self._is_fan(power):
                    _LOGGER.debug("%s: OFF verified after %s (power %s).", self.entity_id, reason, power)
                    return
                # A reading from before the toggle (late plug) is no reason to resend:
                # the resend would switch a heater that did go off back on. Nor is a
                # fan-band reading younger than the wind-down tail (up to ~41 s).
                waited = 0
                while waited < MODE_FRESH_WAIT_SECONDS and not (
                        self._fresh_reading()
                        and not (self._is_fan(self.current_power_usage)
                                 and (datetime.now(timezone.utc) - self._last_power_event).total_seconds() < FAN_CONFIRM_SECONDS)):
                    await asyncio.sleep(MODE_FRESH_POLL_SECONDS)
                    waited += MODE_FRESH_POLL_SECONDS
                    if self._attr_hvac_mode != HVACMode.OFF:
                        return
                power = self.current_power_usage
                if not self._is_heating(power) and not self._is_fan(power):
                    _LOGGER.debug("%s: OFF verified late after %s (power %s).", self.entity_id, reason, power)
                    return
                if attempt < OFF_VERIFY_RETRIES:
                    _LOGGER.warning(
                        "%s: Still drawing %.1f W %ds after %s. Sending OFF toggle again.",
                        self.entity_id, power, OFF_VERIFY_SECONDS, reason,
                    )
                    sent = await self._send_toggle(f"{reason} retry {attempt + 1}")
                    fails = 0
                    while not sent and fails < OFF_SEND_FAIL_RETRIES:
                        fails += 1
                        await asyncio.sleep(OFF_SEND_FAIL_WAIT_SECONDS)
                        if self._attr_hvac_mode != HVACMode.OFF:
                            return
                        power = self.current_power_usage
                        if not self._is_heating(power) and not self._is_fan(power):
                            _LOGGER.debug("%s: OFF verified while waiting for the IR blaster after %s (power %s).",
                                          self.entity_id, reason, power)
                            return
                        _LOGGER.warning("%s: The OFF toggle was not sent (IR blaster). Sending it again (%d/%d).",
                                        self.entity_id, fails, OFF_SEND_FAIL_RETRIES)
                        sent = await self._send_toggle(f"{reason} retry {attempt + 1} resend {fails}")
            # Still on after the retries: tell the truth instead of showing OFF
            still = HVACMode.FAN_ONLY if self._is_fan(power) else HVACMode.HEAT
            _LOGGER.error(
                "%s: Heater still drawing %.1f W after %d OFF attempts. Showing %s.",
                self.entity_id, power, OFF_VERIFY_RETRIES + 1, still,
            )
            self._sync_mode(still, "off_failed")
            timer_minutes = self._timer_limit_minutes
            if reason.startswith("timer") and timer_minutes > TIMER_OFF_FAILED_RETRY_MINUTES:
                # the timer already ran out once: try again soon, not after a whole new period
                self._heat_start_time = datetime.now(timezone.utc) - timedelta(
                    minutes=timer_minutes - TIMER_OFF_FAILED_RETRY_MINUTES)
                self.async_write_ha_state()
        except asyncio.CancelledError:
            pass


    # --- Mode Sync (no IR sent) ---
    async def _apply_pending(self):
        """Apply the latest held on/off request once COALESCE_SECONDS passed since our last IR."""
        try:
            while True:
                since = (datetime.now(timezone.utc) - self._last_command_time).total_seconds()                     if self._last_command_time else COALESCE_SECONDS
                if since >= COALESCE_SECONDS:
                    break
                await asyncio.sleep(COALESCE_SECONDS - since + 1)
            mode, self._pending_mode = self._pending_mode, None
            if mode is None or mode == self._attr_hvac_mode:
                self.async_write_ha_state()
                return
            if mode == HVACMode.OFF:
                power = self.current_power_usage
                running_now = power is not None and (self._is_heating(power) or self._is_fan(power))
                ran_since_command = (self._last_running_seen is not None and self._last_command_time is not None
                                     and self._last_running_seen > self._last_command_time)
                if power is not None and not running_now and not ran_since_command:
                    # Our last ON never reached the heater: it is off. A toggle would switch it ON.
                    await self._stop_monitoring_task()
                    for task in ("_verify_task", "_confirm_task", "_mode_task", "_fan_confirm_task"):
                        self._cancel_task(task)
                    self._sync_mode(HVACMode.OFF, "already_off")
                    return
            self._applying_pending = True
            try:
                await self.async_set_hvac_mode(mode)
            finally:
                self._applying_pending = False
        except asyncio.CancelledError:
            raise

    def _sync_mode(self, hvac_mode, reason):
        """Change the shown mode to match the real heater, without sending IR."""
        now = datetime.now(timezone.utc)
        self._attr_hvac_mode = hvac_mode
        self.last_mode_change_time = now
        self._last_sync_reason = reason
        self._rest_peak_temp = None
        self._fan_zero_passes = 0
        self._heat_unverified = False
        if hvac_mode in (HVACMode.HEAT, HVACMode.FAN_ONLY):
            if self._heat_start_time is None:
                if (reason in ("heating_detected", "fan_detected") and self._carry_start is not None
                        and self._carry_off_time is not None
                        and now - self._carry_off_time <= timedelta(minutes=TIMER_CARRY_MINUTES)):
                    self._heat_start_time = self._carry_start
                    _LOGGER.info("%s: on again %d s after it was taken to be off: the timer goes on from %s.",
                                 self.entity_id, (now - self._carry_off_time).total_seconds(), self._carry_start)
                else:
                    self._heat_start_time = now
                    self._timer_extra = 0
                    self._reset_warm_up()
            self._carry_start = self._carry_off_time = None
            if hvac_mode == HVACMode.HEAT:
                self._last_heating_seen = now
            self.hass.async_create_task(self._start_monitoring_task())
        else:
            if reason in TIMER_CARRY_REASONS and self._heat_start_time is not None:
                self._carry_start, self._carry_off_time = self._heat_start_time, now
            else:
                self._carry_start = self._carry_off_time = None
            self._heat_start_time = None
        _LOGGER.info("%s: Synced mode to %s (%s).", self.entity_id, hvac_mode, reason)
        self.async_write_ha_state()


    # --- Monitoring Task ---
    async def _monitor_power_and_temperature(self):
        """Background task for timer, idle-off detection and temperature maintenance while in HEAT mode."""
        _LOGGER.info("Monitoring task started for %s.", self.entity_id)
        try:
            while True:
                if self._attr_hvac_mode not in (HVACMode.HEAT, HVACMode.FAN_ONLY):
                    _LOGGER.info("%s: HVAC mode is now %s. Stopping monitoring task.", self.entity_id, self._attr_hvac_mode)
                    break
                fan_mode = self._attr_hvac_mode == HVACMode.FAN_ONLY

                now = datetime.now(timezone.utc)
                power = self.current_power_usage
                room = self.native_current_temperature
                if self._is_heating(power) or self._is_fan(power):
                    self._last_running_seen = now
                self._track_heat_run(now, power)
                if self._is_heating(power):
                    self._last_heating_seen = now
                    self._rest_peak_temp = None
                elif (room is not None and power is not None and not fan_mode
                      and not self._is_fan(power) and not self._in_settle_window(now)):
                    self._rest_peak_temp = room if self._rest_peak_temp is None else max(self._rest_peak_temp, room)

                # --- 1. Timer Check ---
                timer_duration_minutes = self._timer_limit_minutes
                if timer_duration_minutes > 0 and self._heat_start_time:
                    elapsed_seconds = (now - self._heat_start_time).total_seconds()
                    if elapsed_seconds >= timer_duration_minutes * 60:
                        # The plug can't tell a rest from off, and rests run past 2 h, so the
                        # timer always presses OFF: it must not leave a 2 kW heater on all night
                        # (2026-11-04/05). The key is a TOGGLE, so if the heater was already off
                        # this turns it on; _verify_off sees it heat and presses again.
                        pressed_at_rest = not self._is_heating(power) and not self._is_fan(power)
                        _LOGGER.info(
                            "%s: Timer expired (elapsed %.1fs >= %d min). Turning OFF.",
                            self.entity_id, elapsed_seconds, timer_duration_minutes
                        )
                        await self._send_toggle("timer expired turn OFF")
                        self._attr_hvac_mode = HVACMode.OFF
                        self._heat_start_time = None
                        self._timer_extra = 0
                        self.last_mode_change_time = datetime.now(timezone.utc)
                        self._last_sync_reason = "timer"
                        self.async_write_ha_state()
                        self._cancel_task("_verify_task")
                        self._verify_task = self.hass.async_create_task(self._verify_off("timer OFF", pressed_at_rest))
                        break

                # --- 1b. Fan only: the fan never rests, ~0 W means it was switched off ---
                if fan_mode:
                    if (power is not None and power < FAN_MIN_WATTS
                            and not self._in_settle_window(now) and not self._stepping_mode()):
                        self._fan_zero_passes += 1
                        if self._fan_zero_passes >= FAN_STOPPED_PASSES:
                            _LOGGER.info("%s: FAN_ONLY but %.1f W for %d checks. Heater is off; syncing to OFF without IR.",
                                         self.entity_id, power, self._fan_zero_passes)
                            self._sync_mode(HVACMode.OFF, "fan_stopped")
                            break
                    else:
                        self._fan_zero_passes = 0
                    await asyncio.sleep(MONITORING_INTERVAL_SECONDS)
                    continue

                # --- 2. Room-cooling Check: switched off outside HA (see ROOM_DROP_OFF) ---
                if (
                    self._rest_peak_temp is not None
                    and room is not None
                    and power is not None
                    and not self._is_heating(power)
                    and not self._is_fan(power)
                    and not self._in_settle_window(now)
                    and room <= self._rest_peak_temp - ROOM_DROP_OFF
                ):
                    _LOGGER.info(
                        "%s: Room %.1f is %.1f below its %.1f peak with no heating: a resting heater "
                        "would have reheated. Heater is off; syncing to OFF without IR.",
                        self.entity_id, room, self._rest_peak_temp - room, self._rest_peak_temp,
                    )
                    self._sync_mode(HVACMode.OFF, "room_cooling")
                    break

                # --- 3. Idle-Off Check (fallback): no heating for a long time ---
                # The heater's own thermostat pauses heating, and the plug reads 0 W
                # then, exactly as when the heater is off. The pauses grow as the room
                # warms: 9, 15, 19, 20, 20 min on 2026-10-28 (bathroom). The old 15 min
                # fired inside them and every re-detection restarted the timer, so the
                # 30-min timer never turned the heater off. Much longer than the
                # longest pause means it was switched off outside HA or lost power.
                idle_minutes = self._idle_off_minutes
                if idle_minutes > 0 and room is not None:
                    # The room rule decides; time alone only when the room stays flat
                    idle_minutes = max(idle_minutes, IDLE_OFF_WITH_ROOM_TEMP_MINUTES)
                if (
                    idle_minutes > 0
                    and self._last_heating_seen is not None
                    and not self._in_settle_window(now)
                    and power is not None
                    and not self._is_heating(power)
                    and not self._is_fan(power)
                    and (now - self._last_heating_seen) >= timedelta(minutes=idle_minutes)
                ):
                    _LOGGER.info(
                        "%s: No heating for %d min (power %.1f W). Heater is off; syncing to OFF without IR.",
                        self.entity_id, idle_minutes, power,
                    )
                    self._sync_mode(HVACMode.OFF, "no_heating")
                    break

                # --- 3b. Wake nudge: on in HEAT but the dial is below the room ---
                if self._dial_sync_due(power):
                    await self._dial_sync(power)
                elif self._wake_nudge_due(now, power):
                    await self._wake_nudge(now, power)

                # --- 4. Temperature Maintenance (opt-in) ---
                if self._temp_maintenance_enabled:
                    await self._maintain_temperature(now, power)

                await asyncio.sleep(MONITORING_INTERVAL_SECONDS)

        except asyncio.CancelledError:
            _LOGGER.info("%s: Monitoring task explicitly cancelled.", self.entity_id)
        except Exception as e:
            _LOGGER.exception("%s: Unhandled exception in monitoring task: %s", self.entity_id, e)
        finally:
            _LOGGER.info("%s: Monitoring task stopped.", self.entity_id)
            if self._monitoring_task is asyncio.current_task():
                self._monitoring_task = None

    def _reset_warm_up(self):
        """A new HEAT session: the dial may be below the room again."""
        self._wake_presses = 0
        self._last_wake_time = None
        self._warmed_up = False
        self._heat_run_start = None
        self._heat_runs = 0
        self._catch_up_presses = 0

    def _track_heat_run(self, now, power):
        """Follow heating runs: one of WARMED_UP_SECONDS, or a second one, ends the warm-up."""
        if power is None:
            return
        if self._is_heating(power):
            if self._heat_run_start is None:
                self._heat_run_start = now
                if self._heat_runs >= 1:
                    self._set_warmed_up("heats again on its own thermostat")
            elif (now - self._heat_run_start).total_seconds() >= WARMED_UP_SECONDS:
                self._set_warmed_up(f"heated {WARMED_UP_SECONDS} s without a break")
            return
        if self._heat_run_start is not None:
            # The run ended; the plug reports start and end with the same lag
            if (now - self._heat_run_start).total_seconds() >= WARMED_UP_SECONDS:
                self._set_warmed_up(f"heated {(now - self._heat_run_start).total_seconds():.0f} s")
            self._heat_runs += 1
            self._heat_run_start = None

    def _set_warmed_up(self, why):
        if self._warmed_up:
            return
        self._warmed_up = True
        _LOGGER.info("%s: Warmed up (%s): no more wake presses.", self.entity_id, why)
        self.async_write_ha_state()

    def _keys_just_pressed(self, now) -> bool:
        """A temperature key went out in the last WAKE_NUDGE_INTERVAL_SECONDS.

        One run of presses per interval, whoever sends it: on 12-04 the wake nudge (wake press + 1)
        and the maintenance press (+1, display still awake) ran in the same loop pass, so Nir
        saw 3 presses and +2 degrees instead of 2 presses and +1.
        """
        return (self._last_temp_key_time is not None
                and (now - self._last_temp_key_time).total_seconds() < WAKE_NUDGE_INTERVAL_SECONDS)

    def _booting(self, now) -> bool:
        """Home Assistant started a moment ago: the power reading is not to be trusted yet."""
        return (now - self._boot_time).total_seconds() < STARTUP_GRACE_SECONDS

    def _wake_nudge_due(self, now, power) -> bool:
        """In the warm-up, idle with the heater on: time for one temperature-up press."""
        return (
            self._attr_hvac_mode == HVACMode.HEAT
            and not self._warmed_up
            and self._wake_presses < WAKE_NUDGE_MAX_PRESSES
            and self._dial_extra < MAX_DIAL_ABOVE_TARGET
            # the heater's dial ends at its maximum: more presses do nothing (Nir, 12-10)
            and (self._target_temp is None
                 or self._target_temp + self._dial_extra < self._attr_max_temp)
            and not self._booting(now)
            and not self._keys_just_pressed(now)
            and self._heat_start_time is not None
            and (now - self._heat_start_time) <= timedelta(minutes=WAKE_NUDGE_WINDOW_MINUTES)
            # only while the room has not reached the target the user chose
            and (self.native_current_temperature is None or self._target_temp is None
                 or self.native_current_temperature < self._target_temp)
            and power is not None
            and not self._is_heating(power)
            and not self._is_fan(power)
            and self._last_heating_seen is not None
            and (now - self._last_heating_seen).total_seconds() >= WAKE_NUDGE_IDLE_SECONDS
            and (self._last_wake_time is None
                 or (now - self._last_wake_time).total_seconds() >= WAKE_NUDGE_INTERVAL_SECONDS)
            and not self._stepping_mode()
            and not self._in_settle_window(now)
            and (self._pending_task is None or self._pending_task.done())
        )

    async def _wake_nudge(self, now, power):
        """Press temperature up; the shown target stays what the user chose (see _dial_extra)."""
        self._wake_presses += 1
        self._last_wake_time = now
        _LOGGER.info("%s: HEAT but no heating for %d s (%.1f W, room %s): dial below the room? "
                     "Temperature up (%d/%d).", self.entity_id, (now - self._last_heating_seen).total_seconds(),
                     power, self.native_current_temperature, self._wake_presses, WAKE_NUDGE_MAX_PRESSES)
        done = await self._press_temp_keys(self._temperature_up_scene,
                                           max(1, min(WAKE_NUDGE_STEPS, MAX_DIAL_ABOVE_TARGET - self._dial_extra)),
                                           f"wake nudge ({self._wake_presses})")
        if done:
            dial = min(self._target_temp + self._dial_extra + done, self._attr_max_temp)
            self._dial_extra = round(dial - self._target_temp)
        self.async_write_ha_state()

    def _dial_sync_due(self, power) -> bool:
        """The heater's dial is not at the chosen target and can be pressed there now.

        Below the target (after a power cut): as soon as the heater is on, in fan or heat.
        Above it (after wake nudges): once it heats, so the nudges have done their work.
        """
        if (not self._dial_extra or power is None or self._attr_hvac_mode != HVACMode.HEAT
                or self._stepping_mode() or not (self._pending_task is None or self._pending_task.done())):
            return False
        if self._dial_extra < 0:
            # only a dial that fell back after a power cut / fan only is pressed back up;
            # one that temperature maintenance lowered stays where it was put
            return (self._dial_reset_pending and self._dial_reset_origin in DIAL_RESET_SEEN
                    and (self._is_heating(power) or self._is_fan(power)))
        # With temperature maintenance the dial is meant to sit above the target: that is
        # how the room is brought up to it, so it is not pressed back.
        return self._is_heating(power) and not self._temp_maintenance_enabled

    async def _dial_sync(self, power):
        """Press the temperature keys until the heater's dial is at the chosen target."""
        steps = abs(self._dial_extra)
        up = self._dial_extra < 0
        _LOGGER.info("%s: The dial is %d %s the chosen %.1f (%.1f W): temperature %s %d.", self.entity_id,
                     steps, "below" if up else "above", self._target_temp, power,
                     "up" if up else "down", steps)
        start = self._dial_extra

        def pressed(done):
            # counted and saved after every press: a restart in the middle must not press again
            self._dial_extra = start + (done if up else -done)
            if up and self._dial_extra >= 0:
                self._dial_reset_pending = False
                self._dial_reset_origin = None
            self.async_write_ha_state()

        await self._press_temp_keys(self._temperature_up_scene if up else self._temperature_down_scene,
                                    steps, "dial to target", on_press=pressed)
        self._dial_synced_at = datetime.now(timezone.utc)
        self.async_write_ha_state()

    async def _press_temp_keys(self, scene, steps, description, on_press=None) -> int:
        """Press a temperature key `steps` times and return how many went out.

        A sleeping display takes the first press as 'show the setting', so a run that does
        not follow another temperature press within DISPLAY_AWAKE_SECONDS starts with one
        extra wake press (it changes nothing on the heater).
        """
        now = datetime.now(timezone.utc)
        if (self._last_temp_key_time is None
                or (now - self._last_temp_key_time).total_seconds() > DISPLAY_AWAKE_SECONDS):
            if not await self._activate_scene(scene, f"{description}: wake the display"):
                return 0
            self._last_temp_key_time = datetime.now(timezone.utc)
            await asyncio.sleep(TEMP_KEY_GAP_SECONDS)
        done = 0
        presses = steps * PRESSES_PER_DEGREE     # steps are degrees on the dial
        for i in range(presses):
            if not await self._activate_scene(scene, f"{description} {i + 1}/{presses}"):
                _LOGGER.error("%s: %s stopped at press %d (key failed).", self.entity_id, description, i + 1)
                break
            done += 1
            self._last_temp_key_time = datetime.now(timezone.utc)
            if on_press is not None and done % PRESSES_PER_DEGREE == 0:
                on_press(done // PRESSES_PER_DEGREE)
            if i < presses - 1:
                await asyncio.sleep(TEMP_KEY_GAP_SECONDS)
        return done // PRESSES_PER_DEGREE

    async def _maintain_temperature(self, now, power):
        """Press UP/DOWN when the room is far from target (only if enabled in options).

        Off by default: when the target is the heater's own dial value (e.g. 43)
        rather than a room temperature, this pressed UP every 2 minutes forever.
        """
        if self._last_maintenance_time and (now - self._last_maintenance_time).total_seconds() < TEMP_MAINTENANCE_INTERVAL_SECONDS:
            return
        current_temp = self.native_current_temperature
        target_temp = self._target_temp
        if current_temp is None or target_temp is None or power is None:
            return
        # The target is the room temperature the user chose and is never changed here; the
        # heater's dial (target + _dial_extra) is the lever, and stays within the heater's range.
        difference = current_temp - target_temp
        dial = target_temp + self._dial_extra
        if self._stepping_mode() or not (self._pending_task is None or self._pending_task.done()):
            return
        if self._keys_just_pressed(datetime.now(timezone.utc)):
            return
        # "Rests" means no heating seen for a while: the plug reports late, and a heater that
        # has just started must not get a press (Nir, 12-02).
        rested = (self._last_heating_seen is None
                  or (now - self._last_heating_seen).total_seconds() >= WAKE_NUDGE_IDLE_SECONDS)
        if self._dial_catch_up_due(now, power, difference, rested):
            # the heater's thermostat stops about where the room is: bring its dial up to a few
            # degrees under the believed one, at most DIAL_CATCH_UP_BURST at a time
            steps = max(1, min(DIAL_CATCH_UP_BURST, DIAL_CATCH_UP_MAX - self._catch_up_presses,
                               int(dial - DIAL_LOW_GAP - current_temp) + 1))
            _LOGGER.info("%s: Room %.1f is below the chosen %.1f and the heater stopped by itself: its dial "
                         "is lower than the believed %.0f. Temperature up %d (catch-up %d/%d so far), the "
                         "believed dial stays.", self.entity_id, current_temp, target_temp, dial, steps,
                         self._catch_up_presses, DIAL_CATCH_UP_MAX)
            self._last_maintenance_time = now
            self._catch_up_presses += await self._press_temp_keys(self._temperature_up_scene, steps, "dial catch-up")
            self.async_write_ha_state()
        elif (difference < -1 and not self._is_heating(power) and rested and dial < self._attr_max_temp
                and self._dial_extra < MAX_DIAL_ABOVE_TARGET and not self._booting(now)):
            _LOGGER.info("%s: Room %.1f is below the chosen %.1f and the heater rests (dial about %.0f): "
                         "temperature up.", self.entity_id, current_temp, target_temp, dial)
            self._last_maintenance_time = now
            # the run proven live on 11-19: the wake press and two steps, 1.5 s apart
            self._dial_extra += await self._press_temp_keys(
                self._temperature_up_scene, max(1, min(WAKE_NUDGE_STEPS, MAX_DIAL_ABOVE_TARGET - self._dial_extra)),
                "monitor temp up")
            self.async_write_ha_state()
        elif (difference > 1 and self._is_heating(power) and dial > self._attr_min_temp
              # a dial that waits to be pressed back up after a power cut is not lowered,
              # and the dial goes no further than MAX_DIAL_BELOW_TARGET under the target
              and not self._dial_reset_pending and self._dial_extra > -MAX_DIAL_BELOW_TARGET):
            _LOGGER.info("%s: Room %.1f is above the chosen %.1f and the heater heats (dial about %.0f): "
                         "temperature down.", self.entity_id, current_temp, target_temp, dial)
            self._last_maintenance_time = now
            self._dial_extra -= await self._press_temp_keys(
                self._temperature_down_scene,
                max(1, min(WAKE_NUDGE_STEPS, MAX_DIAL_BELOW_TARGET + self._dial_extra)), "monitor temp down")
            self.async_write_ha_state()


    def _dial_catch_up_due(self, now, power, difference, rested) -> bool:
        """The heater rests far below the target although the believed dial is above it (see DIAL_LOW_GAP)."""
        dial = self._target_temp + self._dial_extra
        return (difference < -1 and self.native_current_temperature <= dial - DIAL_LOW_GAP and rested
                and not self._is_heating(power) and not self._is_fan(power)
                and self._dial_extra >= 0 and not self._dial_reset_pending
                and self._catch_up_presses < DIAL_CATCH_UP_MAX
                and self._heat_start_time is not None and self._last_heating_seen is not None
                and self._last_heating_seen >= self._heat_start_time   # it heated in this session: it is on
                and not self._booting(now) and not self._in_settle_window(now))

    # --- The heater's dial went back to POWER_CUT_DIAL ---
    def _dial_reset(self, why, origin):
        """The heater lost power, or left fan only: its dial shows POWER_CUT_DIAL again (Nir, 12-04).

        The chosen target stays; _dial_sync presses the dial back up to it once the heater is on.
        """
        if self._target_temp is None:
            return
        self._dial_extra = round(POWER_CUT_DIAL - self._target_temp)
        self._dial_reset_pending = self._dial_extra < 0
        self._dial_reset_origin = origin if self._dial_reset_pending else None
        _LOGGER.info("%s: %s: the dial is taken to be %d, %d from the chosen %.1f.", self.entity_id, why,
                     POWER_CUT_DIAL, self._dial_extra, self._target_temp)
        self.async_write_ha_state()

    @callback
    def _async_plug_switch_changed(self, event: Event) -> None:
        """The plug that feeds the heater was switched off: the heater lost power."""
        old_state: State | None = event.data.get("old_state")
        new_state: State | None = event.data.get("new_state")
        if old_state is None or new_state is None or old_state.state != "on" or new_state.state != "off":
            return
        self._power_cut_suspected = True
        self._dial_reset(f"the plug {new_state.entity_id} was switched off", "plug")

    def _plug_switches(self):
        """The on/off switches of the plug that carries the power sensor (not child lock and the like)."""
        try:
            reg = er.async_get(self.hass)
            entry = reg.async_get(self._power_usage_sensor)
            if entry is None or not entry.device_id:
                return []
            return [e.entity_id for e in er.async_entries_for_device(reg, entry.device_id)
                    if e.domain == "switch" and not e.disabled_by
                    and not any(w in e.entity_id for w in ("child_lock", "overcharge", "indicator", "backlight"))]
        except Exception as e:  # never let this stop the heater from loading
            _LOGGER.warning("%s: could not find the plug's switch: %s", self.entity_id, e)
            return []


    # --- Power Sensor Change Callback ---
    @callback
    def _async_power_sensor_changed(self, event: Event) -> None:
        """Handle power sensor updates: remember real heating, and auto-ON with a double check."""
        new_state: State | None = event.data.get("new_state")
        power = self._power_watts(new_state)
        if power is None:
            return

        now = datetime.now(timezone.utc)
        self._last_power_event = now
        self._track_heat_run(now, power)
        if self._is_heating(power):
            self._last_heating_seen = now
            self._rest_peak_temp = None
            self._heat_unverified = False
            self._power_cut_suspected = False  # it heats again: the cut is behind it
        if self._attr_hvac_mode != HVACMode.OFF:
            self.async_write_ha_state()  # hvac_action follows the plug

        # Fan only switched on or chosen on the remote: confirm it holds
        if self._is_fan(power):
            if (self._attr_hvac_mode != HVACMode.FAN_ONLY and not self._stepping_mode()
                    and not (self._fan_confirm_task and not self._fan_confirm_task.done())):
                self._fan_confirm_task = self.hass.async_create_task(self._confirm_fan())
        else:
            self._cancel_task("_fan_confirm_task")

        if self._attr_hvac_mode not in (HVACMode.OFF, HVACMode.FAN_ONLY) or not self._is_heating(power):
            return
        if self._stepping_mode():
            return
        if self._in_settle_window(now):
            # Our own toggle is still landing (wind-down tail, late plug report)
            _LOGGER.debug("%s: %.1f W within %ds of our IR command. Ignoring for auto-on.", self.entity_id, power, COMMAND_SETTLE_SECONDS)
            return
        if self._confirm_task and not self._confirm_task.done():
            return
        _LOGGER.debug("%s: %.1f W while OFF. Confirming in %ds before auto-on.", self.entity_id, power, AUTO_ON_CONFIRM_SECONDS)
        self._confirm_task = self.hass.async_create_task(self._confirm_auto_on())

    async def _confirm_auto_on(self):
        """Second look: the heater must still be heating before we show HEAT."""
        try:
            await asyncio.sleep(AUTO_ON_CONFIRM_SECONDS)
            power = self.current_power_usage
            if (
                self._attr_hvac_mode in (HVACMode.OFF, HVACMode.FAN_ONLY)
                and not self._in_settle_window()
                and not self._stepping_mode()
                and self._is_heating(power)
            ):
                _LOGGER.info(
                    "%s: Auto-ON confirmed: %.1f W >= %.0f W twice, %ds apart. Setting mode to HEAT.",
                    self.entity_id, power, self._power_threshold, AUTO_ON_CONFIRM_SECONDS,
                )
                was_fan = self._attr_hvac_mode == HVACMode.FAN_ONLY
                self._sync_mode(HVACMode.HEAT, "heating_detected")
                if was_fan:
                    self._dial_reset("left fan only on the heater itself", "fan")
            else:
                _LOGGER.debug("%s: Auto-ON not confirmed (power %s).", self.entity_id, power)
        except asyncio.CancelledError:
            pass


    async def async_update(self) -> None:
        """Polled every minute: catch a plug reading whose change event we missed.

        A full restart (10-30) brought fan only back as OFF: the plug reported after
        the entity was set up and no fan check ever started. A steady reading sends no
        new events, so look here as well.
        """
        if self._stepping_mode() or self._in_settle_window():
            return
        power = self.current_power_usage
        if (self._attr_hvac_mode != HVACMode.FAN_ONLY and self._is_fan(power)
                and not (self._fan_confirm_task and not self._fan_confirm_task.done())):
            # OFF or HEAT while the plug sits in the fan band (10-30, downstairs)
            self._fan_confirm_task = self.hass.async_create_task(self._confirm_fan())
        elif (self._attr_hvac_mode == HVACMode.OFF and self._is_heating(power)
                and not (self._confirm_task and not self._confirm_task.done())):
            self._confirm_task = self.hass.async_create_task(self._confirm_auto_on())

    async def _confirm_fan(self):
        """A fan-band reading held FAN_CONFIRM_SECONDS (longer than the OFF tail) is fan only."""
        try:
            await asyncio.sleep(FAN_CONFIRM_SECONDS)
            power = self.current_power_usage
            if (
                self._attr_hvac_mode != HVACMode.FAN_ONLY
                and self._is_fan(power)
                and not self._in_settle_window()
                and not self._stepping_mode()
            ):
                if self._attr_hvac_mode == HVACMode.HEAT and self._heat_unverified and self._mode_button:
                    # We asked for heat but stopped before the plug answered (late plug,
                    # e.g. after a power cut): the heater is in fan only, step it on.
                    self._heat_unverified = False
                    _LOGGER.info("%s: %.1f W held %ds after an unverified HEAT: stepping out of fan only.",
                                 self.entity_id, power, FAN_CONFIRM_SECONDS)
                    self._mode_task = self.hass.async_create_task(self._step_mode_to(HVACMode.HEAT))
                    return
                _LOGGER.info("%s: %.1f W held %ds: fan only. Setting mode to FAN_ONLY.",
                             self.entity_id, power, FAN_CONFIRM_SECONDS)
                self._sync_mode(HVACMode.FAN_ONLY, "fan_detected")
        except asyncio.CancelledError:
            pass

    async def _step_mode_to(self, target, wait_first=False):
        """Press the mode button until the plug shows `target`.

        Fan only is the fan band; heat is anything else (it may be resting at 0 W).
        The plug shows a press 18-30 s late, so each press waits MODE_STEP_SECONDS
        before reading; pressing faster would skip past the wanted mode.
        """
        try:
            self._heat_unverified = False
            sent = wait_first
            temp_key_tried = False
            saw_fan = False
            last_press_at = datetime.now(timezone.utc)
            if wait_first:
                await asyncio.sleep(MODE_STEP_SECONDS)  # the ON toggle lands first
            for press in range(MODE_MAX_PRESSES + 1):
                if self._attr_hvac_mode != target:
                    return
                if sent and not await self._wait_fresh_reading(target):
                    return
                power = self.current_power_usage
                if power is None:
                    return
                if (target == HVACMode.HEAT and sent and not self._is_heating(power) and not self._is_fan(power)
                        and not self._fresh_reading()):
                    # Still the pre-command 0 W: the result is unknown. Leave HEAT and let
                    # a later fan-band reading finish the job (_confirm_fan).
                    self._heat_unverified = True
                    _LOGGER.info("%s: Plug has not reported since the last IR (%.1f W); HEAT not verified yet.",
                                 self.entity_id, power)
                    return
                if self._is_fan(power):
                    saw_fan = True
                if self._is_fan(power) == (target == HVACMode.FAN_ONLY):
                    _LOGGER.info("%s: Mode is %s (%.1f W) after %d press(es).", self.entity_id, target, power, press)
                    if target == HVACMode.HEAT and saw_fan:
                        if self._dial_synced_at is not None and self._dial_synced_at > last_press_at:
                            # Nir 12-07: the monitor already pressed the dial from 23 to the target
                            # after our last press here; resetting again sent 12 more UP presses.
                            _LOGGER.info("%s: Out of fan only, and the dial was already synced since; no reset.",
                                         self.entity_id)
                        else:
                            self._dial_reset("stepped out of fan only", "fan")
                    return
                if press == MODE_MAX_PRESSES:
                    _LOGGER.warning("%s: Still %.1f W after %d mode presses; %s not reached.",
                                    self.entity_id, power, press, target)
                    return
                if (target == HVACMode.HEAT and not temp_key_tried and self._is_fan(power)
                        and ((press > 0 and not self._fresh_reading())
                             or self._power_cut_suspected)):
                    # The bars press changed nothing, or the box just came back from a house
                    # power cut: the heater sits in fan only until a temperature key is
                    # pressed (Nir, 11-04 / 11-12), so press that (first, after a cut).
                    temp_key_tried = True
                    self._last_command_time = datetime.now(timezone.utc)
                    await self._activate_scene(self._temperature_up_scene, f"wake to heat ({press + 1})")
                else:
                    await self._press_mode(f"step to {target} ({press + 1})")
                last_press_at = datetime.now(timezone.utc)
                sent = True
                await asyncio.sleep(MODE_STEP_SECONDS)
        except asyncio.CancelledError:
            pass

    def _fresh_reading(self) -> bool:
        """True when the plug reported after our last IR command."""
        return (self._last_power_event is not None and self._last_command_time is not None
                and self._last_power_event > self._last_command_time)

    async def _wait_fresh_reading(self, target) -> bool:
        """Wait up to MODE_FRESH_WAIT_SECONDS for a reading newer than our IR.

        For HEAT a heating reading is an answer at once. A stale 0 W or fan reading is not:
        the plug may simply not have reported yet. Fan with no report for this long
        after a press means the press changed nothing.
        Returns False when the mode was changed meanwhile.
        """
        waited = 0
        while waited < MODE_FRESH_WAIT_SECONDS and not self._fresh_reading():
            power = self.current_power_usage
            if target == HVACMode.HEAT and power is not None and self._is_heating(power):
                break
            await asyncio.sleep(MODE_FRESH_POLL_SECONDS)
            waited += MODE_FRESH_POLL_SECONDS
            if self._attr_hvac_mode != target:
                return False
        return True

    async def _press_mode(self, action_description):
        """Press the mode button (button.press, or scene.turn_on for a scene)."""
        self._last_command_time = datetime.now(timezone.utc)
        domain = self._mode_button.split(".", 1)[0]
        try:
            await self.hass.services.async_call(
                domain=domain,
                service="press" if domain == "button" else "turn_on",
                service_data={"entity_id": self._mode_button},
                blocking=True,
            )
            _LOGGER.debug("%s: Pressed mode button %s: %s", self.entity_id, self._mode_button, action_description)
            return True
        except Exception as e:
            _LOGGER.error("%s: Error pressing mode button %s: %s", self.entity_id, self._mode_button, e)
            return False


    # --- Scene Activation Helpers ---
    async def _send_toggle(self, action_description):
        """Send the on/off IR toggle and start the settle window."""
        self._last_command_time = datetime.now(timezone.utc)
        return await self._activate_scene(self._scene_turn_on_off, action_description)

    async def _activate_scene(self, scene_entity_id, action_description=""):
        """Press one IR key: scene.turn_on, button.press or script.turn_on."""
        if not scene_entity_id:
             _LOGGER.error("%s: Scene entity ID missing for action: %s", self.entity_id, action_description)
             return False
        _LOGGER.debug("%s: Activating scene '%s' for action: %s", self.entity_id, scene_entity_id, action_description)
        try:
            domain = scene_entity_id.split(".", 1)[0]
            await self.hass.services.async_call(
                domain=domain,
                service="press" if domain == "button" else "turn_on",
                service_data={"entity_id": scene_entity_id},
                blocking=True
            )
            _LOGGER.debug("%s: Successfully called service for scene '%s'", self.entity_id, scene_entity_id)
            return True
        except asyncio.TimeoutError:
             _LOGGER.error("%s: Timeout error during scene activation for '%s'", self.entity_id, action_description)
        except Exception as e:
            _LOGGER.error("%s: Error calling scene '%s' for action '%s': %s", self.entity_id, scene_entity_id, action_description, e)
        return False


    # --- Entity Lifecycle and Options Handling ---
    async def async_added_to_hass(self):
        """Run when entity about to be added to hass, including state restoration."""
        # Call RestoreEntity's async_added_to_hass first
        await super().async_added_to_hass()
        _LOGGER.debug("%s: Entity added to HASS. Attempting state restoration.", self.entity_id)

        # --- State Restoration ---
        last_state = await self.async_get_last_state() # From RestoreEntity
        restored_temp = None
        if last_state is not None and last_state.attributes.get("power_cut_suspected"):
            self._power_cut_suspected = True
        cut_known = self._power_cut_suspected    # the cut was already known before this start
        if last_state is not None:
            try:
                if last_state.attributes.get("timer_carry_start") and last_state.attributes.get("timer_carry_off"):
                    self._carry_start = datetime.fromisoformat(last_state.attributes["timer_carry_start"])
                    self._carry_off_time = datetime.fromisoformat(last_state.attributes["timer_carry_off"])
            except (TypeError, ValueError):
                self._carry_start = self._carry_off_time = None
        self._dial_store = Store(self.hass, DIAL_STORE_VERSION, f"my_heater.dial.{self._attr_unique_id}")
        try:
            stored = await self._dial_store.async_load()
        except Exception as e:  # a broken file must not stop the heater from loading
            _LOGGER.warning("%s: could not read the saved dial: %s", self.entity_id, e)
            stored = None
        # The store is written after every press, the restore state only every 15 minutes
        self._dial_extra, self._dial_reset_pending, self._dial_reset_origin = self._restored_dial(
            stored if stored is not None else (last_state.attributes if last_state is not None else None))
        self._dial_saved = None   # the first state write saves what was decided here
        uptime = await self.hass.async_add_executor_job(_host_uptime)
        if uptime is not None:
            booted = datetime.now(timezone.utc) - timedelta(seconds=uptime)
            last_heat = None
            if last_state is not None and last_state.attributes.get("last_heating_seen"):
                try:
                    last_heat = datetime.fromisoformat(last_state.attributes["last_heating_seen"])
                except (TypeError, ValueError):
                    last_heat = None
            if last_heat is not None and self._last_heating_seen is None:
                self._last_heating_seen = last_heat  # kept across restarts in every mode
            # Just booted, or booted after this heater last heated (or recently, when that is
            # unknown): the heater lost power with the box, or may have. A reboot without a
            # cut costs one temperature press at most.
            if (uptime < POWER_CUT_UPTIME_SECONDS
                    or (last_heat is not None and last_heat < booted)
                    or (last_heat is None and uptime < POWER_CUT_UNKNOWN_HOURS * 3600)):
                _LOGGER.info("%s: the box booted at %s, after this heater last heated (%s): the next HEAT "
                             "that lands in fan presses a temperature key first.", self.entity_id,
                             booted.isoformat(timespec="seconds"), last_heat)
                self._power_cut_suspected = True

        if last_state is not None:
            _LOGGER.debug("%s: Found last state: %s", self.entity_id, last_state)
            # Restore target temperature
            if ATTR_TEMPERATURE in last_state.attributes:
                temp_from_state = last_state.attributes[ATTR_TEMPERATURE]
                try:
                    temp_float = float(temp_from_state)
                    if self._attr_min_temp <= temp_float <= self._attr_max_temp:
                        restored_temp = temp_float
                        _LOGGER.debug("%s: Restored target_temperature: %.1f", self.entity_id, restored_temp)
                    else:
                        _LOGGER.warning("%s: Restored target_temperature %.1f out of range (%.1f-%.1f). Will use default.", self.entity_id, temp_float, self._attr_min_temp, self._attr_max_temp)
                except (ValueError, TypeError):
                     _LOGGER.warning("%s: Invalid target_temperature '%s' found in last_state attributes.", self.entity_id, temp_from_state)
            else:
                _LOGGER.debug("%s: target_temperature not found in last_state attributes.", self.entity_id)
        else:
            _LOGGER.debug("%s: No last state found.", self.entity_id)

        # The mode starts OFF; a heater that was in HEAT is resumed below, once the
        # power listener is in place (see _restore_heat).
        self._attr_hvac_mode = HVACMode.OFF
        self._target_temp = restored_temp if restored_temp is not None else self._default_temp # Use stored default

        if self._power_cut_suspected and not cut_known:
            # Only a guess (12-10 23:03: a planned reboot of the box looked the same, and 12 presses
            # went to a heater that had heated at 35 all along). The dial is not touched here: a real
            # cut shows on the heater itself (it comes back in fan only, or the plug was switched
            # off) and _dial_reset takes the dial to POWER_CUT_DIAL then.
            _LOGGER.info("%s: the box may have lost power; the dial stays %d from the target until the "
                         "heater shows it.", self.entity_id, self._dial_extra)

        _LOGGER.debug("%s: Final initial state - Mode: %s, Target Temp: %.1f",
                      self.entity_id, self._attr_hvac_mode, self._target_temp)

        # --- Setup Listeners ---
        self._options_listener_remove = self.config_entry.add_update_listener(
            self._async_options_updated
        )
        _LOGGER.debug("%s: Added options update listener.", self.entity_id)

        if self._power_usage_sensor:
            _LOGGER.debug("%s: Adding power sensor listener for %s", self.entity_id, self._power_usage_sensor)
            self._power_sensor_listener_remove = async_track_state_change_event(
                self.hass, [self._power_usage_sensor], self._async_power_sensor_changed
            )
            plug_switches = self._plug_switches()
            if plug_switches:
                self._plug_switch_listener_remove = async_track_state_change_event(
                    self.hass, plug_switches, self._async_plug_switch_changed)
                _LOGGER.info("%s: watching the plug's switch %s for power cuts.", self.entity_id, plug_switches)
            if last_state is not None and last_state.state == HVACMode.HEAT:
                self._restore_heat(last_state)
            elif (last_state is not None and last_state.state == HVACMode.FAN_ONLY and self._mode_button
                  and (self.current_power_usage is None or self._is_fan(self.current_power_usage))):
                # The fan never rests: still in the fan band means still in fan only. On a
                # full restart the plug often reports after us (10-30: fan_only came back
                # OFF), so no reading yet also resumes; the monitor shows OFF if it then reads ~0 W.
                try:
                    self._heat_start_time = datetime.fromisoformat(last_state.attributes["heat_started"])
                    self._timer_extra = int(last_state.attributes.get("timer_extra_minutes") or 0)
                except (KeyError, TypeError, ValueError):
                    pass
                self._sync_mode(HVACMode.FAN_ONLY, "restored")
            elif self._attr_hvac_mode == HVACMode.OFF and self._is_fan(self.current_power_usage):
                self._fan_confirm_task = self.hass.async_create_task(self._confirm_fan())
            # Heater already heating when HA starts: show it (same double check)
            if self._attr_hvac_mode == HVACMode.OFF and self._is_heating(self.current_power_usage):
                self._confirm_task = self.hass.async_create_task(self._confirm_auto_on())
        else:
            _LOGGER.debug("%s: Power sensor not configured, skipping auto-on listener setup.", self.entity_id)


    def _restore_heat(self, last_state) -> None:
        """Resume HEAT after a restart, keeping the timer start and the room peak.

        Before 2026-10-29 every restart showed the heater OFF: a resting heater (0 W)
        stayed OFF until it reheated (up to ~20 min) and the timer then started from
        zero, so each restart could add 20 + 30 min. Now the saved start time and room
        peak come back with the state. If the room already fell ROOM_DROP_OFF below the
        saved peak with no heating, the heater was switched off while HA was down:
        it stays OFF and nothing is sent. A timer that ran out meanwhile fires on the
        first monitor pass.
        """
        attrs = last_state.attributes
        now = datetime.now(timezone.utc)

        def when(key):
            try:
                return datetime.fromisoformat(attrs[key]) if attrs.get(key) else None
            except (TypeError, ValueError):
                return None

        try:
            peak = float(attrs["rest_peak_temperature"]) if attrs.get("rest_peak_temperature") is not None else None
        except (TypeError, ValueError):
            peak = None
        seen = when("last_heating_seen")
        if seen is not None and now - seen > timedelta(minutes=IDLE_OFF_WITH_ROOM_TEMP_MINUTES):
            _LOGGER.info("%s: Was HEAT before restart but no heating since %s. Staying OFF.", self.entity_id, seen)
            return
        power, room = self.current_power_usage, self.native_current_temperature
        if (peak is not None and room is not None and power is not None
                and not self._is_heating(power) and room <= peak - ROOM_DROP_OFF):
            _LOGGER.info("%s: Room %.1f is %.1f below its %.1f peak since before the restart. "
                         "Switched off while HA was down; staying OFF.", self.entity_id, room, peak - room, peak)
            self._last_sync_reason = "room_cooling"
            if when("heat_started") is not None:      # a guess: if it heats again soon the timer goes on
                self._carry_start, self._carry_off_time = when("heat_started"), now
            return
        self._attr_hvac_mode = HVACMode.HEAT
        self._heat_start_time = when("heat_started") or now
        try:
            self._timer_extra = int(attrs.get("timer_extra_minutes") or 0) if when("heat_started") else 0
        except (TypeError, ValueError):
            self._timer_extra = 0
        self._last_heating_seen = seen or now
        self._rest_peak_temp = peak
        # A state saved before warmed_up existed counts as warmed: never nudge a resting heater
        self._warmed_up = bool(attrs.get("warmed_up", True))
        try:
            self._wake_presses = int(attrs.get("wake_presses") or 0)
        except (TypeError, ValueError):
            self._wake_presses = 0
        self.last_mode_change_time = now
        self._last_sync_reason = "restored"
        _LOGGER.info("%s: Restored HEAT (started %s).", self.entity_id, self._heat_start_time)
        self.hass.async_create_task(self._start_monitoring_task())

    async def async_will_remove_from_hass(self) -> None:
        """Run when entity will be removed from hass."""
        _LOGGER.debug("%s: Entity removing from HASS.", self.entity_id)
        self._cancel_task("_pending_task")
        # Remove options listener
        if self._options_listener_remove:
            self._options_listener_remove()
            _LOGGER.debug("%s: Removed options update listener.", self.entity_id)
            self._options_listener_remove = None

        # Remove power sensor listener
        if self._power_sensor_listener_remove:
            self._power_sensor_listener_remove()
            _LOGGER.debug("%s: Removed power sensor listener.", self.entity_id)
            self._power_sensor_listener_remove = None

        if self._plug_switch_listener_remove:
            self._plug_switch_listener_remove()
            self._plug_switch_listener_remove = None

        # Stop background tasks
        self._cancel_task("_verify_task")
        self._cancel_task("_confirm_task")
        self._cancel_task("_mode_task")
        self._cancel_task("_fan_confirm_task")
        await self._stop_monitoring_task()
        # Call super last
        await super().async_will_remove_from_hass()
        _LOGGER.debug("%s: Entity removal complete.", self.entity_id)


    async def _async_options_updated(self, hass: HomeAssistant, entry: ConfigEntry):
        """Handle options update from the UI.

        Update listeners must be coroutines: as a plain @callback HA failed to schedule
        it and every options save answered 500 (the entry still reloaded via __init__).
        """
        _LOGGER.info(
            "%s: Options updated: %s. Monitoring task will use new values on next check.",
             self.entity_id, entry.options
        )
        # Update state if visual representation depends on options (e.g., timer display)
        self.async_write_ha_state()
