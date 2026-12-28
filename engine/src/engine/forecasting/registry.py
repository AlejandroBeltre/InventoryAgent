"""Models by name. The modules in `engine.forecasting.models` are imported on first use."""

from __future__ import annotations

import importlib
import pkgutil

from engine.forecasting.base import Forecaster, Parameter


class UnknownModelError(LookupError):
    """No model is registered under this name. There is no fallback to another one."""


class ForecasterRegistry:
    def __init__(self, models_package: str | None = None) -> None:
        self._classes: dict[str, type[Forecaster]] = {}
        self._pending_package = models_package

    def register[F: Forecaster](self, cls: type[F]) -> type[F]:
        """Class decorator. A name can be used once."""
        name = getattr(cls, "name", "")
        if not name:
            raise ValueError(f"{cls.__name__} has no model name")
        if name in self._classes:
            raise ValueError(f"model name {name!r} is already registered")
        self._classes[name] = cls
        return cls

    def names(self) -> tuple[str, ...]:
        self._load()
        return tuple(sorted(self._classes))

    def seasonal_names(self) -> frozenset[str]:
        """The models that only the SEASONAL tier may use."""
        self._load()
        return frozenset(name for name, cls in self._classes.items() if cls.seasonal)

    def create(self, name: str, **parameters: Parameter) -> Forecaster:
        """A model by name. Its constructor refuses parameters that it does not know."""
        self._load()
        try:
            cls = self._classes[name]
        except KeyError:
            raise UnknownModelError(f"no forecasting model named {name!r}") from None
        return cls(**parameters)

    def _load(self) -> None:
        if self._pending_package is None:
            return
        package = importlib.import_module(self._pending_package)
        for module in pkgutil.iter_modules(package.__path__, f"{package.__name__}."):
            importlib.import_module(module.name)
        self._pending_package = None  # only once all imports worked, so a failure stays visible


registry = ForecasterRegistry("engine.forecasting.models")
