from typing import Any, Optional
from bson import ObjectId
from fastapi import HTTPException, status
from app.core.tenant import tenant_matches, tenant_query
from app.utils.helpers import to_utc_iso

# Explicit exclusion projection for non-authentication user lookups.
# Prevents password_hash from being loaded into memory unnecessarily.
PUBLIC_USER_PROJECTION = {"password_hash": 0}


def _is_privacy_field_visible(
    setting_value: Optional[str],
    *,
    is_self: bool,
    is_contact: bool,
) -> bool:
    """Determine whether a privacy-controlled profile field is visible."""
    if is_self:
        return True
    normalized = str(setting_value or "everyone").strip().lower()
    if normalized == "everyone":
        return True
    if normalized == "contacts":
        return is_contact
    # "nobody" or any unknown value fails closed.
    return False


def is_privacy_field_visible(
    setting_value: Optional[str],
    *,
    is_self: bool = False,
    is_contact: bool = False,
) -> bool:
    """Public wrapper around _is_privacy_field_visible without changing its logic."""
    return _is_privacy_field_visible(setting_value, is_self=is_self, is_contact=is_contact)


def build_public_user_profile(
    user_doc: dict[str, Any],
    *,
    is_self: bool = False,
    is_contact: bool = False,
) -> dict[str, Any]:
    """Serialize a user document using a strict allowlist of public profile fields.

    Never exposes password_hash, phone_number, privacy_settings,
    notification_settings, theme, tokens, or other internal account fields.
    """
    if not user_doc:
        return {}

    privacy = user_doc.get("privacy_settings") or {}
    if not isinstance(privacy, dict):
        privacy = {}

    can_see_picture = _is_privacy_field_visible(
        privacy.get("profile_picture"),
        is_self=is_self,
        is_contact=is_contact,
    )
    can_see_about = _is_privacy_field_visible(
        privacy.get("about"),
        is_self=is_self,
        is_contact=is_contact,
    )
    can_see_online = _is_privacy_field_visible(
        privacy.get("online_status"),
        is_self=is_self,
        is_contact=is_contact,
    )
    can_see_last_seen = _is_privacy_field_visible(
        privacy.get("last_seen"),
        is_self=is_self,
        is_contact=is_contact,
    )

    user_id = user_doc.get("_id")
    if user_id is None:
        user_id = user_doc.get("id", "")

    payload: dict[str, Any] = {
        "id": str(user_id),
        "full_name": user_doc.get("full_name"),
        "username": user_doc.get("username"),
        "profile_picture": (user_doc.get("profile_picture") or "") if can_see_picture else "",
        "about": (user_doc.get("about") or "") if can_see_about else "",
        "signature_emoji": user_doc.get("signature_emoji") or "🚀",
    }

    if can_see_online:
        payload["online_status"] = bool(user_doc.get("online_status", False))

    if can_see_last_seen and user_doc.get("last_seen") is not None:
        payload["last_seen"] = to_utc_iso(user_doc.get("last_seen"))

    return payload


async def get_related_peer_ids(db, user_id: str, tenant_id: Optional[str] = None) -> tuple[set[str], set[str]]:
    """Return (related_peer_ids, saved_contact_user_ids) for a user, scoped to tenant_id when provided."""
    uid = str(user_id)
    related_peers: set[str] = set()
    saved_contact_ids: set[str] = set()

    conv_q = tenant_query(tenant_id, {"participants": uid}) if tenant_id else {"participants": uid}
    # 1. Users sharing any conversation (private or group) with `user_id`
    convs = await db.conversations.find(
        conv_q,
        {"participants": 1, "tenant_id": 1},
    ).to_list(length=1000)
    for conv in convs:
        if tenant_id and not tenant_matches(conv, tenant_id):
            continue
        for participant in conv.get("participants", []):
            p_str = str(participant)
            if p_str and p_str != uid:
                related_peers.add(p_str)

    owner_q = tenant_query(tenant_id, {"registered_user_id": uid}) if tenant_id else {"registered_user_id": uid}
    # 2. Users who have saved `user_id` in their contact list
    contact_owners = await db.contacts.find(
        owner_q,
        {"owner_id": 1, "tenant_id": 1},
    ).to_list(length=1000)
    for contact in contact_owners:
        if tenant_id and not tenant_matches(contact, tenant_id):
            continue
        owner_id = contact.get("owner_id")
        if owner_id:
            o_str = str(owner_id)
            if o_str != uid:
                related_peers.add(o_str)

    my_q = tenant_query(tenant_id, {"owner_id": uid, "registered_user_id": {"$ne": None}}) if tenant_id else {"owner_id": uid, "registered_user_id": {"$ne": None}}
    # 3. Registered users that `user_id` has saved as contacts (for "contacts" privacy)
    my_contacts = await db.contacts.find(
        my_q,
        {"registered_user_id": 1, "tenant_id": 1},
    ).to_list(length=1000)
    for contact in my_contacts:
        if tenant_id and not tenant_matches(contact, tenant_id):
            continue
        reg_id = contact.get("registered_user_id")
        if reg_id:
            saved_contact_ids.add(str(reg_id))

    return related_peers, saved_contact_ids


async def require_conversation_member(
    db,
    conversation_id: Any,
    user_id: Any,
    *,
    tenant_id: Optional[str] = None,
) -> dict[str, Any]:
    """Retrieve a conversation and verify that `user_id` is a participant (and tenant matches).

    Raises 404 when the conversation is missing or belongs to another tenant (no existence leak),
    and 403 when authorization fails.
    """
    if conversation_id is None or str(conversation_id).strip() == "":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    if user_id is None or str(user_id).strip() == "":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied",
        )

    conv_id_str = str(conversation_id)
    conv_query = {"_id": ObjectId(conv_id_str)} if ObjectId.is_valid(conv_id_str) else {"_id": conv_id_str}
    conv = await db.conversations.find_one(conv_query)
    if not conv:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    if tenant_id is not None and not tenant_matches(conv, tenant_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    participants = conv.get("participants")
    if not isinstance(participants, list):
        # Fail closed on missing or malformed participant authorization data.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied",
        )

    participant_ids = {str(p) for p in participants if p is not None}
    if str(user_id) not in participant_ids:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        )

    return conv
