"""Compatibility shim.

The implementation moved to :mod:`app.llm_client`, which uses the OpenAI SDK
for transport and Instructor for structured output.
"""

from app.llm_client import LLMClient, llm_client

__all__ = ["LLMClient", "llm_client"]
