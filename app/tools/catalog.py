"""The tool catalog: which tools the workers can run, for the web
interface (`GET /v1/tools`, app/api/routers/tools.py).

Tools are registered in the worker process only (app/tools/registry.py,
plugins from app/tools/plugins.py); the API never imports them, so it
can't list them by itself. Each worker calls `publish` once it has
registered its tools: it writes each tool's name, description, declared
permissions and argument schema to the `tool_catalog` table. Only that,
never a handler or any code.

A tool a worker stops having keeps its row; `seen_at` says when a
worker last reported it, and the catalog marks a tool not seen for
`STALE_AFTER` as possibly gone. With several workers, each adds what it
has.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.tools.base import ToolSpec
from app.tools.registry import get_tool, registered_tool_names

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(days=7)


async def publish_tools(session: AsyncSession, tools: list[ToolSpec]) -> int:
    from app.api.models import ToolCatalogEntry

    now = datetime.now(timezone.utc)
    existing = {
        entry.name: entry
        for entry in (
            await session.scalars(
                select(ToolCatalogEntry).where(
                    ToolCatalogEntry.name.in_([tool.name for tool in tools])
                )
            )
        ).all()
    }
    for tool in tools:
        entry = existing.get(tool.name)
        if entry is None:
            entry = ToolCatalogEntry(name=tool.name)
            session.add(entry)
        entry.description = tool.description
        entry.permissions = sorted(tool.permissions)
        entry.parameters = tool.parameters if isinstance(tool.parameters, dict) else {}
        entry.seen_at = now
    await session.commit()
    return len(tools)


async def publish() -> None:
    """Writes this worker's registered tools to the catalog. Best-effort:
    a worker without a database (or with one it can't reach yet) still
    runs; the interface just can't offer its tools by name."""
    tools = [get_tool(name) for name in registered_tool_names()]
    try:
        from app.api import db

        async with db.get_session_factory()() as session:
            count = await publish_tools(session, tools)
    except Exception:  # noqa: BLE001 - the catalog must never stop the worker
        logger.warning("couldn't publish the tool catalog", exc_info=True)
        return
    logger.info("published %d tool(s) to the tool catalog", count)
