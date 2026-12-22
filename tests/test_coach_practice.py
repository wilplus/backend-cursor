"""
STORY    As a coach, I want my students to record, and to answer each one with
         one tap that sends my own video, so that I never repeat myself and
         they hear themselves get better.
OUTCOME
  O1  The first time, I give my name and pick what I coach, and I get a
      starter list, prompts and my own link.
  O2  A student who joins through my link gets my first prompt, and is let in
      even though I am new here and a whole class joins on one day.
  O3  I see who is waiting. I pick one thing to fix; the student gets that
      video and tries again; I hear before and after and say "better"; the
      student gets the next prompt.
  O4  "Not yet" gives the student the same video again.
  O5  A student never waits for me to record: a new recording takes the
      waiting one's place, and my answer to the old one is refused.
  O6  A fix without a video cannot be sent.
  O7  A video sent in parts becomes the fix's video; a file that is not a
      video says so and the old one stays. A new video that was left half
      done is finished later, and the old one plays until then.
  O8  Nobody else gets in: not a stranger, not another coach. When the
      founder switches a coach off, their page closes and their students get
      the app without a coach.
  O9  No recording is stored before the student agreed to it.
  O10 A student who asked to leave is no longer heard.
PROVES   O1 -> CoachPracticeTest::test_a_new_coach_gets_a_list_prompts_and_a_link
         O2 -> CoachPracticeTest::test_a_whole_class_joins_a_new_coach
         O3 -> CoachPracticeTest::test_one_round_from_first_try_to_better
         O4 -> CoachPracticeTest::test_not_yet_gives_the_same_video_again
         O5 -> CoachPracticeTest::test_a_new_recording_replaces_the_waiting_one
         O6 -> CoachPracticeTest::test_a_fix_without_a_video_is_not_sent
         O7 -> CoachPracticeTest::test_a_video_in_parts_becomes_the_fix_s_video
               CoachPracticeTest::test_a_video_left_half_done_is_finished_later
         O8 -> CoachPracticeTest::test_only_the_coach_and_only_while_switched_on
         O9 -> CoachPracticeTest::test_no_recording_without_agreement
         O10 -> CoachPracticeTest::test_a_student_who_left_is_not_heard
WHY      Founder 2026-12-22: "now we need an mvp that can be sold to the first
         clients"; simple for the coach to use and for the founder to manage.
"""
from __future__ import annotations

import subprocess
import unittest
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from services import coach_practice, membership, practice_media
from services.db import db
from services.processing_authorization import ProcessingAuthorizationError
from tests.chat_fakes import _Store

MARTA = "11111111-1111-4111-8111-111111111111"
ANA = "22222222-2222-4222-8222-222222222222"
STRANGER = "33333333-3333-4333-8333-333333333333"
RIVAL = "44444444-4444-4444-8444-444444444444"
PEOPLE = {MARTA: ("Marta Nowak", "marta@example.com"), ANA: ("Ana Silva", "ana@example.com"),
          STRANGER: ("Sam", "sam@example.com"), RIVAL: ("Rita", "rita@example.com")}


class Store(_Store):
    """The chat tables in memory, on the real clock."""

    def defaults(self, name, row):
        made = super().defaults(name, row)
        moment = datetime.now(timezone.utc).isoformat()
        return {**made, "created_at": moment, "updated_at": moment, **row}


class Files:
    """The storage, as a dict."""

    def __init__(self):
        self.kept: dict[str, bytes] = {}

    def store(self, key, body, _kind):
        self.kept[key] = body
        return "bucket"

    def read(self, _bucket, key):
        return self.kept[key]

    def delete(self, _bucket, keys):
        for key in keys:
            self.kept.pop(key, None)


class Now:
    """The background worker, done at once."""

    def submit(self, work, *args):
        work(*args)


class CoachPracticeTest(unittest.TestCase):
    def setUp(self):
        import app as app_module
        import auth
        from routes import admin

        self.client = app_module.app.test_client()
        self.store, self.files = Store(), Files()
        self.agreed = {MARTA, ANA, STRANGER, RIVAL}
        self.refusal = "PROCESSING_AUTHORIZATION_REQUIRED"
        self.store.tables["coach_users"] = [
            {"id": "c1", "email": "marta@example.com", "is_active": True},
            {"id": "c2", "email": "rita@example.com", "is_active": True}]
        admin._role_cache.clear()
        membership.forget()

        def payload(token):
            name, email = PEOPLE.get(token, ("New", f"{token}@example.com"))
            return {"sub": token, "email": email, "user_metadata": {"full_name": name}}

        def account(user_id):
            return SimpleNamespace(created_at="2026-12-20T10:00:00Z", email=payload(user_id)["email"])

        def agreement(_service, principal, **_kwargs):
            if principal not in self.agreed:
                raise ProcessingAuthorizationError(self.refusal, "Not agreed.", 403)

        service = "services.processing_authorization.ProcessingAuthorizationService."
        for p in (patch.object(auth, "verify_supabase_token", payload),
                  patch.object(db, "client", self.store),
                  patch.object(membership, "_auth_user", account),
                  patch(service + "resolve_acquisition_principal", lambda _s, p, **_k: p),
                  patch(service + "require_current", agreement),
                  patch("services.project_repository.ProjectRepository.owner_for_user",
                        lambda _s, user_id: SimpleNamespace(id=user_id)),
                  patch.object(practice_media, "playable_take", lambda a, _t: (a, "audio/mp4")),
                  patch.object(practice_media, "playable_video",
                               lambda src, dest, _beat: dest.write_bytes(src.read_bytes())),
                  patch.object(practice_media, "store", self.files.store),
                  patch.object(practice_media, "read", self.files.read),
                  patch.object(practice_media, "delete", self.files.delete),
                  patch.object(practice_media, "play_url",
                               lambda _b, key: self.files.kept[key].decode() if key else None),
                  patch.object(coach_practice, "_pool", Now())):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(membership.forget)
        self.addCleanup(admin._role_cache.clear)

    # ── who does what ──

    def call(self, who, method, path, **kwargs):
        response = self.client.open(f"/v2{path}", method=method,
                                    headers={"Authorization": f"Bearer {who}"}, **kwargs)
        return response.status_code, response.get_json()

    def ok(self, who, method, path, **kwargs):
        status, body = self.call(who, method, path, **kwargs)
        self.assertIn(status, (200, 201), body)
        return body

    def open_room(self, who=MARTA, name="Marta"):
        self.ok(who, "POST", "/coach", json={"name": name, "kind": "accent"})
        return self.ok(who, "GET", "/coach")

    def join(self, who=ANA):
        path = self.ok(MARTA, "GET", "/coach")["path"]
        return self.ok(who, "POST", path.replace("/c/", "/chats/join/"), json={})

    def record(self, sound, who=ANA):
        return self.ok(who, "POST", "/practice/takes",
                       data={"audio": (BytesIO(sound.encode()), "take.webm")})

    def film(self, fix_id, *parts):
        video = self.ok(MARTA, "POST", f"/coach/fixes/{fix_id}/video", json={"parts": len(parts)})
        for number, part in enumerate(parts):
            self.ok(MARTA, "PUT", f"/coach/videos/{video['id']}/parts/{number}", data=part)
        self.ok(MARTA, "POST", f"/coach/videos/{video['id']}/done")

    def waiting(self):
        return self.ok(MARTA, "GET", f"/coach/students/{ANA}")["waiting"]

    def answer(self, answer, **body):
        take = self.waiting()["take"]["id"]
        return self.call(MARTA, "POST", f"/coach/takes/{take}/answer", json={"answer": answer, **body})

    def a_class(self):
        """Marta's room, one filmed fix, and Ana in it."""
        self.open_room()
        self.join()
        fix = self.ok(MARTA, "GET", "/coach/fixes")["fixes"][0]
        self.film(fix["id"], b"tongue ", b"out")
        return fix

    # ── the stories ──

    def test_a_new_coach_gets_a_list_prompts_and_a_link(self):
        first = self.ok(MARTA, "GET", "/coach")
        self.assertEqual((first["open"], first["name"]), (False, "Marta"))
        home = self.open_room(name="Coach Marta")
        self.assertEqual((home["name"], home["students"]), ("Coach Marta", []))
        self.assertTrue(home["path"].startswith("/c/"))
        invited = self.ok(ANA, "GET", home["path"].replace("/c/", "/chats/join/"))
        self.assertEqual(invited["invited"], "Coach Marta invited you")
        self.assertTrue(self.ok(MARTA, "GET", "/coach/fixes")["fixes"])
        self.assertTrue(self.ok(MARTA, "GET", "/coach/prompts")["prompts"])

    def test_a_whole_class_joins_a_new_coach(self):
        self.open_room()
        membership.forget()  # another server, which never met Marta
        for n in range(12):
            joined = self.join(f"55555555-5555-4555-8555-{n:012d}")
            self.assertIn("chat", joined)
        self.assertEqual(len(self.ok(MARTA, "GET", "/coach")["students"]), 12)
        first = self.ok(MARTA, "GET", "/coach/prompts")["prompts"][0]["text"]
        now = self.ok("55555555-5555-4555-8555-000000000000", "GET", "/practice")
        self.assertEqual((now["step"], now["prompt"]["text"], now["coach"]["name"]),
                         ("record", first, "Marta"))

    def test_one_round_from_first_try_to_better(self):
        fix = self.a_class()
        self.assertEqual(self.record("fink")["step"], "waiting")
        self.assertTrue(self.ok(MARTA, "GET", "/coach")["students"][0]["waiting"])
        self.assertEqual(self.waiting()["take"]["url"], "fink")
        self.assertEqual(self.answer("fix", fix_id=fix["id"])[0], 200)

        told = self.ok(ANA, "GET", "/practice")
        self.assertEqual((told["step"], told["fix"]["title"], told["fix"]["video_url"]),
                         ("fix", fix["title"], "tongue out"))
        self.record("think")
        heard = self.waiting()
        self.assertEqual((heard["before"]["url"], heard["take"]["url"], heard["fix"]["title"]),
                         ("fink", "think", fix["title"]))
        self.assertEqual(self.answer("better")[0], 200)

        done = self.ok(ANA, "GET", "/practice")
        prompts = self.ok(MARTA, "GET", "/coach/prompts")["prompts"]
        self.assertEqual((done["step"], done["before"]["url"], done["take"]["url"], done["prompt"]),
                         ("better", "fink", "think", prompts[1]))
        past = self.ok(MARTA, "GET", f"/coach/students/{ANA}")["rounds"][0]
        self.assertEqual((past["answer"], past["fix"]["title"]), ("better", fix["title"]))

    def test_not_yet_gives_the_same_video_again(self):
        fix = self.a_class()
        self.record("fink")
        self.answer("fix", fix_id=fix["id"])
        self.record("fink again")
        self.answer("not_yet")
        told = self.ok(ANA, "GET", "/practice")
        self.assertEqual((told["step"], told["fix"]["video_url"]), ("not_yet", "tongue out"))
        self.record("think")
        self.assertEqual(self.waiting()["before"]["url"], "fink")

    def test_a_new_recording_replaces_the_waiting_one(self):
        self.a_class()
        self.record("first")
        old = self.waiting()["take"]["id"]
        self.record("second")
        self.assertEqual(self.waiting()["take"]["url"], "second")
        self.assertNotIn(b"first", self.files.kept.values())
        status, body = self.call(MARTA, "POST", f"/coach/takes/{old}/answer", json={"answer": "good"})
        self.assertEqual((status, body["code"]), (409, "TAKE_CHANGED"))
        self.assertEqual(self.ok(MARTA, "GET", "/coach")["students"][0]["takes"], 1)

    def test_a_fix_without_a_video_is_not_sent(self):
        self.a_class()
        self.record("hello")
        bare = self.ok(MARTA, "POST", "/coach/fixes", json={"title": "Smile"})
        status, body = self.answer("fix", fix_id=bare["id"])
        self.assertEqual((status, body["code"]), (409, "NO_VIDEO"))
        self.assertIsNotNone(self.waiting())

    def test_a_video_in_parts_becomes_the_fix_s_video(self):
        fix = self.a_class()

        def video():
            return self.ok(MARTA, "GET", f"/coach/fixes/{fix['id']}")

        self.assertEqual((video()["video"], video()["video_url"]), ("ready", "tongue out"))
        self.film(fix["id"], b"take two")
        self.assertEqual(video()["video_url"], "take two")
        self.assertEqual(list(self.files.kept.values()), [b"take two"])
        broken = subprocess.CalledProcessError(1, "ffmpeg")
        with patch.object(practice_media, "playable_video", side_effect=broken):
            self.film(fix["id"], b"a holiday photo")
            other = self.ok(MARTA, "POST", "/coach/fixes", json={"title": "Smile"})
            self.film(other["id"], b"a holiday photo")
        self.assertEqual((video()["video"], video()["video_url"]), ("failed", "take two"))
        self.assertEqual([f["video"] for f in self.ok(MARTA, "GET", "/coach/fixes")["fixes"]
                          if f["id"] in (fix["id"], other["id"])], ["ready", "failed"])

    def test_a_video_left_half_done_is_finished_later(self):
        fix = self.a_class()

        class Later:
            """A worker whose jobs wait; a server that stops loses them."""

            def __init__(self):
                self.jobs = []

            def submit(self, work, *args):
                self.jobs.append((work, args))

        path, worker = f"/coach/fixes/{fix['id']}", Later()
        with patch.object(coach_practice, "_pool", worker):
            self.film(fix["id"], b"take two")
            worker.jobs.clear()
            half = self.ok(MARTA, "GET", path)
            self.assertEqual((half["video"], half["video_url"]), ("preparing", "tongue out"))
            self.assertEqual(worker.jobs, [])
            for video in self.store.tables["coach_videos"]:
                video["updated_at"] = "2026-12-01T10:00:00+00:00"
            self.ok(MARTA, "GET", path)
        [(work, args)] = worker.jobs
        work(*args)
        done = self.ok(MARTA, "GET", path)
        self.assertEqual((done["video"], done["video_url"]), ("ready", "take two"))

    def test_only_the_coach_and_only_while_switched_on(self):
        from routes import admin
        fix = self.a_class()
        self.record("private")
        take = self.waiting()["take"]["id"]
        self.assertEqual(self.call(STRANGER, "GET", "/coach")[0], 403)
        self.assertEqual(self.client.get("/v2/coach").status_code, 401)
        self.open_room(RIVAL, "Rita")
        for method, path, body in (("GET", f"/coach/students/{ANA}", None),
                                   ("GET", f"/coach/fixes/{fix['id']}", None),
                                   ("DELETE", f"/coach/fixes/{fix['id']}", None),
                                   ("POST", f"/coach/fixes/{fix['id']}/video", {"parts": 1})):
            self.assertEqual(self.call(RIVAL, method, path, json=body)[0], 404, path)
        self.assertEqual(self.call(RIVAL, "POST", f"/coach/takes/{take}/answer",
                                   json={"answer": "good"})[0], 409)
        self.assertEqual(self.ok(STRANGER, "GET", "/practice"), {"role": None})
        self.assertEqual(self.ok(MARTA, "GET", "/practice"), {"role": "coach"})

        self.store.tables["coach_users"][0]["is_active"] = False
        admin._role_cache.clear()
        self.assertEqual(self.call(MARTA, "GET", "/coach")[0], 403)
        self.assertEqual(self.ok(ANA, "GET", "/practice"), {"role": None})

    def test_no_recording_without_agreement(self):
        self.a_class()
        before = dict(self.files.kept)
        self.agreed.discard(ANA)
        status, body = self.call(ANA, "POST", "/practice/takes",
                                 data={"audio": (BytesIO(b"hello"), "take.webm")})
        self.assertEqual((status, body["code"]), (403, "PROCESSING_AUTHORIZATION_REQUIRED"))
        self.assertEqual(self.files.kept, before)

    def test_a_student_who_left_is_not_heard(self):
        self.a_class()
        self.record("hello")
        self.agreed.discard(ANA)
        self.refusal = "PROCESSING_SERVICE_BLOCKED"
        self.assertIsNone(self.waiting())
