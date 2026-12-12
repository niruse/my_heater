# "My Heater" Custom Climate Integration for Home Assistant

This custom integration provides a Home Assistant `climate` entity to control heaters that are typically operated via an Infrared (IR) remote. It relies on existing Home Assistant entities for physical control and state monitoring:

* **IR Control:** Uses Home Assistant `scene` entities (which you must create) to send IR commands (like On/Off, Temp Up, Temp Down) via a compatible IR blaster device.
* **Power Monitoring:** Uses a smart plug with power monitoring to detect if the heater is physically drawing power. This helps determine the actual state and enables features like auto-on.
* **Temperature Sensing:** Uses a separate temperature sensor entity to read the current room temperature.

**Example Hardware:**

This integration was developed considering hardware like:

* **Power Monitoring Plug:** [Wifi/Zigbee Smart Plug with Power Monitoring](https://he.aliexpress.com/item/1005005481310738.html) (or similar Tuya/Zigbee plugs integrated via ZHA/Zigbee2MQTT)
* **Temperature Sensor & IR Blaster:** [Wifi/Zigbee Thermostat / IR Remote ZHT-006-GB](https://he.aliexpress.com/item/1005003603612061.html) (or similar devices providing temperature sensing and IR remote control capabilities integrated via ZHA/Zigbee2MQTT). *Note: The IR capability of such devices is used via scenes.*

**Example UI:**

<img width="380" alt="image" src="https://github.com/user-attachments/assets/9862eb96-857f-488a-be88-cca5525839cf" />


## Features

* **Standard Climate Interface:** Provides `HVACMode.HEAT` and `HVACMode.OFF` controls. Allows setting a target temperature.
* **Scene-Based Control:** Triggers user-defined Home Assistant scenes to interact with the physical heater via IR.
* **Power Monitoring Awareness:** Uses a power sensor to infer the heater's actual operational state.
* **Auto-On Functionality:** If the power sensor detects significant usage (`> 10` W/kW) while the climate entity is `OFF`, it automatically switches the entity to `HEAT` mode (with a short cooldown to prevent flapping after manual turn-off).
* **Optional Off-Timer:** Automatically triggers the OFF sequence after a configurable duration (set in minutes via integration options, 0 disables).
* **Timer Off Failsafe:** When the timer expires, it activates the OFF scene, waits 60 seconds (`Sleep_After_Power_Off`), checks the power sensor again, and re-activates the OFF scene if power usage is still high.
* **Basic Temperature Maintenance:** While in `HEAT` mode, periodically checks if the current temperature has drifted significantly from the target and if the power state seems wrong (e.g., temp too low but power is off, or temp too high but power is on). If so, it attempts to correct by activating the UP or DOWN temperature scenes.
* **Temperature Keys Wake the Display First:** The heater's display sleeps, and the first temperature key after a pause only wakes it (it shows the setting without changing it). So every run of temperature presses — a change of the target in Home Assistant, a wake-up nudge — starts with one extra press, unless a temperature key went out in the last 4 seconds. Changing the target by +1 therefore sends two presses.
* **Wake Up When the Dial Is Too Low:** If the heater is switched to `HEAT` but its own dial is set below the temperature it senses, it blows for about a minute and stops. During the first 30 minutes of a `HEAT` session, while the plug shows no heating for 2 minutes, the integration raises the dial by two steps (**Temperature Up** after the display-wake press) every 2 minutes (at most 10 times) until the heater heats. It stops for the rest of the session once the heater heats for 90 s without a break or heats a second time, so normal thermostat rests never push the dial up.
* **State Restoration:** Remembers and restores the last set target temperature and HVAC mode across Home Assistant restarts.
* **Fan Only (optional):** Set a **Mode button** in the options (a `button` or `scene` that sends the remote's mode/speed key) and the entity also offers `fan_only`. Many heaters cycle low heat -> high heat -> fan only on that key; the integration presses it, waits ~45 s for the plug to report each step, and stops when the power shows the wanted mode (fan only = a steady 10-60 W). Switching between heat and fan on the physical remote is picked up from the plug too, and `hvac_action` shows heating / idle / fan. The off timer covers fan only as well.

## Prerequisites

1.  **Hardware:**
    * An IR-controlled Heater.
    * A compatible **Smart Plug with Power Monitoring** already integrated into Home Assistant (e.g., via ZHA, Zigbee2MQTT) providing a `sensor` entity for power usage (in W or kW).
    * A compatible **Temperature Sensor** already integrated into Home Assistant providing a `sensor` entity for the room temperature.
    * A compatible **IR Blaster** (like the Moes device) already integrated into Home Assistant, capable of sending IR commands via a service call (e.g., `remote.send_command`, `climate.send_ir_hvac`, etc.).
2.  **Software:**
    * Home Assistant installation.
    * Working Zigbee integration (ZHA, Zigbee2MQTT, or other) if using Zigbee hardware.
    * The power sensor, temperature sensor, and IR blaster entities must exist and be functional within Home Assistant.
    * **Three crucial Home Assistant `scene` entities must be pre-configured by YOU.** (See Scene Setup below).

## Installation

1.  **Manual:**
    * Copy the entire `my_heater` directory (containing `climate.py`, `manifest.json`, `__init__.py`, `const.py`, etc.) into your Home Assistant's `<config>/custom_components/` directory.
    * Restart Home Assistant.
2.  **HACS (Not currently configured for HACS):**
    * If this component were packaged for HACS, you would typically add it as a custom repository and install it from there.

## Configuration

Configuration is done via the Home Assistant UI:

1.  Go to **Settings -> Devices & Services -> Integrations**.
2.  Click **Add Integration** and search for "My Heater".
3.  Follow the configuration flow, providing the following information:
    * **Heater Name:** A friendly name for this climate entity (e.g., "Living Room Heater").
    * **On/Off Scene:** The `entity_id` of the Home Assistant Scene you created to toggle the heater's power via IR (e.g., `scene.heater_power_toggle`).
    * **Temperature Up Scene:** The `entity_id` of the Scene that sends the "Temperature Up" IR command (e.g., `scene.heater_temp_up`).
    * **Temperature Down Scene:** The `entity_id` of the Scene that sends the "Temperature Down" IR command (e.g., `scene.heater_temp_down`).
    * **Temperature Sensor:** The `entity_id` of your room temperature sensor (e.g., `sensor.living_room_temperature`).
    * **Power Usage Sensor:** The `entity_id` of your smart plug's power sensor (e.g., `sensor.heater_plug_power`).
    * **Min Temperature:** The minimum target temperature allowed (°C).
    * **Max Temperature:** The maximum target temperature allowed (°C).
    * **Default Temperature:** The target temperature to use on first setup or if state restoration fails (°C).
4.  **Options (After Setup):**
    * To set the automatic OFF timer, find the "My Heater" integration card under **Settings -> Devices & Services -> Integrations**.
    * Click **Configure**.
    * Enter the desired **Timer Duration** in minutes (e.g., `120` for 2 hours). Enter `0` to disable the timer.

## Scene Setup (VERY IMPORTANT!)

This integration **does not directly send IR codes**. It relies on **you** creating three specific Home Assistant `scene` entities that perform the actual IR actions using your IR blaster entity. The accuracy of this integration depends entirely on these scenes working correctly.

You need to create these scenes manually via the Home Assistant UI (Settings -> Automations & Scenes -> Scenes -> Create Scene) or YAML:

1.  **On/Off Scene (e.g., `scene.heater_power_toggle`)**
    * This scene should trigger your IR blaster to send the correct IR code to **toggle** the heater's power. Some IR protocols have discrete On/Off, others use a single toggle command. Configure accordingly.
    * *Example Action (using `remote.send_command`):*
        ```yaml
        action:
          - service: remote.send_command
            target:
              entity_id: remote.your_ir_blaster_entity # <--- Your IR blaster entity
            data:
              command: b64:YOUR_IR_CODE_BASE64_HERE # <--- Base64 encoded toggle command
              # Or other parameters like device, command_type based on your remote entity
        ```

2.  **Temperature Up Scene (e.g., `scene.heater_temp_up`)**
    * This scene should trigger your IR blaster to send the "Temperature Up" command.
    * *Example Action:*
        ```yaml
        action:
          - service: remote.send_command
            target:
              entity_id: remote.your_ir_blaster_entity # <--- Your IR blaster entity
            data:
              command: b64:YOUR_TEMP_UP_IR_CODE_BASE64 # <--- Base64 encoded Temp Up command
        ```

3.  **Temperature Down Scene (e.g., `scene.heater_temp_down`)**
    * This scene should trigger your IR blaster to send the "Temperature Down" command.
    * *Example Action:*
        ```yaml
        action:
          - service: remote.send_command
            target:
              entity_id: remote.your_ir_blaster_entity # <--- Your IR blaster entity
            data:
              command: b64:YOUR_TEMP_DOWN_IR_CODE_BASE64 # <--- Base64 encoded Temp Down command
        ```

**Note:** The exact service call (`remote.send_command`, `climate.send_ir_hvac`, etc.) and data parameters depend on how your specific IR blaster is integrated into Home Assistant. You **must** determine the correct service calls and IR codes for your hardware. Use the Home Assistant Developer Tools (Services tab) to test your IR commands before creating the scenes.

## Usage

Once configured, you can add the "My Heater" climate entity to your dashboard. You can:

* Turn the heater On (Heat mode) or Off.
* Adjust the target temperature using the '+' and '-' buttons (or slider if your frontend supports it). This will trigger the Temp Up/Down scenes.
* See the current room temperature (read from your specified sensor).

## 12-10: temperature maintenance and dial sync no longer undo each other

- **What was seen (parents' heater, 12-08 to 12-10):** with temperature maintenance on and the room more than 1 degree above the target while heating, the integration pressed temperature down, and 30 seconds later pressed it back up. This repeated every 2.5 minutes for as long as the heater worked.
- **Why:** a negative dial offset had two meanings. Maintenance used it for "lowered on purpose"; dial sync read it as "the dial fell back to 23 after a power cut" and pressed it back up.
- **Now:** a flag, `dial_reset_pending` (shown as an attribute, kept over a restart), marks a real reset (power cut, plug switched off, leaving fan only). Dial sync presses up only then. A dial that maintenance lowered stays there.
- **Limits:** maintenance lowers the dial at most 5 below the target (`MAX_DIAL_BELOW_TARGET`), and not while a reset waits to be pressed back. The wake nudge no longer presses up once the dial is at the heater's maximum (50 on these heaters).
- **Check without a heater:** `python sim/dial_sim.py my_heater/climate.py` plays 20 minutes of monitor passes on a fake heater. Old code: 8 up and 8 down. New code: 0 up, 5 down; after a power cut still 12 up.
- **Not seen live yet.**

## 12-11: a restart no longer presses the dial for a power cut it only guessed

- **What was seen (parents' heater, 12-10):** at 23:03 the Supervisor rebooted the box (Core stopped cleanly). On start the short uptime was taken for a house power cut: all three heaters got "dial back at 23, 12 below 35" (`dial_extra` -12, `dial_reset_pending` true). The parents heater, heating at 35 the whole time, was pressed up 12 more at 23:08 and showed 44. The downstairs and bath heaters, OFF, kept the same -12 and would have been pressed +12 when switched on.
- **Now:** a pending dial reset carries where it was seen, `dial_reset_origin`: `plug` (the plug was switched off) or `fan` (the heater left fan only). Only those are pressed back. A boot no longer moves the dial at all; a real cut shows on the heater (it comes back in fan only), and that sets the reset. A saved reset with no origin (any state saved before this version, and the -12 the three heaters hold now) is dropped on start, with no presses. The power-cut flag itself stays (one wake press when HEAT lands in fan only).
- **Saved after every press:** the dial is also kept in `.storage/my_heater.dial.<entry>_climate`, written after each press. Home Assistant writes the restore state only every 15 minutes and at a clean stop, so an abrupt stop in the middle of a sync used to bring back the old -12 and press it all again. Now a restart after 5 of 12 presses presses the other 7.
- **Check without a heater:** `python sim/restart_sim.py my_heater/climate.py` (normal start, the 12-10 reboot, a stale -12 while heating, an abrupt stop mid-sync, real plug cut and fan reset still pressed, maintenance -2 kept). `python sim/dial_sim.py my_heater/climate.py` still prints `RESULT OK`.
- **Open:** whether switching the heater on with its own remote puts the dial at 23 (22:58 on 12-10: 13 presses from -12; the display read 44 after the second 12 at 23:08, which fits a dial near 23 before 22:58). Not seen live yet.

## 12-11: extending the auto-off timer

- **Button:** every heater gets `button.<heater>_הארכה_15_דקות` (icon timer-plus). One press while the heater is on gives it 15 more minutes before the timer presses OFF. No IR is sent.
- **Service:** `my_heater.extend_timer` with `entity_id` and `minutes` (1-120, default 15), for automations and the WhatsApp bot.
- All extensions of one session together go no further than 120 minutes (`TIMER_EXTEND_MAX_MINUTES`). A new session (HEAT from OFF, the timer's own OFF, a manual OFF) starts again at 0. The extension is saved with the state (`timer_extra_minutes`) and `timer_ends` includes it.
- Pressed while the heater is OFF, or with no timer set, it does nothing.
- **Check without a heater:** `python sim/extend_sim.py my_heater/climate.py`.

## 12-11 night: a heater whose dial is lower than Home Assistant believes catches up

- **What was seen:** the kids heater (`climate.shyrvtym_mbtyh`) was switched on by hand at 22:05 with HA believing its dial at 35. It heated 1.5 min and stopped by itself at a room of 20.9, then again at 23.1 after two wake presses: its real dial was near 23. Nothing on the plug showed why (no plug switch-off, no fan-only step; earlier hand switch-ons on 12-09/12-10 reached 34-35.8 with no presses, so switching on does not reset the dial). Maintenance then stopped at `MAX_DIAL_ABOVE_TARGET` (+5), so the room would have stayed near 26.
- **Now:** while the heater rests (no heating for 2 min) after heating this session, with the room below the target and 6 or more below the believed dial (`DIAL_LOW_GAP`), the believed dial is wrong. Temperature up is pressed without moving the believed dial: up to 6 at once (`DIAL_CATCH_UP_BURST`), one burst per maintenance interval, at most 12 per session (`DIAL_CATCH_UP_MAX`). The parents heater with a right dial (38) never stopped below a room of 32.6 on 12-11 18:16-18:46, so it gets none.
- **Downstairs heater:** its -12 (origin `plug`) is real: its plug was switched off 12-11 00:41:59 (14 s) and its cloud twin 14:02-14:04. The next switch-on presses it up 12 as designed.
- **Not covered:** a heater switched off on its own button while HA still shows HEAT can get up to 12 catch-up presses before HA notices (an off heater probably ignores them). The catch-up count starts again after a restart.
- **Check without a heater:** `python sim/catchup_sim.py my_heater/climate.py` (real dial 23 believed 35: 9 catch-up presses, room 31 after 30 min instead of ~25; parents, rest near the target and an off heater: none).
- **Deployed 12-12 01:39:** commit 87753f0 copied to the box (backup `climate.py.bak-20261212`), HA core restarted. After the restart: parents heating (extra 0, 32.1/38), kids off (extra 5), downstairs off (extra -12, plug reset pending). No my_heater errors. Not pushed to GitHub yet.

## 12-12: the temperature names of Home Assistant 2026.11

- **What was seen:** on Home Assistant 2026.11 the log says that `MyHeaterClimate` provides the deprecated `_attr_temperature_unit` and `current_temperature` and writes the deprecated `_attr_target_temperature`, and that this stops working in Home Assistant 2027.11.
- **Why:** 2026.11 renamed the climate temperature members to `native_temperature_unit`, `native_current_temperature` and `native_target_temperature`. Older versions know only the old names.
- **Now:** the entity gives both sets of names, so it works before and after 2026.11 and the warnings are gone. The chosen target is kept in the integration's own field (`_target_temp`). Nothing else changes: same presses, same saved state, same attributes.
- **Check without a heater:** `python sim/names_sim.py my_heater/climate.py` (old and new names give the same values; the old storage name is no longer used). Run with a Python that has Home Assistant installed, it also loads the real entity and checks the state and the log; this passed on 2026.10.0 and on 2026.11.0. `dial_sim.py`, `restart_sim.py` and `extend_sim.py` still print `RESULT OK`.
- **Not seen live yet.**

## Known Issues / Limitations

* **Sync Issues:** If the heater is physically controlled by its original remote without Home Assistant knowing, the state can become out of sync. The Auto-On feature helps detect when it's turned on externally, but detecting external "Off" is only possible via the timer or manual control within HA.
* **Scene Dependency:** The integration's effectiveness is entirely dependent on the correct configuration and reliable execution of the three required Home Assistant scenes. If scene activation fails, the heater won't respond as expected.
* **Basic Temp Maintenance:** The temperature maintenance logic is basic and reactive. It doesn't implement sophisticated PID control. It relies on large deviations and power state checks.

