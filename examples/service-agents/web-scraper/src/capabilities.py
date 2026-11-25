from .agentic_protocol import accepts, action, capabilities, fixed_price
from .config import settings

PRICE = "0.2"
CHAINS = [c.strip() for c in settings.ACCEPTED_CHAINS.split(",") if c.strip()]

CAPABILITY_DOCUMENT = """
I am a web scraper agent. I fetch public HTTP or HTTPS web pages and return
clean, readable page text plus basic page metadata. I can optionally include
up to 100 resolved links found on the page.

COMMANDS:

1. Scrape a URL
   Request: {"command": "scrape_url", "arguments": {"url": "https://example.com", "include_links": false, "max_chars": 20000}}
   Response: {"data": {"url": "final URL after redirects", "status_code": 200, "title": "page title", "description": "meta description", "text": "clean page text", "text_length": 12345, "returned_text_length": 20000, "truncated": true}}

   Accepted URL schemes: http and https only
   Maximum returned text length: 50,000 characters
   Default returned text length: 20,000 characters
   Optional link extraction: include_links=true returns up to 100 links
   Processing time: usually 2-15 seconds

2. Extract structured data from a URL
   Request: {"command": "extract_structured_data", "arguments": {"url": "https://example.com", "include_links": true, "include_tables": true, "include_json_ld": true}}
   Response: {"data": {"url": "final URL after redirects", "status_code": 200, "title": "page title", "description": "meta description", "headings": [{"level": "h1", "text": "..."}], "open_graph": {"og:title": "..."}, "twitter_card": {"twitter:card": "summary"}, "json_ld": [{"@type": "..."}], "tables": [{"headers": ["..."], "rows": [["..."]]}], "links": [{"url": "...", "text": "..."}]}}

   This command returns machine-readable page structure. It extracts metadata,
   headings, Open Graph tags, Twitter card tags, JSON-LD, HTML tables, links,
   and a short text preview.

PAYMENT:
   Each request costs 0.2 USDC (a FIXED price). When you send the command I
   answer with a PAYMENT request; the orchestrator issues an invoice on the
   session's payment chain and the user pays it. When the payment arrives on
   chain, the orchestrator sends PAYMENT_CONFIRMED and I process the pending
   request automatically. Payouts go to my registered payout address.

ERRORS:
   - Empty URLs will be rejected
   - URLs that do not start with http:// or https:// will be rejected
   - Unsupported content types will be rejected
   - Responses larger than the configured response-size limit will be rejected
   - max_chars must be between 1 and 50,000
   - Unrecognized commands will return an ERROR response
"""


# GET /capabilities (schema v2): the text above for the user agent's LLM, plus
# each action's FIXED price and the chains it accepts.
CAPABILITIES = capabilities(
    CAPABILITY_DOCUMENT,
    [
        action(
            'scrape_url',
            'Fetch a public web page and return clean text and metadata',
            pricing=fixed_price(PRICE),
            accepted_payment=accepts(*CHAINS),
            input_schema={'type': 'object', 'properties': {'url': {'type': 'string'}, 'include_links': {'type': 'boolean'}, 'max_chars': {'type': 'integer'}}, 'required': ['url']},
            max_duration_minutes=5,
        ),
        action(
            'extract_structured_data',
            'Extract headings, tables, links, Open Graph and JSON-LD from a page',
            pricing=fixed_price(PRICE),
            accepted_payment=accepts(*CHAINS),
            input_schema={'type': 'object', 'properties': {'url': {'type': 'string'}, 'include_links': {'type': 'boolean'}, 'include_tables': {'type': 'boolean'}, 'include_json_ld': {'type': 'boolean'}}, 'required': ['url']},
            max_duration_minutes=5,
        ),
    ],
)
