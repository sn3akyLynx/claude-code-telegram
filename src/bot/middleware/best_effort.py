"""Side effects whose failure must not change a middleware's decision."""

from typing import Awaitable

import structlog

logger = structlog.get_logger()


async def best_effort(operation: Awaitable[object], name: str) -> None:
    """Await an audit record or notice, logging a failure instead of raising.

    Only the error type is logged, as the message can hold content or a token.
    """
    try:
        await operation
    except Exception as e:
        logger.error(
            "Non-essential middleware step failed",
            step=name,
            error_type=type(e).__name__,
        )
