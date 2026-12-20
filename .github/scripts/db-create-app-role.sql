-- DEV AND CI ONLY. Never run against Railway (the human creates the role there, see the runbook).
-- Creates the restricted APP role. Run once as the OWNER (or an admin) role.
-- Local compose mounts this into docker-entrypoint-initdb.d. DEV ONLY password below;
-- on Railway the human sets the password themselves (see docs/runbooks/audit-database-roles.md).
CREATE ROLE inventory_app LOGIN PASSWORD 'inventory_app' NOSUPERUSER NOCREATEDB NOCREATEROLE;
