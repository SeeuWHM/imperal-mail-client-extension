"""Mail Client · Smart Filters bar — compact left-panel dropdown Menu.

Clicking a filter loads filtered emails directly in the left panel.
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


async def build_filters_bar(ctx, active_filter_id: str = "") -> ui.UINode | None:
    """Build a compact Smart Filters dropdown Menu for the active account."""
    try:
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

        active_name = ""
        menu_items: list[dict] = []
        for f in page_data:
            name = f.data.get("name", "filter")
            is_active = f.id == active_filter_id
            if is_active:
                active_name = name
            menu_items.append({
                "label": name,
                "icon": "Check" if is_active else "Filter",
                "on_click": ui.Call(
                    "__panel__inbox",
                    filter_id=f.id,
                    search_query="",
                    page_cursor="",
                    prev_cursor="",
                    page_num=1,
                ),
            })

        trigger_label = active_name[:18] if active_name else f"Filters ({len(page_data)})"
        row: list[ui.UINode] = [
            ui.Menu(
                items=menu_items,
                trigger=ui.Button(
                    trigger_label,
                    icon="Filter",
                    variant="primary" if active_filter_id else "outline",
                    size="sm",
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

        return ui.Stack(row, direction="h", gap=1, align="center")

    except Exception as e:
        log.debug(f"filters_bar: {e}")
        return None
