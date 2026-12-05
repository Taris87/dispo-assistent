"""Imports every module's models so `Base.metadata` is complete for Alembic and tests.

Lives at package level because it reaches into every module; `db` itself stays at the bottom
of the layering (ARCHITECTURE 4.2).
"""

from __future__ import annotations

from dispo_assistent.audit import models as audit_models
from dispo_assistent.db.base import Base
from dispo_assistent.geo import models as geo_models
from dispo_assistent.matching import models as matching_models
from dispo_assistent.offers import models as offers_models
from dispo_assistent.persons import models as persons_models
from dispo_assistent.routing import models as routing_models
from dispo_assistent.search import models as search_models
from dispo_assistent.settings import models as settings_models
from dispo_assistent.telegram import models as telegram_models
from dispo_assistent.tours import models as tours_models
from dispo_assistent.vehicles import models as vehicles_models
from dispo_assistent.web import models as web_models
from dispo_assistent.worker import models as worker_models

metadata = Base.metadata

__all__ = [
    "audit_models",
    "geo_models",
    "matching_models",
    "metadata",
    "offers_models",
    "persons_models",
    "routing_models",
    "search_models",
    "settings_models",
    "telegram_models",
    "tours_models",
    "vehicles_models",
    "web_models",
    "worker_models",
]
