"""Hermes entry point for the business-intel plugin.

Hermes loads this module and calls register(ctx). All logic lives in the
business_intel package so it can be unit-tested without a Hermes host.
"""

from .business_intel.plugin import register

__all__ = ["register"]
