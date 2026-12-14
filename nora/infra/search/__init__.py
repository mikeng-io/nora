"""Delegate web extraction to search providers so model-chosen URLs never receive direct
requests from Nora's network.
"""

from .exa import ExaSearchProvider
from .tavily import TavilySearchProvider

__all__ = ["ExaSearchProvider", "TavilySearchProvider"]
