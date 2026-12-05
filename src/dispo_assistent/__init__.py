"""dispo-assistent: read-only dispatch assistant for freight exchange offers along main tours.

The package is a modular monolith. Module boundaries follow ARCHITECTURE.md section 4
and are enforced by import-linter (see pyproject.toml).
"""

from importlib.metadata import version

__version__ = version("dispo-assistent")

__all__ = ["__version__"]
