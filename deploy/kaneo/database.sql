\getenv password KANEO_DB_PASSWORD
SELECT pg_advisory_lock(42703);
SELECT format('CREATE ROLE kaneo LOGIN PASSWORD %L', :'password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'kaneo')
\gexec
ALTER ROLE kaneo PASSWORD :'password';
SELECT 'CREATE DATABASE kaneo OWNER kaneo'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'kaneo')
\gexec
REVOKE CONNECT ON DATABASE kaneo FROM PUBLIC;
SELECT pg_advisory_unlock(42703);
