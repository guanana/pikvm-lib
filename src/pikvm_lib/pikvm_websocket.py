"""
Module for interacting with PiKVM server using WebSocket
"""

from collections import deque
from contextlib import contextmanager
from typing import Optional
from urllib.parse import urljoin

import websocket
import ssl
import time
import re
import json

from pikvm_lib.pikvm_aux.pikvm_aux import BuildPiKVM, DEFAULT_WS_TIMEOUT, DEFAULT_CHECK_TIMEOUT
from pikvm_lib.keymaps import KEYMAP_BASE,KEYMAP_SHIFT, TYPEABLE_CHARACTERS, describe_untypeable

# What a websocket raises when its connection is gone or does not answer in time:
# websocket-client's own errors (closed, timeout, protocol) and the socket's
# (ConnectionResetError, BrokenPipeError, TimeoutError, ssl.SSLError).
CONNECTION_ERRORS = (websocket.WebSocketException, OSError)

# Text messages check_connection reads while it waits for its pong, kept for
# get_json_message. Bounded: nobody may ever read them.
PENDING_MESSAGES_LIMIT = 64

# Marks a timeout argument that was not given, since None means "no timeout".
_UNSET = object()


class PiKVMWebsocket(BuildPiKVM):
    """
    Class for sending keyboard events to PiKVM server over WebSocket
    """

    def __init__(self, hostname: str, username: str, password: str, secret: str = None, cert_trusted: bool = False,
                 extra_verbose: bool = False, max_retries: int = 3, retry_delay: float = 1.0, activate_streamer: bool = False,
                 timeout: Optional[float] = DEFAULT_WS_TIMEOUT):

        """
        Initialize PiKVMWebsocket object

        :param hostname: PiKVM server hostname or IP address
        :param username: PiKVM server username
        :param password: PiKVM server password
        :param secret: PiKVM server secret (optional)
        :param cert_trusted: Whether to trust server's SSL certificate (optional)
        :param extra_verbose: Print extra logging information (optional)
        :param max_retries: Maximum number of connection retry attempts (optional)
        :param retry_delay: Delay between retry attempts in seconds (optional)
        :param timeout: Seconds for the connect (TCP, TLS and the upgrade), then for each recv, send and ping
            (default 15). None waits as long as it takes.
        """
        super().__init__(hostname, username, password, secret, schema="wss", cert_trusted=cert_trusted)

        self.base_wss = "/api/ws?stream={}".format(int(activate_streamer))
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.extra_verbose = extra_verbose
        self.timeout = timeout
        self._pending = deque(maxlen=PENDING_MESSAGES_LIMIT)
        self.ws = self._connect()
        self.streamer_active = activate_streamer
        self.map_csv = KEYMAP_BASE
        self.map_shift_csv = KEYMAP_SHIFT
        if self.extra_verbose:
            self.logger.debug(self.ws)

    def __enter__(self):
        """Support for context manager"""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Ensure websocket is closed when exiting context"""
        self.close()

    def _connect(self):
        """
        Connect to PiKVM server over WebSocket with retry mechanism

        :return: WebSocket object
        :raises: Exception after max_retries attempts
        """
        retries = 0
        last_exception = None
        self.logger.debug(f"Connecting to {self.base_url} with {self.base_wss}")
        while retries < self.max_retries:
            try:
                if not self.certificate_trusted:
                    ws = websocket.WebSocket(sslopt={"cert_reqs": ssl.CERT_NONE})
                else:
                    ws = websocket.WebSocket()
                url = urljoin(self.base_url, self.base_wss)
                # The timeout is set on the socket before it connects, and stays
                # on it for every later recv, send and ping.
                ws.connect(url, header=self.headers, timeout=self.timeout)
                self.logger.debug(f"Connected to {url} successfully")
                # Messages from the old connection are about a state that is gone.
                self._pending.clear()
                return ws
            except Exception as e:
                last_exception = e
                retries += 1
                if retries < self.max_retries:
                    self.logger.info(f"WebSocket connection attempt {retries} failed: {e}. Retrying in {self.retry_delay} seconds...")
                    time.sleep(self.retry_delay)

        self.logger.error(f"Failed to connect to WebSocket after {self.max_retries} attempts: {last_exception}")
        raise last_exception

    def _ensure_connection(self):
        """
        Ensure WebSocket connection is active, reconnect if necessary

        A ping that goes out does not prove the connection is alive: on a connection
        the network dropped it only fills the send buffer. check_connection waits for
        the answer.

        :return: True if the connection was kept, False if it was reconnected
        """
        try:
            self.ws.ping()
        except CONNECTION_ERRORS as e:
            self.logger.info(f"WebSocket connection lost: {e}. Attempting to reconnect...")
            self._close_quietly()
            self.ws = self._connect()
            return False
        return True

    def _close_quietly(self):
        """Close a websocket whose connection failed, at once: without waiting for kvmd's reply to the close
        (websocket-client waits up to 3 s, which a dead connection never sends), and ignoring errors."""
        try:
            self.ws.close(timeout=0)
        except Exception:
            pass

    def check_connection(self, timeout: Optional[float] = DEFAULT_CHECK_TIMEOUT, reconnect: bool = True) -> bool:
        """
        Check that kvmd still answers on this websocket: send a ping and wait for its pong.

        Unlike a plain ping, this finds a connection the network dropped without either side
        noticing, where sends go nowhere without an error. It costs one round trip to the PiKVM,
        and up to `timeout` when the connection is dead. Text messages read while waiting are
        kept for get_json_message.

        :param timeout: Seconds to wait for the pong (default 3). None waits as long as it takes.
        :param reconnect: Reconnect when there is no pong (default True); its errors are raised.
        :return: True if kvmd answered, False if it did not (and the websocket was reconnected
            when `reconnect` is set)
        """
        payload = f"pikvm-lib-check-{time.monotonic_ns()}".encode()
        deadline = None if timeout is None else time.monotonic() + timeout
        alive = False
        try:
            with self._socket_timeout(timeout):
                self.ws.ping(payload)
                while True:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        self.ws.settimeout(remaining)
                    opcode, frame = self.ws.recv_data_frame(control_frame=True)
                    if opcode == websocket.ABNF.OPCODE_PONG:
                        # A pong to an earlier ping (_ensure_connection's) does not count.
                        if frame.data == payload:
                            alive = True
                            break
                    elif opcode == websocket.ABNF.OPCODE_TEXT:
                        data = frame.data
                        self._pending.append(data.decode('utf-8', 'replace') if isinstance(data, bytes) else data)
                    elif opcode == websocket.ABNF.OPCODE_CLOSE:
                        break
        except CONNECTION_ERRORS as e:
            self.logger.info(f"WebSocket connection check failed: {e}")
        if not alive:
            self.logger.info(f"WebSocket did not answer a ping within {timeout} seconds")
            if reconnect:
                self._close_quietly()
                self.ws = self._connect()
        return alive

    @contextmanager
    def _socket_timeout(self, timeout):
        """Use `timeout` on the websocket for the block, then restore its own."""
        if timeout is _UNSET:
            yield
            return
        previous = self.ws.gettimeout()
        self.ws.settimeout(timeout)
        try:
            yield
        finally:
            try:
                self.ws.settimeout(previous)
            except Exception:
                pass

    def _send_with_retry(self, event_str: str):
        """
        Send WebSocket message with automatic reconnection

        :param event_str: Event string to send
        """
        retries = 0
        while retries < self.max_retries:
            try:
                self._ensure_connection()
                self.ws.send(event_str)
                return
            except CONNECTION_ERRORS as e:
                retries += 1
                if retries >= self.max_retries:
                    self.logger.error(f"Failed to send WebSocket message after {self.max_retries} attempts: {e}")
                    raise
                self.logger.info(f"Send attempt {retries} failed: {e}. Retrying in {self.retry_delay} seconds...")
                time.sleep(self.retry_delay)
                self._close_quietly()
                self.ws = self._connect()

    def close(self, **kwargs):
        """
        Close WebSocket connection to PiKVM server

        :param kwargs: keyword arguments to pass to WebSocket.close()
        """
        self.ws.close(**kwargs)
    
    def get_json_message(self, timeout=_UNSET):
        """
        Receive and parse a JSON message from the WebSocket connection.
        
        :param timeout: Seconds to wait for this message (default is the websocket's timeout; None waits
            as long as it takes)
        :return: Parsed JSON message as a Python object, or None if parsing fails
        :raises websocket.WebSocketTimeoutException: If no message arrives in time
        :raises websocket.WebSocketConnectionClosedException: If the connection is closed
        """
        if self._pending:
            message = self._pending.popleft()
        else:
            with self._socket_timeout(timeout):
                message = self.ws.recv()
        try:
            return json.loads(message)
        except json.JSONDecodeError as e:
            self.logger.debug(f"Failed to parse JSON message: {e} Raw message: {message}")
            return None

    def _map_csv(self, csvname: str = "keymap.csv"):
        """
        Read key mappings from a CSV file bundled with this package.

        :param csvname: CSV filename (default: keymap.csv)
        :return: dictionary of key mappings
        """
        if csvname == "keymap.csv":
            return KEYMAP_BASE
        elif csvname == "keymap_shift.csv":
            return KEYMAP_SHIFT

    def _create_event(self, key, state: str):
        """
        Create JSON event message to send to PiKVM server

        :param key: key to send
        :param state: key press state (true for pressed, false for released)
        :return: JSON message
        """
        event = f'{{"event_type": "key", "event": {{"key": "{key}", "state": {state}}}}}'
        if self.extra_verbose:
            self.logger.debug(event)
        return event

    def _send_extra_key(self, key: str):
        """
        Send key press event for a special key that is not defined in the key map

        :param key: special key to send
        """
        try:
            if self.extra_verbose:
                self.logger.debug(f"Found special keys to send: {key}")
            self.send_key(self.map_csv[key])
        except KeyError:
            try:
                if self.extra_verbose:
                    self.logger.debug(f"Looking for 'shift' key to send: {key}")
                # Special case for "
                if key == '"':
                    self._send_shift_key("Quote")
                    return

                self._send_shift_key(self.map_shift_csv[key])
            except KeyError:
                self.logger.debug(f"Special key found that cannot be recognised {key}")

    def _find_special_keys(self, text: str):
        """
        Find all the special keys in a string of text.

        :param text: The text to search.

        Returns:
            List[re.Match]: A list of matches for the special keys.
        """
        matches = []
        p = re.compile(r"<(?P<word>\w+)>")
        for m in p.finditer(text):
            if any(key in m.group() for key in self.map_csv.keys()):
                self.logger.debug(f"Found special keys to send: {m.start(), m.end(), m.group()}")
                matches.append(m)
        return matches

    def _send_shift_key(self, key):
        """
        Send a shift key press event. Used mainly for upper case and special characters

        :param key: The key to send.
        """
        self._send_with_retry(self._create_event("ShiftLeft", "true"))
        self.send_key(key)
        self._send_with_retry(self._create_event("ShiftLeft", "false"))

    def _send_standard_keys(self, key):
        """
        Send a key press event for a standard key.

        :param key: The key to send.
        """
        if key.isupper():
            self._send_shift_key(f"Key{key.upper()}")
            if self.extra_verbose:
                self.logger.debug(f"Upper case {key} sent")
        elif key.isdigit():
            self.send_key(f"Digit{key}")
        elif key.isspace():
            self.send_key("Space")
            if self.extra_verbose:
                self.logger.debug(f"Space sent")
        else:
            self.send_key(f"Key{key.upper()}")

    def send_ctrl_alt_sup(self):
        """
        Sends the Ctrl+Alt+Delete key combination.
        """
        self._send_with_retry(self._create_event("ControlLeft", "true"))
        time.sleep(0.05)
        self._send_with_retry(self._create_event("AltLeft", "true"))
        time.sleep(0.05)
        self._send_with_retry(self._create_event("Delete", "true"))
        time.sleep(0.05)
        self._send_with_retry(self._create_event("ControlLeft", "false"))
        time.sleep(0.05)
        self._send_with_retry(self._create_event("AltLeft", "false"))
        time.sleep(0.05)
        self._send_with_retry(self._create_event("Delete", "false"))
        time.sleep(0.05)

    def send_key(self, key):
        """
        Send a key press event for a key.

        :param key: The key to send.
        """
        self._send_with_retry(self._create_event(key, "true"))
        time.sleep(0.05)
        self._send_with_retry(self._create_event(key, "false"))
        if self.extra_verbose:
            self.logger.debug(f"Key: {key} sent")
        time.sleep(0.001)

    def send_key_press(self, key, action: str = "true"):
        """
        Send a key press event for a key.

        :param action: It can be true for press or false to release. Default true/pressed
        :param key: The key to send.
        """
        if action not in ["true", "false"]:
            self.logger.error("It can only be true for press or false for release")
            self.logger.error(f"Failed trying to action key {key}")
            raise
        self._send_with_retry(self._create_event(key, action))
        time.sleep(0.05)
        if self.extra_verbose:
            self.logger.debug(f"Key: {key} sent")
        time.sleep(0.001)

    def send_input(self, text: str):
        """
        Send a text input to the PiKVM server.

        :param text: The text to send.
        """
        self.logger.debug(f"Sending input {text}")
        matches = self._find_special_keys(text)
        # Checked before anything is sent: a character with no key used to be
        # typed as Space (any whitespace, "\r" and "\n" included) or dropped.
        special_positions = set()
        for match in matches:
            special_positions.update(range(match.start(), match.end()))
        for idx, key in enumerate(text):
            if idx not in special_positions and key not in TYPEABLE_CHARACTERS:
                raise ValueError(describe_untypeable(key, idx))
        iteration = enumerate(text)
        for idx, key in iteration:
            if matches and matches[0].start() == idx:
                self.send_key(matches[0].group("word"))
                self.logger.debug(f"Sent special key {matches[0].group('word')}")
                characters_to_remove = matches[0].end() - matches[0].start() - 1
                [next(iteration) for _ in range(characters_to_remove)]
                matches.pop(0)
            elif key in ("\r", "\n"):
                # "\r\n" is one line break, as are a lone "\r" and "\n".
                self.send_key("Enter")
                if key == "\r" and text[idx + 1:idx + 2] == "\n":
                    next(iteration)
            elif key == "\t":
                self.send_key("Tab")
            elif key.isalpha() or key == " " or key.isdigit():
                self._send_standard_keys(key)
            else:
                self._send_extra_key(key)
