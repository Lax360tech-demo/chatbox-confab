"""Focused isolated security & compatibility tests for Batch 1 / F1.2.

Verifies that Socket.IO user_status events on connect and disconnect are strictly
scoped to authorized related peers, independently honor privacy_settings.online_status
and privacy_settings.last_seen, preserve multi-tab behaviour, and never broadcast
globally under any failure condition.

Uses an in-memory fake database and captured sio.emit calls so MongoDB Atlas
is never contacted and no production data is touched.
"""
import asyncio
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bson import ObjectId

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.sockets import socket_manager


class FakeCursor:
    def __init__(self, docs):
        self._docs = docs

    async def to_list(self, length=None):
        if length is None:
            return copy.deepcopy(self._docs)
        return copy.deepcopy(self._docs[:length])


class FakeCollection:
    def __init__(self, docs=None, *, fail_find=False, fail_find_one=False, fail_update=False):
        self.docs = list(docs or [])
        self.fail_find = fail_find
        self.fail_find_one = fail_find_one
        self.fail_update = fail_update

    def _matches(self, doc, query):
        for key, value in query.items():
            if key == "$or":
                if not any(self._matches(doc, sub) for sub in value):
                    return False
                continue
            if key == "$and":
                if not all(self._matches(doc, sub) for sub in value):
                    return False
                continue
            if isinstance(value, dict):
                if "$exists" in value and ((key in doc) != bool(value["$exists"])):
                    return False
                if "$ne" in value and doc.get(key) == value["$ne"]:
                    return False
                if "$in" in value and doc.get(key) not in value["$in"]:
                    return False
            else:
                doc_val = doc.get(key)
                if isinstance(doc_val, list):
                    if value not in doc_val:
                        return False
                elif doc_val != value:
                    return False
        return True

    def _project(self, doc, projection):
        if not projection:
            return copy.deepcopy(doc)
        has_include = any(v for k, v in projection.items() if k != "_id")
        if has_include:
            out = {}
            if projection.get("_id", 1):
                out["_id"] = doc.get("_id")
            for k, v in projection.items():
                if v and k in doc:
                    out[k] = copy.deepcopy(doc[k])
            return out
        out = copy.deepcopy(doc)
        for k, v in projection.items():
            if not v:
                out.pop(k, None)
        return out

    async def find_one(self, query, projection=None):
        if self.fail_find_one:
            raise RuntimeError("Simulated find_one failure")
        for doc in self.docs:
            if self._matches(doc, query):
                return self._project(doc, projection)
        return None

    def find(self, query, projection=None):
        if self.fail_find:
            raise RuntimeError("Simulated peer lookup failure")
        matched = [
            self._project(doc, projection)
            for doc in self.docs
            if self._matches(doc, query)
        ]
        return FakeCursor(matched)

    async def update_one(self, query, update):
        if self.fail_update:
            raise RuntimeError("Simulated update failure")
        for doc in self.docs:
            if self._matches(doc, query):
                if "$set" in update:
                    doc.update(copy.deepcopy(update["$set"]))
                return

    async def update_many(self, query, update):
        return


class FakeDB:
    def __init__(
        self,
        users=None,
        conversations=None,
        contacts=None,
        messages=None,
        *,
        fail_users_find_one=False,
        fail_users_update=False,
        fail_conv_find=False,
        fail_contacts_find=False,
    ):
        self.users = FakeCollection(
            users,
            fail_find_one=fail_users_find_one,
            fail_update=fail_users_update,
        )
        self.conversations = FakeCollection(conversations, fail_find=fail_conv_find)
        self.contacts = FakeCollection(contacts, fail_find=fail_contacts_find)
        self.messages = FakeCollection(messages)


class TestUserStatusPrivacyF1_2(unittest.TestCase):
    def setUp(self):
        socket_manager.connected_users.clear()
        socket_manager.sid_to_user.clear()
        socket_manager.meeting_rooms.clear()

        self.user_a = str(ObjectId())          # Subject connecting/disconnecting
        self.user_b_conv = str(ObjectId())     # Shares conv with A; neither saved the other
        self.user_c_unrel = str(ObjectId())    # Completely unrelated
        self.user_d_mutual = str(ObjectId())   # Mutual contact (A saved D AND D saved A)
        self.user_e_in = str(ObjectId())       # Incoming-only contact (E saved A; A did NOT save E)
        self.user_f_out_conv = str(ObjectId()) # Outgoing-only contact (A saved F; shares conv)
        self.user_g_out_only = str(ObjectId()) # Outgoing-only contact (A saved G; NO shared conv)

    def tearDown(self):
        socket_manager.connected_users.clear()
        socket_manager.sid_to_user.clear()
        socket_manager.meeting_rooms.clear()

    def _build_db(
        self,
        privacy_settings="DEFAULT",
        *,
        fail_users_find_one=False,
        fail_users_update=False,
        fail_conv_find=False,
        fail_contacts_find=False,
    ):
        user_doc = {
            "_id": ObjectId(self.user_a),
            "full_name": "Alice",
            "password_hash": "$2b$12$neverloaded",
            "online_status": False,
        }
        if privacy_settings == "DEFAULT":
            user_doc["privacy_settings"] = {
                "online_status": "everyone",
                "last_seen": "everyone",
            }
        elif privacy_settings is not None:
            user_doc["privacy_settings"] = privacy_settings
        # When privacy_settings is None, key is omitted to simulate legacy user document.

        conversations = [
            {"_id": ObjectId(), "type": "private", "participants": [self.user_a, self.user_b_conv]},
            {"_id": ObjectId(), "type": "private", "participants": [self.user_a, self.user_f_out_conv]},
        ]
        contacts = [
            # Mutual D
            {"_id": ObjectId(), "owner_id": self.user_a, "registered_user_id": self.user_d_mutual},
            {"_id": ObjectId(), "owner_id": self.user_d_mutual, "registered_user_id": self.user_a},
            # Incoming-only E (E saved A; A did NOT save E)
            {"_id": ObjectId(), "owner_id": self.user_e_in, "registered_user_id": self.user_a},
            # Outgoing-only F (A saved F; shares conv)
            {"_id": ObjectId(), "owner_id": self.user_a, "registered_user_id": self.user_f_out_conv},
            # Outgoing-only G (A saved G; NO shared conv)
            {"_id": ObjectId(), "owner_id": self.user_a, "registered_user_id": self.user_g_out_only},
        ]
        return FakeDB(
            users=[user_doc],
            conversations=conversations,
            contacts=contacts,
            messages=[],
            fail_users_find_one=fail_users_find_one,
            fail_users_update=fail_users_update,
            fail_conv_find=fail_conv_find,
            fail_contacts_find=fail_contacts_find,
        )

    def _connect(self, db, sid="sid-1"):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room, "kwargs": kwargs})

        async def run():
            with patch.object(socket_manager, "decode_token", return_value={"sub": self.user_a, "type": "access"}), \
                 patch.object(socket_manager, "get_database", return_value=db), \
                 patch.object(socket_manager.sio, "enter_room", new=AsyncMock()), \
                 patch.object(socket_manager.sio, "emit", side_effect=fake_emit):
                result = await socket_manager.connect(sid, {}, {"token": "fake"})
            return result

        result = asyncio.run(run())
        return result, [e for e in emitted if e["event"] == "user_status"]

    def _disconnect(self, db, sid="sid-1"):
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": copy.deepcopy(data), "room": room, "kwargs": kwargs})

        async def run():
            with patch.object(socket_manager, "get_database", return_value=db), \
                 patch.object(socket_manager.sio, "leave_room", new=AsyncMock()), \
                 patch.object(socket_manager.sio, "emit", side_effect=fake_emit):
                await socket_manager.disconnect(sid)

        asyncio.run(run())
        return [e for e in emitted if e["event"] == "user_status"]

    def test_everyone_everyone_scoped_to_related_peers_only(self):
        db = self._build_db({"online_status": "everyone", "last_seen": "everyone"})
        _, on_events = self._connect(db, "sid-1")
        off_events = self._disconnect(db, "sid-1")

        expected_rooms = {
            f"user:{self.user_b_conv}",
            f"user:{self.user_d_mutual}",
            f"user:{self.user_e_in}",
            f"user:{self.user_f_out_conv}",
        }
        self.assertEqual({e["room"] for e in on_events}, expected_rooms)
        self.assertEqual({e["room"] for e in off_events}, expected_rooms)

        # Never global, never unrelated C, never self, never outgoing-no-conv G
        for e in on_events + off_events:
            self.assertIsNotNone(e["room"])
            self.assertNotEqual(e["room"], f"user:{self.user_c_unrel}")
            self.assertNotEqual(e["room"], f"user:{self.user_a}")
            self.assertNotEqual(e["room"], f"user:{self.user_g_out_only}")

        for e in on_events:
            self.assertEqual(e["data"], {"user_id": self.user_a, "online": True})
        for e in off_events:
            self.assertEqual(e["data"]["user_id"], self.user_a)
            self.assertFalse(e["data"]["online"])
            self.assertIn("last_seen", e["data"])

    def test_nobody_online_hides_connect_and_disconnect_even_if_last_seen_everyone(self):
        db = self._build_db({"online_status": "nobody", "last_seen": "everyone"})
        _, on_events = self._connect(db, "sid-1")
        off_events = self._disconnect(db, "sid-1")

        self.assertEqual(on_events, [])
        self.assertEqual(off_events, [])

    def test_everyone_online_nobody_last_seen_omits_last_seen(self):
        db = self._build_db({"online_status": "everyone", "last_seen": "nobody"})
        _, on_events = self._connect(db, "sid-1")
        off_events = self._disconnect(db, "sid-1")

        self.assertTrue(len(on_events) > 0)
        self.assertTrue(len(off_events) > 0)
        for e in off_events:
            self.assertEqual(e["data"], {"user_id": self.user_a, "online": False})
            self.assertNotIn("last_seen", e["data"])

    def test_contacts_privacy_both_asymmetric_directions(self):
        db = self._build_db({"online_status": "contacts", "last_seen": "contacts"})
        _, on_events = self._connect(db, "sid-1")
        off_events = self._disconnect(db, "sid-1")

        # Only mutual D and outgoing-with-conv F (saved in A's own contact list)
        expected_rooms = {
            f"user:{self.user_d_mutual}",
            f"user:{self.user_f_out_conv}",
        }
        self.assertEqual({e["room"] for e in on_events}, expected_rooms)
        self.assertEqual({e["room"] for e in off_events}, expected_rooms)

        # Explicitly verify incoming-only E, conv-only B, outgoing-no-conv G, unrelated C excluded
        for excluded in (self.user_e_in, self.user_b_conv, self.user_g_out_only, self.user_c_unrel):
            self.assertNotIn(f"user:{excluded}", {e["room"] for e in on_events})
            self.assertNotIn(f"user:{excluded}", {e["room"] for e in off_events})

        for e in off_events:
            self.assertIn("last_seen", e["data"])

    def test_everyone_online_contacts_last_seen_independent(self):
        db = self._build_db({"online_status": "everyone", "last_seen": "contacts"})
        self._connect(db, "sid-1")
        off_events = self._disconnect(db, "sid-1")
        by_room = {e["room"]: e["data"] for e in off_events}

        # Contacts D & F receive last_seen
        self.assertIn("last_seen", by_room[f"user:{self.user_d_mutual}"])
        self.assertIn("last_seen", by_room[f"user:{self.user_f_out_conv}"])
        # Non-contacts B & incoming-only E receive online: False WITHOUT last_seen
        self.assertNotIn("last_seen", by_room[f"user:{self.user_b_conv}"])
        self.assertNotIn("last_seen", by_room[f"user:{self.user_e_in}"])

    def test_invalid_privacy_values_fail_closed(self):
        db = self._build_db({"online_status": "public_all", "last_seen": "friends"})
        _, on_events = self._connect(db, "sid-1")
        off_events = self._disconnect(db, "sid-1")
        self.assertEqual(on_events, [])
        self.assertEqual(off_events, [])

        # Valid online_status with invalid last_seen omits last_seen
        db2 = self._build_db({"online_status": "everyone", "last_seen": "invalid"})
        self._connect(db2, "sid-2")
        off_events2 = self._disconnect(db2, "sid-2")
        self.assertTrue(len(off_events2) > 0)
        for e in off_events2:
            self.assertNotIn("last_seen", e["data"])

    def test_missing_legacy_privacy_settings_uses_app_default_scoped_to_peers(self):
        db = self._build_db(privacy_settings=None)
        _, on_events = self._connect(db, "sid-1")
        off_events = self._disconnect(db, "sid-1")

        expected_rooms = {
            f"user:{self.user_b_conv}",
            f"user:{self.user_d_mutual}",
            f"user:{self.user_e_in}",
            f"user:{self.user_f_out_conv}",
        }
        self.assertEqual({e["room"] for e in on_events}, expected_rooms)
        self.assertEqual({e["room"] for e in off_events}, expected_rooms)
        for e in off_events:
            self.assertIn("last_seen", e["data"])
            self.assertIsNotNone(e["room"])

    def test_multitab_disconnect_emits_only_on_last_tab(self):
        db = self._build_db({"online_status": "everyone", "last_seen": "everyone"})
        self._connect(db, "sid-tab1")
        self._connect(db, "sid-tab2")

        # Closing first tab must NOT emit offline status
        off_first = self._disconnect(db, "sid-tab1")
        self.assertEqual(off_first, [])
        self.assertIn(self.user_a, socket_manager.connected_users)

        # Closing last tab emits offline status to authorized peers only
        off_last = self._disconnect(db, "sid-tab2")
        self.assertTrue(len(off_last) > 0)
        self.assertTrue(all(e["room"] is not None for e in off_last))
        self.assertNotIn(f"user:{self.user_c_unrel}", {e["room"] for e in off_last})
        self.assertNotIn(self.user_a, socket_manager.connected_users)

    def test_db_and_peer_lookup_failures_never_broadcast_globally(self):
        # 1. Database unavailable (get_database raises)
        emitted = []

        async def fake_emit(event, data, room=None, **kwargs):
            emitted.append({"event": event, "data": data, "room": room})

        async def run_db_down():
            with patch.object(socket_manager, "decode_token", return_value={"sub": self.user_a, "type": "access"}), \
                 patch.object(socket_manager, "get_database", side_effect=RuntimeError("DB down")), \
                 patch.object(socket_manager.sio, "enter_room", new=AsyncMock()), \
                 patch.object(socket_manager.sio, "leave_room", new=AsyncMock()), \
                 patch.object(socket_manager.sio, "emit", side_effect=fake_emit):
                await socket_manager.connect("sid-down", {}, {"token": "fake"})
                await socket_manager.disconnect("sid-down")

        asyncio.run(run_db_down())
        self.assertEqual([e for e in emitted if e["event"] == "user_status"], [])

        # 2. Peer lookup failure (conversations.find raises)
        db_conv_fail = self._build_db(fail_conv_find=True)
        _, on_events = self._connect(db_conv_fail, "sid-fail-conv")
        off_events = self._disconnect(db_conv_fail, "sid-fail-conv")
        self.assertEqual(on_events, [])
        self.assertEqual(off_events, [])

        # 3. Contacts lookup failure (contacts.find raises)
        db_contacts_fail = self._build_db(fail_contacts_find=True)
        _, on_events2 = self._connect(db_contacts_fail, "sid-fail-contacts")
        off_events2 = self._disconnect(db_contacts_fail, "sid-fail-contacts")
        self.assertEqual(on_events2, [])
        self.assertEqual(off_events2, [])

        # 4. User privacy fetch failure (users.find_one raises)
        db_user_fail = self._build_db(fail_users_find_one=True)
        _, on_events3 = self._connect(db_user_fail, "sid-fail-user")
        off_events3 = self._disconnect(db_user_fail, "sid-fail-user")
        self.assertEqual(on_events3, [])
        self.assertEqual(off_events3, [])


if __name__ == "__main__":
    unittest.main()
