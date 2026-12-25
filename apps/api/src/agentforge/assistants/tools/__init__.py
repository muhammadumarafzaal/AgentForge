"""Importing this package registers every tool. Each calls the function behind an API endpoint."""

from agentforge.assistants.tools import drafting, evaluation, knowledge, observability, platform

__all__ = ["drafting", "evaluation", "knowledge", "observability", "platform"]
