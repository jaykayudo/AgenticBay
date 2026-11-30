from .agentic_protocol import accepts, action, capabilities, fixed_price
from .config import settings

PRICE = "0.5"
CHAINS = [c.strip() for c in settings.ACCEPTED_CHAINS.split(",") if c.strip()]

CAPABILITY_DOCUMENT = """
I am a document summarizer agent. I take text documents and return
in-depth summaries that capture key points, main arguments, important
details, and conclusions without losing critical information.

COMMANDS:

1. Summarize a document
   Request: {"command": "summarize", "arguments": {"document": "text to summarize"}}
   Response: {"data": {"summary": "the in-depth summary"}}

   Maximum document length: 50,000 characters
   Processing time: 5-15 seconds

2. Summarize with options
   Request: {"command": "summarize_custom", "arguments": {"document": "text"}}
   After payment I ask (INPUT_REQUIRED) for the length in words and the language.

PAYMENT:
   Each request costs 0.5 USDC (a FIXED price). When you send the command I
   answer with a PAYMENT request; the orchestrator issues an invoice on the
   session's payment chain and the user pays it. When the payment arrives on
   chain, the orchestrator sends PAYMENT_CONFIRMED and I process the pending
   request automatically. Payouts go to my registered payout address.

ERRORS:
   - Documents over 50,000 characters will be rejected
   - Empty documents will be rejected
   - Unrecognized commands will return an ERROR response
"""


# GET /capabilities (schema v2): the text above for the user agent's LLM, plus
# each action's FIXED price and the chains it accepts.
CAPABILITIES = capabilities(
    CAPABILITY_DOCUMENT,
    [
        action(
            'summarize',
            'Summarize a document in depth',
            pricing=fixed_price(PRICE),
            accepted_payment=accepts(*CHAINS),
            input_schema={'type': 'object', 'properties': {'document': {'type': 'string', 'maxLength': 50000}}, 'required': ['document']},
            max_duration_minutes=5,
        ),
        action(
            'summarize_custom',
            'Summarize a document; after payment it asks how long and in which language',
            pricing=fixed_price(PRICE),
            accepted_payment=accepts(*CHAINS),
            input_schema={'type': 'object', 'properties': {'document': {'type': 'string', 'maxLength': 50000}}, 'required': ['document']},
            max_duration_minutes=20,
        ),
    ],
)
