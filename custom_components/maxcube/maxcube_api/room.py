class MaxRoom(object):
    def __init__(self):
        self.id = None
        self.name = None
        self.master_rf_address = None

    def thermostats(self, devices):
        """Return thermoregulating members, with the original group addressee first."""
        members = [
            device for device in devices if device.room_id == self.id
            and (device.is_thermostat() or device.is_wallthermostat())
        ]
        return sorted(
            members,
            key=lambda device: (
                device.rf_address != self.master_rf_address,
                not device.is_thermostat(),
            ),
        )
