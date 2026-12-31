"""Connection persistence never touches a real profile or manuscript."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktop.story_settings import StorySettings, local_settings, _protect
from studio.story_provider import Profiles, StoryError


DUMMY = {"endpoint": "https://example.invalid/provider/qa", "model": "fiction-demo",
         "key": "unusable-test-credential", "jsonMode": False}


class Settings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = StorySettings(self.root)

    def profiles(self, **kwargs):
        return Profiles(desktop=True, environ={}, settings=self.store, **kwargs)

    def test_default_never_writes_and_unavailable_is_explicit(self):
        profiles = self.profiles()
        with patch("desktop.story_settings._protect", side_effect=AssertionError):
            self.assertFalse(profiles.replace(DUMMY)["remembered"])
            self.assertFalse(self.profiles().public()["configured"])
            self.assertEqual(list(self.root.iterdir()), [])
        other = Profiles(desktop=True, environ={})
        self.assertNotIn("canRemember", other.public())
        with self.assertRaises(StoryError):
            other.replace(dict(DUMMY, remember=True))
        self.assertEqual(local_settings(self.root) is not None, os.name == "nt")

    def test_process_configuration_and_web_ignore_local_data(self):
        with patch.object(self.store, "load", side_effect=AssertionError):
            for desktop, env in [(False, {}), (True, {"AIREAD_STORY_URL": "http://localhost",
                                                      "AIREAD_STORY_MODEL": "a"})]:
                operator = Profiles(desktop=desktop, environ=env, settings=self.store)
                info = operator.public()
                self.assertNotIn("canRemember", info)
                with self.assertRaises(StoryError) as error:
                    operator.replace(dict(DUMMY, remember=True))
                self.assertEqual(error.exception.status, 403)

    def test_missing_record_and_malformed_edits(self):
        profiles = self.profiles()
        for changes in ({"remember": "true"}, {"remember": 1}, {"clear": True, "endpoint": "a"},
                        {"clear": True, "remember": True}, {"managedReader": True, "key": "test"},
                        {"connectionId": profiles.public()["connectionId"], "remember": True}):
            with self.subTest(changes=changes), self.assertRaises(StoryError):
                profiles.replace(changes)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_protection_failure_does_not_commit_or_emit_detail(self):
        profiles = self.profiles()
        active = profiles.replace(DUMMY)
        with patch("desktop.story_settings._protect", side_effect=OSError(DUMMY["key"])):
            with self.assertRaises(StoryError) as error:
                profiles.replace(dict(DUMMY, model="other", remember=True))
        self.assertNotIn(DUMMY["key"], str(error.exception))
        self.assertEqual(active, profiles.public())
        self.assertEqual(list(self.root.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_opt_in_restart_without_network_and_forget_while_connected(self):
        with patch("studio.story_provider.http.client.HTTPSConnection", side_effect=AssertionError):
            first = self.profiles()
            info = first.replace(DUMMY)
            remembered = first.replace({"remember": True, "connectionId": info["connectionId"]})
            self.assertTrue(remembered["remembered"])
            self.assertEqual(list(self.root.iterdir()), [self.store.path])
            raw = self.store.path.read_bytes()
            for item in [DUMMY["key"], DUMMY["model"], DUMMY["endpoint"], "provider/qa"]:
                self.assertNotIn(item.encode(), raw)
            restarted = self.profiles()
            new = restarted.public()
            self.assertEqual(new["profileId"], info["profileId"])
            self.assertNotEqual(new["connectionId"], remembered["connectionId"])
            for field in (DUMMY["key"], "provider/qa"):
                self.assertNotIn(field, json.dumps(new))
            profile = restarted.require(new["profileId"])
            self.assertEqual(profile.key, DUMMY["key"])
            self.assertFalse(profile.json_mode)
            with self.assertRaises(StoryError):
                restarted.replace({"remember": False, "connectionId": remembered["connectionId"]})
            self.assertEqual(self.store.path.read_bytes(), raw)
            current = restarted.replace({"remember": False, "connectionId": new["connectionId"]})
            self.assertTrue(current["configured"])
            self.assertTrue(current["hasKey"])
            self.assertFalse(self.store.path.exists())
            self.assertFalse(self.profiles().public()["configured"])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_rotation_protects_against_stale_actions_and_failed_writes(self):
        profiles = self.profiles()
        before = profiles.replace(dict(DUMMY, remember=True))
        cid = before["connectionId"]
        previous = self.store.path.read_bytes()
        change = dict(DUMMY, key="fake-replacement", connectionId=cid, remember=True)
        with patch("desktop.story_settings.os.replace", side_effect=PermissionError):
            with self.assertRaises(StoryError):
                profiles.replace(change)
            self.assertEqual(profiles.public(), before)
            self.assertEqual(list(self.root.iterdir()), [self.store.path])
            self.assertEqual(self.store.path.read_bytes(), previous)
        newer = profiles.replace(change)
        self.assertEqual(newer["profileId"], before["profileId"])
        self.assertEqual(self.profiles().require(newer["profileId"]).key, "fake-replacement")
        for request in [{"clear": True}, {"clear": True, "connectionId": cid}, change]:
            with self.assertRaises(StoryError):
                profiles.replace(request)
        with patch.object(Path, "unlink", side_effect=PermissionError):
            with self.assertRaises(StoryError):
                profiles.replace({"clear": True, "connectionId": newer["connectionId"]})
            self.assertEqual(profiles.public(), newer)
        cleared = profiles.replace({"clear": True, "connectionId": newer["connectionId"]})
        self.assertFalse(cleared["configured"])
        self.assertFalse(self.store.path.exists())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_invalid_data_held_for_explicit_clear(self):
        other = _protect(b'{"endpoint":"http://localhost","model":"irrelevant"}')
        for raw in (other, b"bad-data", b"x" * 33000, _protect(self.store.PREFIX + b'{"clear":true}')):
            self.store.path.write_bytes(raw)
            profiles = self.profiles()
            info = profiles.public()
            self.assertFalse(info["configured"])
            self.assertTrue(info["error"])
            self.assertEqual(self.store.path.read_bytes(), raw)
            clean = profiles.replace({"connectionId": info["connectionId"], "clear": True})
            self.assertFalse(clean["error"])
            self.assertFalse(self.store.path.exists())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_remembered_embedded_model_still_requires_verification(self):
        reader = Mock(ready=True, signature="fake")
        reader.public.return_value = {"configured": True, "managedReader": True, "profileId": "fake"}
        first = self.profiles(reader=reader)
        first.replace({"managedReader": True, "remember": True})
        self.assertEqual(self.store.load(), {"managedReader": True})
        reader.ready = False
        again = self.profiles(reader=reader)
        self.assertTrue(again.public()["managedReader"])
        self.assertFalse(again.public()["readerReady"])
        with self.assertRaises(StoryError):
            again.require("fake")
        reader.ready = True
        self.assertIs(again.require("fake"), reader)
        reader.check.assert_not_called()
        reader.session.assert_not_called()
