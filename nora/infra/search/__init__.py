"""Delegate web extraction to search providers, or to a scraper confined to the egress gateway,
so model-chosen URLs never receive direct requests from Nora's network.
"""

from .chain import FetchChain
from .exa import ExaSearchProvider
from .firecrawl import FirecrawlFetcher
from .tavily import TavilySearchProvider

__all__ = ["ExaSearchProvider", "FetchChain", "FirecrawlFetcher", "TavilySearchProvider"]
