"""Focused client wrappers for the upstream services."""

from ninmu.clients.notediscovery import NoteDiscoveryClient
from ninmu.clients.todo import TodoClient, UpstreamError

__all__ = ["NoteDiscoveryClient", "TodoClient", "UpstreamError"]
