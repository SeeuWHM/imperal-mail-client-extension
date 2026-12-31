"""Mail Client · Smart Filters bar — compact left-panel Select switcher.

Uses ui.Select (native/portal dropdown) instead of ui.Menu so the open list
never gets clipped by the narrow left panel boundary.
No bulky Form/Apply button and no management buttons here — management lives
in agent tools (create_filter / update_filter / delete_filter) and overview
lives in the right panel Filters tab.
"""
from __future__ import annotations

import logging
from imperal_sdk import ui
from mail_providers.helpers import _active_account

FILTERS_COLLECTION = "mail_filters"
log = logging.getLogger("mail")


async def build_filters_bar(
    ctx,
    active_filter_id: str = "",
    active_email: str | None = None,
) -> ui.UINode | None:
    """Build a compact Smart Filters Select switcher for the active account."""
    try:
        if active_email is None:
            acc = await _active_account(ctx, "")
            active_email = acc.get("email", "") if acc else ""
        page = await ctx.store.query(
            FILTERS_COLLECTION,
            where={"owner_id": ctx.user.imperal_id},
            limit=20,
        )
        page_data = [
            f for f in page.data
            if not f.data.get("account_email")
            or f.data.get("account_email") == active_email
        ]
        if not page_data:
            return None

        options: list[dict] = [
            {"value": "", "label": f"Filters ({len(page_data)})"},
            *[
                {"value": f.id, "label": f.data.get("name", "filter")}
                for f in page_data
            ],
        ]
        row: list[ui.UINode] = [
            ui.Select(
                options=options,
                value=active_filter_id,
                param_name="filter_id",
                placeholder="Filters",
                on_change=ui.Call(
                    "__panel__inbox",
                    filter_id="$value",
                    search_query="",
                    page_cursor="",
                    prev_cursor="",
                    page_num=1,
                ),
            ),
        ]

        if active_filter_id:
            row.append(ui.Button(
                "",
                icon="X",
                variant="ghost",
                size="sm",
                on_click=ui.Call(
                    "__panel__inbox",
                    filter_id="",
                    search_query="",
                    page_cursor="",
                    prev_cursor="",
                    page_num=1,
                ),
            ))

        return ui.Stack(row, direction="h", gap=1, align="center", wrap=False)

    except Exception as e:
        log.debug(f"filters_bar: {e}")
        return None
