"""Mail Client · Inbox panel helpers — actions, account switch, list builders."""
from __future__ import annotations

import datetime as _dt
import email.utils as _eu
import logging

from imperal_sdk import ui

from mail_providers.helpers import _invalidate_first_page, COLLECTION

log = logging.getLogger(__name__)

FOLDERS = [
    {"key": "INBOX",    "label": "Inbox"},
    {"key": "sent",     "label": "Sent"},
    {"key": "drafts",   "label": "Drafts"},
    {"key": "spam",     "label": "Spam"},
    {"key": "trash",    "label": "Trash"},
    {"key": "starred",  "label": "Starred"},
    # archive shown for IMAP/Outlook; all_mail shown for Gmail/Yahoo
    {"key": "archive",  "label": "Archive"},
    {"key": "all_mail", "label": "All Mail"},
]

# Providers that use "All Mail" instead of "Archive"
_ALLMAIL_PROVIDERS = ("oauth", "google", "yahoo")

# Map user-facing names (from set_folder_prefs) to canonical folder keys
FOLDER_KEY_MAP = {
    "inbox": "INBOX", "INBOX": "INBOX",
    "sent": "sent",   "drafts": "drafts",
    "spam": "spam",   "trash": "trash",
    "starred": "starred", "archive": "archive",
    "all_mail": "all_mail", "allmail": "all_mail",
}


def _format_msg_date(date_str: str) -> str:
    """Today → HH:MM, yesterday → Yesterday, this year → Jan 05, older → Jan 05 2025."""
    if not date_str:
        return ""
    try:
        try:
            parsed = _eu.parsedate_to_datetime(date_str)
        except Exception:
            parsed = _dt.datetime.fromisoformat(date_str.replace("Z", "+00:00"))
        now  = _dt.datetime.now(_dt.timezone.utc)
        msg  = parsed.astimezone(_dt.timezone.utc)
        diff = (now.date() - msg.date()).days
        if diff == 0:
            return msg.strftime("%H:%M")
        if diff == 1:
            return "Yesterday"
        if msg.year == now.year:
            return msg.strftime("%b %d")
        return msg.strftime("%b %d %Y")
    except Exception:
        return date_str[:10]


async def _execute_panel_action(ctx, provider, acc, action: str, message_id: str,
                                 folder: str = "INBOX") -> None:
    """Execute a single-message action inline before the inbox list renders."""
    if not action or not message_id:
        return
    email = acc.get("email", "")
    try:
        if action == "archive":
            await provider.archive(ctx, acc, message_id)
        elif action == "delete":
            await provider.delete(ctx, acc, message_id)
        elif action == "spam":
            await provider.move(ctx, acc, message_id, "INBOX", "spam")
        elif action == "mark_read":
            await provider.mark_read(ctx, acc, message_id, read=True)
        elif action == "mark_unread":
            await provider.mark_read(ctx, acc, message_id, read=False)
        elif action == "star":
            await provider.star(ctx, acc, message_id, starred=True)
        elif action == "unstar":
            await provider.star(ctx, acc, message_id, starred=False)
        elif action == "unspam":
            await provider.move(ctx, acc, message_id, "spam", "INBOX")
        elif action == "unarchive":
            await provider.move(ctx, acc, message_id, "archive", "INBOX")
        elif action == "restore":
            await provider.move(ctx, acc, message_id, "trash", "INBOX")
        # Only invalidate cache for structural changes (messages move between folders).
        # State-only changes (star/unstar/mark_read/mark_unread) are handled by
        # the optimistic patch in inbox_panel — no re-fetch needed, avoids
        # Gmail eventual-consistency returning stale unread state.
        if action in ("archive", "delete", "spam", "unspam", "unarchive", "restore"):
            await _invalidate_first_page(ctx, email, "INBOX")
            if folder.upper() != "INBOX":
                await _invalidate_first_page(ctx, email, folder)
    except Exception as e:
        log.warning("panel action=%s message=%s failed: %s", action, message_id[:16], e)


async def _switch_active_account(ctx, target_email: str) -> None:
    """Update is_active in the store so _get_acc returns the right account."""
    try:
        page = await ctx.store.query(COLLECTION)
        for d in page.data:
            should_be_active = (d.data.get("email") == target_email)
            if d.data.get("is_active") != should_be_active:
                await ctx.store.update(COLLECTION, d.id,
                                       {**d.data, "is_active": should_be_active})
    except Exception as e:
        log.warning("switch_active_account to %s failed: %s", target_email, e)


# Lucide icon per built-in folder key (kept minimal and recognizable)
_FOLDER_ICONS = {
    "INBOX": "Inbox",
    "sent": "Send",
    "drafts": "FileEdit",
    "spam": "ShieldAlert",
    "trash": "Trash2",
    "starred": "Star",
    "archive": "Archive",
    "all_mail": "Mail",
}


def _build_folder_tabs(folder: str, active_email: str,
                       folder_unread: dict | None = None,
                       visible_folders: list | None = None,
                       provider_type: str = "",
                       custom_folders: list | None = None) -> ui.UINode:
    """Compact single-row folder dropdown Menu.

    Replaces the old wrapping wall of folder buttons so the left inbox panel
    stays minimalist and info-first. Provider-aware: Gmail/Yahoo → All Mail;
    IMAP/Outlook → Archive.
    """
    counts = folder_unread or {}
    is_allmail_provider = provider_type in _ALLMAIL_PROVIDERS

    # Provider-specific base folder list
    base = [
        f for f in FOLDERS
        if not (f["key"] == "archive" and is_allmail_provider)
        and not (f["key"] == "all_mail" and not is_allmail_provider)
    ]

    # Apply user visibility preferences
    if visible_folders:
        canonical = {FOLDER_KEY_MAP.get(v, v) for v in visible_folders}
        active_folders = [f for f in base if f["key"] in canonical]
    else:
        active_folders = list(base)

    # Append custom folders only when allowed by user visibility preferences
    custom_entries: list[dict] = []
    if custom_folders:
        existing_keys = {f["key"] for f in active_folders}
        visible_set = {FOLDER_KEY_MAP.get(v, v) for v in visible_folders} if visible_folders else None
        for cf in custom_folders:
            if not cf or cf in existing_keys:
                continue
            if visible_set is not None and cf not in visible_set and cf.lower() not in visible_set:
                continue
            custom_entries.append({"key": cf, "label": cf})

    all_entries = active_folders + custom_entries

    def _menu_item(f: dict) -> dict:
        key = f["key"]
        label = f["label"]
        n = int(counts.get(key, 0) or 0)
        item_label = f"{label} ({n})" if n > 0 else label
        icon = "Check" if key == folder else _FOLDER_ICONS.get(key, "Folder")
        return {
            "label": item_label,
            "icon": icon,
            "on_click": ui.Call(
                "__panel__inbox",
                folder=key,
                filter_id="",
                page_cursor="",
                prev_cursor="",
                page_num=1,
                folder_stats_unread=0,
            ),
        }

    menu_items: list[dict] = [_menu_item(f) for f in active_folders]
    if custom_entries:
        menu_items.append({"separator": True, "label": ""})
        menu_items.extend(_menu_item(f) for f in custom_entries)

    # Determine active folder label + unread count for the compact trigger button
    active_meta = next((f for f in all_entries if f["key"] == folder), None)
    active_label = active_meta["label"] if active_meta else folder
    active_n = int(counts.get(folder, 0) or 0)
    trigger_label = f"{active_label} ({active_n})" if active_n > 0 else active_label

    menu = ui.Menu(
        items=menu_items,
        trigger=ui.Button(
            trigger_label,
            icon=_FOLDER_ICONS.get(folder, "Folder"),
            variant="outline",
            size="sm",
        ),
    )
    return ui.Stack([menu], direction="h", gap=1, align="center")


def _build_email_list(
    messages: list[dict],
    active_email: str,
    folder: str,
    unread_count: int = 0,
) -> ui.UINode:
    """Email list with contextual per-folder actions, per-message star/read toggles,
    smart date formatting, and on-demand pagination via on_end_reached."""
    folder_lower = folder.lower()
    msg_ids  = [msg.get("message_id", msg.get("id", "")) for msg in messages]
    full_ids = ",".join(msg_ids)

    # ── Folder-context primary action (archive vs unarchive vs unspam etc.) ──
    if folder_lower in ("spam", "junk"):
        def _primary(mid):
            return {"label": "Not Spam", "icon": "ShieldCheck",
                    "on_click": ui.Call("__panel__inbox", folder=folder,
                                        do_action="unspam", do_message_id=mid)}
    elif folder_lower == "archive":
        def _primary(mid):
            return {"label": "To Inbox", "icon": "Inbox",
                    "on_click": ui.Call("__panel__inbox", folder=folder,
                                        do_action="unarchive", do_message_id=mid)}
    elif folder_lower in ("trash", "deleted"):
        def _primary(mid):
            return {"label": "Restore", "icon": "Undo",
                    "on_click": ui.Call("__panel__inbox", folder=folder,
                                        do_action="restore", do_message_id=mid)}
    else:
        def _primary(mid):
            return {"label": "Archive", "icon": "Archive",
                    "on_click": ui.Call("__panel__inbox", folder=folder,
                                        do_action="archive", do_message_id=mid)}

    # ── Bulk actions (context-aware per folder) ──────────────────────────────
    if folder_lower in ("spam", "junk"):
        bulk = [
            {"label": "Not Spam", "icon": "ShieldCheck",
             "action": ui.Call("mail_action", action="unspam",     account=active_email)},
            {"label": "Delete",   "icon": "Trash2",
             "action": ui.Call("mail_action", action="delete",     account=active_email)},
            {"label": "Read",     "icon": "MailOpen",
             "action": ui.Call("mail_action", action="mark_read",  account=active_email)},
            {"label": "Unread",   "icon": "Mail",
             "action": ui.Call("mail_action", action="mark_unread",account=active_email)},
        ]
    elif folder_lower == "archive":
        bulk = [
            {"label": "To Inbox", "icon": "Inbox",
             "action": ui.Call("mail_action", action="unarchive",  account=active_email)},
            {"label": "Delete",   "icon": "Trash2",
             "action": ui.Call("mail_action", action="delete",     account=active_email)},
            {"label": "Read",     "icon": "MailOpen",
             "action": ui.Call("mail_action", action="mark_read",  account=active_email)},
            {"label": "Unread",   "icon": "Mail",
             "action": ui.Call("mail_action", action="mark_unread",account=active_email)},
        ]
    elif folder_lower in ("trash", "deleted"):
        bulk = [
            {"label": "Restore", "icon": "Undo",
             "action": ui.Call("mail_action", action="restore",    account=active_email)},
            {"label": "Delete",  "icon": "Trash2",
             "action": ui.Call("mail_action", action="delete",     account=active_email)},
            {"label": "Read",    "icon": "MailOpen",
             "action": ui.Call("mail_action", action="mark_read",  account=active_email)},
        ]
    elif folder_lower == "starred":
        bulk = [
            {"label": "Unstar",  "icon": "StarOff",
             "action": ui.Call("mail_action", action="unstar",     account=active_email)},
            {"label": "Archive", "icon": "Archive",
             "action": ui.Call("mail_action", action="archive",    account=active_email)},
            {"label": "Delete",  "icon": "Trash2",
             "action": ui.Call("mail_action", action="delete",     account=active_email)},
            {"label": "Read",    "icon": "MailOpen",
             "action": ui.Call("mail_action", action="mark_read",  account=active_email)},
        ]
    else:
        bulk = [
            {"label": "Archive", "icon": "Archive",
             "action": ui.Call("mail_action", action="archive",    account=active_email)},
            {"label": "Delete",  "icon": "Trash2",
             "action": ui.Call("mail_action", action="delete",     account=active_email)},
            {"label": "Star",    "icon": "Star",
             "action": ui.Call("mail_action", action="star",       account=active_email)},
            {"label": "Read",    "icon": "MailOpen",
             "action": ui.Call("mail_action", action="mark_read",  account=active_email)},
            {"label": "Unread",  "icon": "Mail",
             "action": ui.Call("mail_action", action="mark_unread",account=active_email)},
        ]

    # ── Per-message items ────────────────────────────────────────────────────
    items = []
    for i, msg in enumerate(messages):
        mid       = msg_ids[i]
        starred   = msg.get("starred", False)
        is_unread = msg.get("unread", False)

        # Star toggle based on current message state
        star_act   = "unstar" if starred else "star"
        star_label = "Unstar" if starred else "Star"
        star_icon  = "StarOff" if starred else "Star"

        # Read/Unread toggle based on current message state
        read_act   = "mark_read" if is_unread else "mark_unread"
        read_label = "Read"      if is_unread else "Unread"
        read_icon  = "MailOpen"  if is_unread else "Mail"

        item_actions = [
            {"label": "Reply",    "icon": "Reply",
             "on_click": ui.Call("__panel__compose", mode="reply",
                                 message_id=mid, account=active_email)},
            {"label": star_label, "icon": star_icon,
             "on_click": ui.Call("__panel__inbox", folder=folder,
                                 do_action=star_act, do_message_id=mid,
                                 do_was_unread=is_unread)},
            _primary(mid),
            {"label": "Delete",   "icon": "Trash2",
             "on_click": ui.Call("__panel__inbox", folder=folder,
                                 do_action="delete", do_message_id=mid)},
            {"label": read_label, "icon": read_icon,
             "on_click": ui.Call("__panel__inbox", folder=folder,
                                 do_action=read_act, do_message_id=mid)},
        ]

        # Badge: unread=blue, starred-but-read=yellow, neither=None
        if is_unread:
            badge = ui.Badge("new", color="blue")
        elif starred:
            badge = ui.Badge("★", color="yellow")
        else:
            badge = None

        items.append(ui.ListItem(
            id=mid,
            title=msg.get("from", "Unknown")[:40],
            subtitle=msg.get("subject", "(no subject)")[:60],
            meta=_format_msg_date(msg.get("date", "")),
            icon="Star" if starred else "",
            badge=badge,
            on_click=ui.Call(
                "__panel__email_viewer",
                message_id=mid,
                account=active_email,
                folder=folder,
                email_list_ids=full_ids,
                current_index=i,
            ),
            actions=item_actions,
        ))

    info = f"{unread_count} unread" if unread_count > 0 else ""

    return ui.Stack([
        ui.Text(info, variant="caption") if info else ui.Stack([]),
        ui.List(items=items, selectable=True, bulk_actions=bulk),
    ], gap=1)
