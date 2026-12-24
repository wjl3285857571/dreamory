"""Reserved extension point for future cross-agent session collectors.

In v0.4.0, dreamory intentionally does NOT scrape external agent logs nightly
(relying on write-isolated ``inbox/`` + one-time cold-start ``dreamory import``).
This package reserves the ``SessionCollector`` protocol and data contract only.
"""

from .base import NormalizedTurn, SessionCollector

__all__ = ["NormalizedTurn", "SessionCollector"]
