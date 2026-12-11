from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase

from polls.models import Choice, Poll, Vote

User = get_user_model()
PASSWORD = "correct-horse-battery"


def make_user(name):
    return User.objects.create_user(username=name, password=PASSWORD)


def client_for(user=None):
    client = APIClient()
    if user:
        token, _ = Token.objects.get_or_create(user=user)
        client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client


class PollTestCase(APITestCase):
    def setUp(self):
        cache.clear()  # throttle counters live in the cache
        self.alice, self.bob, self.carol = make_user("alice"), make_user("bob"), make_user("carol")
        self.as_alice, self.as_bob, self.as_carol = client_for(self.alice), client_for(self.bob), client_for(self.carol)
        self.anon = client_for()

    def create_poll(self, client=None, question="Tea or coffee?", choices=("Tea", "Coffee", "Neither")):
        response = (client or self.as_alice).post(
            "/api/polls/", {"question": question, "choices": list(choices)}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)
        return response.json()


class AccountTests(PollTestCase):
    def test_register_returns_a_working_token(self):
        r = self.anon.post("/api/register/", {"username": "dev", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 201)
        token = r.json()["token"]
        me = APIClient()
        me.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(me.get("/api/me/").json()["username"], "dev")

    def test_register_rejects_duplicate_username_and_weak_password(self):
        r = self.anon.post("/api/register/", {"username": "alice", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("username", r.json())
        for weak in ("short", "12345678", "password"):
            r = self.anon.post("/api/register/", {"username": "newbie", "password": weak}, format="json")
            self.assertEqual(r.status_code, 400, weak)
            self.assertIn("password", r.json())

    def test_passwords_are_hashed(self):
        self.assertNotEqual(self.alice.password, PASSWORD)
        self.assertTrue(self.alice.check_password(PASSWORD))

    def test_login_logout_flow(self):
        r = self.anon.post("/api/login/", {"username": "alice", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 200)
        token = r.json()["token"]
        authed = APIClient()
        authed.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(authed.post("/api/logout/").status_code, 204)
        self.assertEqual(authed.get("/api/me/").status_code, 401)  # token is gone

    def test_wrong_password_is_400_with_a_clear_message(self):
        r = self.anon.post("/api/login/", {"username": "alice", "password": "nope"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["detail"], "Incorrect username or password.")

    def test_stale_token_does_not_block_login(self):
        stale = APIClient()
        stale.credentials(HTTP_AUTHORIZATION="Token not-a-real-token")
        r = stale.post("/api/login/", {"username": "alice", "password": PASSWORD}, format="json")
        self.assertEqual(r.status_code, 200)

    def test_login_is_rate_limited(self):
        codes = [
            self.anon.post("/api/login/", {"username": "alice", "password": "bad"}, format="json").status_code
            for _ in range(22)
        ]
        self.assertEqual(codes[:20], [400] * 20)
        self.assertEqual(codes[20:], [429, 429])


class CreatePollTests(PollTestCase):
    def test_create_poll(self):
        p = self.create_poll()
        self.assertEqual(p["question"], "Tea or coffee?")
        self.assertEqual(p["created_by"], "alice")
        self.assertEqual([c["text"] for c in p["choices"]], ["Tea", "Coffee", "Neither"])
        self.assertTrue(p["is_open"] and p["is_owner"])
        self.assertEqual((p["total_votes"], p["my_choice"]), (0, None))

    def test_must_be_logged_in(self):
        r = self.anon.post("/api/polls/", {"question": "Q?", "choices": ["a", "b"]}, format="json")
        self.assertEqual(r.status_code, 401)

    def test_validation(self):
        bad_payloads = {
            "one choice": {"question": "Q?", "choices": ["only"]},
            "seven choices": {"question": "Q?", "choices": list("abcdefg")},
            "blank choice": {"question": "Q?", "choices": ["a", "  "]},
            "duplicate choices": {"question": "Q?", "choices": ["Yes", "yes"]},
            "blank question": {"question": "   ", "choices": ["a", "b"]},
            "no question": {"choices": ["a", "b"]},
            "overlong question": {"question": "x" * 201, "choices": ["a", "b"]},
            "overlong choice": {"question": "Q?", "choices": ["a", "x" * 101]},
        }
        for label, payload in bad_payloads.items():
            r = self.as_alice.post("/api/polls/", payload, format="json")
            self.assertEqual(r.status_code, 400, label)
        self.assertEqual(Poll.objects.count(), 0)

    def test_whitespace_is_trimmed(self):
        p = self.create_poll(question="  Spaces?  ", choices=("  a ", "b  "))
        self.assertEqual(p["question"], "Spaces?")
        self.assertEqual([c["text"] for c in p["choices"]], ["a", "b"])


class VotingTests(PollTestCase):
    def setUp(self):
        super().setUp()
        self.poll = self.create_poll()
        self.tea, self.coffee, self.neither = (c["id"] for c in self.poll["choices"])

    def vote(self, client, choice, poll_id=None):
        return client.post(f"/api/polls/{poll_id or self.poll['id']}/vote/", {"choice": choice}, format="json")

    def test_vote_updates_counts_and_my_choice(self):
        r = self.vote(self.as_bob, self.coffee)
        self.assertEqual(r.status_code, 201)
        body = r.json()
        self.assertEqual((body["total_votes"], body["my_choice"]), (1, self.coffee))
        self.assertEqual({c["text"]: c["votes"] for c in body["choices"]}, {"Tea": 0, "Coffee": 1, "Neither": 0})

    def test_cannot_vote_twice(self):
        self.assertEqual(self.vote(self.as_bob, self.tea).status_code, 201)
        r = self.vote(self.as_bob, self.coffee)  # even for a different choice
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["detail"], "You have already voted in this poll.")
        self.assertEqual(Vote.objects.count(), 1)

    def test_database_enforces_one_vote_per_user(self):
        Vote.objects.create(poll_id=self.poll["id"], choice_id=self.tea, user=self.bob)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Vote.objects.create(poll_id=self.poll["id"], choice_id=self.coffee, user=self.bob)

    def test_must_be_logged_in_to_vote(self):
        self.assertEqual(self.vote(self.anon, self.tea).status_code, 401)

    def test_cannot_vote_on_a_closed_poll(self):
        self.as_alice.patch(f"/api/polls/{self.poll['id']}/", {"is_open": False}, format="json")
        r = self.vote(self.as_bob, self.tea)
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "This poll is closed."))

    def test_choice_must_belong_to_the_poll(self):
        other = self.create_poll(question="Cats or dogs?", choices=("Cats", "Dogs"))
        foreign = other["choices"][0]["id"]
        self.assertEqual(self.vote(self.as_bob, foreign).status_code, 400)
        self.assertEqual(self.vote(self.as_bob, 99999).status_code, 400)
        self.assertEqual(Vote.objects.count(), 0)

    def test_bad_choice_values(self):
        for bad in (None, "", "abc", [1]):
            self.assertEqual(self.vote(self.as_bob, bad).status_code, 400, repr(bad))

    def test_unknown_poll_is_404(self):
        self.assertEqual(self.vote(self.as_bob, self.tea, poll_id=99999).status_code, 404)

    def test_voting_in_one_poll_does_not_affect_another(self):
        other = self.create_poll(question="Cats or dogs?", choices=("Cats", "Dogs"))
        self.vote(self.as_bob, self.tea)
        r = self.vote(self.as_bob, other["choices"][0]["id"], poll_id=other["id"])
        self.assertEqual(r.status_code, 201)


class ResultsAndListTests(PollTestCase):
    def setUp(self):
        super().setUp()
        self.poll = self.create_poll()
        self.tea, self.coffee, self.neither = (c["id"] for c in self.poll["choices"])

    def vote(self, client, choice):
        return client.post(f"/api/polls/{self.poll['id']}/vote/", {"choice": choice}, format="json")

    def test_results_percentages_and_leader(self):
        self.vote(self.as_alice, self.coffee)
        self.vote(self.as_bob, self.coffee)
        self.vote(self.as_carol, self.tea)
        r = self.anon.get(f"/api/polls/{self.poll['id']}/results/").json()
        self.assertEqual(r["total_votes"], 3)
        self.assertEqual(r["leading"], [self.coffee])
        self.assertEqual([(c["text"], c["votes"], c["percent"]) for c in r["choices"]],
                         [("Coffee", 2, 66.7), ("Tea", 1, 33.3), ("Neither", 0, 0.0)])

    def test_results_with_no_votes_have_no_leader_and_no_division_error(self):
        r = self.anon.get(f"/api/polls/{self.poll['id']}/results/").json()
        self.assertEqual((r["total_votes"], r["leading"]), (0, []))
        self.assertTrue(all(c["percent"] == 0.0 for c in r["choices"]))

    def test_tie_lists_all_leaders(self):
        self.vote(self.as_alice, self.tea)
        self.vote(self.as_bob, self.coffee)
        r = self.anon.get(f"/api/polls/{self.poll['id']}/results/").json()
        self.assertEqual(set(r["leading"]), {self.tea, self.coffee})

    def test_list_is_public_and_shows_my_choice_only_to_me(self):
        self.vote(self.as_bob, self.tea)
        as_bob = self.as_bob.get("/api/polls/").json()["results"][0]
        as_carol = self.as_carol.get("/api/polls/").json()["results"][0]
        as_anon = self.anon.get("/api/polls/").json()["results"][0]
        self.assertEqual((as_bob["my_choice"], as_carol["my_choice"], as_anon["my_choice"]), (self.tea, None, None))
        self.assertEqual((as_bob["is_owner"], as_anon["is_owner"]), (False, False))
        self.assertEqual(self.as_alice.get("/api/polls/").json()["results"][0]["is_owner"], True)

    def test_list_is_newest_first_paginated_and_searchable(self):
        for i in range(11):
            self.create_poll(question=f"Question {i}", choices=("a", "b"))
        page1 = self.anon.get("/api/polls/").json()
        self.assertEqual((page1["count"], len(page1["results"])), (12, 10))
        self.assertEqual(page1["results"][0]["question"], "Question 10")
        self.assertIsNotNone(page1["next"])
        self.assertEqual(len(self.anon.get(page1["next"].replace("http://testserver", "")).json()["results"]), 2)
        found = self.anon.get("/api/polls/", {"search": "tea or"}).json()
        self.assertEqual([p["question"] for p in found["results"]], ["Tea or coffee?"])

    def test_mine_filter(self):
        self.create_poll(client=self.as_bob, question="Bob's poll", choices=("x", "y"))
        mine = self.as_bob.get("/api/polls/", {"mine": "1"}).json()
        self.assertEqual([p["question"] for p in mine["results"]], ["Bob's poll"])
        self.assertEqual(self.anon.get("/api/polls/", {"mine": "1"}).status_code, 401)

    def test_list_query_count_does_not_grow_with_the_number_of_polls(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def count_queries():
            with CaptureQueriesContext(connection) as ctx:
                self.as_bob.get("/api/polls/")
            return len(ctx)

        few = count_queries()
        for i in range(8):
            self.create_poll(question=f"Q{i}", choices=("a", "b", "c"))
        self.assertEqual(count_queries(), few)  # no per-poll queries (no N+1)


class OwnerRulesTests(PollTestCase):
    def setUp(self):
        super().setUp()
        self.poll = self.create_poll()
        self.url = f"/api/polls/{self.poll['id']}/"

    def test_owner_can_close_and_reopen(self):
        r = self.as_alice.patch(self.url, {"is_open": False}, format="json")
        self.assertEqual((r.status_code, r.json()["is_open"]), (200, False))
        self.assertTrue(self.as_alice.patch(self.url, {"is_open": True}, format="json").json()["is_open"])

    def test_others_cannot_close_or_delete(self):
        self.assertEqual(self.as_bob.patch(self.url, {"is_open": False}, format="json").status_code, 403)
        self.assertEqual(self.as_bob.delete(self.url).status_code, 403)
        self.assertEqual(self.anon.delete(self.url).status_code, 401)
        self.assertTrue(Poll.objects.get(pk=self.poll["id"]).is_open)

    def test_patch_cannot_change_the_question(self):
        self.as_alice.patch(self.url, {"question": "Hijacked", "is_open": False}, format="json")
        self.assertEqual(Poll.objects.get(pk=self.poll["id"]).question, "Tea or coffee?")

    def test_owner_can_delete_and_votes_go_with_it(self):
        choice = self.poll["choices"][0]["id"]
        self.as_bob.post(f"{self.url}vote/", {"choice": choice}, format="json")
        self.assertEqual(self.as_alice.delete(self.url).status_code, 204)
        self.assertEqual((Poll.objects.count(), Choice.objects.count(), Vote.objects.count()), (0, 0, 0))

    def test_put_is_not_allowed(self):
        r = self.as_alice.put(self.url, {"question": "x", "choices": ["a", "b"]}, format="json")
        self.assertEqual(r.status_code, 405)


class PageTests(TestCase):
    def test_home_page_is_served(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "PollBox")
