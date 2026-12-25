"""Helpers that answer questions to the built-in assistants in the test process."""

from uuid import UUID, uuid4

from agentforge.assistants.executor import AssistantExecutor
from agentforge.assistants.toolkit import TOOLS, Found, Turn, call_tool
from tests.evaluation_support import real_model
from tests.support import calls


async def enable(account) -> dict:
    """Choose a model that is not the mock. Tests replace its client, so nothing is ever called."""
    ref = await real_model(account)
    response = await account.client.put("/assistant/model", json=ref)
    assert response.status_code == 200, response.text
    return ref


def use(name: str, /, **arguments):
    return calls(name, arguments)


async def ask(account, text="Hello", **fields) -> dict:
    response = await account.client.post("/assistant/messages", json={"input": text} | fields)
    assert response.status_code == 202, response.text
    return response.json()


async def execute(account, run: dict, provider) -> dict:
    await AssistantExecutor(account.org_id, account.user_id, UUID(run["id"]), provider).execute()
    response = await account.client.get(f"/assistant/runs/{run['id']}")
    assert response.status_code == 200, response.text
    return response.json()


async def answer(account, provider, text="Hello", **fields) -> dict:
    return await execute(account, await ask(account, text, **fields), provider)


async def read_with(account, name: str, /, **arguments) -> Found:
    """Call one tool that stores nothing."""
    turn = Turn(account.org_id, account.user_id, uuid4(), uuid4())
    return await call_tool(TOOLS[name], turn, arguments)


async def proposal(account, turn: dict, index: int = 0) -> dict:
    response = await account.client.get(f"/assistant/proposals/{turn['proposal_ids'][index]}")
    assert response.status_code == 200, response.text
    return response.json()


async def confirm(account, proposed: dict, **body):
    return await account.client.post(
        f"/assistant/proposals/{proposed['id']}/confirm",
        json={"digest": proposed["digest"]} | body,
    )
