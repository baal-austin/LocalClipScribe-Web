-- Local V1 only. tenant_segments remains in force.
GRANT SELECT (user_id, document_id, ordinal, speaker_label, text)
ON public.segments TO v1_worker;
-- Rollback: REVOKE SELECT (user_id, document_id, ordinal, speaker_label, text) ON public.segments FROM v1_worker;
