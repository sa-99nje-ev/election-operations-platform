REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_api_role;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_ballot_role;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_selection_role;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_audit_role;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_worker_role;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_dispatcher_role;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_dashboard_role;

GRANT SELECT ON users TO election_api_role;
GRANT INSERT (id, username, role, is_active, constituency_id, hashed_password, password_hash, must_change_password, password_changed_at, token_version, failed_login_count, locked_until) ON users TO election_api_role;
GRANT UPDATE (is_active, constituency_id, hashed_password, password_hash, must_change_password, password_changed_at, token_version, failed_login_count, locked_until) ON users TO election_api_role;
GRANT SELECT, INSERT ON refresh_tokens TO election_api_role;
GRANT UPDATE (invalidated, revoked_at, revoked_reason, last_used_at, replaced_by_id) ON refresh_tokens TO election_api_role;
-- Retained historical rate-window table. API no longer reads/writes it.
GRANT SELECT, INSERT ON election_candidates TO election_api_role;
GRANT UPDATE (status, withdrawn_at) ON election_candidates TO election_api_role;
GRANT SELECT ON election_candidates TO election_ballot_role;
GRANT SELECT, INSERT ON result_snapshots TO election_api_role;
GRANT SELECT, INSERT ON identity_verifications TO election_api_role;
GRANT SELECT, INSERT, UPDATE ON elections, constituencies, polling_booths, voters, candidates
    TO election_api_role;
REVOKE SELECT (polling_booth_id) ON voting_records FROM election_api_role;
GRANT SELECT (id, candidate_id, election_id, booth_id, status, voted_at, timestamp)
    ON voting_records TO election_api_role;
GRANT SELECT ON outbox_events TO election_api_role;
GRANT UPDATE (status, attempts, delivery_generation, available_at, locked_until, last_error, last_dispatch_outcome) ON outbox_events TO election_api_role;
GRANT SELECT (id, status, voted_at) ON voting_records TO election_dispatcher_role;
GRANT SELECT, INSERT, UPDATE ON outbox_events TO election_dispatcher_role;
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON audit_logs, audit_chain_state, audit_checkpoints FROM election_api_role;
REVOKE ALL ON FUNCTION public.eop_audit_append(text,uuid,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.eop_audit_append(text,uuid,uuid,text,text) TO election_api_role;
REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM election_checkpoint_role;
GRANT USAGE ON SCHEMA public TO election_checkpoint_role;
GRANT SELECT ON audit_logs, audit_chain_state, audit_checkpoints, result_snapshots TO election_checkpoint_role;
GRANT INSERT ON audit_checkpoints TO election_checkpoint_role;

GRANT SELECT ON audit_logs, audit_chain_state, audit_checkpoints TO election_audit_role;

GRANT SELECT ON elections, constituencies, polling_booths, voters, candidates
    TO election_ballot_role;
GRANT UPDATE (ballot_lock_marker) ON elections, polling_booths, voters TO election_ballot_role;
GRANT SELECT, INSERT ON voting_records TO election_ballot_role;
GRANT INSERT ON outbox_events TO election_ballot_role;
GRANT SELECT (id, created_at) ON outbox_events TO election_ballot_role;
GRANT INSERT ON ballot_selections TO election_selection_role;
GRANT SELECT (created_at) ON ballot_selections TO election_selection_role;

GRANT SELECT (id, status, attempts, delivery_generation), UPDATE (status, processed_at, locked_until, last_error, last_dispatch_outcome)
    ON outbox_events TO election_worker_role;

REVOKE SELECT (id, national_id, full_name, status, constituency_id)
    ON public.voters FROM election_dashboard_role;
CREATE OR REPLACE VIEW public.dashboard_voter_counts AS
    SELECT status, COUNT(*) AS voter_count FROM public.voters GROUP BY status;
REVOKE ALL PRIVILEGES ON public.dashboard_voter_counts FROM PUBLIC;
GRANT SELECT ON public.dashboard_voter_counts TO election_dashboard_role;
GRANT SELECT (id, name, region) ON constituencies TO election_dashboard_role;
GRANT SELECT (id, full_name, party, constituency_id) ON candidates TO election_dashboard_role;
GRANT SELECT (id, booth_code, constituency_id) ON polling_booths TO election_dashboard_role;
GRANT SELECT (id, name, status) ON elections TO election_dashboard_role;
REVOKE SELECT (polling_booth_id) ON voting_records FROM election_dashboard_role;
GRANT SELECT (id, candidate_id, booth_id, voted_at)
    ON voting_records TO election_dashboard_role;
GRANT SELECT (event_type, created_at) ON audit_logs TO election_dashboard_role;

GRANT USAGE ON SCHEMA public TO election_api_role, election_ballot_role,
    election_selection_role, election_audit_role, election_worker_role, election_dashboard_role, election_dispatcher_role;

REVOKE ALL ON FUNCTION public.approve_demo_activation(uuid,uuid,uuid,text,uuid) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.consume_demo_activation(text,text,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.approve_demo_activation(uuid,uuid,uuid,text,uuid) TO election_api_role;
GRANT EXECUTE ON FUNCTION public.consume_demo_activation(text,text,text,uuid) TO election_api_role;
