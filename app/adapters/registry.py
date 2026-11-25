from dataclasses import dataclass, field
import importlib
import logging
import pkgutil
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Type

from app.adapters.base import BaseAdapter

logger = logging.getLogger("resonance-agent.adapters")

_SKIP_MODULES = {"base", "registry", "speech"}


@dataclass(frozen=True)
class AdapterEntry:
    service: str
    provider: str
    cls: Type[BaseAdapter]
    aliases: Tuple[str, ...] = field(default_factory=tuple)
    default: bool = False
    fallback: bool = False


class AdapterRegistry:
    """Self-registering, auto-discovering factory registry for app.adapters.<service>."""

    def __init__(self, root_package: str = "app.adapters") -> None:
        self._root_package = root_package
        self._services: Dict[str, Dict[str, AdapterEntry]] = {}
        self._aliases: Dict[str, Dict[str, str]] = {}
        self._defaults: Dict[str, str] = {}
        self._fallbacks: Dict[str, str] = {}
        self._discovered_services: Set[str] = set()
        self._discovered_all: bool = False

    def register(
        self,
        service: str,
        provider: str,
        cls: Type[BaseAdapter],
        *,
        aliases: Iterable[str] = (),
        default: bool = False,
        fallback: bool = False,
    ) -> Type[BaseAdapter]:
        svc = service.strip().lower()
        prov = provider.strip().lower()
        if not svc or not prov:
            raise ValueError("Adapter registration requires non-empty service and provider names.")
        if not issubclass(cls, BaseAdapter):
            raise TypeError(f"{cls.__name__} must inherit from BaseAdapter.")

        # Ensure class metadata matches registration if left as defaults
        if not getattr(cls, "service_type", None) or cls.service_type == "base":
            cls.service_type = svc
        if not getattr(cls, "provider_name", None) or cls.provider_name == "base":
            cls.provider_name = prov

        alias_tuple = tuple(
            a.strip().lower() for a in aliases if a and a.strip().lower() != prov
        )
        entry = AdapterEntry(
            service=svc,
            provider=prov,
            cls=cls,
            aliases=alias_tuple,
            default=default,
            fallback=fallback,
        )

        self._services.setdefault(svc, {})[prov] = entry
        alias_map = self._aliases.setdefault(svc, {})
        for alias in alias_tuple:
            alias_map[alias] = prov

        if default or svc not in self._defaults:
            self._defaults[svc] = prov
        if fallback:
            self._fallbacks[svc] = prov

        return cls

    def discover(self, service: Optional[str] = None, *, force: bool = False) -> None:
        """Auto-imports provider modules under app.adapters.<service> so decorators run."""
        if service is None:
            if self._discovered_all and not force:
                return
            root_pkg = importlib.import_module(self._root_package)
            pkg_path = getattr(root_pkg, "__path__", None)
            if pkg_path:
                for mod in pkgutil.iter_modules(pkg_path):
                    if mod.ispkg and not mod.name.startswith("_"):
                        self.discover(mod.name, force=force)
            self._discovered_all = True
            return

        svc = service.strip().lower()
        if svc in self._discovered_services and not force:
            return

        pkg_name = f"{self._root_package}.{svc}"
        try:
            svc_pkg = importlib.import_module(pkg_name)
        except ModuleNotFoundError as exc:
            raise ValueError(f"Unknown adapter service '{svc}' (package '{pkg_name}' not found).") from exc

        pkg_path = getattr(svc_pkg, "__path__", None)
        if pkg_path:
            for mod in pkgutil.iter_modules(pkg_path):
                if mod.name.startswith("_") or mod.name in _SKIP_MODULES:
                    continue
                importlib.import_module(f"{pkg_name}.{mod.name}")

        self._discovered_services.add(svc)

    def resolve(self, service: str, provider: Optional[str] = None) -> Tuple[str, Type[BaseAdapter]]:
        """Resolves a provider name (or alias/default/fallback) to its adapter class."""
        svc = service.strip().lower()
        self.discover(svc)

        entries = self._services.get(svc)
        if not entries:
            raise ValueError(f"No adapters registered for service '{svc}'.")

        requested = (provider or "").strip().lower()
        if not requested:
            default_prov = self._defaults.get(svc)
            if default_prov and default_prov in entries:
                return default_prov, entries[default_prov].cls
            first_prov = next(iter(entries))
            return first_prov, entries[first_prov].cls

        if requested in entries:
            return requested, entries[requested].cls

        alias_target = self._aliases.get(svc, {}).get(requested)
        if alias_target and alias_target in entries:
            return requested, entries[alias_target].cls

        fallback_prov = self._fallbacks.get(svc)
        if fallback_prov and fallback_prov in entries:
            logger.debug(
                "Using fallback '%s' adapter for %s provider '%s'",
                fallback_prov,
                svc,
                requested,
            )
            return requested, entries[fallback_prov].cls

        available = ", ".join(sorted(entries.keys()))
        raise ValueError(
            f"Unsupported {svc} provider '{requested}'. Available providers: {available}"
        )

    def create(
        self,
        service: str,
        cfg: Any,
        provider_override: Optional[str] = None,
    ) -> BaseAdapter:
        """Instantiates the resolved adapter for a service from AgentConfig."""
        svc = service.strip().lower()
        requested = provider_override
        if not requested:
            cfg_attr = {
                "chat": "llm_provider",
                "tts": "tts_provider",
                "stt": "stt_provider",
            }.get(svc, f"{svc}_provider")
            requested = getattr(cfg, cfg_attr, None)

        effective_provider, adapter_cls = self.resolve(svc, requested)
        return adapter_cls.from_config(cfg, provider=effective_provider)

    def list_providers(self, service: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
        """Returns structured metadata for all registered adapters (one service or all)."""
        if service is not None:
            svc = service.strip().lower()
            self.discover(svc)
            services_to_report = [svc]
        else:
            self.discover(None)
            services_to_report = sorted(self._services.keys())

        result: Dict[str, List[Dict[str, Any]]] = {}
        for svc in services_to_report:
            items: List[Dict[str, Any]] = []
            for prov, entry in sorted(self._services.get(svc, {}).items()):
                meta = entry.cls.describe()
                meta.update(
                    {
                        "provider": prov,
                        "aliases": list(entry.aliases),
                        "isDefault": self._defaults.get(svc) == prov,
                        "isFallback": self._fallbacks.get(svc) == prov,
                    }
                )
                items.append(meta)
            result[svc] = items
        return result


registry = AdapterRegistry()


def register_adapter(
    service: str,
    provider: str,
    *,
    aliases: Iterable[str] = (),
    default: bool = False,
    fallback: bool = False,
) -> Callable[[Type[BaseAdapter]], Type[BaseAdapter]]:
    """Class decorator that registers a concrete adapter with the global AdapterRegistry."""

    def _decorator(cls: Type[BaseAdapter]) -> Type[BaseAdapter]:
        return registry.register(
            service,
            provider,
            cls,
            aliases=aliases,
            default=default,
            fallback=fallback,
        )

    return _decorator
