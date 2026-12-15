import requests

from pikvm_lib.pikvm_atx import PiKVMATX
from pikvm_lib.pikvm_aux.pikvm_aux import BuildPiKVM
from pikvm_lib.pikvm_gpio import PiKVMGPIO
from pikvm_lib.pikvm_msd import PiKVMMSD
from pikvm_lib.pikvm_streamer import PiKVMStreamer
from pikvm_lib.pikvm_websocket import PiKVMWebsocket
from pikvm_lib.pikvm_mouse import PiKVMMouse
from pikvm_lib.pikvm_keyboard import PiKVMKeyboard
from pikvm_lib.pikvm_aux.pikvm_aux import (DEFAULT_HTTP_TIMEOUT, DEFAULT_WS_TIMEOUT, DEFAULT_STREAMER_TIMEOUT,
                                         DEFAULT_CHECK_TIMEOUT)

class PiKVM(BuildPiKVM, PiKVMATX, PiKVMGPIO, PiKVMMSD, PiKVMStreamer, PiKVMMouse, PiKVMKeyboard):

    def __init__(self, hostname, username, password, secret=None, schema="https", cert_trusted=False, ws_client='initialize',
                 http_timeout=DEFAULT_HTTP_TIMEOUT, ws_timeout=DEFAULT_WS_TIMEOUT,
                 streamer_timeout=DEFAULT_STREAMER_TIMEOUT):
        """
        Initializes the PiKVM client: checks the system info and, unless ws_client says otherwise, opens its websocket.

        Parameters:
        - hostname, username, password, secret, schema, cert_trusted: As BuildPiKVM.
        - ws_client: 'initialize' (default) opens a websocket; None opens none until one is needed; anything else
          is used as the websocket.
        - http_timeout: Timeout of every HTTP request, as requests takes it (default is (10, 30): connect, read).
        - ws_timeout: Seconds for every websocket's connect, and each recv, send and ping on it (default is 15).
        - streamer_timeout: Seconds to wait for kvmd to report the streamer's video source online (default is 30).

        A timeout of None waits as long as it takes.
        """
        BuildPiKVM.__init__(self, hostname, username, password, secret, schema, cert_trusted, http_timeout=http_timeout)
        PiKVMKeyboard.__init__(self)
        PiKVMMouse.__init__(self)
        self.ws_timeout = ws_timeout
        self.streamer_timeout = streamer_timeout
        
        if self.schema not in ["http", "https"]:
            self.logger.error("Schema must be http or https")
            raise
        if not self.certificate_trusted:
            self.logger.debug("Disabling SSL certificate verification")
            requests.packages.urllib3.disable_warnings()
        self.systeminfo = self.get_system_info()
        if ws_client == 'initialize':
            self.ws_client = self._new_websocket()
        else:
            self.ws_client = ws_client
        
    def check_connection(self, timeout=DEFAULT_CHECK_TIMEOUT, reconnect=True):
        """
        Checks that kvmd still answers on the client's websocket (PiKVMWebsocket.check_connection): a ping and its
        pong. Call it before sending input after the websocket has been idle, to find a connection the network
        dropped, where sends go nowhere without an error.

        Parameters:
        - timeout: Seconds to wait for the pong (default is 3).
        - reconnect: Reconnect when there is no pong (default is True).

        Returns:
        - bool: True if kvmd answered, False if not (or the client has no websocket).
        """
        if self.ws_client is None:
            return False
        return self.ws_client.check_connection(timeout=timeout, reconnect=reconnect)


    def attach_ws_client(self, ws_client: PiKVMWebsocket):
        """
        Attaches a websocket to the streamer.
        """
        self.ws_client = ws_client

    def __enter__(self):
        """Support for context manager."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Ensure websocket client is closed when exiting context."""
        self.close()

    def close(self):
        """Closes the attached WebSocket client if present."""
        if self.ws_client is not None:
            try:
                self.ws_client.close()
            finally:
                self.ws_client = None
        

    def _auth(self, path="/api/auth/check"):
        """
        Checks if the user is authenticated.

        Parameters:
        - path: The authentication check endpoint path (default is "/api/auth/check").

        Returns:
        - bool: True if authenticated, False otherwise.
        """
        if self._get(path).status_code == 200:
            return True
        return False

    def isauth(self):
        """
        Checks and logs whether the user is authenticated.

        Returns:
        - bool: True if authenticated, False otherwise.
        """
        if self._auth():
            self.logger.info("User is authenticated")
        else:
            self.logger.info("User NOT authenticated")
        return self._auth()

    # Gets

    def get_system_info(self, path="/api/info"):
        """
        Gets system information.

        Parameters:
        - path: The system information endpoint path (default is "/api/info").

        Returns:
        - dict: System information.
        """
        return self._get_infos(path)

    def get_system_log(self, path="/api/log", seek=3600):
        """
        Gets the system log.

        Parameters:
        - path: The system log endpoint path (default is "/api/log").
        - seek: The time to seek in seconds (default is 3600).

        Returns:
        - None
        """
        self.logger.debug(self._get(path, f"seek={seek}").text)

    def get_prometheus_metrics(self, path="/api/export/prometheus/metrics"):
        """
        Gets Prometheus metrics.

        Parameters:
        - path: The Prometheus metrics endpoint path (default is "/api/export/prometheus/metrics").

        Returns:
        - dict: Prometheus metrics information.
        """
        return self._get_infos(path)
