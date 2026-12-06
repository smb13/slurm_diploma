\getenv password LANGFUSE_DB_PASSWORD
SELECT pg_advisory_lock(42706);
SELECT format('CREATE ROLE langfuse LOGIN PASSWORD %L', :'password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'langfuse')
\gexec
ALTER ROLE langfuse PASSWORD :'password';
SELECT 'CREATE DATABASE langfuse OWNER langfuse'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'langfuse')
\gexec
REVOKE CONNECT ON DATABASE langfuse FROM PUBLIC;
SELECT pg_advisory_unlock(42706);
