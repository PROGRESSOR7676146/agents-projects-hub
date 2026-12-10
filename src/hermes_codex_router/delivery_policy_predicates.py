"""Dependency-neutral SQL for the standing topic delivery policy (ADR 0126).

Aliases are trusted internal constants, never user input. This predicate reads a
local setting only; it grants no native, writer, stop or capacity authority.
"""


def standing_final_release(outbox: str) -> str:
    """An unknown saved provider result in a topic whose owner enabled continuation.

    Only a new-style provider result qualifies: legacy rows, execution notices and
    progress deliveries keep their own conservative handling. Leased rows never match.
    The destination must also be one the gap notice can address (a reply target and a
    real numeric topic), so a release is never silent.
    """
    return f"""({outbox}.status='unknown' AND {outbox}.purpose='provider_result'
        AND {outbox}.lease_owner IS NULL AND {outbox}.lease_token IS NULL
        AND {outbox}.lease_expires_at IS NULL
        AND EXISTS (
          SELECT 1 FROM provider_jobs policy_job
          JOIN topics policy_topic ON policy_topic.topic_id=policy_job.topic_id
          JOIN topic_delivery_policies policy ON policy.topic_id=policy_topic.topic_id
          WHERE policy_job.job_id={outbox}.job_id AND policy.enabled=1
            AND policy_job.status='result_ready' AND policy_job.message_id>0
            AND policy_job.agent_id={outbox}.sender_agent_id
            AND policy_job.chat_id={outbox}.chat_id
            AND policy_topic.chat_id={outbox}.chat_id
            AND policy_topic.thread_id={outbox}.thread_id
            AND policy_topic.thread_id>0 AND {outbox}.chat_id!=0
            AND EXISTS (SELECT 1 FROM provider_job_results policy_result
                        WHERE policy_result.job_id=policy_job.job_id)
        ))"""
