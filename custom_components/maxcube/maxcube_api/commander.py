"""Run one MAX! Cube request at a time."""

import base64
import logging

from .connection import Connection
from .deadline import Deadline, Timeout
from .message import Message

_LOGGER = logging.getLogger(__name__)

QUIT = Message("q")
UPDATE = Message("l")
READ_TIMEOUT = Timeout("update", 3.0)
REPLY_TIMEOUT = Timeout("reply", 2.0)


class Commander:
    def __init__(self, host: str, port: int):
        self._host = host
        self._port = port
        self._connection: Connection | None = None
        self.use_persistent_connection = True
        self.duty_cycle: int | None = None
        self.free_slots: int | None = None

    def disconnect(self) -> None:
        if self._connection is not None:
            try:
                self._connection.send(QUIT)
            except OSError:
                pass
            finally:
                self._close()

    def update(self) -> list[Message]:
        try:
            if self._connection is not None:
                try:
                    deadline = Deadline(READ_TIMEOUT)
                    self._connection.send(UPDATE)
                    return self._receive("L", deadline)
                except (OSError, ValueError):
                    self._close()
            return self._connect()
        finally:
            if not self.use_persistent_connection:
                self.disconnect()

    def send_radio_msg(self, hex_radio_msg: str, *, log_exchange: bool = False) -> bool:
        request = Message("s", base64.b64encode(bytes.fromhex(hex_radio_msg)).decode("ascii"))
        try:
            if self._connection is None:
                self._connect()
            if log_exchange:
                _LOGGER.debug("MAX! climate TX to %s: %s", self._host, hex_radio_msg)
            self._connection.send(request)
            reply = self._receive("S", Deadline(REPLY_TIMEOUT))[-1]
            if log_exchange:
                _LOGGER.debug("MAX! climate RX from %s: S:%s", self._host, reply.arg)
            duty_cycle, status, free_slots = reply.arg.split(",")
            if status not in {"0", "1"}:
                raise ValueError(f"Unknown MAX! Cube command status: {status}")
            duty = int(duty_cycle, 16)
            slots = int(free_slots, 16)
            # S:FF,1,00 is observed when the Cube has exhausted its radio allowance.
            if duty == 0xFF:
                duty = 100
            if not 0 <= duty <= 100 or not 0 <= slots <= 0xFF:
                raise ValueError("Invalid MAX! Cube radio status")
            self.duty_cycle = duty
            self.free_slots = slots
            return status == "0"
        except (OSError, ValueError) as err:
            if log_exchange:
                _LOGGER.debug("MAX! climate exchange with %s failed: %s", self._host, err)
            self._close()
            raise
        finally:
            if not self.use_persistent_connection:
                self.disconnect()

    def wake_room(self, room_id: int, *, acknowledge: bool) -> None:
        """Ask the Cube to keep a room awake before sending its settings."""
        try:
            if self._connection is None:
                self._connect()
            self._connection.send(Message("z", f"1E,G,{room_id:02X}"))
            if acknowledge:
                self._receive("A", Deadline(REPLY_TIMEOUT))
        except (OSError, ValueError):
            self._close()
            raise
        finally:
            if not self.use_persistent_connection:
                self.disconnect()

    def _connect(self) -> list[Message]:
        deadline = Deadline(READ_TIMEOUT)
        try:
            self._connection = Connection(self._host, self._port, deadline.remaining())
            return self._receive("L", deadline)
        except (OSError, ValueError):
            self._close()
            raise

    def _receive(self, reply_code: str, deadline: Deadline) -> list[Message]:
        messages = []
        while not deadline.is_expired():
            message = self._connection.recv(deadline)
            messages.append(message)
            if message.cmd == reply_code:
                return messages
        raise TimeoutError(f"No {reply_code}: reply from MAX! Cube")

    def _close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
