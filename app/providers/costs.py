"""What one model call cost, in US dollars, for the run page and for
measuring an org's use later on.

- A local server (Ollama, vLLM, ...: `LocalCredential`) costs nothing per
  call: 0.0.
- A subscription (ChatGPT plan usage: `SubscriptionCredential`) isn't
  billed per token: None, "no per-call price".
- A key of the org's own (`ApiKeyCredential`) is priced with litellm's
  own price list. A model litellm has no price for gives None rather than
  a guess, and so does a call whose provider reported no token counts.

It's an estimate from list prices: a provider's discounts, cached-input
rates or batch prices aren't known here.
"""

import logging

from app.providers.auth import Credential, LocalCredential, SubscriptionCredential

logger = logging.getLogger(__name__)


def estimate_cost_usd(
    model: str,
    credential: Credential,
    input_tokens: int | None,
    output_tokens: int | None,
) -> float | None:
    if isinstance(credential, LocalCredential):
        return 0.0
    if isinstance(credential, SubscriptionCredential):
        return None
    if input_tokens is None and output_tokens is None:
        return None
    try:
        import litellm

        prompt_cost, completion_cost = litellm.cost_per_token(
            model=model,
            prompt_tokens=input_tokens or 0,
            completion_tokens=output_tokens or 0,
        )
    except Exception:  # a model litellm has no price for, or an older litellm
        logger.debug("no price for model %s", model)
        return None
    total = float(prompt_cost) + float(completion_cost)
    return round(total, 8)
