import os
from io import BytesIO
from PIL import Image
import random
import string
import time

import websocket

from pikvm_lib.pikvm_aux.pikvm_endpoints_base import PiKVMEndpoints
from pikvm_lib.pikvm_websocket import PiKVMWebsocket, CONNECTION_ERRORS

class PiKVMStreamer(PiKVMEndpoints):

    def _new_websocket(self, activate_streamer=False):
        """
        Builds a websocket to this PiKVM with the client's settings (ws_timeout). Every websocket the
        client opens comes from here, the streamer one included.

        Parameters:
        - activate_streamer: Ask kvmd to run the video streamer while it is open (default is False).

        Returns:
        - PiKVMWebsocket: The connected websocket.
        """
        return PiKVMWebsocket(
            self.hostname,
            self.username,
            self.password,
            self.secret,
            self.certificate_trusted,
            activate_streamer=activate_streamer,
            timeout=self.ws_timeout,
        )

    def _await_streamer_initialization(self, timeout=None, ws_client=None):
        """
        Awaits the streamer to be initialized.
        
        The limit holds even when kvmd sends nothing: each read waits only for the time that is left.

        Parameters:
        - timeout: Maximum time in seconds to wait for initialization (default is the client's
          streamer_timeout, 30)
        - ws_client: The websocket to read (default is the client's ws_client)
        
        Returns:
        - bool: True if initialization succeeded, False if timed out or the websocket closed
        """
        if timeout is None:
            timeout = self.streamer_timeout
        if ws_client is None:
            ws_client = self.ws_client
        self.logger.info(f"Awaiting streamer initialization (timeout: {timeout}s)")
        deadline = None if timeout is None else time.monotonic() + timeout

        while True:
            # None: no limit, each read waits as long as it takes.
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                self.logger.warning(f"Streamer initialization timed out after {timeout} seconds")
                return False
            try:
                message = ws_client.get_json_message(timeout=remaining)
                self.logger.debug(f"Received message: {message}")
                if (isinstance(message, dict) and 
                    message.get('event_type') == 'streamer' and 
                    message.get('event', {}).get('streamer', {}).get('source', {}).get('online', False)):
                    return True
            except websocket.WebSocketTimeoutException:
                continue
            except CONNECTION_ERRORS as e:
                # Every later read would fail the same way at once.
                self.logger.warning(f"Streamer websocket failed while awaiting initialization: {e}")
                return False
            except Exception as e:
                self.logger.debug(f"Error processing streamer message: {e}")
                continue

    def _ensure_streamer_started(self):
        """
        Ensures the streamer is started: the client's websocket is one that runs it (stream=1) and kvmd
        reports its video source online.

        Raises:
        - Exception: If kvmd does not report the source online within streamer_timeout. A new
          streamer websocket is then closed and the client keeps its old websocket; a reconnected one is
          reset, so the next call opens a new one.
        - The websocket's connection errors, if it cannot connect. The client keeps its old websocket.
        """
        current = self.ws_client
        if current is not None and current.streamer_active:
            if current._ensure_connection():
                return
            # It reconnected: kvmd starts the stream again for the new connection.
            if not self._await_streamer_initialization(ws_client=current):
                self.logger.error("Failed to initialize streamer")
                self.reset_streamer()
                raise Exception("Failed to initialize streamer")
            return

        self.logger.info("Starting new streamer enabled websocket")
        streamer_ws = self._new_websocket(activate_streamer=True)
        if not self._await_streamer_initialization(ws_client=streamer_ws):
            self.logger.error("Failed to initialize streamer")
            # timeout=0: a websocket that did not answer will not answer the close either.
            streamer_ws.close(timeout=0)
            raise Exception("Failed to initialize streamer")
        self.ws_client = streamer_ws
        if current is not None:
            current.close()

    def reset_streamer(self):
        """
        Closes the streamer websocket and marks it inactive, so the next snapshot opens a new one instead
        of trusting a connection that failed. Keys sent in between reconnect it as before.
        """
        ws_client = self.ws_client
        if ws_client is None or not ws_client.streamer_active:
            return
        # timeout=0: the connection may be the one that failed, which will not answer the close.
        ws_client.close(timeout=0)
        ws_client.streamer_active = False
        # A later reconnect (a key sent in between) must not start the stream again.
        ws_client.base_wss = "/api/ws?stream=0"

    
    def get_streamer_state(self, path="/api/streamer"):
        """
        Gets the state of the streamer subsystem.

        Parameters:
        - path: The Streamer state endpoint path (default is "/api/streamer").

        Returns:
        - dict: Streamer subsystem state information.
        """
        return self._get_infos(path)
    
    # @staticmethod
    # def _make_random_id():
    #     chars = string.ascii_letters + string.digits
    #     return ''.join(random.choice(chars) for _ in range(16))
    
    # def initialize_streamer(self, path="/kvm/streamer/stream"):
    #     """
    #     Initializes the streamer subsystem.

    #     Parameters:
    #     - path: The Streamer state endpoint path (default is "/api/streamer").
    #     """
    #     options = "key={}".format(PiKVMStreamer._make_random_id())
    #     return self._get(path, options).content

    def _validate_streamer_response(self, response):
        """
        Validates the streamer response for potential JSON errors.
        
        Parameters:
        - response: The response object to validate
        
        Returns:
        - bool: True if response is valid, False if it contains errors
        """
        try:
            json_response = response.json()
            if 'result' in json_response and 'error' in json_response['result']:
                return False
        except ValueError:
            # Response is not JSON, proceed with normal handling
            pass
        return True

    def get_streamer_snapshot(self, path="/api/streamer/snapshot", snapshot_path=os.getcwd(), filename="snapshot.jpeg",
                              ocr=False):
        """
        Gets screen snapshot

        Parameters:
        - path: The Streamer state endpoint path (default is "/api/streamer").
        - snapshot_path: Folder to download the snapshot to (default is _current path_)
        - filename: Name of the snapshot or text file name if ocr is enabled (default is "snapshot.jpeg")
        - ocr: Enable OCR recognition and creates a text file instead

        Returns:
        - file: Path to the file.

        Raises:
        - requests.exceptions.Timeout: If the snapshot request times out (the streamer websocket is reset)
        """
        self._ensure_streamer_started()

        options = "allow_offline=1"
        if ocr:
            if filename.endswith(".jpeg"):
                self.logger.warning("Detected OCR but jpeg extension found, changing to txt")
                filename = f"{os.path.splitext(filename)[0]}.txt"
            options = "ocr=1&allow_offline=1"
        else:
            if filename.endswith(".txt"):
                self.logger.warning("OCR off but txt extension found, changing to jpeg")
                filename = f"{os.path.splitext(filename)[0]}.jpeg"

        response = self._get_snapshot(path, options)
        if not self._validate_streamer_response(response):
            self.ws_client.close()
            return self.get_streamer_snapshot(path, snapshot_path, filename, ocr)
        response_content = response.content
        file = os.path.join(snapshot_path, filename)
        f = open(file, 'wb')
        f.write(response_content)
        f.close()
        self.logger.info(f"Writing snapshot to: {file}")
        return file

    def _get_snapshot(self, path, options):
        """The snapshot request. If it fails, the streamer websocket is reset first: the connection that failed
        may be the network's, and the next snapshot should not trust it."""
        try:
            return self._get(path, options)
        except Exception:
            self.reset_streamer()
            raise

    def get_streamer_image(self, path="/api/streamer/snapshot", max_retries=3) -> Image.Image:
        """
        Gets screen snapshot as bytes

        Parameters:
        - path: The Streamer state endpoint path (default is "/api/streamer/snapshot").
        - max_retries: Maximum number of retry attempts (default is 3)

        Returns:
        - Image.Image: PIL Image object containing the snapshot
        
        Raises:
        - Exception: If maximum retries are exceeded
        - requests.exceptions.Timeout: If the snapshot request times out (the streamer websocket is reset)
        """
        self._ensure_streamer_started()
        options = "allow_offline=1"
        response = self._get_snapshot(path, options)
        if not self._validate_streamer_response(response):
            if max_retries <= 0:
                self.logger.error("Failed to get valid streamer image after multiple attempts")
                raise Exception("Maximum retries exceeded when getting streamer image")
            
            self.logger.info(f"Invalid streamer response, retrying ({max_retries} attempts left)")
            self.ws_client.close()
            return self.get_streamer_image(path, max_retries - 1)
            
        response_content = response.content
        bytes_im = BytesIO(response_content)
        source_im = Image.open(bytes_im, formats=['JPEG'])
        return source_im
