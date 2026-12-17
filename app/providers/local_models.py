"""Model names and addresses for a self-hosted model server (Ollama, vLLM,
LM Studio, llama.cpp, ...).

A saved `local` credential has one address, but those servers answer on
two shapes of path:

- the OpenAI-compatible API, under `/v1` (`/v1/models`,
  `/v1/chat/completions`), which every one of them serves; litellm reaches
  it for a model named `openai/<name>` (or `hosted_vllm/<name>`, ...);
- Ollama's own API, under the server's root (`/api/tags`, `/api/chat`),
  which litellm reaches for `ollama/<name>` or `ollama_chat/<name>`.

People save either `http://host:11434` or `http://host:11434/v1`, and name
a model either way or with no prefix at all (`llama3.2:latest`). Sent to
litellm as typed, a bare name fails ("LLM Provider NOT provided") and
`ollama/<name>` with a `/v1` address fails with a 404 (litellm adds
`/api/chat` after it). `route` picks the address that fits the name, so
both saved forms and every name form work.
"""

from urllib.parse import urlsplit, urlunsplit

# litellm prefixes that call Ollama's own API at the server's root.
NATIVE_OLLAMA_PREFIXES = frozenset({"ollama", "ollama_chat"})

# litellm prefixes that call an OpenAI-compatible API (under /v1).
OPENAI_COMPATIBLE_PREFIXES = frozenset(
    {"openai", "hosted_vllm", "lm_studio", "llamafile", "text-completion-openai"}
)

# The prefix a name with none gets: every one of these servers speaks it.
DEFAULT_PREFIX = "openai"


def _with_path(api_base: str, path: str) -> str:
    parts = urlsplit(api_base)
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def openai_base(api_base: str) -> str:
    """The address of the OpenAI-compatible API: `/v1` is added when the
    saved address is only the server (`http://host:11434`). An address
    with any other path (a proxy's `/llm/v1`, say) is used as it is."""
    base = api_base.rstrip("/")
    if urlsplit(base).path in ("", "/"):
        return _with_path(base, "/v1")
    return base


def native_base(api_base: str) -> str:
    """The address of Ollama's own API: the saved address without a
    trailing `/v1`."""
    base = api_base.rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return base


def prefix_of(model: str) -> str | None:
    """The litellm prefix a model name starts with, if it's one a local
    server is reached by. A served name like `meta-llama/Llama-3.1-8B`
    has a slash but no such prefix, so it gives None."""
    head, sep, _ = model.partition("/")
    if sep and head in NATIVE_OLLAMA_PREFIXES | OPENAI_COMPATIBLE_PREFIXES:
        return head
    return None


def with_prefix(model: str) -> str:
    """`model` as litellm needs it for a local server: a name with no
    known prefix gets `openai/`, which every such server serves."""
    model = model.strip()
    return model if prefix_of(model) else f"{DEFAULT_PREFIX}/{model}"


def route(model: str, api_base: str) -> tuple[str, str]:
    """The model name and address to give litellm for a local server."""
    model = with_prefix(model)
    if prefix_of(model) in NATIVE_OLLAMA_PREFIXES:
        return model, native_base(api_base)
    return model, openai_base(api_base)
