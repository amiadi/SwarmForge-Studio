"""Which personal-connection providers this server offers.

Add a provider by subclassing `IntegrationProvider` and listing the class
here — nothing else in the API or the worker names a provider.
"""

from app.integrations.base import IntegrationProvider
from app.integrations.config import IntegrationSettings, get_integration_settings
from app.integrations.confluence import ConfluenceProvider
from app.integrations.slack import SlackProvider

PROVIDER_CLASSES: dict[str, type[IntegrationProvider]] = {
    SlackProvider.name: SlackProvider,
    ConfluenceProvider.name: ConfluenceProvider,
}


class UnknownProviderError(KeyError):
    pass


def get_provider(name: str, settings: IntegrationSettings | None = None) -> IntegrationProvider:
    try:
        cls = PROVIDER_CLASSES[name]
    except KeyError:
        raise UnknownProviderError(f"no integration provider named {name!r}") from None
    return cls(settings or get_integration_settings())


def all_providers(settings: IntegrationSettings | None = None) -> list[IntegrationProvider]:
    settings = settings or get_integration_settings()
    return [cls(settings) for cls in PROVIDER_CLASSES.values()]


def provider_for_tool(tool_name: str) -> str | None:
    """The provider that offers `tool_name`, if any."""
    for name, cls in PROVIDER_CLASSES.items():
        if tool_name in cls.tool_names:
            return name
    return None
