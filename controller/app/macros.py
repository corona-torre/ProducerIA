"""Executes macro steps defined in show.yaml."""
from .obs_client import OBS


class MacroRunner:
    def __init__(self, obs: OBS, cfg: dict):
        self.obs, self.cfg = obs, cfg
        self.snapshot: dict[str, dict] = {}
        self.prev_scene: str | None = None

    def scene_name(self, key: str) -> str:
        return self.cfg["scenes"].get(key, key)

    def scene_key(self, name: str) -> str:
        """Reverse lookup: OBS scene name -> config key."""
        return next((k for k, v in self.cfg["scenes"].items() if v == name), name)

    def switch(self, key: str) -> dict:
        """Switch horizontal scene and its paired vertical scene (if any)."""
        name = self.scene_name(key)
        self.obs.set_scene(name)
        vertical = self.cfg.get("vertical", {}).get(key)
        if vertical:
            self.obs.set_vertical_scene(vertical)
        return {"scene": name, "vertical": vertical}

    def audio_name(self, key: str) -> str:
        return self.cfg["audio"].get(key, key)

    def run(self, name: str) -> list[str]:
        steps = self.cfg["macros"].get(name)
        if steps is None:
            raise KeyError(name)
        # Idempotency: pressing "pausa" twice must not overwrite the snapshot with the paused state.
        target = next((s["scene"] for s in steps if "scene" in s), None)
        if target and target != "previous" and self.scene_name(target) == self.obs.current_scene():
            return ["ya activo"]
        # "regresar" only makes sense right after a pause; never jump back to a stale scene.
        if target == "previous" and not self.prev_scene:
            return ["sin pausa activa"]
        done = []
        for step in steps:
            done.append(self._step(step))
        return done

    def _step(self, step: dict) -> str:
        (kind, arg), = step.items()
        match kind:
            case "scene":
                if arg == "previous":
                    if not self.prev_scene:
                        return "scene: sin escena previa"
                    arg, self.prev_scene = self.prev_scene, None
                self.switch(arg)
            case "mute" | "unmute":
                self.obs.set_mute(self.audio_name(arg), kind == "mute")
            case "volume_db":
                for key, db in arg.items():
                    self.obs.set_volume_db(self.audio_name(key), db)
            case "snapshot":
                self.snapshot = {k: self.obs.get_audio(self.audio_name(k)) for k in arg}
                self.prev_scene = self.scene_key(self.obs.current_scene())
            case "restore":
                for key, s in self.snapshot.items():
                    name = self.audio_name(key)
                    self.obs.set_volume_db(name, s["db"])
                    self.obs.set_mute(name, s["muted"])
                self.snapshot = {}
            case "replay":
                if not self.obs.save_replay():
                    return "replay: buffer inactivo"
            case _:
                raise ValueError(f"Paso desconocido: {kind}")
        return f"{kind}: {arg}"
