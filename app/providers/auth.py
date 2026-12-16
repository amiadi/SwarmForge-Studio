from dataclasses import dataclass


@dataclass(frozen=True)
class ApiKeyCredential:
    """BYOK: the user's own API key for a given LLM provider."""

    api_key: str


@dataclass(frozen=True)
class SubscriptionCredential:
    """Bring-your-own-subscription: an OAuth access token for a consumer
    plan (e.g. ChatGPT Plus/Pro "plan usage"), scoped to one provider.

    Only OpenAI documents a self-serve path for this today (see
    app/subscriptions/openai_chatgpt.py). Anthropic's terms explicitly
    forbid using Claude.ai/Claude Code subscription tokens in any other
    product, and Google has no equivalent for Gemini Advanced — so no
    SubscriptionCredential provider exists for those vendors.
    """

    provider: str
    access_token: str


@dataclass(frozen=True)
class LocalCredential:
    """A self-hosted, OpenAI-API-compatible server: Ollama, vLLM, LM
    Studio, llama.cpp's server, or anything else speaking that protocol.

    No account or vendor involved, so there's no API key to bring — just
    the server's own base URL. Some local servers accept any string as a
    bearer token and others don't check one at all, so `api_key` is
    optional; `LiteLLMProvider` sends a placeholder when it's left unset.
    `model` (passed to `LLMProvider.complete`, not stored here) should
    still carry a litellm provider prefix matching the server's API shape,
    e.g. `ollama/llama3.1` for Ollama's native API, or `openai/<model>` for
    an OpenAI-compatible one like vLLM or LM Studio. A name without one is
    sent as `openai/<model>`, and `api_base` may be saved with or without
    `/v1`: see app/providers/local_models.py.
    """

    api_base: str
    api_key: str | None = None


Credential = ApiKeyCredential | SubscriptionCredential | LocalCredential
