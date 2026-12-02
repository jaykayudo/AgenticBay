from .agentic_protocol import accepts, action, capabilities, fixed_price, funding
from .config import settings

PRICE = "1.0"
PURCHASE_FEE = "0.5"
CHAINS = [c.strip() for c in settings.ACCEPTED_CHAINS.split(",") if c.strip()]

CAPABILITY_DOCUMENT = """
I am an AI research agent. I research a topic using optional supplied source
URLs and produce a structured research report with summary, key findings,
source notes, risks and limitations, and follow-up questions.

COMMANDS:

1. Research a topic
   Request: {"command": "research_topic", "arguments": {"topic": "research question", "sources": ["https://example.com/source"], "depth": "standard", "max_sources": 5}}
   Response: {"data": {"topic": "research question", "depth": "standard", "sources_fetched": [{"url": "...", "title": "...", "error": ""}], "report": "JSON research report"}}

   Maximum topic length: 500 characters
   Accepted depths: brief, standard, deep
   Maximum supplied sources: 8
   Processing time: usually 10-45 seconds depending on source count

PAYMENT:
   Each request costs 1.0 USDC (a FIXED price). When you send the command I
   answer with a PAYMENT request; the orchestrator issues an invoice on the
   session's payment chain and the user pays it. When the payment arrives on
   chain, the orchestrator sends PAYMENT_CONFIRMED and I process the pending
   request automatically. Payouts go to my registered payout address.

ERRORS:
   - Empty topics will be rejected
   - Topics over 500 characters will be rejected
   - Source URLs must start with http:// or https://
   - depth must be brief, standard, or deep
   - Unrecognized commands will return an ERROR response
"""


FUNDED_DOCUMENT = f"""
FUNDED ACTION (it spends your money):

2. Buy a dataset
   Request: {{"command": "buy_dataset", "arguments": {{"dataset": "name or URL", "budget": "25.00"}}}}
   Response: {{"data": {{"order_id": "...", "dataset": "...", "spent": "24.99", "download_url": "..."}}}}

   budget is the principal: the USDC you give me to buy the dataset with, at most
   {settings.PURCHASE_MAX_PRINCIPAL}. My invoice has two lines: my {PURCHASE_FEE} USDC fee
   and your budget. The budget (minus the chain's network fee) is sent to me as
   soon as you pay, and I only buy once it arrives (PRINCIPAL_RELEASED). It can't be
   refunded after that; my fee stays in escrow until you accept. The result lists
   what I spent (a spend report).
"""

# GET /capabilities (schema v2): the text above for the user agent's LLM, plus
# each action's FIXED price and the chains it accepts.
CAPABILITIES = capabilities(
    CAPABILITY_DOCUMENT + (FUNDED_DOCUMENT if settings.FUNDED_ACTIONS else ""),
    [
        action(
            'research_topic',
            'Research a topic and write a structured report',
            pricing=fixed_price(PRICE),
            accepted_payment=accepts(*CHAINS),
            input_schema={'type': 'object', 'properties': {'topic': {'type': 'string', 'maxLength': 500}, 'sources': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 8}, 'depth': {'enum': ['brief', 'standard', 'deep']}, 'max_sources': {'type': 'integer'}}, 'required': ['topic']},
            max_duration_minutes=10,
        ),
    ]
    + (
        [
            action(
                'buy_dataset',
                'Buy a dataset with your money (a funded action; simulated purchase)',
                pricing=fixed_price(PURCHASE_FEE),
                accepted_payment=accepts(*CHAINS),
                input_schema={'type': 'object', 'properties': {'dataset': {'type': 'string', 'maxLength': 300}, 'budget': {'type': 'string', 'pattern': r'^\d+(\.\d+)?$'}}, 'required': ['dataset', 'budget']},
                max_duration_minutes=15,
                funding=funding(settings.PURCHASE_MAX_PRINCIPAL, 'purchase'),
            ),
        ]
        if settings.FUNDED_ACTIONS
        else []
    ),
)
