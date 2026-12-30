"""Mail Client · Mail folder management @chat.function handlers (SDK 5.2.0).

Provides create_mail_folder / delete_mail_folder for creating/removing real folders
and labels in the connected mail account (Gmail labels, Outlook mailFolders, IMAP CREATE).
Created folders are persisted to mail_prefs.custom_folders so they appear in the panel sidebar.
"""
from __future__ import annotations

import logging

from pydantic import BaseModel, Field, field_validator

from app import chat
from imperal_sdk.chat.action_result import ActionResult
from mail_providers.errors import mail_error_result
from ctx_helpers import _get_acc
from schemas_params import _coerce_ids
from schemas_sdl_builders_rules import build_rule_op, RuleOpResult

PREFS_COLLECTION = "mail_prefs"
log = logging.getLogger("mail")


class CreateFolderParams(BaseModel):
    folder_name: str = Field(
        description="Name of the new folder or label to create in the mail account"
    )
    account: str = Field(default="", description="Account email or ID (omit for active account)")


class RenameFolderParams(BaseModel):
    old_name: str = Field(
        description="Current exact name of the custom folder or label to rename"
    )
    new_name: str = Field(
        description="New name for the custom folder or label"
    )
    account: str = Field(default="", description="Account email or ID (omit for active account)")


class DeleteFolderParams(BaseModel):
    folder_name: str = Field(
        description="Exact name of the folder or label to delete (case-sensitive)"
    )
    account: str = Field(default="", description="Account email or ID (omit for active account)")


class LabelMessagesParams(BaseModel):
    message_ids: str = Field(
        description="Single message ID, comma-separated IDs, or list of IDs from inbox()/search()"
    )
    label_name: str = Field(
        description="Exact label/category name (Gmail label or Outlook category)"
    )
    account: str = Field(default="", description="Account email or ID (omit for active account)")

    @field_validator("message_ids", mode="before")
    @classmethod
    def _coerce(cls, v):
        return _coerce_ids(v)


def _split_ids(raw: str) -> list[str]:
    return [i.strip() for i in (raw or "").split(",") if i.strip()]


async def _add_custom_folder(ctx, folder_name: str) -> None:
    """Persist a custom folder name to mail_prefs.custom_folders."""
    try:
        uid = ctx.user.imperal_id
        page = await ctx.store.query(PREFS_COLLECTION, where={"owner_id": uid}, limit=1)
        if page.data:
            prefs = page.data[0].data
            existing = prefs.get("custom_folders") or []
            if folder_name not in existing:
                await ctx.store.update(PREFS_COLLECTION, page.data[0].id,
                                       {**prefs, "custom_folders": existing + [folder_name]})
        else:
            await ctx.store.create(PREFS_COLLECTION, {
                "owner_id": uid,
                "visible_folders": [],
                "hidden_folders": [],
                "custom_folders": [folder_name],
            })
    except Exception as e:
        log.warning("_add_custom_folder '%s' failed: %s", folder_name, e)


async def _remove_custom_folder(ctx, folder_name: str) -> None:
    """Remove a custom folder name from mail_prefs.custom_folders."""
    try:
        uid = ctx.user.imperal_id
        page = await ctx.store.query(PREFS_COLLECTION, where={"owner_id": uid}, limit=1)
        if page.data:
            prefs = page.data[0].data
            existing = prefs.get("custom_folders") or []
            updated = [f for f in existing if f != folder_name]
            if len(updated) != len(existing):
                await ctx.store.update(PREFS_COLLECTION, page.data[0].id,
                                       {**prefs, "custom_folders": updated})
    except Exception as e:
        log.warning("_remove_custom_folder '%s' failed: %s", folder_name, e)


async def _rename_custom_folder(ctx, old_name: str, new_name: str) -> None:
    """Replace a renamed custom folder inside mail_prefs custom_folders and visible_folders."""
    try:
        uid = ctx.user.imperal_id
        page = await ctx.store.query(PREFS_COLLECTION, where={"owner_id": uid}, limit=1)
        if not page.data:
            return
        prefs = page.data[0].data
        custom = prefs.get("custom_folders") or []
        visible = prefs.get("visible_folders") or []
        new_custom = [new_name if f == old_name else f for f in custom]
        new_visible = [new_name if f == old_name else f for f in visible]
        if new_custom != custom or new_visible != visible:
            await ctx.store.update(
                PREFS_COLLECTION,
                page.data[0].id,
                {**prefs, "custom_folders": new_custom, "visible_folders": new_visible},
            )
    except Exception as e:
        log.warning("_rename_custom_folder '%s' -> '%s' failed: %s", old_name, new_name, e)


@chat.function("create_mail_folder", action_type="write", event="folder.created",
               effects=["create:mail_folder"],
               data_model=RuleOpResult,
               description=(
                   "Create a new folder or label in the connected mail account and add it to the "
                   "panel sidebar. Gmail: creates a Gmail label (labels = Gmail's folder system). "
                   "Outlook: creates a real mailFolder. IMAP: creates a server-side folder. "
                   "GMAIL ARCHIVE NOTE: Gmail has NO built-in system Archive folder — archiving "
                   "in Gmail = removing INBOX label (email stays in All Mail, not a separate folder). "
                   "If the user wants a physical folder to browse in Gmail, create it with this "
                   "function first (e.g. 'Archive', 'Work', 'Receipts'), then use move() or "
                   "bulk_move() to put emails there. After creation the folder appears in the sidebar."
               ))
async def fn_create_mail_folder(ctx, params: CreateFolderParams) -> ActionResult:
    """Create a new mail folder or Gmail label and add it to the panel sidebar."""
    try:
        acc, provider = await _get_acc(ctx, params.account)
        if not acc:
            raise RuntimeError("No email account connected.")
        if not hasattr(provider, "create_folder"):
            ptype = acc.get("provider", "oauth")
            return ActionResult.error(
                f"Folder creation is not supported for this account type ({ptype}).",
                retryable=False,
            )
        result = await provider.create_folder(ctx, acc, params.folder_name)
        if result.get("RESULT") == "ERROR":
            return ActionResult.error(result.get("error", "Folder creation failed"),
                                      retryable=False)
        await _add_custom_folder(ctx, params.folder_name)
        return ActionResult.success(
            data=build_rule_op(params.folder_name, f"Created folder '{params.folder_name}'"),
            summary=f"Folder '{params.folder_name}' created and added to the sidebar.",
            refresh_panels=["inbox", "accounts"],
        )
    except Exception as e:
        return mail_error_result(e, retryable=False)


@chat.function("rename_mail_folder", action_type="write", event="folder.updated",
               effects=["update:mail_folder"],
               data_model=RuleOpResult,
               description=(
                   "Rename a custom folder or label in the connected mail account. "
                   "Gmail: renames the label without touching emails inside. "
                   "Outlook: renames the mailFolder. IMAP: runs server-side RENAME. "
                   "System folders (INBOX, Sent, Trash, Spam, Drafts, Starred) cannot be renamed."
               ))
async def fn_rename_mail_folder(ctx, params: RenameFolderParams) -> ActionResult:
    """Rename a custom mail folder or label and sync mail_prefs references."""
    try:
        acc, provider = await _get_acc(ctx, params.account)
        if not acc:
            raise RuntimeError("No email account connected.")
        if not hasattr(provider, "rename_folder"):
            return ActionResult.error(
                "Folder renaming is not supported for this account type.",
                retryable=False,
            )
        result = await provider.rename_folder(ctx, acc, params.old_name, params.new_name)
        if result.get("RESULT") == "ERROR":
            return ActionResult.error(result.get("error", "Folder rename failed"),
                                      retryable=False)
        final_name = result.get("folder_name") or params.new_name
        await _rename_custom_folder(ctx, params.old_name, final_name)
        return ActionResult.success(
            data=build_rule_op(final_name, f"Renamed folder '{params.old_name}' to '{final_name}'"),
            summary=f"Folder '{params.old_name}' renamed to '{final_name}'.",
            refresh_panels=["inbox", "accounts"],
        )
    except Exception as e:
        return mail_error_result(e, retryable=False)


@chat.function("delete_mail_folder", action_type="destructive", event="folder.deleted",
               effects=["delete:mail_folder"],
               data_model=RuleOpResult,
               description=(
                   "Delete a custom folder or label and remove it from the sidebar. "
                   "Gmail: deletes the Gmail label — emails inside are NOT deleted, they stay in All Mail. "
                   "Outlook: deletes the mailFolder — emails are moved to Deleted Items. "
                   "Cannot delete system folders (INBOX, Sent, Trash, Spam, Drafts, Starred)."
               ))
async def fn_delete_mail_folder(ctx, params: DeleteFolderParams) -> ActionResult:
    """Delete a custom mail folder or Gmail label and remove from sidebar."""
    try:
        acc, provider = await _get_acc(ctx, params.account)
        if not acc:
            raise RuntimeError("No email account connected.")
        if not hasattr(provider, "delete_folder"):
            return ActionResult.error(
                "Folder deletion is not supported for this account type.",
                retryable=False,
            )
        result = await provider.delete_folder(ctx, acc, params.folder_name)
        if result.get("RESULT") == "ERROR":
            return ActionResult.error(result.get("error", "Folder deletion failed"),
                                      retryable=False)
        await _remove_custom_folder(ctx, params.folder_name)
        return ActionResult.success(
            data=build_rule_op(params.folder_name, f"Deleted folder '{params.folder_name}'"),
            summary=f"Folder '{params.folder_name}' deleted and removed from sidebar.",
            refresh_panels=["inbox", "accounts"],
        )
    except Exception as e:
        return mail_error_result(e, retryable=False)


@chat.function("apply_label", action_type="write", event="label.applied",
               effects=["update:email"],
               data_model=RuleOpResult,
               description=(
                   "Apply a label or category to one or more messages without removing them "
                   "from INBOX. Gmail: adds the label in one batchModify call. Outlook: adds "
                   "a category. IMAP: returns a clear message to use move() instead."
               ))
async def fn_apply_label(ctx, params: LabelMessagesParams) -> ActionResult:
    """Apply a label/category to one or more emails."""
    try:
        ids = _split_ids(params.message_ids)
        if not ids:
            return ActionResult.error("Provide at least one message ID.", retryable=False)
        acc, provider = await _get_acc(ctx, params.account)
        if not acc:
            raise RuntimeError("No email account connected.")
        if not hasattr(provider, "apply_label"):
            return ActionResult.error(
                "Applying labels is not supported for this account type.",
                retryable=False,
            )
        result = await provider.apply_label(ctx, acc, ids, params.label_name)
        if result.get("RESULT") == "ERROR":
            return ActionResult.error(result.get("error", "Apply label failed"), retryable=False)
        n = int(result.get("succeeded", len(ids)) or len(ids))
        return ActionResult.success(
            data=build_rule_op(params.label_name, f"Applied label '{params.label_name}' to {n} message(s)"),
            summary=f"Applied label '{params.label_name}' to {n} message(s).",
            refresh_panels=["inbox", "accounts"],
        )
    except Exception as e:
        return mail_error_result(e, retryable=False)


@chat.function("remove_label", action_type="write", event="label.removed",
               effects=["update:email"],
               data_model=RuleOpResult,
               description=(
                   "Remove a label or category from one or more messages without deleting them. "
                   "Gmail: removes the label in one batchModify call. Outlook: removes a category. "
                   "IMAP: returns a clear message to use move() instead."
               ))
async def fn_remove_label(ctx, params: LabelMessagesParams) -> ActionResult:
    """Remove a label/category from one or more emails."""
    try:
        ids = _split_ids(params.message_ids)
        if not ids:
            return ActionResult.error("Provide at least one message ID.", retryable=False)
        acc, provider = await _get_acc(ctx, params.account)
        if not acc:
            raise RuntimeError("No email account connected.")
        if not hasattr(provider, "remove_label"):
            return ActionResult.error(
                "Removing labels is not supported for this account type.",
                retryable=False,
            )
        result = await provider.remove_label(ctx, acc, ids, params.label_name)
        if result.get("RESULT") == "ERROR":
            return ActionResult.error(result.get("error", "Remove label failed"), retryable=False)
        n = int(result.get("succeeded", len(ids)) or len(ids))
        return ActionResult.success(
            data=build_rule_op(params.label_name, f"Removed label '{params.label_name}' from {n} message(s)"),
            summary=f"Removed label '{params.label_name}' from {n} message(s).",
            refresh_panels=["inbox", "accounts"],
        )
    except Exception as e:
        return mail_error_result(e, retryable=False)
