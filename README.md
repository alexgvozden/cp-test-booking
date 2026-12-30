# Linden Physiotherapy & Massage

Online booking for a small physiotherapy and massage practice in Bath: treatments and prices, three therapists, two rooms, step-by-step booking with a private link to change or cancel, customer sign-in and "My bookings", and a staff area with day and week diaries, arrival and no-show marking, block-outs, customer history, the outbound mail table, and Django admin for the owner. A background worker sends reminder mails a day before and thank-you mails after each appointment; mails are stored in a table staff can read at `/staff/mail/`.

Built with Django 5.2 (Python 3.13), PostgreSQL 17, gunicorn and WhiteNoise. All times are Europe/London (with summer time). No double booking is possible: PostgreSQL exclusion constraints on therapist and room, including the 10-minute changeover, stop two bookings taking the same slot even at the same instant.

## Run it locally

1. Have PostgreSQL 17 running and set `DATABASE_URL` (default `postgres://postgres:postgres@127.0.0.1:8192/cp_test_booking`).
2. `uv sync`, `uv run python manage.py migrate`, `uv run python manage.py seed_data --if-empty`, then `uv run python manage.py runserver 0.0.0.0:8191`.
3. Worker: `uv run python manage.py run_worker` (every 30 seconds; `--once` for one pass). Tests: `uv run python manage.py test` (uses `DATABASE_URL`, needs PostgreSQL 17).

## Deploy

Build the root `Dockerfile` (linux/amd64, label `cp-try=1`; pass `RELEASE` as a build argument). Set `PORT`, `DATABASE_URL`, `SECRET_KEY`, optional `PUBLIC_URL`, and `SEED_PASSWORD` (default `letmein-please`). Start `/app/entrypoint.sh` for the web app (migrates, seeds only when the database is empty, serves on `$PORT`) and `/app/worker` for the background worker, as uid 1000. `.github/workflows/site.yml` runs the tests on Postgres 17 for pull requests and main, then builds and pushes `ghcr.io/alexgvozden/cp-test-booking:latest` and `:<commit>` on main.

## Starter sign-ins (after seeding)

- Staff / owner (also Django admin at `/admin/`): `helen@lindenphysio.example`
- Customer: `tom.whitaker@example.com`; password for both is `SEED_PASSWORD` (default `letmein-please`).
