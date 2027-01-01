# eQ-3 MAX! Cube Custom

A fork of the [Home Assistant MAX! Cube integration](https://www.home-assistant.io/integrations/maxcube) for the original eQ-3 Cube firmware. It provides the valve opening, wall thermostat temperature, battery and window status, radio link errors, and Cube radio diagnostics. The integration connects locally and requires Home Assistant 2026.11 or later.

<!-- ha-marketplace:exclude-start -->
## Installation

In **Settings → Marketplace**, add `JirLap/hass_maxcube` as a custom integration repository. Install from the repository after a compatible release is available. The Marketplace asks for confirmation because this integration replaces the built-in `maxcube` integration.

For a development version, copy `custom_components/maxcube` from the chosen branch into the Home Assistant configuration directory and restart. For a new setup, add **eQ-3 MAX! Custom** under **Settings → Devices & services** and enter the Cube's host and port. Existing custom config entries and entity unique IDs are reused.
<!-- ha-marketplace:exclude-end -->

## Room programme and configuration

Open **MAX!** from the Home Assistant sidebar as an administrator. Choose a Cube and one of the rooms already configured on it. The editor loads the stored weekly programme and shows which thermostats reported a different programme. You can edit 1–13 periods per day, copy days and send only the changes. The final period always ends at midnight.

The Cube sends a room command to its main thermostat and room group, following the original MAX! Software. After about five minutes Home Assistant reads each thermostat's configuration to verify the result. Use **Read from Cube** to see the latest programme and verification. The format for days with more than seven periods was checked against the original MAX! Software 1.4.6. It is covered by offline tests and still needs verification on physical hardware.

Under **Settings → Devices & services**, each MAX! room has configuration entities for comfort, eco, minimum, maximum and open-window temperatures. Setting one value updates the room's thermostats and preserves their other settings, including individual offsets.

## Temperature offset

Open the thermostat or radiator valve in **Settings → Devices & services** and find **Temperature offset** in its **Configuration** section. The offset is stored in the device and ranges from −3.5 to +3.5 °C in 0.5 °C steps. The setting is available after the Cube reports the device's temperature configuration.

The integration reads a fresh configuration before sending a change and copies the other thermostat settings into the same command. It displays the value reported by the Cube, which may take a few minutes to reflect a change. The packet layouts are cross-checked against the [community protocol notes](https://github.com/Bouni/max-cube-protocol/blob/master/S-Message.md#command-11-temperature-setting), [MAX! Home Automation](https://github.com/dmitry-kazakov/max_home_automation/blob/main/gnat-sockets-connection_state_machine-elv_max_cube_client.adb#L4988-L5164), and the [FHEM parser](https://github.com/fhem/fhem-mirror/blob/master/fhem/FHEM/00_MAXLAN.pm#L589-L623). Some older wall thermostat firmware leaves the offset fields out of its reply, so the control is unavailable there.

## Timers on MAX! devices

| Action | Behavior |
| --- | --- |
| `maxcube.set_holiday` | Hold a temperature in °C until a future date and time on a full or half hour. Affects thermostats in the selected device's MAX! room. |
| `maxcube.get_weekly_schedule` | Return the weekly programme last read from the Cube and the status of recent writes. The reader supports up to 13 periods per day. |
| `maxcube.set_day_schedule` | Write one day to the selected thermostat. Enter 1–7 consecutive periods, with temperatures in 0.5 °C steps and end times in 5-minute steps. End the last period at `24:00`. |
| `maxcube.configure_boost` | Set the radiator's native Boost duration to 0, 5, 10, 15, 20, 25, 30 or 60 minutes and optionally set the valve opening in 5% steps. Use the Boost climate preset to start it. |

The thermostat's firmware runs these timers. A successful write means the Cube accepted the radio command. For a schedule write, the optional action response can report `pending` or `confirmed`. Home Assistant reads the configuration again after about five minutes. Check `get_weekly_schedule` for `confirmed` (the Cube now reports the requested programme) or `sent_not_confirmed` (the new programme could not be verified). The check only reads from the Cube.

After the Cube accepts Off, Auto or Boost, the integration reads the reported state immediately and checks every few seconds for up to about 12 seconds. If a device has not reported the requested mode, Home Assistant identifies it in the action error. The integration continues reading valve positions for up to two minutes because heads can report their movement after the mode changes. These checks only read from the Cube.

To investigate a climate command, open **Settings → Devices & services → eQ-3 MAX! Custom** and select **Enable debug logging** from the integration menu. Reproduce the problem once and wait for the mode check to finish. Open **Show logs** and search for `MAX! climate` to find the sent command, the Cube's reply, and the reported mode and valve position for each target. Disable debug logging when finished. Share the relevant lines if you need help interpreting them. [Home Assistant debug logging](https://www.home-assistant.io/docs/configuration/troubleshooting/#debug-logs-and-diagnostics)

The existing device action uses the seven-period format backed by [community hardware measurements](https://github.com/Ebenhoeh80/ha-maxcube/blob/v1.9.12/docs/ENGINEERING.md). Use the room editor for longer days.

Add `dry_run: true` to validate the input without a radio command. The action returns `validated` when the input passes.

```yaml
action: maxcube.set_day_schedule
target:
  entity_id: climate.living_room
data:
  day: monday
  periods:
    - {temp: 18, until: "06:00"}
    - {temp: 21.5, until: "22:00"}
    - {temp: 18, until: "24:00"}
```
