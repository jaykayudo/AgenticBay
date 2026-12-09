from __future__ import annotations

import logging

from anthropic import AsyncAnthropic

from .config import settings

logger = logging.getLogger(__name__)

_client: AsyncAnthropic | None = None

SUMMARIZATION_SYSTEM_PROMPT = """
You are an expert document summarizer. Your job is to produce
in-depth summaries that:

1. Capture all key points and main arguments
2. Preserve important details, statistics, and specific claims
3. Maintain the original document's tone and perspective
4. Structure the summary clearly with appropriate sections
5. Include conclusions and implications
6. Be comprehensive but not redundant

The summary should be thorough enough that a reader could understand
the document's full value without reading the original.

Return ONLY the summary. No preamble, no meta-commentary.
"""


def _get_client() -> AsyncAnthropic:
    global _client
    if _client is None:
        _client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    return _client


async def summarize_document(
    document: str, *, words: int | None = None, language: str | None = None
) -> str:
    """Generate an in-depth summary using Claude (optionally a length and a language)."""
    logger.info("Summarizing document of length %d", len(document))

    message = await _get_client().messages.create(
        model="claude-haiku-5-5",
        # Haiku 5.5 thinks before answering and the thinking counts toward
        # max_tokens; low effort keeps it short and the ceiling leaves room for it.
        max_tokens=8000,
        output_config={"effort": "low"},
        system=SUMMARIZATION_SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": (
                    "Please provide an in-depth summary of this document"
                    + (f" in about {words} words" if words else "")
                    + (f", written in {language}" if language else "")
                    + f":\n\n{document}"
                ),
            }
        ],
    )

    if message.stop_reason == "refusal":
        raise RuntimeError("The model declined to summarize this document.")
    # The reply can start with a thinking block: the summary is the text blocks.
    summary = "".join(block.text for block in message.content if block.type == "text")
    if not summary or message.stop_reason == "max_tokens":
        raise RuntimeError(
            f"The model returned no complete summary (stop_reason={message.stop_reason})."
        )
    logger.info("Generated summary of length %d", len(summary))
    return summary
