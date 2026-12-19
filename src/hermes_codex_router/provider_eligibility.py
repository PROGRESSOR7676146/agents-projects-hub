"""One eligibility query for worker claims and cross-provider fairness."""

from .codex_control_predicates import control_scope_is_clear
from .delivery_hold_predicates import job_blocks_topic_fifo
from .topic_concurrency import execution_conflict

ELIGIBLE_PROVIDER_JOB_SQL = f"""SELECT candidate.* FROM provider_jobs candidate
   JOIN topics candidate_topic ON candidate_topic.topic_id = candidate.topic_id
   WHERE candidate.agent_id = ?
     AND {control_scope_is_clear("candidate_topic.execution_scope", topic_id_expression="candidate_topic.topic_id")}
     AND candidate.attempt_count < candidate.max_attempts
     AND (
       (candidate.status = 'queued'
           AND (candidate.next_attempt_at IS NULL OR candidate.next_attempt_at <= ?))
       OR (candidate.status = 'retry_wait'
           AND candidate.next_attempt_at IS NOT NULL AND candidate.next_attempt_at <= ?)
     )
     AND NOT EXISTS (
       SELECT 1 FROM provider_job_holds held WHERE held.job_id = candidate.job_id
         AND held.decision = 'pending'
     )
     AND (EXISTS (SELECT 1 FROM provider_job_continuations special
                  WHERE special.continuation_job_id = candidate.job_id)
          OR NOT EXISTS (
       SELECT 1 FROM provider_jobs earlier
       WHERE earlier.topic_id = candidate.topic_id
         AND earlier.topic_sequence < candidate.topic_sequence
         AND {job_blocks_topic_fifo("earlier")}
     ))
     AND (EXISTS (SELECT 1 FROM provider_job_continuations special
                  WHERE special.continuation_job_id = candidate.job_id)
          OR NOT EXISTS (
       SELECT 1 FROM provider_jobs earlier
       JOIN topics earlier_topic ON earlier_topic.topic_id=earlier.topic_id
       WHERE (earlier_topic.project_id=candidate_topic.project_id OR
             COALESCE(earlier_topic.execution_scope, 'project:' || earlier_topic.project_id) =
             COALESCE(candidate_topic.execution_scope, 'project:' || candidate_topic.project_id))
         AND (earlier.created_at < candidate.created_at
              OR (earlier.created_at=candidate.created_at
                  AND earlier.job_id<candidate.job_id))
         AND earlier.status IN ('queued','retry_wait')
         AND EXISTS (SELECT 1 FROM provider_job_holds held
                     WHERE held.job_id=earlier.job_id AND held.decision='pending')
     ))
     AND NOT EXISTS (
       SELECT 1 FROM provider_jobs active
       JOIN topics active_topic ON active_topic.topic_id = active.topic_id
       WHERE active.job_id != candidate.job_id
         AND {execution_conflict("active_topic", "candidate_topic", "active")}
         AND (
           active.status = 'executing'
           OR (active.status = 'leased' AND active.lease_expires_at > ?)
           OR (active.status = 'indeterminate' AND NOT EXISTS (
             SELECT 1 FROM provider_job_resolutions resolutions
             WHERE resolutions.job_id = active.job_id
           ) AND NOT EXISTS (
             SELECT 1 FROM provider_turn_terminal_evidence evidence
             WHERE evidence.job_id = active.job_id
           ))
         )
     )
     AND NOT EXISTS (
       SELECT 1 FROM agent_sessions writer
       JOIN topics writer_topic ON writer_topic.topic_id = writer.topic_id
       WHERE writer.status IN ('active', 'satellite')
         AND writer.writer_mode != 'telegram'
         AND (writer_topic.project_id=candidate_topic.project_id OR
             COALESCE(writer_topic.execution_scope, 'project:' || writer_topic.project_id) =
             COALESCE(candidate_topic.execution_scope, 'project:' || candidate_topic.project_id))
     )
     AND NOT EXISTS (
       SELECT 1 FROM turn_dispatches dispatch
       JOIN topics dispatch_topic ON dispatch_topic.topic_id = dispatch.topic_id
       WHERE dispatch.status = 'running'
         AND (dispatch_topic.project_id=candidate_topic.project_id OR
             COALESCE(dispatch_topic.execution_scope, 'project:' || dispatch_topic.project_id) =
             COALESCE(candidate_topic.execution_scope, 'project:' || candidate_topic.project_id))
     )
   ORDER BY candidate.created_at, candidate.topic_id, candidate.topic_sequence
   LIMIT 1"""
