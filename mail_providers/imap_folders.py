"""IMAP folder operations — list, create, rename, delete."""
from __future__ import annotations

import logging
import re

from .imap_connection import _imap_connect_auth
from mail_providers.errors import MailAuthExpiredError

log = logging.getLogger(__name__)

_LIST_RE = re.compile(r'\((?P<flags>[^)]*)\)\s+"?(?P<delim>[^" ]+|NIL)"?\s+(?P<name>.+)$')
_STATUS_MESSAGES_RE = re.compile(r"MESSAGES\s+(\d+)", re.IGNORECASE)
_STATUS_UNSEEN_RE = re.compile(r"UNSEEN\s+(\d+)", re.IGNORECASE)

_SPECIAL_USE_MAP = {
    "\\sent": "sent",
    "\\trash": "trash",
    "\\junk": "spam",
    "\\drafts": "drafts",
    "\\archive": "archive",
    "\\all": "all_mail",
    "\\flagged": "starred",
}

_SYSTEM_NAME_MAP = {
    "inbox": "INBOX",
    "sent": "sent",
    "sent items": "sent",
    "sent mail": "sent",
    "[gmail]/sent mail": "sent",
    "trash": "trash",
    "deleted items": "trash",
    "deleted messages": "trash",
    "[gmail]/trash": "trash",
    "spam": "spam",
    "junk": "spam",
    "junk email": "spam",
    "[gmail]/spam": "spam",
    "drafts": "drafts",
    "[gmail]/drafts": "drafts",
    "archive": "archive",
    "archives": "archive",
    "[gmail]/all mail": "all_mail",
    "all mail": "all_mail",
    "starred": "starred",
    "[gmail]/starred": "starred",
}


def _quote_mailbox(name: str) -> str:
    """Escape and quote an IMAP mailbox name."""
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_list_line(item) -> tuple[str, list[str], str] | None:
    """Parse one IMAP LIST response line into (name, flags, delimiter)."""
    raw = item.decode("utf-8", errors="replace") if isinstance(item, bytes) else str(item)
    m = _LIST_RE.match(raw.strip())
    if not m:
        return None
    flags = [f.strip().lower() for f in m.group("flags").split() if f.strip()]
    delim = m.group("delim")
    if delim.upper() == "NIL":
        delim = ""
    name = m.group("name").strip()
    if len(name) >= 2 and name[0] == '"' and name[-1] == '"':
        name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return name, flags, delim


def _classify_folder(name: str, flags: list[str]) -> tuple[str, str]:
    """Classify an IMAP folder as (canonical_key, 'system'|'user')."""
    for fl in flags:
        if fl in _SPECIAL_USE_MAP:
            return _SPECIAL_USE_MAP[fl], "system"
    lower = name.lower()
    if lower in _SYSTEM_NAME_MAP:
        return _SYSTEM_NAME_MAP[lower], "system"
    return name, "user"


def _extract_error(data) -> str:
    if data and isinstance(data[0], bytes):
        return data[0].decode("utf-8", errors="replace")
    return str(data) if data else ""


def _sync_imap_list_folders(
    email_addr: str,
    host: str,
    port: int,
    *,
    password: str = "",
    access_token: str = "",
) -> list[dict]:
    """List selectable IMAP folders with total/unread message counts."""
    imap = _imap_connect_auth(
        email_addr, host, port, password=password, access_token=access_token,
    )
    try:
        r, data = imap.list()
        if r != "OK" or not data:
            return []
        folders: list[dict] = []
        for item in data:
            if not item:
                continue
            parsed = _parse_list_line(item)
            if not parsed:
                continue
            name, flags, delim = parsed
            if "\\noselect" in flags or "\\nonexistent" in flags:
                continue
            key, ftype = _classify_folder(name, flags)
            total = 0
            unread = 0
            try:
                sr, sdata = imap.status(_quote_mailbox(name), "(MESSAGES UNSEEN)")
                if sr == "OK" and sdata:
                    sraw = sdata[0].decode("utf-8", errors="replace") if isinstance(sdata[0], bytes) else str(sdata[0])
                    mm = _STATUS_MESSAGES_RE.search(sraw)
                    mu = _STATUS_UNSEEN_RE.search(sraw)
                    if mm:
                        total = int(mm.group(1))
                    if mu:
                        unread = int(mu.group(1))
            except Exception as e:
                log.debug("IMAP STATUS failed for %s: %s", name, e)
            folders.append({
                "id": name,
                "name": name,
                "key": key,
                "type": ftype,
                "total": total,
                "unread": unread,
                "delimiter": delim,
            })
        return folders
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def _sync_imap_create_folder(
    email_addr: str,
    host: str,
    port: int,
    folder_name: str,
    *,
    password: str = "",
    access_token: str = "",
) -> tuple[bool, str]:
    """Create a server-side IMAP folder."""
    try:
        imap = _imap_connect_auth(
            email_addr, host, port, password=password, access_token=access_token,
        )
        try:
            r, data = imap.create(_quote_mailbox(folder_name))
            if r == "OK":
                return True, ""
            return False, _extract_error(data) or f"IMAP CREATE failed ({r})"
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    except MailAuthExpiredError:
        raise
    except Exception as e:
        return False, str(e)


def _sync_imap_rename_folder(
    email_addr: str,
    host: str,
    port: int,
    old_name: str,
    new_name: str,
    *,
    password: str = "",
    access_token: str = "",
) -> tuple[bool, str]:
    """Rename a server-side IMAP folder."""
    try:
        imap = _imap_connect_auth(
            email_addr, host, port, password=password, access_token=access_token,
        )
        try:
            r, data = imap.rename(_quote_mailbox(old_name), _quote_mailbox(new_name))
            if r == "OK":
                return True, ""
            return False, _extract_error(data) or f"IMAP RENAME failed ({r})"
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    except MailAuthExpiredError:
        raise
    except Exception as e:
        return False, str(e)


def _sync_imap_delete_folder(
    email_addr: str,
    host: str,
    port: int,
    folder_name: str,
    *,
    password: str = "",
    access_token: str = "",
) -> tuple[bool, str]:
    """Delete a server-side IMAP folder."""
    try:
        imap = _imap_connect_auth(
            email_addr, host, port, password=password, access_token=access_token,
        )
        try:
            r, data = imap.delete(_quote_mailbox(folder_name))
            if r == "OK":
                return True, ""
            return False, _extract_error(data) or f"IMAP DELETE failed ({r})"
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    except MailAuthExpiredError:
        raise
    except Exception as e:
        return False, str(e)
