"""Focused isolated security & compatibility tests for Batch 1 / F1.4C.4C.1.

Verifies viewer-specific meeting participant avatar privacy (Option 1):
1. Public ("everyone") avatar is visible to unrelated meeting participant.
2. Contacts-only avatar is visible when target saved viewer in target's contacts.
3. Contacts-only avatar is hidden when viewer saved target but target did NOT save viewer.
4. Contacts-only avatar is hidden for unrelated participants.
5. Nobody avatar is hidden from all other participants.
6. Self-avatar follows existing is_self semantics across multiple SIDs of same user.
7. Missing legacy privacy_settings follows existing helper default ("everyone").
8. Client-supplied avatar cannot override database-authoritative avatar.
9. Raw privacy_settings are never stored in meeting_rooms peer state or emitted.
10. Hidden avatars are never stored in meeting_rooms or exposed in meeting_participants.
11. meeting_peer_joined sends viewer-specific payloads to multiple recipients.
12. One recipient's contact visibility does not leak to another recipient.
13. Contact lookup failure fails closed for contacts-only avatars.
14. Public avatars remain visible when unrelated contact lookup fails.
15. No private user fields (password_hash, phone_number, privacy_settings, theme, etc.) appear.
16. Existing host & participant join behavior remains intact.

Uses in-memory fake DB and captured sio calls; never touches Atlas.
"""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.sockets import socket_manager as sm


_PRIVATE_FIELDS = (
    "password_hash",
    "phone_number",
    "privacy_settings",
    "notification_settings",
    "theme",
)


class FakeCursor:
    def __init__(self, docs, *, fail=False):
        self._docs = docs
        self._fail = fail

    async def to_list(self, length=None):
        if self._fail:
            raise RuntimeError("Simulated contacts/users lookup failure")
        return copy.deepcopy(self._docs[:length] if length is not None else self._docs)


class FakeCollection:
    def __init__(self, docs=None, *, fail_find=False):
        self.docs = [copy.deepcopy(d) for d in (docs or [])]
        self.fail_find = fail_find

    def _matches(self, doc, query):
        for k, v in query.items():
            dv = doc.get(k)
            if isinstance(v, dict) and "$in" in v:
                if dv not in v["$in"]:
                    return False
            elif dv != v:
                return False
        return True

    def _project(self, doc, projection):
        if not projection:
            return copy.deepcopy(doc)
        out = {"_id": doc["_id"]} if projection.get("_id", 1) and "_id" in doc else {}
        for k, v in projection.items():
            if v and k in doc:
                out[k] = copy.deepcopy(doc[k])
        return out

    async def find_one(self, query, projection=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        if self.fail_find:
            return FakeCursor([], fail=True)
        matched = [self._project(d, projection) for d in self.docs if self._matches(d, query)]
        return FakeCursor(matched)

    async def update_one(self, query, update):
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        lst = doc.setdefault(k, [])
                        if v not in lst:
                            lst.append(v)
                return type("Res", (), {"matched_count": 1, "modified_count": 1})()
        return type("Res", (), {"matched_count": 0, "modified_count": 0})()


class FakeDB:
    def __init__(self, users=None, meetings=None, contacts=None, *, fail_contacts=False):
        self.users = FakeCollection(users)
        self.meetings = FakeCollection(meetings)
        self.contacts = FakeCollection(contacts, fail_find=fail_contacts)


def _make_user(name, avatar, pic_privacy=..., oid=None):
    doc = {
        "_id": oid or ObjectId(),
        "full_name": name,
        "profile_picture": avatar,
        "signature_emoji": "🚀",
        "password_hash": "secret_hash",
        "phone_number": "+919876543210",
        "notification_settings": {"mute": False},
        "theme": "dark",
    }
    if pic_privacy is not ...:
        doc["privacy_settings"] = {"profile_picture": pic_privacy}
    return doc


def _make_meeting(host_id, code="abc-defg-hij"):
    return {
        "_id": ObjectId(),
        "code": code,
        "host_id": str(host_id),
        "status": "live",
        "is_locked": False,
        "invited_user_ids": [],
        "removed_user_ids": [],
        "participants_history": [str(host_id)],
    }


class TestMeetingAvatarPrivacyF1_4C4C1(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sm.meeting_rooms.clear()
        sm.sid_to_user.clear()

    def tearDown(self):
        sm.meeting_rooms.clear()
        sm.sid_to_user.clear()

    async def _join(self, db, sid, user_doc, code="abc-defg-hij", extra_data=None):
        sm.sid_to_user[sid] = str(user_doc["_id"])
        emitted = []

        async def fake_emit(ev, payload, to=None, room=None, skip_sid=None, **kw):
            emitted.append((ev, copy.deepcopy(payload), to, room, skip_sid))

        async def fake_enter_room(s, r):
            pass

        payload = {"code": code}
        if extra_data:
            payload.update(extra_data)

        with patch.object(sm, "get_database", return_value=db), \
             patch.object(sm.sio, "emit", side_effect=fake_emit), \
             patch.object(sm.sio, "enter_room", side_effect=fake_enter_room):
            await sm.meeting_join(sid, payload)
        return emitted

    def _assert_no_private_fields(self, obj):
        if isinstance(obj, dict):
            for k in _PRIVATE_FIELDS:
                self.assertNotIn(k, obj)
            for v in obj.values():
                self._assert_no_private_fields(v)
        elif isinstance(obj, list):
            for item in obj:
                self._assert_no_private_fields(item)

    async def test_public_and_legacy_missing_privacy_visible_to_unrelated(self):
        host = _make_user("Host", "https://cdn/host.png", "everyone")
        legacy = _make_user("Legacy", "https://cdn/legacy.png")  # no privacy_settings
        stranger = _make_user("Stranger", "https://cdn/stranger.png", "everyone")
        db = FakeDB(users=[host, legacy, stranger], meetings=[_make_meeting(host["_id"])])

        await self._join(db, "sid-h", host)
        await self._join(db, "sid-l", legacy)
        emitted = await self._join(db, "sid-s", stranger)

        mp = [e[1] for e in emitted if e[0] == "meeting_participants"][0]
        avatars = {p["user_id"]: p["avatar"] for p in mp["peers"]}
        self.assertEqual(avatars[str(host["_id"])], "https://cdn/host.png")
        self.assertEqual(avatars[str(legacy["_id"])], "https://cdn/legacy.png")
        self._assert_no_private_fields(emitted)

    async def test_contacts_only_owner_direction_and_nobody_hidden(self):
        host = _make_user("Host", "https://cdn/host.png", "everyone")
        owner_saved_viewer = _make_user("SavedMe", "https://cdn/savedme.png", "contacts")
        viewer_saved_target_only = _make_user("OneWay", "https://cdn/oneway.png", "contacts")
        nobody_user = _make_user("Private", "https://cdn/private.png", "nobody")
        viewer = _make_user("Viewer", "https://cdn/viewer.png", "everyone")

        contacts = [
            # owner_saved_viewer saved viewer -> viewer CAN see avatar
            {"owner_id": str(owner_saved_viewer["_id"]), "registered_user_id": str(viewer["_id"])},
            # viewer saved viewer_saved_target_only -> viewer CANNOT see avatar
            {"owner_id": str(viewer["_id"]), "registered_user_id": str(viewer_saved_target_only["_id"])},
        ]
        db = FakeDB(
            users=[host, owner_saved_viewer, viewer_saved_target_only, nobody_user, viewer],
            meetings=[_make_meeting(host["_id"])],
            contacts=contacts,
        )

        await self._join(db, "sid-h", host)
        await self._join(db, "sid-1", owner_saved_viewer)
        await self._join(db, "sid-2", viewer_saved_target_only)
        await self._join(db, "sid-3", nobody_user)

        # Stored peer records must NEVER hold hidden avatars or privacy_settings
        self.assertEqual(sm.meeting_rooms["abc-defg-hij"]["sid-1"]["avatar"], "")
        self.assertEqual(sm.meeting_rooms["abc-defg-hij"]["sid-2"]["avatar"], "")
        self.assertEqual(sm.meeting_rooms["abc-defg-hij"]["sid-3"]["avatar"], "")
        self._assert_no_private_fields(sm.meeting_rooms["abc-defg-hij"])

        emitted = await self._join(db, "sid-v", viewer)
        mp = [e[1] for e in emitted if e[0] == "meeting_participants"][0]
        avatars = {p["user_id"]: p["avatar"] for p in mp["peers"]}
        self.assertEqual(avatars[str(host["_id"])], "https://cdn/host.png")
        self.assertEqual(avatars[str(owner_saved_viewer["_id"])], "https://cdn/savedme.png")
        self.assertEqual(avatars[str(viewer_saved_target_only["_id"])], "")
        self.assertEqual(avatars[str(nobody_user["_id"])], "")
        self._assert_no_private_fields(emitted)

    async def test_meeting_peer_joined_is_viewer_specific_and_self_visible(self):
        saved_contact = _make_user("Friend", "https://cdn/friend.png", "everyone")
        stranger = _make_user("Stranger", "https://cdn/stranger.png", "everyone")
        newcomer = _make_user("Newcomer", "https://cdn/new.png", "contacts")
        contacts = [
            {"owner_id": str(newcomer["_id"]), "registered_user_id": str(saved_contact["_id"])},
        ]
        db = FakeDB(
            users=[saved_contact, stranger, newcomer],
            meetings=[_make_meeting(saved_contact["_id"])],
            contacts=contacts,
        )

        await self._join(db, "sid-friend", saved_contact)
        await self._join(db, "sid-stranger", stranger)
        await self._join(db, "sid-new-tab1", newcomer)
        # Second tab joins -> existing tab1 (self), friend (contact), stranger (non-contact)
        emitted = await self._join(
            db, "sid-new-tab2", newcomer,
            extra_data={"user_avatar": "https://evil.example/spoof.png"},
        )

        # Every meeting_peer_joined must be individually addressed (to=<psid>, room=None)
        pj = {e[2]: e[1]["peer"]["avatar"] for e in emitted if e[0] == "meeting_peer_joined"}
        self.assertEqual(pj["sid-friend"], "https://cdn/new.png")
        self.assertEqual(pj["sid-stranger"], "")
        self.assertEqual(pj["sid-new-tab1"], "https://cdn/new.png")
        for ev, payload, to, room, _ in emitted:
            if ev == "meeting_peer_joined":
                self.assertIsNotNone(to)
                self.assertIsNone(room)

        # Self also sees own avatar inside meeting_participants
        mp = [e[1] for e in emitted if e[0] == "meeting_participants"][0]
        self_peer = [p for p in mp["peers"] if p["sid"] == "sid-new-tab1"][0]
        self.assertEqual(self_peer["avatar"], "https://cdn/new.png")
        # Stored state still holds only public-sanitized empty string
        self.assertEqual(sm.meeting_rooms["abc-defg-hij"]["sid-new-tab2"]["avatar"], "")
        self._assert_no_private_fields(emitted)

    async def test_contact_lookup_failure_fails_closed_for_contacts_keeps_public(self):
        host = _make_user("Host", "https://cdn/host.png", "everyone")
        contacts_peer = _make_user("ContactsOnly", "https://cdn/c.png", "contacts")
        viewer = _make_user("Viewer", "https://cdn/v.png", "everyone")
        db = FakeDB(
            users=[host, contacts_peer, viewer],
            meetings=[_make_meeting(host["_id"])],
            contacts=[{"owner_id": str(contacts_peer["_id"]), "registered_user_id": str(viewer["_id"])}],
            fail_contacts=True,
        )

        await self._join(db, "sid-h", host)
        await self._join(db, "sid-c", contacts_peer)
        emitted = await self._join(db, "sid-v", viewer)

        mp = [e[1] for e in emitted if e[0] == "meeting_participants"][0]
        avatars = {p["user_id"]: p["avatar"] for p in mp["peers"]}
        self.assertEqual(avatars[str(host["_id"])], "https://cdn/host.png")
        self.assertEqual(avatars[str(contacts_peer["_id"])], "")


if __name__ == "__main__":
    unittest.main()
