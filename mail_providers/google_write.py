"""Google Mail Provider — write/action operations (send, reply, forward, manage)."""
from __future__ import annotations

import asyncio

from imperal_sdk import Context

from .helpers import (
    GMAIL_API,
    _api_get, _api_post, _api_patch, _api_delete,
    _refresh_token_if_needed,
    _remove_from_cache, _update_read_in_cache,
    _build_message, _decode_body, _header, _short_sender,
)
from mail_providers.errors import MailAuthExpiredError
from mail_providers.errors import raise_if_auth_expired


class GoogleWriteMixin:

    async def send(self, ctx: Context, acc: dict, to: str, subject: str, body: str,
                   cc: str = "", bcc: str = "", is_html: bool = False) -> dict:
        raw  = _build_message(to, subject, body, from_email=acc.get("email", ""), cc=cc, bcc=bcc,
                              is_html=is_html)
        resp = await _api_post(ctx, "messages/send", acc, json={"raw": raw})
        if resp.status_code in (200, 201):
            return self.ok(sent=True, to=to, subject=subject, from_=acc.get("email", ""))
        return self.err(f"Send failed {resp.status_code}: {resp.text[:200]}")

    async def reply(self, ctx: Context, acc: dict, message_id: str, body: str,
                    to: str = "", cc: str = "", bcc: str = "", is_html: bool = False) -> dict:
        email_addr = acc.get("email", "")
        meta = await _api_get(ctx, f"messages/{message_id}", acc, params={
            "format": "metadata", "metadataHeaders": ["From", "Subject", "Message-ID"],
        })
        if meta.status_code == 404:
            return self.err(
                "Message not found in this account. "
                "If it belongs to a different account, switch accounts first."
            )
        meta.raise_for_status()
        msg        = meta.json()
        headers    = msg.get("payload", {}).get("headers", [])
        orig_from  = _header(headers, "From")
        orig_subj  = _header(headers, "Subject")
        mid_header = _header(headers, "Message-ID")
        thread_id  = msg.get("threadId", "")
        reply_to   = to.split(",")[0].strip() if to else orig_from
        reply_subj = orig_subj if orig_subj.lower().startswith("re:") else f"Re: {orig_subj}"
        raw        = _build_message(reply_to, reply_subj, body, from_email=email_addr,
                                    cc=cc, bcc=bcc, reply_to_id=mid_header, is_html=is_html)
        payload: dict = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        resp = await _api_post(ctx, "messages/send", acc, json=payload)
        if resp.status_code in (200, 201):
            return self.ok(sent=True, to=_short_sender(reply_to), subject=reply_subj,
                           bcc=bcc if bcc else None, from_=email_addr)
        return self.err(f"Reply failed {resp.status_code}: {resp.text[:200]}")

    async def forward(self, ctx: Context, acc: dict, message_id: str,
                      to: str, comment: str = "") -> dict:
        try:
            resp = await _api_get(ctx, f"messages/{message_id}", acc, params={"format": "full"})
            if resp.status_code == 404:
                return self.err(f"Message {message_id} not found.")
            resp.raise_for_status()
            data      = resp.json()
            headers   = data.get("payload", {}).get("headers", [])
            orig_subj = _header(headers, "Subject") or "(no subject)"
            orig_from = _header(headers, "From") or "unknown"
            orig_date = _header(headers, "Date") or ""
            orig_body = _decode_body(data.get("payload", {}))
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Could not read original for forward: {e}")
        fwd_subj = f"Fwd: {orig_subj}" if not orig_subj.lower().startswith("fwd:") else orig_subj
        fwd_body = (f"{comment}\n\n" if comment else "") + (
            f"---------- Forwarded message ----------\n"
            f"From: {orig_from}\nDate: {orig_date}\nSubject: {orig_subj}\n\n{orig_body}"
        )
        return await self.send(ctx, acc, to=to, subject=fwd_subj, body=fwd_body)

    async def archive(self, ctx: Context, acc: dict, message_id: str) -> dict:
        email_addr = acc.get("email", "")
        try:
            resp = await _api_post(ctx, f"messages/{message_id}/modify", acc,
                                   json={"removeLabelIds": ["INBOX"]})
            resp.raise_for_status()
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Gmail archive error: {e}")
        await _remove_from_cache(ctx, email_addr, message_id)
        return self.ok(archived=True, message_id=message_id)

    async def delete(self, ctx: Context, acc: dict, message_id: str) -> dict:
        email_addr = acc.get("email", "")
        try:
            resp = await _api_post(ctx, f"messages/{message_id}/trash", acc, json={})
            resp.raise_for_status()
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Gmail delete error: {e}")
        await _remove_from_cache(ctx, email_addr, message_id)
        return self.ok(deleted=True, message_id=message_id,
                       note="Can be restored from Trash within 30 days.")

    async def mark_read(self, ctx: Context, acc: dict, message_id: str, read: bool = True) -> dict:
        email_addr = acc.get("email", "")
        payload = {"removeLabelIds": ["UNREAD"]} if read else {"addLabelIds": ["UNREAD"]}
        resp = await _api_post(ctx, f"messages/{message_id}/modify", acc, json=payload)
        if resp.status_code == 200:
            await _update_read_in_cache(ctx, email_addr, message_id, is_read=read)
            return self.ok(marked="read" if read else "unread", message_id=message_id)
        return self.err(f"Mark failed {resp.status_code}")

    async def star(self, ctx: Context, acc: dict, message_id: str, starred: bool = True) -> dict:
        payload = {"addLabelIds": ["STARRED"]} if starred else {"removeLabelIds": ["STARRED"]}
        resp = await _api_post(ctx, f"messages/{message_id}/modify", acc, json=payload)
        if resp.status_code == 200:
            return self.ok(**{"starred" if starred else "unstarred": True, "message_id": message_id})
        return self.err(f"Star failed {resp.status_code}")

    async def _find_label_id(self, ctx: Context, acc: dict, name: str) -> str | None:
        """Look up a Gmail label ID by display name (case-insensitive)."""
        try:
            resp = await _api_get(ctx, "labels", acc)
            if resp.status_code == 200:
                for label in resp.json().get("labels", []):
                    if label.get("name", "").lower() == name.lower():
                        return label.get("id")
        except MailAuthExpiredError:
            raise
        except Exception:
            pass
        return None

    async def move(self, ctx: Context, acc: dict, message_id: str,
                   from_folder: str = "INBOX", to_folder: str = "INBOX") -> dict:
        email_addr = acc.get("email", "")
        to = to_folder.lower()
        try:
            if to == "inbox":
                if from_folder.lower() in ("trash", "deleted"):
                    resp = await _api_post(ctx, f"messages/{message_id}/untrash", acc)
                else:
                    resp = await _api_post(ctx, f"messages/{message_id}/modify", acc,
                                           json={"addLabelIds": ["INBOX"], "removeLabelIds": ["SPAM", "TRASH"]})
            elif to in ("spam", "junk"):
                resp = await _api_post(ctx, f"messages/{message_id}/modify", acc,
                                       json={"addLabelIds": ["SPAM"], "removeLabelIds": ["INBOX"]})
            elif to in ("trash", "deleted"):
                resp = await _api_post(ctx, f"messages/{message_id}/trash", acc)
            elif to in ("archive", "all mail"):
                resp = await _api_post(ctx, f"messages/{message_id}/modify", acc,
                                       json={"removeLabelIds": ["INBOX"]})
            else:
                label_id = await self._find_label_id(ctx, acc, to_folder)
                if not label_id:
                    return self.err(
                        f"Gmail label '{to_folder}' not found. "
                        "Use create_folder() to create it first, or check the exact name."
                    )
                resp = await _api_post(ctx, f"messages/{message_id}/modify", acc,
                                       json={"addLabelIds": [label_id]})
            resp.raise_for_status()
            await _remove_from_cache(ctx, email_addr, message_id)
            return self.ok(moved=True, message_id=message_id,
                           from_folder=from_folder, to_folder=to_folder)
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Gmail move error: {e}")

    async def bulk_apply_label(self, ctx: Context, acc: dict,
                                message_ids: list, label_name: str) -> dict:
        """Add a Gmail label to N messages in ONE batchModify call."""
        label_id = await self._find_label_id(ctx, acc, label_name)
        if not label_id:
            return self.err(f"Gmail label '{label_name}' not found.")
        return await self._batch_modify(ctx, acc, message_ids, add_labels=[label_id])

    async def purge(self, ctx: Context, acc: dict, message_id: str,
                    from_folder: str = "Trash") -> dict:
        try:
            acc  = await _refresh_token_if_needed(ctx, acc)
            resp = await ctx.http.delete(
                f"{GMAIL_API}/messages/{message_id}",
                headers={"Authorization": f"Bearer {acc['access_token']}"},
            )
            raise_if_auth_expired(resp, acc=acc, provider="google")
            if resp.status_code in (200, 204, 404):
                return self.ok(purged=True, message_id=message_id)
            return self.err(f"Gmail permanent delete failed: {resp.status_code}")
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Gmail purge failed: {e}")

    # ── Gmail Batch APIs (single HTTP call for up to 1000 messages) ─────────

    async def _batch_modify(self, ctx: Context, acc: dict, message_ids: list,
                            add_labels: list | None = None,
                            remove_labels: list | None = None) -> dict:
        """messages.batchModify — one call, up to 1000 IDs."""
        try:
            acc = await _refresh_token_if_needed(ctx, acc)
            payload: dict = {"ids": message_ids[:1000]}
            if add_labels:
                payload["addLabelIds"] = add_labels
            if remove_labels:
                payload["removeLabelIds"] = remove_labels
            resp = await ctx.http.post(
                f"{GMAIL_API}/messages/batchModify",
                headers={"Authorization": f"Bearer {acc['access_token']}"},
                json=payload,
            )
            raise_if_auth_expired(resp, acc=acc, provider="google")
            if resp.status_code in (200, 204):
                return self.ok(succeeded=len(message_ids), total=len(message_ids))
            return self.err(f"batchModify {resp.status_code}: {resp.text[:200]}")
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"batchModify failed: {e}")

    async def bulk_mark_read(self, ctx: Context, acc: dict,
                             message_ids: list, read: bool = True) -> dict:
        add = [] if read else ["UNREAD"]
        remove = ["UNREAD"] if read else []
        return await self._batch_modify(ctx, acc, message_ids, add or None, remove or None)

    async def bulk_archive_messages(self, ctx: Context, acc: dict,
                                    message_ids: list) -> dict:
        return await self._batch_modify(ctx, acc, message_ids, remove_labels=["INBOX"])

    async def bulk_trash_messages(self, ctx: Context, acc: dict,
                                  message_ids: list) -> dict:
        return await self._batch_modify(ctx, acc, message_ids,
                                        add_labels=["TRASH"], remove_labels=["INBOX"])

    async def bulk_star_messages(self, ctx: Context, acc: dict,
                                 message_ids: list, starred: bool = True) -> dict:
        add = ["STARRED"] if starred else None
        remove = None if starred else ["STARRED"]
        return await self._batch_modify(ctx, acc, message_ids, add, remove)

    async def bulk_read_and_archive(self, ctx: Context, acc: dict,
                                    message_ids: list) -> dict:
        """Remove INBOX + UNREAD in ONE batchModify call — half the round-trips."""
        return await self._batch_modify(ctx, acc, message_ids,
                                        remove_labels=["INBOX", "UNREAD"])

    async def bulk_purge_messages(self, ctx: Context, acc: dict,
                                  message_ids: list) -> dict:
        """messages.batchDelete — permanently delete up to 1000 messages."""
        try:
            acc = await _refresh_token_if_needed(ctx, acc)
            resp = await ctx.http.post(
                f"{GMAIL_API}/messages/batchDelete",
                headers={"Authorization": f"Bearer {acc['access_token']}"},
                json={"ids": message_ids[:1000]},
            )
            raise_if_auth_expired(resp, acc=acc, provider="google")
            if resp.status_code in (200, 204):
                return self.ok(succeeded=len(message_ids), total=len(message_ids))
            return self.err(f"batchDelete {resp.status_code}: {resp.text[:200]}")
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"batchDelete failed: {e}")

    async def list_folders(self, ctx: Context, acc: dict) -> list[dict]:
        """List all Gmail system and user labels with total/unread counts."""
        sys_key_map = {
            "INBOX": "INBOX", "SENT": "sent", "SPAM": "spam",
            "TRASH": "trash", "DRAFT": "drafts", "STARRED": "starred",
        }
        resp = await _api_get(ctx, "labels", acc)
        if resp.status_code != 200:
            return []
        raw_labels = resp.json().get("labels", []) or []
        sem = asyncio.Semaphore(10)

        async def _detail(lbl: dict) -> dict:
            lid = lbl.get("id", "")
            name = lbl.get("name", lid)
            ltype = lbl.get("type", "user")
            total = unread = 0
            if lid:
                async with sem:
                    try:
                        dresp = await _api_get(ctx, f"labels/{lid}", acc)
                        if dresp.status_code == 200:
                            dd = dresp.json()
                            total = int(dd.get("messagesTotal", 0) or 0)
                            unread = int(dd.get("messagesUnread", 0) or 0)
                    except MailAuthExpiredError:
                        raise
                    except Exception:
                        pass
            parent_id = name.rsplit("/", 1)[0] if ltype == "user" and "/" in name else ""
            key = sys_key_map.get(lid.upper(), name) if ltype == "system" else name
            return {
                "id": lid,
                "name": name,
                "key": key,
                "type": ltype,
                "total": total,
                "unread": unread,
                "parent_id": parent_id,
            }

        return list(await asyncio.gather(*[_detail(l) for l in raw_labels]))

    async def apply_label(self, ctx: Context, acc: dict, message_ids: list[str],
                          label_name: str) -> dict:
        """Apply a Gmail label to one or more messages in a single batchModify call."""
        if not message_ids:
            return self.err("No message IDs provided.")
        return await self.bulk_apply_label(ctx, acc, message_ids, label_name)

    async def remove_label(self, ctx: Context, acc: dict, message_ids: list[str],
                           label_name: str) -> dict:
        """Remove a Gmail label from one or more messages in a single batchModify call."""
        if not message_ids:
            return self.err("No message IDs provided.")
        label_id = await self._find_label_id(ctx, acc, label_name)
        if not label_id:
            return self.err(f"Gmail label '{label_name}' not found.")
        return await self._batch_modify(ctx, acc, message_ids, remove_labels=[label_id])

    async def rename_folder(self, ctx: Context, acc: dict, old_name: str, new_name: str) -> dict:
        """Rename a user Gmail label (system labels cannot be renamed)."""
        try:
            list_resp = await _api_get(ctx, "labels", acc)
            if list_resp.status_code != 200:
                return self.err(f"Could not list labels: {list_resp.status_code}")
            labels = list_resp.json().get("labels", [])
            label = next(
                (l for l in labels if l.get("name", "").lower() == old_name.lower()),
                None,
            )
            if not label:
                return self.err(f"Gmail label '{old_name}' not found.")
            if label.get("type") == "system":
                return self.err(f"Cannot rename system label '{old_name}'.")
            resp = await _api_patch(ctx, f"labels/{label['id']}", acc, json={"name": new_name})
            if resp.status_code in (200, 201):
                d = resp.json()
                return self.ok(
                    renamed=True,
                    folder_id=d.get("id", label["id"]),
                    old_name=old_name,
                    folder_name=d.get("name", new_name),
                )
            return self.err(f"Rename label failed {resp.status_code}: {resp.text[:200]}")
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Gmail rename_folder failed: {e}")

    async def create_folder(self, ctx: Context, acc: dict, folder_name: str) -> dict:
        """Create a Gmail label (labels are Gmail's folder equivalent)."""
        try:
            resp = await _api_post(ctx, "labels", acc, json={
                "name": folder_name,
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show",
            })
            if resp.status_code in (200, 201):
                d = resp.json()
                return self.ok(created=True, folder_id=d.get("id"),
                               folder_name=d.get("name", folder_name))
            if resp.status_code == 409:
                return self.err(f"Gmail label '{folder_name}' already exists.")
            return self.err(f"Create label failed {resp.status_code}: {resp.text[:200]}")
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Gmail create_folder failed: {e}")

    async def delete_folder(self, ctx: Context, acc: dict, folder_name: str) -> dict:
        """Delete a Gmail label by name (emails inside are NOT deleted)."""
        try:
            list_resp = await _api_get(ctx, "labels", acc)
            if list_resp.status_code != 200:
                return self.err(f"Could not list labels: {list_resp.status_code}")
            labels = list_resp.json().get("labels", [])
            label = next(
                (l for l in labels if l.get("name", "").lower() == folder_name.lower()),
                None,
            )
            if not label:
                return self.err(f"Gmail label '{folder_name}' not found.")
            # Prevent deleting system labels
            if label.get("type") == "system":
                return self.err(
                    f"Cannot delete system label '{folder_name}' (INBOX, Sent, Trash, etc.)."
                )
            del_resp = await _api_delete(ctx, f"labels/{label['id']}", acc)
            if del_resp.status_code in (200, 204, 404):
                return self.ok(deleted=True, folder_name=folder_name)
            return self.err(f"Delete label failed {del_resp.status_code}: {del_resp.text[:200]}")
        except MailAuthExpiredError:
            raise
        except Exception as e:
            return self.err(f"Gmail delete_folder failed: {e}")
