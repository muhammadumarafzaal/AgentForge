"""Load test against a running installation. See docs/TESTING_GUIDE.md.

It creates its own organizations and uses only the mock provider, so no model is called and the
results say nothing about the speed of a real one. Run it against a test installation: the
organizations stay there.
"""

import itertools
import os
import sys
import time

import requests
from locust import HttpUser, between, events, task

ORGANIZATIONS = int(os.environ.get("LOADTEST_ORGANIZATIONS", "4"))
# One address can register 20 accounts per hour.
MAX_ORGANIZATIONS = 10
WEB = {"X-AgentForge-Client": "web"}
tenants: list[dict] = []
turns = itertools.count()


def _tenant(api: str, number: int) -> dict:
    session = requests.Session()
    session.headers.update(WEB)

    def call(path: str, data: dict | None = None) -> dict:
        response = session.request("POST" if data else "GET", f"{api}{path}", json=data)
        if not response.ok:
            raise RuntimeError(f"Setup failed: {path} {response.status_code} {response.text}")
        return response.json()

    account = call(
        "/auth/register",
        {
            "name": f"Load test {number}",
            "email": f"load-{number}-{time.time_ns()}@example.com",
            "password": f"load-{os.urandom(12).hex()}",
        },
    )
    session.headers["X-Organization-Id"] = account["memberships"][0]["organization_id"]
    project = call("/projects", {"name": "Load", "workspace_id": call("/workspaces")[0]["id"]})
    provider = call("/providers", {"name": "Mock", "kind": "mock"})
    model = {"primary": {"provider_id": provider["id"], "model": "mock-1"}}
    agent = call(
        "/agents",
        {
            "project_id": project["id"],
            "name": "Load agent",
            "config": {"system_prompt": "Answer.", "model": model},
        },
    )
    slug = f"load-{number}-{time.time_ns()}"
    rate = {"requests_per_minute": 6000}
    call("/deployments", {"agent_id": agent["id"], "name": "Load", "slug": slug} | rate)
    key = call("/api-keys", {"name": "Load"} | rate)["key"]
    return {
        "cookies": session.cookies.get_dict(),
        "headers": dict(WEB) | {"X-Organization-Id": session.headers["X-Organization-Id"]},
        "agent": agent["id"],
        "slug": slug,
        "key": key,
    }


@events.test_start.add_listener
def _prepare(environment, **_kwargs) -> None:
    api = f"{environment.host}/api/v1"
    count = min(ORGANIZATIONS, MAX_ORGANIZATIONS)
    try:
        tenants.extend([_tenant(api, number) for number in range(count)])
    except Exception as error:
        # Locust would log this and go on without anyone to act as.
        sys.exit(str(error))


class Person(HttpUser):
    """Looks around in the application."""

    weight = 3
    wait_time = between(1, 3)

    def on_start(self) -> None:
        self.tenant = tenants[next(turns) % len(tenants)]
        self.client.headers.update(self.tenant["headers"])
        self.client.cookies.update(self.tenant["cookies"])

    @task(3)
    def overview(self) -> None:
        self.client.get("/api/v1/overview")

    @task(3)
    def runs(self) -> None:
        self.client.get("/api/v1/agent-runs?limit=20")

    @task(2)
    def agent(self) -> None:
        self.client.get(f"/api/v1/agents/{self.tenant['agent']}", name="/api/v1/agents/{id}")

    @task(1)
    def usage(self) -> None:
        self.client.get("/api/v1/usage")


class Program(HttpUser):
    """Calls a deployment and waits for the answer, which includes the time in the queue."""

    weight = 1
    wait_time = between(1, 3)

    def on_start(self) -> None:
        self.tenant = tenants[next(turns) % len(tenants)]
        self.client.headers["Authorization"] = f"Bearer {self.tenant['key']}"

    @task
    def invoke(self) -> None:
        with self.client.post(
            f"/api/v1/deployments/{self.tenant['slug']}/invoke",
            json={"input": "Where is my order?"},
            name="/api/v1/deployments/{slug}/invoke",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"{response.status_code} {response.text[:200]}")
            elif response.json()["status"] != "succeeded":
                response.failure(f"The run ended as {response.json()['status']}")
