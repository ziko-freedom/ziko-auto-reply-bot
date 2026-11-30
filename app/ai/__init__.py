"""Provider-independent AI reply engine (Claude / OpenAI / Gemini).

See app/ai/engine.py for the orchestration and fallback policy, and
app/ai/providers.py for the per-provider HTTP clients.
"""
from app.ai.engine import AIReplyEngine
from app.ai.providers import AIProviderError, AIReply, get_provider

__all__ = ["AIReplyEngine", "AIProviderError", "AIReply", "get_provider"]
