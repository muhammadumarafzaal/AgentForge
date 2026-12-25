"""Helpers for experiments that run in the test process."""

import json
from uuid import UUID, uuid4

from agentforge.evaluation.runner import ExperimentExecutor
from agentforge.evaluation.scoring import Providers
from agentforge.gateway.embeddings import build_embedder
from tests.conftest import create_agent, create_project, create_provider, owner_connection
from tests.support import ScriptedProvider, says


class AnsweringProvider(ScriptedProvider):
    """Looks the turn up by the last message, because examples run in any order.

    A list of turns is played back one at a time. Requests of a judge, which have an output schema,
    get the turns under "judge".
    """

    def __init__(self, turns: dict[str, list]) -> None:
        self.answers = dict(turns)
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        key = "judge" if request.output_schema else request.messages[-1].content
        turns = self.answers.get(key, self.answers.get("*"))
        turn = turns.pop(0) if len(turns) > 1 else turns[0]
        for step in turn if isinstance(turn, list) else [turn]:
            if isinstance(step, Exception):
                raise step
            yield step


def rates(score, rationale: str = "Because."):
    return says(json.dumps({"rationale": rationale, "score": score}))


async def the_project(account) -> str:
    projects = (await account.client.get("/projects")).json()["items"]
    return (projects[0] if projects else await create_project(account))["id"]


async def real_model(account, **prices) -> dict:
    """A provider that is not the mock. Tests replace its client, so nothing is ever called."""
    provider = await create_provider(account, "openai", name="Real", api_key="sk-test-key-123")
    if prices:
        response = await account.client.post(
            "/models", json={"provider_id": provider["id"], "model": "real-1"} | prices
        )
        assert response.status_code == 201, response.text
    return {"provider_id": provider["id"], "model": "real-1"}


async def create_dataset(account, examples: list, name="Questions") -> dict:
    """Returns the version that has the examples. A string is an example with only an input."""
    created = await account.client.post(
        "/datasets", json={"project_id": await the_project(account), "name": name}
    )
    assert created.status_code == 201, created.text
    return await save_examples(account, created.json()["latest_version"], examples)


async def save_examples(account, version: dict, examples: list) -> dict:
    body = {
        "base_version": version["number"],
        "examples": [{"input": e} if isinstance(e, str) else e for e in examples],
    }
    response = await account.client.post(f"/datasets/{version['dataset_id']}/versions", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def create_evaluator(account, type: str, name: str = "", **config) -> dict:
    """Returns the latest version, whose id is what an experiment needs."""
    response = await account.client.post(
        "/evaluators",
        json={
            "project_id": await the_project(account),
            "name": name or f"{type} {uuid4().hex[:6]}",
            "config": {"type": type} | config,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["latest_version"]


async def begin(account, dataset: dict, agents: list[dict], evaluators=(), **fields) -> dict:
    """`agents` are agents as the API returns them, or ids of versions."""
    body = {
        "name": "Baseline",
        "dataset_version_id": dataset["id"],
        "agent_version_ids": [a if isinstance(a, str) else a["latest_version_id"] for a in agents],
        "evaluator_version_ids": [e["id"] for e in evaluators],
    }
    response = await account.client.post("/experiments", json=body | fields)
    assert response.status_code == 202, response.text
    return response.json()


async def advance(account, experiment: dict, provider=None, embedder=build_embedder, **options):
    """Do the work of one job."""
    providers = Providers(**({"model": provider} if provider else {}), embedder=embedder)
    await ExperimentExecutor(account.org_id, UUID(experiment["id"]), providers, **options).execute()
    return await read(account, experiment)


async def read(account, experiment: dict) -> dict:
    response = await account.client.get(f"/experiments/{experiment['id']}")
    assert response.status_code == 200, response.text
    return response.json()


async def rows(account, experiment: dict, **params) -> list[dict]:
    """The result matrix."""
    response = await account.client.get(f"/experiments/{experiment['id']}/results", params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


async def values(account, experiment: dict, evaluator: dict, variant: int = 0) -> list[dict]:
    """For every example, the scores of one evaluator by the name of the metric."""
    prefix = f"{evaluator['id']}:"
    return [
        {
            score["metric"].removeprefix(prefix): score
            for score in row["results"][variant]["scores"]
            if score["metric"].startswith(prefix)
        }
        for row in await rows(account, experiment)
    ]


def average(experiment: dict, key: str, variant: int = 0) -> dict:
    """The average whose key ends with the given text, such as "run:latency"."""
    variant_id = experiment["variants"][variant]["id"]
    [found] = [
        a
        for a in experiment["averages"]
        if a["variant_id"] == variant_id and a["metric"].endswith(key)
    ]
    return found


async def simple_agent(account, name="Helper", **config) -> dict:
    return (await create_agent(account, name, **config))[0]


async def sql(statement: str, *arguments):
    connection = await owner_connection()
    try:
        return await connection.fetch(statement, *arguments)
    finally:
        await connection.close()
