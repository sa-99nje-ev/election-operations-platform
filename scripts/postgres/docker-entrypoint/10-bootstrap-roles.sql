\set QUIET 1
\getenv api_user ELECTION_API_DB_USER
\getenv api_password ELECTION_API_DB_PASSWORD
\getenv ballot_user ELECTION_BALLOT_DB_USER
\getenv ballot_password ELECTION_BALLOT_DB_PASSWORD
\getenv worker_user ELECTION_WORKER_DB_USER
\getenv worker_password ELECTION_WORKER_DB_PASSWORD
\getenv migrator_user ELECTION_MIGRATOR_DB_USER
\getenv migrator_password ELECTION_MIGRATOR_DB_PASSWORD
\getenv dashboard_user ELECTION_DASHBOARD_DB_USER
\getenv dashboard_password ELECTION_DASHBOARD_DB_PASSWORD
\getenv dispatcher_user ELECTION_DISPATCHER_DB_USER
\getenv dispatcher_password ELECTION_DISPATCHER_DB_PASSWORD

SELECT format(
    'CREATE ROLE election_api_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_api_role')
\gexec
ALTER ROLE election_api_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT format(
    'CREATE ROLE election_ballot_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_ballot_role')
\gexec
ALTER ROLE election_ballot_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT format(
    'CREATE ROLE election_selection_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_selection_role')
\gexec
ALTER ROLE election_selection_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT format(
    'CREATE ROLE election_audit_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_audit_role')
\gexec
ALTER ROLE election_audit_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT format(
    'CREATE ROLE election_worker_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_worker_role')
\gexec
ALTER ROLE election_worker_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT format(
    'CREATE ROLE election_dashboard_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_dashboard_role')
\gexec
ALTER ROLE election_dashboard_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'api_user', :'api_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'api_user')
\gexec
ALTER ROLE :"api_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'api_password';

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'ballot_user', :'ballot_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'ballot_user')
\gexec
ALTER ROLE :"ballot_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'ballot_password';

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'worker_user', :'worker_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'worker_user')
\gexec
ALTER ROLE :"worker_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'worker_password';

SELECT format('CREATE ROLE %I LOGIN NOINHERIT PASSWORD %L', :'migrator_user', :'migrator_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'migrator_user')
\gexec
ALTER ROLE :"migrator_user" LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'migrator_password';

SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'dashboard_user', :'dashboard_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'dashboard_user')
\gexec
ALTER ROLE :"dashboard_user" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'dashboard_password';

GRANT election_api_role TO :"api_user";
GRANT election_ballot_role TO :"ballot_user";
GRANT election_selection_role TO election_ballot_role;
GRANT election_audit_role TO election_api_role;
GRANT election_worker_role TO :"worker_user";
GRANT election_dashboard_role TO :"dashboard_user";

SELECT format('REVOKE CONNECT ON DATABASE %I FROM PUBLIC', current_database())
\gexec
SELECT format(
    'GRANT CONNECT ON DATABASE %I TO %I, %I, %I, %I, %I',
    current_database(),
    :'api_user',
    :'ballot_user',
    :'worker_user',
    :'migrator_user',
    :'dashboard_user'
)
\gexec

REVOKE ALL ON SCHEMA public FROM PUBLIC;
SELECT format('ALTER SCHEMA public OWNER TO %I', :'migrator_user')
\gexec
GRANT USAGE ON SCHEMA public TO election_api_role, election_ballot_role, election_selection_role,
    election_audit_role, election_worker_role, election_dashboard_role;
SELECT format('CREATE ROLE election_dispatcher_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_dispatcher_role')
\gexec
SELECT format('CREATE ROLE %I LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', :'dispatcher_user', :'dispatcher_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'dispatcher_user')
\gexec
GRANT election_dispatcher_role TO :"dispatcher_user";
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'dispatcher_user')
\gexec
GRANT USAGE ON SCHEMA public TO election_dispatcher_role;

\set QUIET 0

SELECT 'CREATE ROLE election_checkpoint_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'election_checkpoint_role')
\gexec
ALTER ROLE election_checkpoint_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
