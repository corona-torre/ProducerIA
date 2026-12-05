"""Thread-safe OBS WebSocket wrapper with lazy reconnect."""
import logging
import threading

import obsws_python as obs

log = logging.getLogger("obs")


class OBS:
    def __init__(self, host: str, port: int, password: str):
        self.host, self.port, self.password = host, port, password
        self._client: obs.ReqClient | None = None
        self._lock = threading.Lock()

    def _connect(self) -> obs.ReqClient:
        if self._client is None:
            self._client = obs.ReqClient(
                host=self.host, port=self.port, password=self.password, timeout=3
            )
            log.info("Conectado a OBS %s:%s", self.host, self.port)
        return self._client

    def call(self, method: str, *args, **kwargs):
        """Run a ReqClient method; on failure drop the connection and retry once."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    return getattr(self._connect(), method)(*args, **kwargs)
                # Any failure drops the client: after OBS restarts the old socket raises
                # websocket-specific errors, and keeping it meant never reconnecting.
                except Exception as e:
                    log.warning("OBS no disponible (%s), intento %d", e, attempt)
                    self._client = None
                    if attempt == 2:
                        raise

    @property
    def connected(self) -> bool:
        try:
            self.call("get_version")
            return True
        except Exception:
            return False

    # --- helpers ---
    def current_scene(self) -> str:
        return self.call("get_current_program_scene").current_program_scene_name

    def set_scene(self, name: str):
        self.call("set_current_program_scene", name)

    def set_vertical_scene(self, name: str):
        """Switch the Aitum Vertical canvas scene."""
        resp = self.call(
            "call_vendor_request", "aitum-vertical-canvas", "switch_scene", {"scene": name}
        )
        if not resp.response_data.get("success"):
            raise RuntimeError(f"Vertical no cambió a '{name}': {resp.response_data}")

    def set_mute(self, input_name: str, muted: bool):
        self.call("set_input_mute", input_name, muted)

    def get_audio(self, input_name: str) -> dict:
        vol = self.call("get_input_volume", input_name)
        mute = self.call("get_input_mute", input_name)
        return {"db": vol.input_volume_db, "muted": mute.input_muted}

    def set_volume_db(self, input_name: str, db: float):
        self.call("set_input_volume", input_name, vol_db=db)

    def save_replay(self) -> bool:
        if not self.call("get_replay_buffer_status").output_active:
            return False
        self.call("save_replay_buffer")
        return True

    def timecodes(self) -> dict:
        s = self.call("get_stream_status")
        r = self.call("get_record_status")
        return {
            "stream": s.output_timecode if s.output_active else None,
            "record": r.output_timecode if r.output_active else None,
        }
