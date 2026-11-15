"""Authenticated Locust workload for the election platform voting API."""

import itertools
import json
import os
import uuid

from locust import HttpUser, between, events, task


_voter_index = itertools.count()


def _required_setting(name):
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Set {name} to run the voting load test")
    return value


def _required_uuid(name):
    value = _required_setting(name)
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a valid UUID") from exc


def _load_voter_accounts():
    raw_accounts = _required_setting("VOTER_ACCOUNTS")
    try:
        accounts = json.loads(raw_accounts)
    except json.JSONDecodeError as exc:
        raise RuntimeError("VOTER_ACCOUNTS must be a JSON array") from exc

    if not isinstance(accounts, list) or not accounts:
        raise RuntimeError("VOTER_ACCOUNTS must be a non-empty JSON array")

    voter_ids = set()
    for account in accounts:
        required_fields = ("username", "password", "voter_id")
        if not isinstance(account, dict) or any(
            not isinstance(account.get(field), str) or not account[field]
            for field in required_fields
        ):
            raise RuntimeError(
                "Each VOTER_ACCOUNTS entry requires username, password, and voter_id"
            )
        try:
            account["voter_id"] = str(uuid.UUID(account["voter_id"]))
        except ValueError as exc:
            raise RuntimeError("Each voter_id must be a valid UUID") from exc
        if account["voter_id"] in voter_ids:
            raise RuntimeError("VOTER_ACCOUNTS must contain unique voter IDs")
        voter_ids.add(account["voter_id"])

    return accounts


class VoterUser(HttpUser):
    """Submit one durable vote per configured voter account."""

    wait_time = between(0.1, 0.5)

    def on_start(self):
        accounts = _load_voter_accounts()
        self.account = accounts[next(_voter_index) % len(accounts)]
        self.candidate_id = _required_uuid("CANDIDATE_ID")
        self.booth_id = _required_uuid("BOOTH_ID")
        self.election_id = _required_uuid("ELECTION_ID")
        self.idempotency_key = str(uuid.uuid4())
        self.vote_submitted = False
        self.token = None
        self.headers = {"Content-Type": "application/json"}
        self._login()

    def _login(self):
        response = self.client.post(
            "/auth/login",
            data={
                "username": self.account["username"],
                "password": self.account["password"],
            },
            catch_response=True,
            name="POST /auth/login",
        )
        if response.status_code != 200:
            response.failure(
                f"Login failed: {response.status_code} {response.text}"
            )
            return

        token = response.json().get("access_token")
        if not token:
            response.failure("Login response missing access_token")
            return

        self.token = token
        self.headers["Authorization"] = f"Bearer {token}"
        response.success()

    @task(5)
    def cast_vote(self):
        if self.token is None or self.vote_submitted:
            return

        payload = {
            "voter_id": self.account["voter_id"],
            "candidate_id": self.candidate_id,
            "booth_id": self.booth_id,
            "election_id": self.election_id,
            "idempotency_key": self.idempotency_key,
        }

        with self.client.post(
            "/vote/cast",
            json=payload,
            headers=self.headers,
            catch_response=True,
            name="POST /vote/cast",
        ) as response:
            if response.status_code == 200:
                self.vote_submitted = True
                response.success()
            else:
                response.failure(
                    f"Vote submission failed with status {response.status_code}: "
                    f"{response.text}"
                )

    @task(2)
    def health_check(self):
        with self.client.get(
            "/health",
            catch_response=True,
            name="GET /health",
        ) as response:
            if response.status_code == 200:
                response.success()
            else:
                response.failure(
                    f"Health check failed with status {response.status_code}: "
                    f"{response.text}"
                )


@events.test_start.add_listener
def on_test_start(environment, **kwargs):
    print("=" * 60)
    print("Starting Election Platform load test")
    print(f"Target: {environment.host}")
    print(f"User class: {VoterUser.__name__}")
    print("=" * 60)


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs):
    print("\n" + "=" * 60)
    print("Load test complete")
    print("=" * 60)

    stats = environment.runner.stats
    total_requests = stats.total.num_requests
    total_failures = stats.total.num_failures
    print(f"Total requests: {total_requests}")
    print(f"Total failures: {total_failures}")

    if total_requests:
        failure_rate = (total_failures / total_requests) * 100
        print(f"Failure rate: {failure_rate:.2f}%")

    print("=" * 60)
