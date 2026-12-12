SELECT 'null_election' AS invariant, count(*) AS violations FROM voting_records WHERE election_id IS NULL
UNION ALL
SELECT 'null_booth' AS invariant, count(*) AS violations FROM voting_records WHERE booth_id IS NULL
UNION ALL
SELECT 'booth_mismatch' AS invariant, count(*) AS violations FROM voting_records WHERE polling_booth_id IS DISTINCT FROM booth_id
UNION ALL
SELECT 'bad_vote_status' AS invariant, count(*) AS violations FROM voting_records WHERE status IS NULL OR status <> 'COMMITTED'
UNION ALL
SELECT 'bad_voter_status' AS invariant, count(*) AS violations FROM voters WHERE status IS NULL OR status NOT IN ('active','inactive','suspended','pending_activation')
UNION ALL
SELECT 'bad_booth_status' AS invariant, count(*) AS violations FROM polling_booths WHERE status IS NULL OR status NOT IN ('OPEN','CLOSED')
UNION ALL
SELECT 'bad_booth_capacity' AS invariant, count(*) AS violations FROM polling_booths WHERE capacity IS NULL OR capacity NOT BETWEEN 1 AND 10000
UNION ALL
SELECT 'bad_election_status' AS invariant, count(*) AS violations FROM elections WHERE status IS NULL OR status NOT IN ('DRAFT','SCHEDULED','OPEN','CLOSED','CERTIFIED')
UNION ALL
SELECT 'bad_role' AS invariant, count(*) AS violations FROM users WHERE role IS NULL OR upper(role) NOT IN ('ADMIN','ELECTION_OFFICER','POLLING_OFFICER','CANDIDATE','VOTER');
