from typing import TypedDict, Literal, Union
import time
import json

from pikvm_lib.pikvm_aux.pikvm_endpoints_base import PiKVMEndpoints

class KeyEvent(TypedDict):
    """Type definition for keyboard events"""
    event_type: Literal["key"]
    event: dict[Literal["key", "state"], str]

class MouseButtonEventData(TypedDict):
    """Type definition for mouse button event data"""
    button: Literal["left", "right", "middle", "up", "down"]
    state: Literal["true", "false"]

class MouseButtonEvent(TypedDict):
    """Type definition for mouse button events"""
    event_type: Literal["mouse_button"]
    event: MouseButtonEventData

class MouseMoveEvent(TypedDict):
    """Type definition for mouse movement events"""
    event_type: Literal["mouse_move"]
    event: dict[Literal["to"], dict[Literal["x", "y"], int]]

class MouseWheelDelta(TypedDict):
    """Wheel steps on each axis, as kvmd reads them (-127 to 127 each)"""
    x: int
    y: int

class MouseWheelEventData(TypedDict):
    """Type definition for mouse wheel event data"""
    delta: MouseWheelDelta

class MouseWheelEvent(TypedDict):
    """Type definition for mouse wheel events"""
    event_type: Literal["mouse_wheel"]
    event: MouseWheelEventData

# kvmd clamps each wheel axis to a signed byte (kvmd.mouse.MouseDelta)
MOUSE_WHEEL_DELTA_MIN = -127
MOUSE_WHEEL_DELTA_MAX = 127

Event = Union[KeyEvent, MouseButtonEvent, MouseMoveEvent, MouseWheelEvent]



class PiKVMMouse(PiKVMEndpoints):

    def __init__(self):
        self.width = None
        self.height = None
        self.extra_verbose = False

    def send_mouse_event(self, button: str, state: str = "true"):
        """
        Send a mouse button event to the PiKVM server.

        :param button: Mouse button name ("left", "right", "middle", "up", "down")
        :param state: Button state ("true" for press, "false" for release)
        """
        if state not in ["true", "false"]:
            self.logger.error("State can only be 'true' for press or 'false' for release")
            raise ValueError("Invalid mouse button state")

        if button not in ["left", "right", "middle", "up", "down"]:
            self.logger.error("Button must be one of: left, right, middle, up, down")
            raise ValueError("Invalid mouse button")
        
        event: MouseButtonEvent = {
            "event_type": "mouse_button",
            "event": {
                "button": button,
                "state": state
            }
        }
        self.ws_client._send_with_retry(json.dumps(event))
        if self.extra_verbose:
            self.logger.debug(f"Mouse button {button} {state} sent")

    def _scale_mouse_xy_to_i16(self, screenx: int, screeny: int, width: int, height: int) -> tuple[int, int]:
        """
        Convert screen coordinates to 16-bit signed integers expected by PiKVM.
        
        :param screenx: X coordinate in screen pixels
        :param screeny: Y coordinate in screen pixels
        :param width: Screen width in pixels (default: 1920)
        :param height: Screen height in pixels (default: 1080)
        :return: Tuple of (x, y) coordinates as 16-bit signed integers
        """
        # Map from (0, width) to signed 16-bit integer (-32768 to 32767)
        hid_x_i16 = int((screenx / width) * 0xFFFF - 0x8000)
        
        # Map from (0, height) to signed 16-bit integer (-32768 to 32767)
        hid_y_i16 = int((screeny / height) * 0xFFFF - 0x8000)
        
        return (hid_x_i16, hid_y_i16)

    def send_mouse_move_event(self, x: int, y: int):
        """
        Send a mouse movement event to the PiKVM server.

        :param x: X coordinate in screen pixels
        :param y: Y coordinate in screen pixels
        """
        if self.width is None or self.height is None:
            streamer_image = self.get_streamer_image()
            self.width, self.height = streamer_image.size
            if self.extra_verbose:
                self.logger.debug(f"Screen size detected: {self.width}x{self.height}")

        kvmx, kvmy = self._scale_mouse_xy_to_i16(x, y, self.width, self.height)
        event: MouseMoveEvent = {
            "event_type": "mouse_move",
            "event": {
                "to": {
                    "x": kvmx,
                    "y": kvmy
                }
            }
        }
        self.ws_client._send_with_retry(json.dumps(event))
        if self.extra_verbose:
            self.logger.debug(f"Mouse moved to x:{x}, y:{y} (KVM coords: {kvmx}, {kvmy})")

    def _valid_wheel_delta(self, value, axis: str) -> int:
        """
        Check one wheel axis: an int from -127 to 127.

        Values outside that range are rejected, not clamped, so a caller
        never scrolls less than it asked for without knowing.
        """
        if isinstance(value, bool) or not isinstance(value, int):
            self.logger.error(f"Mouse wheel {axis} must be an int, got {value!r}")
            raise ValueError(f"Invalid mouse wheel {axis} delta: {value!r} is not an int")
        if not MOUSE_WHEEL_DELTA_MIN <= value <= MOUSE_WHEEL_DELTA_MAX:
            self.logger.error(
                f"Mouse wheel {axis} must be between {MOUSE_WHEEL_DELTA_MIN} and {MOUSE_WHEEL_DELTA_MAX}, got {value}"
            )
            raise ValueError(
                f"Invalid mouse wheel {axis} delta: {value} is outside "
                f"{MOUSE_WHEEL_DELTA_MIN}..{MOUSE_WHEEL_DELTA_MAX}; send several events instead"
            )
        return value

    def send_mouse_wheel_event(self, delta: Union[int, MouseWheelDelta], delta_x: int = 0):
        """
        Send a mouse wheel event to the PiKVM server.

        kvmd takes a wheel delta per axis, each from -127 to 127. Positive y
        scrolls up and negative y scrolls down; positive x scrolls right and
        negative x scrolls left. PiKVM's web UI sends 5 per wheel step by
        default (its scroll rate setting, 1 to 25).

        :param delta: Vertical wheel delta (-127 to 127), or a dict
            ``{"x": ..., "y": ...}`` with both axes, sent as is
        :param delta_x: Horizontal wheel delta (-127 to 127) when ``delta``
            is an int. Must be left at 0 when ``delta`` is a dict.
        :raises ValueError: if a delta is not an int or is outside -127..127
            (values are rejected, not clamped)
        """
        if isinstance(delta, dict):
            unknown = set(delta) - {"x", "y"}
            if unknown:
                self.logger.error(f"Mouse wheel delta dict takes only 'x' and 'y', got {sorted(unknown)}")
                raise ValueError(f"Invalid mouse wheel delta keys: {sorted(unknown)}")
            if delta_x != 0:
                self.logger.error("Pass delta_x either in the delta dict or as delta_x, not both")
                raise ValueError("Invalid mouse wheel delta: delta_x given with a delta dict")
            wheel_x = self._valid_wheel_delta(delta.get("x", 0), "x")
            wheel_y = self._valid_wheel_delta(delta.get("y", 0), "y")
        else:
            wheel_x = self._valid_wheel_delta(delta_x, "x")
            wheel_y = self._valid_wheel_delta(delta, "y")

        event: MouseWheelEvent = {
            "event_type": "mouse_wheel",
            "event": {
                "delta": {
                    "x": wheel_x,
                    "y": wheel_y
                }
            }
        }
        self.ws_client._send_with_retry(json.dumps(event))
        if self.extra_verbose:
            self.logger.debug(f"Mouse wheel delta: x={wheel_x}, y={wheel_y}")

    def send_click(self, button: Literal["left", "right", "middle", "up", "down"], delay: float = 0.05):
        """
        Send a complete mouse click (press and release) for the specified button.

        :param button: Mouse button name ("left", "right", "middle", "up", "down")
        :param delay: Delay between press and release (default: 0.05 seconds)
        """
        self.send_mouse_event(button, "true")
        time.sleep(delay)
        self.send_mouse_event(button, "false")
        if self.extra_verbose:
            self.logger.debug(f"Mouse {button} click completed")
