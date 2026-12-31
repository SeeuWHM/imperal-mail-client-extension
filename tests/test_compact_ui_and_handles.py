"""Red-then-green tests for compact minimalist mail UI and full folder/label agent handles."""
from __future__ import annotations

import pathlib
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

MAIL_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(MAIL_ROOT) not in sys.path:
    sys.path.insert(0, str(MAIL_ROOT))

import panels_accounts as pa
import panels_filters_bar as pfb
from panels_inbox import _build_folder_tabs


def _find_nodes(node, node_type: str) -> list:
    """Recursively collect UINodes of a given type across children, items, and trigger."""
    found = []
    if node is None:
        return found
    if getattr(node, "type", None) == node_type:
        found.append(node)
    props = getattr(node, "props", {}) or {}
    for child in props.get("children", []) or []:
        found.extend(_find_nodes(child, node_type))
    for item in props.get("items", []) or []:
        if not isinstance(item, dict):
            found.extend(_find_nodes(item, node_type))
    trigger = props.get("trigger")
    if trigger is not None:
        found.extend(_find_nodes(trigger, node_type))
    return found


class _FakeDoc:
    def __init__(self, doc_id: str, data: dict):
        self.id = doc_id
        self.data = data


class _FakePage:
    def __init__(self, data: list):
        self.data = data


# ── Compact minimalist left inbox UI ─────────────────────────────────────────

def test_folder_tabs_render_as_compact_select_not_wrapping_buttons():
    node = _build_folder_tabs(
        folder="INBOX",
        active_email="u@gmail.com",
        folder_unread={"INBOX": 42, "starred": 3},
        visible_folders=["INBOX", "sent", "starred", "trash"],
        provider_type="google",
        custom_folders=["Clients", "Secret Department"],
    )
    selects = _find_nodes(node, "Select")
    assert len(selects) == 1, "folders must render as a single compact non-clipping Select"
    assert _find_nodes(node, "Menu") == [], "must not use clipped ui.Menu in narrow left panel"
    sel = selects[0]
    assert sel.props.get("value") == "INBOX"
    assert sel.props.get("param_name") == "folder"
    on_change = sel.props.get("on_change")
    assert on_change is not None
    assert on_change.params.get("params", {}).get("folder") == "$value"

    option_labels = [opt["label"] for opt in sel.props.get("options", [])]
    assert any("Inbox" in lbl and "42" in lbl for lbl in option_labels)
    assert any("Starred" in lbl and "3" in lbl for lbl in option_labels)
    assert any("Sent" in lbl for lbl in option_labels)
    assert any("Trash" in lbl for lbl in option_labels)
    assert not any("Clients" in lbl for lbl in option_labels)
    assert not any("Secret Department" in lbl for lbl in option_labels)

    # Top-level wrapper must not wrap into multiple tall button rows
    assert node.props.get("wrap") is False


@pytest.mark.asyncio
async def test_filters_bar_uses_compact_select_without_bulky_form():
    ctx = MagicMock()
    ctx.user.imperal_id = "imp_u_test"
    ctx.store.query = AsyncMock(return_value=_FakePage([
        _FakeDoc("f1", {"name": "VIP", "account_email": "u@gmail.com"}),
        _FakeDoc("f2", {"name": "Invoices", "account_email": "u@gmail.com"}),
    ]))
    with patch.object(pfb, "_active_account", new=AsyncMock(return_value={"email": "u@gmail.com"})):
        node = await pfb.build_filters_bar(ctx, active_filter_id="f1")

    assert node is not None
    assert _find_nodes(node, "Form") == [], "filters bar must not render a bulky Form + Apply button"
    assert _find_nodes(node, "Menu") == [], "must not use clipped ui.Menu in narrow left panel"
    selects = _find_nodes(node, "Select")
    assert len(selects) == 1
    sel = selects[0]
    assert sel.props.get("value") == "f1"
    assert sel.props.get("param_name") == "filter_id"
    assert sel.props.get("on_change").params.get("params", {}).get("filter_id") == "$value"
    labels = [opt["label"] for opt in sel.props.get("options", [])]
    assert "VIP" in labels and "Invoices" in labels
    # Clear button appears when a filter is active
    buttons = _find_nodes(node, "Button")
    assert any("Clear" in (b.props.get("label") or "") or b.props.get("icon") == "X" for b in buttons)
    assert node.props.get("wrap") is False


# ── Right panel Folders overview tab (info-first) ────────────────────────────

@pytest.mark.asyncio
async def test_accounts_panel_has_info_first_folders_tab():
    ctx = MagicMock()
    ctx.user.imperal_id = "imp_u_test"
    ctx.store.query = AsyncMock(return_value=_FakePage([
        _FakeDoc("pref1", {"owner_id": "imp_u_test", "visible_folders": ["INBOX", "sent"], "hidden_folders": ["trash"]}),
    ]))
    acc = {"email": "u@gmail.com", "provider": "google"}
    prov = MagicMock()
    prov.list_folders = AsyncMock(return_value=[
        {"id": "INBOX", "name": "INBOX", "key": "INBOX", "type": "system", "total": 2613, "unread": 757, "parent_id": ""},
        {"id": "SENT", "name": "SENT", "key": "sent", "type": "system", "total": 1750, "unread": 0, "parent_id": ""},
        {"id": "Lbl_1", "name": "Work/Receipts", "key": "Work/Receipts", "type": "user", "total": 19, "unread": 2, "parent_id": "Work"},
    ])
    with (
        patch.object(pa, "_active_account", new=AsyncMock(return_value=acc)),
        patch.object(pa, "get_provider", return_value=prov),
    ):
        node = await pa.build_accounts_panel(ctx, tab="folders")

    headers = _find_nodes(node, "Header")
    assert headers and "Folder" in headers[0].props.get("text", "")
    stats = _find_nodes(node, "Stat")
    assert len(stats) >= 2
    list_items = _find_nodes(node, "ListItem")
    titles = [it.props.get("title", "") for it in list_items]
    assert "Work/Receipts" in titles
    receipts_item = next(it for it in list_items if it.props.get("title") == "Work/Receipts")
    assert "19" in (receipts_item.props.get("subtitle") or "") or "19" in (receipts_item.props.get("meta") or "")
    # No bulky create/delete buttons in the info-first overview list
    assert not any("Create" in (b.props.get("label") or "") for b in _find_nodes(node, "Button"))


# ── Missing agent handles: rename_mail_folder, apply_label, remove_label ─────

@pytest.mark.asyncio
async def test_rename_mail_folder_updates_provider_and_prefs():
    import handlers_folders as hfo

    assert hasattr(hfo, "fn_rename_mail_folder"), "missing rename_mail_folder @chat.function"
    assert hasattr(hfo, "RenameFolderParams"), "missing RenameFolderParams"

    pref_doc = _FakeDoc("pref1", {
        "owner_id": "u1",
        "visible_folders": ["INBOX", "Work"],
        "hidden_folders": [],
        "custom_folders": ["Work", "Receipts"],
    })
    ctx = MagicMock()
    ctx.user.imperal_id = "u1"
    ctx.store.query = AsyncMock(return_value=_FakePage([pref_doc]))
    ctx.store.update = AsyncMock()

    acc = {"email": "u@gmail.com", "provider": "google"}
    prov = MagicMock()
    prov.rename_folder = AsyncMock(return_value={"RESULT": "SUCCESS", "old_name": "Work", "folder_name": "Projects"})

    with patch.object(hfo, "_get_acc", new=AsyncMock(return_value=(acc, prov))):
        res = await hfo.fn_rename_mail_folder(
            ctx,
            hfo.RenameFolderParams(old_name="Work", new_name="Projects"),
        )

    assert res.status == "success"
    prov.rename_folder.assert_awaited_once_with(ctx, acc, "Work", "Projects")
    saved = ctx.store.update.call_args.args[2]
    assert "Projects" in saved["custom_folders"] and "Work" not in saved["custom_folders"]
    assert "Projects" in saved["visible_folders"] and "Work" not in saved["visible_folders"]


@pytest.mark.asyncio
async def test_apply_and_remove_label_handles():
    import handlers_folders as hfo

    assert hasattr(hfo, "fn_apply_label"), "missing apply_label @chat.function"
    assert hasattr(hfo, "fn_remove_label"), "missing remove_label @chat.function"

    ctx = MagicMock()
    acc = {"email": "u@gmail.com", "provider": "google"}
    prov = MagicMock()
    prov.apply_label = AsyncMock(return_value={"RESULT": "SUCCESS", "succeeded": 2, "total": 2})
    prov.remove_label = AsyncMock(return_value={"RESULT": "SUCCESS", "succeeded": 1, "total": 1})

    with patch.object(hfo, "_get_acc", new=AsyncMock(return_value=(acc, prov))):
        r_add = await hfo.fn_apply_label(
            ctx,
            hfo.LabelMessagesParams(message_ids=["m1", "m2"], label_name="Work"),
        )
        r_rm = await hfo.fn_remove_label(
            ctx,
            hfo.LabelMessagesParams(message_ids="m1", label_name="Work"),
        )

    assert r_add.status == "success"
    assert r_rm.status == "success"
    prov.apply_label.assert_awaited_once_with(ctx, acc, ["m1", "m2"], "Work")
    prov.remove_label.assert_awaited_once_with(ctx, acc, ["m1"], "Work")


@pytest.mark.asyncio
async def test_list_mail_folders_fetches_live_provider_folders_with_counts():
    import handlers_filters as hf
    from schemas_params import AccountParam

    ctx = MagicMock()
    ctx.user.imperal_id = "u1"
    ctx.store.query = AsyncMock(return_value=_FakePage([
        _FakeDoc("pref1", {"owner_id": "u1", "hidden_folders": ["trash"], "custom_folders": ["Legacy"]}),
    ]))
    acc = {"email": "u@gmail.com", "provider": "google"}
    prov = MagicMock()
    prov.list_folders = AsyncMock(return_value=[
        {"id": "INBOX", "name": "INBOX", "key": "INBOX", "type": "system", "total": 120, "unread": 7, "parent_id": ""},
        {"id": "TRASH", "name": "TRASH", "key": "trash", "type": "system", "total": 5, "unread": 0, "parent_id": ""},
        {"id": "Lbl_9", "name": "Clients", "key": "Clients", "type": "user", "total": 33, "unread": 4, "parent_id": ""},
    ])

    with patch.object(hf, "_get_acc", new=AsyncMock(return_value=(acc, prov))):
        res = await hf.fn_list_mail_folders(ctx, AccountParam(account="u@gmail.com"))

    assert res.status == "success"
    prov.list_folders.assert_awaited_once_with(ctx, acc)
    data = res.data.model_dump() if hasattr(res.data, "model_dump") else res.data
    assert data["provider"] == "google"
    assert "Clients" in (data.get("all_folders") or [])
    assert data.get("folders") and any(f["name"] == "Clients" and f["unread"] == 4 for f in data["folders"])
