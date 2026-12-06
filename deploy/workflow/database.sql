SELECT pg_advisory_lock(42704);
SELECT 'CREATE DATABASE workflow OWNER mattermost'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'workflow')
\gexec
REVOKE CONNECT ON DATABASE workflow FROM PUBLIC;
SELECT pg_advisory_unlock(42704);
