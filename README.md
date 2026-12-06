# eQ-3 MAX! Cube Custom

A fork of the [Home Assistant MAX! Cube integration](https://www.home-assistant.io/integrations/maxcube) for the original eQ-3 Cube firmware. It provides the valve opening, wall thermostat temperature, battery and window status, radio link errors, and Cube radio diagnostics. The integration connects locally and requires Home Assistant 2026.11 or later.

<!-- ha-marketplace:exclude-start -->
## Installation

In **Settings → Marketplace**, add `JirLap/hass_maxcube` as a custom integration repository. Install from the repository after a compatible release is available. The Marketplace asks for confirmation because this integration replaces the built-in `maxcube` integration.

For a development version, copy `custom_components/maxcube` from the chosen branch into the Home Assistant configuration directory and restart. For a new setup, add **eQ-3 MAX! Custom** under **Settings → Devices & services** and enter the Cube's host and port. Existing custom config entries and entity unique IDs are reused.
<!-- ha-marketplace:exclude-end -->

## Timers on MAX! devices

| Action | Behavior |
| --- | --- |
| `maxcube.set_holiday` | Hold a temperature in °C until a future date and time on a full or half hour. Affects thermostats in the selected device's MAX! room. |
| `maxcube.get_weekly_schedule` | Return the weekly programme last read from the Cube for the selected thermostat. |
| `maxcube.set_day_schedule` | Write one day to the selected thermostat. Enter 1–13 consecutive periods, with temperatures in 0.5 °C steps and end times in 5-minute steps. End the last period at `24:00`. |
| `maxcube.configure_boost` | Set the radiator's native Boost duration to 0, 5, 10, 15, 20, 25, 30 or 60 minutes and optionally set the valve opening in 5% steps. Use the Boost climate preset to start it. |

The thermostat's firmware runs these timers. A successful write means the Cube accepted the radio command. Check the returned programme or the thermostat when confirming a change, since radio delivery can lag.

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
