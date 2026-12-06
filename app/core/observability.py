import logging
import os
from contextlib import ExitStack, contextmanager

from langfuse import Langfuse, propagate_attributes
from langfuse.langchain import CallbackHandler
from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

logger = logging.getLogger(__name__)


def mask_payload(*, data):
    return "<redacted>" if data is not None else None


def mask_errors(params):
    return MaskOtelSpansResult(span_patches={
        identifier: OtelSpanPatch(delete_attributes=("langfuse.observation.status_message",))
        for identifier, span in params.spans.items()
        if "langfuse.observation.status_message" in span.attributes
    })


class Observability:
    def __init__(self):
        self.client = None
        self.handler = None
        if os.getenv("LANGFUSE_TRACING_ENABLED", "true").strip().lower() == "false":
            return

        public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        if not (public_key and secret_key):
            if public_key or secret_key:
                logger.warning("Langfuse tracing requires both project keys")
            return

        self.client = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or "https://cloud.langfuse.com",
            environment=os.getenv("LANGFUSE_TRACING_ENVIRONMENT") or "default",
            mask=mask_payload,
            mask_otel_spans=mask_errors,
        )
        self.handler = CallbackHandler(public_key=public_key)

    @contextmanager
    def span(self, name, *, as_type="span"):
        if self.client is None:
            yield None
            return
        with ExitStack() as stack:
            observation = stack.enter_context(self.client.start_as_current_observation(name=name, as_type=as_type))
            try:
                yield observation
            except Exception:
                observation.update(level="ERROR")
                # Close the observation before raising so OpenTelemetry does not record the exception payload.
                stack.close()
                raise

    @contextmanager
    def workflow(self, thread_id, phase):
        if self.handler is None:
            yield {}
            return
        with self.span(f"support-workflow.{phase}", as_type="chain"), propagate_attributes(
            session_id=thread_id, tags=["slurm-diploma", "mattermost"],
        ):
            yield {"callbacks": [self.handler], "run_name": "support-graph"}
