"""Stage 2: read plan passages with an LLM and cross-check them with XBRL tags.

The default provider is a local open model served by Ollama. Paid providers
(Anthropic, OpenAI, Gemini) plug in through the same ``Provider`` interface.
"""

from tenb51.extract.llm_schema import PROMPT_VERSION, LlmExtraction, LlmPlan
from tenb51.extract.providers import get_provider, list_providers
from tenb51.extract.runner import ExtractionResult, Extractor

__all__ = [
    "PROMPT_VERSION",
    "ExtractionResult",
    "Extractor",
    "LlmExtraction",
    "LlmPlan",
    "get_provider",
    "list_providers",
]
