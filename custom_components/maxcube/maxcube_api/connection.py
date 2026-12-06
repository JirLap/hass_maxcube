"""Socket transport for CRLF-delimited MAX! Cube messages."""

import socket

from .deadline import Deadline
from .message import Message

BLOCK_SIZE = 4096
MAX_MESSAGE_SIZE = 65536
SEND_TIMEOUT = 2.0


class Connection:
    def __init__(self, host: str, port: int, timeout: float):
        self._buffer = bytearray()
        self._socket = socket.create_connection((host, port), timeout)

    def recv(self, deadline: Deadline) -> Message:
        while not deadline.is_expired():
            end = self._buffer.find(b"\r\n")
            if end >= 0:
                frame = bytes(self._buffer[:end])
                del self._buffer[: end + 2]
                return Message.decode(frame)

            self._socket.settimeout(deadline.remaining(lower_bound=0.001))
            data = self._socket.recv(BLOCK_SIZE)
            if not data:
                raise ConnectionError("MAX! Cube closed the connection")
            self._buffer.extend(data)
            if len(self._buffer) > MAX_MESSAGE_SIZE:
                raise ValueError("MAX! Cube reply exceeds the maximum message size")
        raise TimeoutError(str(deadline))

    def send(self, message: Message) -> None:
        self._socket.settimeout(SEND_TIMEOUT)
        self._socket.sendall(message.encode())

    def close(self) -> None:
        self._socket.close()
