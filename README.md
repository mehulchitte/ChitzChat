# ChitChat — Render + PostgreSQL

This version stores account and chat data in PostgreSQL on Render. It does **not** silently use SQLite on Render.

## Render deployment

1. Push the repository to GitHub.
2. In Render, create/sync the Blueprint from `render.yaml`.
3. The Blueprint creates `chitchat-db` and connects its `connectionString` to `DATABASE_URL` automatically.
4. Deploy the web service.
5. Open `/health`. It should report `status: ok`, `database: connected`, and `database_type: postgresql`.

### Important

The included Blueprint uses the `basic-256mb` Postgres plan so the database is not the temporary free database. If you choose a free Render Postgres instance manually, Render currently expires free Postgres databases after 30 days; upgrade to a paid plan for long-term storage.

Do not put real `DATABASE_URL` or passwords in GitHub. Render environment variables/secrets should hold them.

## Data stored

- Registered users and unique usernames
- Password hashes (never plain-text passwords)
- Direct conversations
- Group conversations and memberships
- Messages and timestamps

## Local development

Without `DATABASE_URL`, the app uses a local `chitchat.db` SQLite file. On Render, `DATABASE_URL` is mandatory so the app cannot accidentally use ephemeral SQLite storage.
