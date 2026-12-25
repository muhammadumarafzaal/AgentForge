from typing import Any

from agentforge.gateway.types import ProviderError
from agentforge.knowledge.retrieval import Identity, NoKnowledgeBase, Passage, retrieve
from agentforge.knowledge.tools import MAX_CHARACTERS, format_passages
from agentforge.workflows.definition import NodeType, RetrieverNode
from agentforge.workflows.expressions import Scope, render
from agentforge.workflows.nodes.base import NodeContext, NodeFailed, NodeHandler, NodeResult

_MAX_QUERY = 2000


def _result(passage: Passage) -> dict[str, Any]:
    return {
        "number": passage.number,
        "document": passage.document_name,
        "document_id": str(passage.document_id),
        "page": passage.page,
        "section": passage.section,
        "content": passage.content,
        "score": passage.score,
    }


class RetrieverHandler(NodeHandler[RetrieverNode]):
    """Searches a knowledge base for the person the run acts for."""

    type = NodeType.RETRIEVER

    def resolve(self, node: RetrieverNode, scope: Scope) -> dict[str, Any]:
        return {"query": render(node.config.query, scope)}

    async def run(
        self, ctx: NodeContext, node: RetrieverNode, inputs: dict[str, Any]
    ) -> NodeResult:
        query = inputs["query"].strip()
        if not query:
            raise NodeFailed("empty_query", "There is nothing to search for.")
        if len(query) > _MAX_QUERY:
            raise NodeFailed("query_too_long", f"The question exceeds {_MAX_QUERY} characters.")
        try:
            passages = await retrieve(
                Identity(ctx.run.org_id, ctx.run.project_id, ctx.run.user_id),
                [node.config.knowledge_base_id],
                query,
                node.config.retrieval,
                node_execution_id=ctx.execution_id,
                max_characters=MAX_CHARACTERS,
            )
        except NoKnowledgeBase:
            raise NodeFailed(
                "unknown_knowledge_base", "The knowledge base of this step no longer exists."
            ) from None
        except ProviderError as error:
            raise NodeFailed(
                error.kind, error.message, retryable=error.retryable, retry_after=error.retry_after
            ) from None
        text = format_passages(passages) if passages else "No matching passages were found."
        return NodeResult({"text": text, "results": [_result(passage) for passage in passages]})
