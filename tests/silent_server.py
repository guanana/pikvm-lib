"""
Local servers on 127.0.0.1 for the timeout tests: what a PiKVM the network dropped
looks like from the client's side (it accepts, then sends nothing), and a websocket
server small enough to script (answer pings, send messages, stay silent).
"""

import base64
import hashlib
import logging
import socket
import struct
import threading
from unittest.mock import patch

from pikvm_lib.pikvm_websocket import PiKVMWebsocket

WEBSOCKET_GUID = b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

OPCODE_TEXT = 0x1
OPCODE_CLOSE = 0x8
OPCODE_PING = 0x9
OPCODE_PONG = 0xA


def _recv_exact(connection, size):
    data = b''
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise ConnectionError('client closed')
        data += chunk
    return data


def read_frame(connection):
    """One frame from the client (masked, as clients send them): (opcode, payload)."""
    first, second = _recv_exact(connection, 2)
    opcode = first & 0x0F
    length = second & 0x7F
    if length == 126:
        length = struct.unpack('>H', _recv_exact(connection, 2))[0]
    elif length == 127:
        length = struct.unpack('>Q', _recv_exact(connection, 8))[0]
    mask = _recv_exact(connection, 4) if second & 0x80 else b''
    payload = _recv_exact(connection, length)
    if mask:
        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
    return opcode, payload


def frame(opcode, payload):
    """One unmasked frame from the server."""
    if isinstance(payload, str):
        payload = payload.encode()
    if len(payload) < 126:
        header = bytes([0x80 | opcode, len(payload)])
    else:
        header = bytes([0x80 | opcode, 126]) + struct.pack('>H', len(payload))
    return header + payload


class LocalServer:
    """
    Accepts connections on 127.0.0.1, each served in its own thread:

    - handshake=False: accepts and sends nothing, ever (not even the websocket handshake).
    - handshake=True: completes the websocket handshake, sends `messages` (text frames), and then:
      - answer_pings=False: sends nothing more.
      - answer_pings=True: answers each ping with `before_pong` text frames and then a pong, carrying
        `pong_payload` if given, else the ping's own payload.

    `connections` counts the connections accepted. stop() closes everything.
    """

    def __init__(self, handshake=False, messages=(), answer_pings=False, before_pong=(), pong_payload=None):
        self.handshake = handshake
        self.messages = list(messages)
        self.answer_pings = answer_pings
        self.before_pong = list(before_pong)
        self.pong_payload = pong_payload
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.sockets = []
        self.connections = 0
        self.stopped = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.stopped.is_set():
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.sockets.append(connection)
            self.connections += 1
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection):
        try:
            if not self.handshake:
                return
            request = b''
            while b'\r\n\r\n' not in request:
                chunk = connection.recv(4096)
                if not chunk:
                    return
                request += chunk
            key = next(line.split(b':', 1)[1].strip() for line in request.split(b'\r\n')
                       if line.lower().startswith(b'sec-websocket-key'))
            accept = base64.b64encode(hashlib.sha1(key + WEBSOCKET_GUID).digest())
            connection.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                               b'Sec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
            for message in self.messages:
                connection.sendall(frame(OPCODE_TEXT, message))
            if not self.answer_pings:
                return
            while not self.stopped.is_set():
                opcode, payload = read_frame(connection)
                if opcode == OPCODE_PING:
                    for message in self.before_pong:
                        connection.sendall(frame(OPCODE_TEXT, message))
                    pong = payload if self.pong_payload is None else self.pong_payload
                    connection.sendall(frame(OPCODE_PONG, pong))
                elif opcode == OPCODE_CLOSE:
                    connection.sendall(frame(OPCODE_CLOSE, payload))
                    return
        except (OSError, ConnectionError):
            return

    def stop(self):
        self.stopped.set()
        self.listener.close()
        for connection in self.sockets:
            try:
                connection.close()
            except OSError:
                pass


def local_websocket(port, timeout, activate_streamer=True, max_retries=1):
    """A PiKVMWebsocket connected over ws:// to a LocalServer (PiKVMWebsocket itself always uses wss)."""
    with patch.object(PiKVMWebsocket, '_connect', return_value=None):
        client = PiKVMWebsocket('127.0.0.1', 'user', 'password', cert_trusted=True, max_retries=max_retries,
                                retry_delay=0, activate_streamer=activate_streamer, timeout=timeout)
    client.base_url = f'ws://127.0.0.1:{port}/'
    client.logger = logging.getLogger('pikvm-lib-tests')
    client.ws = client._connect()
    return client
