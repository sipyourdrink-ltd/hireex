# Database roles

The baseline migration (`baseline_0001`) sets up three kinds of database access.

| Role | Used by | Privileges |
|---|---|---|
| Database owner (the role that runs `alembic upgrade head`) | Migrations and maintenance | Owns every object in the schema. |
| `app_user_login` | The API and the discovery worker at runtime | Read and write on every application table and sequence, granted through default privileges, so tables added by later migrations are covered too. |
| `app_admin` | Reserved | No table privileges. |

## Maintenance

Run maintenance tasks (migrations, backfills, manual SQL, backups) as the database owner role. `app_admin` has no table privileges by design, so a connection as `app_admin` cannot read or change application data.

## Row-level security

Row-level security is enabled and forced on the per-user tables. `app_user_login` currently keeps its `BYPASSRLS` attribute, as before the baseline: the per-user policies are in place, and the API narrows queries by user in code. Making the policies bind the API role directly is planned as a separate change with a Postgres test sweep of every route.
