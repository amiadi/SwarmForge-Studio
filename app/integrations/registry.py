"""Which personal-connection providers this server offers.

Add a provider by subclassing `IntegrationProvider` and listing the class
here — nothing else in the API or the worker names a provider.
"""

from app.integrations.base import CollabTool, IntegrationProvider
from app.integrations.bitbucket import BitbucketProvider
from app.integrations.config import IntegrationSettings, get_integration_settings
from app.integrations.confluence import ConfluenceProvider
from app.integrations.microsoft import MicrosoftProvider
from app.integrations.slack import SlackProvider

PROVIDER_CLASSES: dict[str, type[IntegrationProvider]] = {
    SlackProvider.name: SlackProvider,
    ConfluenceProvider.name: ConfluenceProvider,
    BitbucketProvider.name: BitbucketProvider,
    MicrosoftProvider.name: MicrosoftProvider,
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


def all_collab_tools(settings: IntegrationSettings | None = None) -> list[CollabTool]:
    """Every screen of the "Collaboration tools" area, in menu order."""
    return [tool for provider in all_providers(settings) for tool in provider.collab_tools()]


def get_collab_tool(tool_id: str, settings: IntegrationSettings | None = None) -> CollabTool:
    for tool in all_collab_tools(settings):
        if tool.id == tool_id:
            return tool
    raise UnknownProviderError(f"no collaboration tool named {tool_id!r}")
