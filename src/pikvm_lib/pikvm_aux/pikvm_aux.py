import json
import pyotp
from urllib.parse import urljoin
import logging
import requests

# Default timeouts. A call to a PiKVM that the network dropped, or a server that accepts and never answers,
# used to wait forever. Each can be changed per client (PiKVM(http_timeout=..., ws_timeout=...,
# streamer_timeout=...)), and None waits as long as it takes, as before.

# (connect, read) in seconds, as requests takes it. The read timeout is the longest wait for the next
# bytes, not for the whole answer, so a large snapshot that is still arriving is not cut off.
DEFAULT_HTTP_TIMEOUT = (10.0, 30.0)
# An MSD image upload: kvmd answers only after the last byte is written.
DEFAULT_UPLOAD_TIMEOUT = (10.0, 300.0)
# A websocket's connect (TCP, TLS and the upgrade), then each recv, send and ping on it.
DEFAULT_WS_TIMEOUT = 15.0
# The whole wait for kvmd to report the streamer's video source online.
DEFAULT_STREAMER_TIMEOUT = 30.0
# How long check_connection waits for the pong to its ping.
DEFAULT_CHECK_TIMEOUT = 3.0


class BuildPiKVM:
    def __init__(self, hostname, username, password, secret=None, schema="https", cert_trusted=False,
                 http_timeout=DEFAULT_HTTP_TIMEOUT):
        """
        Initializes the PiKVM object.

        Parameters:
        - hostname: The hostname or IP address of the PiKVM device.
        - username: The username for authentication.
        - password: The password for authentication.
        - secret: The secret for two-factor authentication (optional).
        - schema: The protocol schema, either "http" or "https" (default is "https").
        - cert_trusted: Whether the SSL certificate is issue by a trusted authority or not (default is False).
        - http_timeout: Timeout of every HTTP request, as requests takes it: seconds, or a (connect, read)
          tuple (default is (10, 30)). None waits as long as it takes.
        """
        self.hostname = hostname
        self.username = username
        self.password = password
        self.secret = secret  # Can be found in /etc/kvmd/totp.secret
        self.certificate_trusted = cert_trusted
        self.http_timeout = http_timeout
        self.logger = logging.getLogger(__name__)
        self.schema = schema
        self.headers = self._set_headers()
        self.base_url = f"{self.schema}://{self.hostname}/placeholder"

    def _set_headers(self):
        """
        Sets the HTTP headers for authentication.

        Returns:
        - dict: The headers.
        """
        if self.secret:
            kvmd_passwd = self.password + pyotp.TOTP(self.secret).now()
        else:
            kvmd_passwd = self.password

        headers = {
            "X-KVMD-User": self.username,
            "X-KVMD-Passwd": kvmd_passwd
        }
        return headers


class PiKVMAuxRequests:
    def _call(self, path, options=None):
        """
        Forms the complete URL for an API call.

        Parameters:
        - path: The API endpoint path.
        - options: Query parameters (optional).

        Returns:
        - str: The complete URL.
        """
        self.logger.debug(
            f"Parameters: schema: {self.schema}, hostname: {self.hostname}, path={path}, options={options}")
        if not options:
            url = urljoin(self.base_url, path)
        else:
            url = urljoin(urljoin(self.base_url, path), f"?{options}")
        self.logger.info(f"Calling: {url}")
        return url

    def _get(self, path, options=None):
        """
        Performs a GET request.

        Parameters:
        - path: The API endpoint path.
        - options: Query parameters (optional).

        Returns:
        - requests.Response: The HTTP response object.

        Raises:
        - requests.exceptions.Timeout: If the server does not connect or answer in time.
        """
        url = self._call(path, options)
        resp = requests.get(url, headers=self.headers, verify=self.certificate_trusted, timeout=self.http_timeout)
        return resp

    def _post(self, path, options=None, **req_kwargs):
        """
        Performs a POST request.

        Parameters:
        - path: The API endpoint path.
        - options: Query parameters (optional).
        - req_kwargs: Additional request parameters. A timeout given here replaces the client's http_timeout.

        Returns:
        - requests.Response: The HTTP response object.

        Raises:
        - requests.exceptions.Timeout: If the server does not connect or answer in time.
        """
        url = self._call(path, options)
        req_kwargs.setdefault('timeout', self.http_timeout)
        resp = requests.post(url, headers=self.headers, verify=self.certificate_trusted, **req_kwargs)
        return resp

    def _get_infos(self, path):
        """
        Performs a GET request and returns parsed result information.

        Parameters:
        - path: The API endpoint path.

        Returns:
        - dict: Parsed result information.
        """
        resp = self._get(path).text
        self.logger.debug(resp)
        return json.loads(resp)['result']

    # Posts
    def _posts(self, path, action_name=None, action=None, valid_actions=None):
        """
        Performs a POST request with specified action parameters.

        Parameters:
        - path: The API endpoint path.
        - action_name: The name of the action parameter.
        - action: The action value.
        - valid_actions: Valid action values.

        Returns:
        - None
        """
        if action not in valid_actions:
            self.logger.error(f"{action} not a valid option. Valid options = {valid_actions}")
            raise
        self._post(path, options=f"{action_name}={action}")


