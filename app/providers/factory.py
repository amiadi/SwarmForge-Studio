from app.providers.auth import ApiKeyCredential, Credential, LocalCredential, SubscriptionCredential
from app.providers.base import LLMProvider
from app.providers.litellm_provider import LiteLLMProvider
from app.providers.openai_subscription_provider import OpenAISubscriptionProvider


def get_provider(credential: Credential) -> LLMProvider:
    """Returns the LLMProvider that can use `credential`.

    An ApiKeyCredential (BYOK) always routes through litellm, which already
    covers every frontier vendor. A LocalCredential (a self-hosted,
    OpenAI-API-compatible server — Ollama, vLLM, LM Studio, ...) also
    routes through litellm, which already knows how to reach a caller-given
    `api_base` instead of a vendor's own endpoint. A SubscriptionCredential
    (BYOS) routes to that vendor's own subscription-inference provider;
    today that's only OpenAI (see app/providers/openai_subscription_provider.py
    and app/subscriptions/openai_chatgpt.py for why Anthropic/Google have none).
    """
    if isinstance(credential, ApiKeyCredential | LocalCredential):
        return LiteLLMProvider()
    if isinstance(credential, SubscriptionCredential):
        if credential.provider == "openai":
            return OpenAISubscriptionProvider()
        raise ValueError(
            f"No bring-your-own-subscription provider for {credential.provider!r}; "
            "use an ApiKeyCredential (BYOK) instead"
        )
    raise TypeError(f"Unknown credential type: {type(credential)!r}")
