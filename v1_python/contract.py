"""The public contract of the Messages API.

Every constant here is part of observable behaviour: the Rust port must use the
same values (see docs/contract.md). Change one only together with v2_rust.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    """Price in microdollars per token."""

    input_per_token: float
    output_per_token: float


MODEL_PRICES: dict[str, ModelPrice] = {
    "pg-small": ModelPrice(input_per_token=1.5, output_per_token=7.5),
    "pg-large": ModelPrice(input_per_token=4.5, output_per_token=22.5),
}
DEFAULT_MODEL = "pg-small"

MAX_BODY_BYTES = 256 * 1024
MAX_MESSAGES = 64
MAX_CONTENT_CHARS = 32_000
MAX_USER_ID_CHARS = 128
VALID_ROLES = ("user", "assistant")

DEFAULT_MAX_TOKENS = 512
MIN_MAX_TOKENS = 1
MAX_MAX_TOKENS = 4096

DEFAULT_TEMPERATURE = 1.0
MIN_TEMPERATURE = 0.0
MAX_TEMPERATURE = 2.0

# Legacy rule: thinking needs headroom, so tiny budgets are silently raised.
THINKING_MIN_MAX_TOKENS = 100
THINKING_BUMPED_MAX_TOKENS = 150

ANONYMOUS_USER_ID = "anonymous"

KNOWN_TOOLS = ("web_search", "calculator")
# Tools whose description is fetched from GET /internal/tool-config per request.
DYNAMIC_TOOLS = frozenset({"web_search"})
STATIC_TOOL_DESCRIPTIONS = {"calculator": "Evaluates an arithmetic expression and returns the result."}

CHARS_PER_TOKEN = 4

TOP_LEVEL_FIELDS = frozenset(
    {"model", "system", "messages", "max_tokens", "temperature", "thinking_mode", "prompt_caching", "tools", "metadata"}
)
MESSAGE_FIELDS = frozenset({"role", "content"})
METADATA_FIELDS = frozenset({"user_id"})

# Checkpoint stages in pipeline order. The verifier compares them in this order.
STAGES = ("validate", "settings", "prompt_build", "output_parse")

THINKING_INSTRUCTION = "Think step by step inside <thinking> tags before answering."

REQUEST_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

# Internal protocol between the shadow proxy and the services (never set by end users).
REQUEST_ID_HEADER = "x-request-id"
DEBUG_HEADER = "x-paritygate-debug"
DEBUG_HEADER_ENABLED = "1"
DEBUG_BODY_KEY = "paritygate"
