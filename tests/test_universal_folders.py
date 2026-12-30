"""Red-to-green tests for universal folders/labels across Google, Microsoft, IMAP,
folder visibility filtering, and confirmed SDK defects.
"""
from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mail_providers.google import GoogleMailProvider
from mail_providers.imap import ImapMailProvider
from mail_providers.microsoft import MicrosoftMailProvider
from panels_inbox import _build_folder_tabs

MAIL_ROOT = Path(__file__).resolve().parent.parent


def _resp(status: int, payload: dict | None = None, text: str = "") -> MagicMock:
    r = MagicMock()
    r.status_code = status
    r.text = text
    r.json.return_value = payload if payload is not None else {}
    r.raise_for_status = MagicMock()
    return r


@pytest.mark.asyncio
async def test_google_list_folders_returns_system_and_custom_with_stats():
    prov = GoogleMailProvider()
    ctx = MagicMock()
    acc = {"email": "u@gmail.com"}

    labels_list = _resp(200, {
        "labels": [
            {"id": "INBOX", "name": "INBOX", "type": "system"},
            {"id": "SENT", "name": "SENT", "type": "system"},
            {"id": "Label_42", "name": "Work/Projects", "type": "user"},
        ]
    })
    details = {
        "labels/INBOX": _resp(200, {
            "id": "INBOX", "name": "INBOX", "type": "system",
            "messagesTotal": 2613, "messagesUnread": 757,
        }),
        "labels/SENT": _resp(200, {
            "id": "SENT", "name": "SENT", "type": "system",
            "messagesTotal": 1750, "messagesUnread": 0,
        }),
        "labels/Label_42": _resp(200, {
            "id": "Label_42", "name": "Work/Projects", "type": "user",
            "messagesTotal": 18, "messagesUnread": 3,
        }),
    }

    async def fake_get(_ctx, path, _acc, **kwargs):
        return labels_list if path == "labels" else details[path]

    with patch("mail_providers.google_write._api_get", new=AsyncMock(side_effect=fake_get)):
        folders = await prov.list_folders(ctx, acc)

    assert len(folders) == 3
    by_name = {f["name"]: f for f in folders}
    assert by_name["Work/Projects"]["id"] == "Label_42"
    assert by_name["Work/Projects"]["type"] == "user"
    assert by_name["Work/Projects"]["total"] == 18
    assert by_name["Work/Projects"]["unread"] == 3


@pytest.mark.asyncio
async def test_google_rename_folder_and_label_ops():
    prov = GoogleMailProvider()
    ctx = MagicMock()
    acc = {"email": "u@gmail.com"}

    labels_list = _resp(200, {
        "labels": [
            {"id": "INBOX", "name": "INBOX", "type": "system"},
            {"id": "Label_7", "name": "Invoices", "type": "user"},
        ]
    })
    patched = _resp(200, {"id": "Label_7", "name": "Bills"})
    batch_ok = _resp(200, {})

    with (
        patch("mail_providers.google_write._api_get", new=AsyncMock(return_value=labels_list)),
        patch("mail_providers.google_write._api_patch", new=AsyncMock(return_value=patched)),
        patch("mail_providers.google_write._refresh_token_if_needed", new=AsyncMock(return_value={**acc, "access_token": "tok"})),
    ):
        res_rename = await prov.rename_folder(ctx, acc, "Invoices", "Bills")
        assert res_rename["RESULT"] == "SUCCESS"
        assert res_rename["folder_name"] == "Bills"

        res_sys = await prov.rename_folder(ctx, acc, "INBOX", "MyInbox")
        assert res_sys["RESULT"] == "ERROR"

    ctx.http.post = AsyncMock(return_value=batch_ok)
    with (
        patch("mail_providers.google_write._api_get", new=AsyncMock(return_value=labels_list)),
        patch("mail_providers.google_write._refresh_token_if_needed", new=AsyncMock(return_value={**acc, "access_token": "tok"})),
    ):
        res_add = await prov.apply_label(ctx, acc, ["m1", "m2"], "Invoices")
        assert res_add["RESULT"] == "SUCCESS"
        res_rm = await prov.remove_label(ctx, acc, ["m1"], "Invoices")
        assert res_rm["RESULT"] == "SUCCESS"


@pytest.mark.asyncio
async def test_microsoft_list_create_rename_delete_folders():
    prov = MicrosoftMailProvider()
    ctx = MagicMock()
    acc = {"email": "u@outlook.com", "provider": "microsoft", "access_token": "tok"}

    list_resp = _resp(200, {
        "value": [
            {"id": "f_inbox", "displayName": "Inbox", "totalItemCount": 100, "unreadItemCount": 5},
            {"id": "f_work", "displayName": "Work", "totalItemCount": 12, "unreadItemCount": 2},
        ]
    })
    create_resp = _resp(201, {"id": "f_new", "displayName": "Bills"})
    rename_resp = _resp(200, {"id": "f_work", "displayName": "Projects"})
    del_resp = _resp(204, {})

    with (
        patch("mail_providers.microsoft_write._graph_get", new=AsyncMock(return_value=list_resp)),
        patch("mail_providers.microsoft_write._graph_post", new=AsyncMock(return_value=create_resp)),
        patch("mail_providers.microsoft_write._graph_patch", new=AsyncMock(return_value=rename_resp)),
        patch("mail_providers.microsoft_write._graph_delete", new=AsyncMock(return_value=del_resp)),
    ):
        folders = await prov.list_folders(ctx, acc)
        assert len(folders) == 2
        assert {f["name"]: f["unread"] for f in folders}["Work"] == 2
        assert (await prov.create_folder(ctx, acc, "Bills"))["RESULT"] == "SUCCESS"
        assert (await prov.rename_folder(ctx, acc, "Work", "Projects"))["RESULT"] == "SUCCESS"
        assert (await prov.delete_folder(ctx, acc, "Work"))["RESULT"] == "SUCCESS"
        assert (await prov.delete_folder(ctx, acc, "Inbox"))["RESULT"] == "ERROR"


@pytest.mark.asyncio
async def test_imap_list_create_rename_delete_folders():
    prov = ImapMailProvider()
    ctx = MagicMock()
    acc = {"email": "u@example.com", "provider": "imap", "imap_host": "imap.example.com", "imap_port": 993}
    fake_args = {"host": "imap.example.com", "port": 993, "password": "pw", "access_token": ""}

    with (
        patch.object(prov, "_imap_args", new=AsyncMock(return_value=fake_args)),
        patch("mail_providers.imap._sync_imap_list_folders", return_value=[
            {"id": "INBOX", "name": "INBOX", "type": "system", "total": 10, "unread": 2},
            {"id": "Invoices", "name": "Invoices", "type": "user", "total": 4, "unread": 1},
        ]),
        patch("mail_providers.imap._sync_imap_create_folder", return_value=(True, "")),
        patch("mail_providers.imap._sync_imap_rename_folder", return_value=(True, "")),
        patch("mail_providers.imap._sync_imap_delete_folder", return_value=(True, "")),
    ):
        folders = await prov.list_folders(ctx, acc)
        assert len(folders) == 2
        assert (await prov.create_folder(ctx, acc, "Bills"))["RESULT"] == "SUCCESS"
        assert (await prov.rename_folder(ctx, acc, "Invoices", "Bills"))["RESULT"] == "SUCCESS"
        assert (await prov.delete_folder(ctx, acc, "Bills"))["RESULT"] == "SUCCESS"
        assert (await prov.delete_folder(ctx, acc, "INBOX"))["RESULT"] == "ERROR"
        assert (await prov.apply_label(ctx, acc, ["1"], "Work"))["RESULT"] == "ERROR"


def test_folder_tabs_respect_visible_folders_and_hide_unwanted_custom():
    node = _build_folder_tabs(
        folder="INBOX",
        active_email="u@gmail.com",
        folder_unread={"INBOX": 757, "starred": 3, "trash": 0, "sent": 0},
        visible_folders=["INBOX", "sent", "starred", "trash"],
        provider_type="oauth",
        custom_folders=[
            "WebHostMost Technical Department",
            "WebHostMost General Enquiries",
        ],
    )
    data = node.to_dict()
    menu = data["props"]["children"][0]
    assert menu["type"] == "Menu"
    labels = [item["label"] for item in menu["props"]["items"] if not item.get("separator")]
    assert "Inbox (757)" in labels
    assert "Starred (3)" in labels
    assert "Sent" in labels
    assert "Trash" in labels
    assert not any("Technical Department" in lbl for lbl in labels)
    assert not any("General Enquiries" in lbl for lbl in labels)


def test_background_task_calls_are_awaited():
    src = (MAIL_ROOT / "handlers_manage.py").read_text()
    tree = ast.parse(src)
    unawaited = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            fn = node.value.func
            if isinstance(fn, ast.Attribute) and fn.attr == "background_task":
                unawaited.append(node.lineno)
    assert unawaited == [], f"Unawaited ctx.background_task() calls at lines {unawaited}"


def test_app_uses_canonical_ext_secret_not_private_dict():
    src = (MAIL_ROOT / "app.py").read_text()
    assert "ext._secrets[" not in src, "app.py should use ext.secret(..., scope='app', env_fallback=...)"


def test_imap_has_no_undeclared_encryption_key_secret():
    src = (MAIL_ROOT / "mail_providers" / "imap.py").read_text()
    assert "imap_encryption_key" not in src


def test_allmail_providers_includes_google():
    from panels_inbox import _ALLMAIL_PROVIDERS

    assert "google" in _ALLMAIL_PROVIDERS
    node = _build_folder_tabs(
        folder="INBOX",
        active_email="u@gmail.com",
        provider_type="google",
    )
    menu = node.to_dict()["props"]["children"][0]
    assert menu["type"] == "Menu"
    labels = [item["label"] for item in menu["props"]["items"] if not item.get("separator")]
    assert "All Mail" in labels
    assert "Archive" not in labels


def test_ops_to_labels_remove_wins_on_conflict():
    from handlers_manage_impl import _ops_to_labels

    add_star, rm_star = _ops_to_labels(["star", "unstar"])
    assert add_star == []
    assert rm_star == ["STARRED"]

    add_read, rm_read = _ops_to_labels(["read", "unread"])
    assert add_read == []
    assert rm_read == ["UNREAD"]

    add_combo, rm_combo = _ops_to_labels(["star", "read"])
    assert add_combo == ["STARRED"]
    assert rm_combo == ["UNREAD"]


@pytest.mark.asyncio
async def test_set_folder_prefs_preserves_custom_folders_and_google_allmail():
    import handlers_filters as hf
    from schemas_params import SetFolderPrefsParams

    existing_doc = MagicMock()
    existing_doc.id = "pref_1"
    existing_doc.data = {
        "owner_id": "u1",
        "visible_folders": [],
        "hidden_folders": [],
        "custom_folders": ["Work", "Receipts"],
    }
    page = MagicMock()
    page.data = [existing_doc]

    ctx = MagicMock()
    ctx.user.imperal_id = "u1"
    ctx.store.query = AsyncMock(return_value=page)
    ctx.store.update = AsyncMock()
    ctx.store.create = AsyncMock()

    google_acc = {"email": "u@gmail.com", "provider": "google"}
    with patch.object(hf, "_active_account", new=AsyncMock(return_value=google_acc)):
        res = await hf.fn_set_folder_prefs(
            ctx,
            SetFolderPrefsParams(visible_folders=["INBOX", "sent", "starred", "trash"]),
        )

    assert res.status == "success"
    ctx.store.update.assert_awaited_once()
    saved = ctx.store.update.call_args.args[2]
    assert saved["custom_folders"] == ["Work", "Receipts"]
    assert "all_mail" in saved["hidden_folders"]
    assert "archive" not in saved["hidden_folders"]


def test_apply_actions_slow_path_uses_core_ops():
    src = (MAIL_ROOT / "handlers_manage.py").read_text()
    assert "for op in params.operations:" not in src
    assert "for op in core_ops:" in src
