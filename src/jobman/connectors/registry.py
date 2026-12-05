"""Connector registry: source id -> connector instance."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from jobman.connectors.ashby import AshbyConnector
from jobman.connectors.base import Connector
from jobman.connectors.greenhouse import GreenhouseConnector
from jobman.connectors.lever import LeverConnector

REGISTRY: Final[Mapping[str, Connector]] = MappingProxyType(
    {
        GreenhouseConnector.source: GreenhouseConnector(),
        LeverConnector.source: LeverConnector(),
        AshbyConnector.source: AshbyConnector(),
    }
)
