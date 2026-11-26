import importlib
import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("resonance-agent.extensions")

_TRUE_VALUES = {"1", "true", "yes", "on"}


def is_hosted_mode() -> bool:
    return os.getenv("RESONANCE_HOSTED_MODE", "").strip().lower() in _TRUE_VALUES


class AgentExtensionHost:
    """
    Lightweight, zero-overhead hook registry for optional private server modules.
    When unconfigured, Resonance Agent uses local SQLite memory and standard
    single-owner config/telemetry without any behavior change.
    """

    def __init__(self) -> None:
        self._loaded: bool = False
        self._module_name: str = ""
        self._telemetry_filter: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None
        self._memory_backend: Any = None
        self._guild_entitlement_checker: Optional[Callable[[Optional[str]], bool]] = None

    def is_loaded(self) -> bool:
        return self._loaded

    def module_name(self) -> str:
        return self._module_name

    def _resolve_module(self) -> Optional[Any]:
        spec_name = (
            os.getenv("RESONANCE_AGENT_EXTENSION", "").strip()
            or os.getenv("RESONANCE_SERVER_MODULE", "").strip()
        )
        module_dir = os.getenv("RESONANCE_SERVER_MODULE_DIR", "").strip()

        if not spec_name and not module_dir:
            return None

        if module_dir:
            resolved_dir = str(Path(module_dir).expanduser().resolve())
            if resolved_dir not in sys.path:
                sys.path.insert(0, resolved_dir)
            if not spec_name:
                spec_name = "server_manager.plugin"

        try:
            return importlib.import_module(spec_name)
        except Exception as exc:
            logger.error("Failed to load agent extension '%s': %s", spec_name, exc)
            return None

    def bind_fastapi_app(self, app: Any, context: Dict[str, Any]) -> bool:
        if self._loaded:
            return True
        mod = self._resolve_module()
        if mod is None:
            return False

        registrar = getattr(mod, "register_agent_extension", None)
        if not callable(registrar):
            logger.warning("Extension module '%s' does not define register_agent_extension()", mod)
            return False

        try:
            hooks = registrar(app=app, **context) or {}
            self._module_name = getattr(mod, "__name__", "server_manager")
            self._telemetry_filter = hooks.get("telemetry_filter")
            self._memory_backend = hooks.get("memory_backend")
            self._guild_entitlement_checker = hooks.get("guild_entitlement_checker")
            self._loaded = True
            logger.info("Loaded Resonance Agent server extension: %s", self._module_name)
            return True
        except Exception as exc:
            logger.exception("Error initializing agent extension '%s': %s", mod, exc)
            return False

    def get_memory_backend(self) -> Any:
        return self._memory_backend

    def filter_telemetry_event(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if callable(self._telemetry_filter):
            try:
                return self._telemetry_filter(event)
            except Exception:
                return event
        return event

    def is_guild_agent_enabled(self, guild_id: Optional[str]) -> bool:
        if callable(self._guild_entitlement_checker):
            try:
                return bool(self._guild_entitlement_checker(guild_id))
            except Exception:
                return False
        return True


agent_extensions = AgentExtensionHost()
