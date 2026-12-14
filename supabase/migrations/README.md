# Database migrations

Every `.sql` file added here is applied to production automatically by `.github/workflows/supabase-migrate.yml`
when it is pushed to `main`.

- Name new files `<YYYYMMDDHHMMSS>_<what>.sql` (e.g. `20261215093000_add_index.sql`). Never edit a file after it ran; add a new one.
- Write SQL that is safe to re-run where possible (`if not exists`, `create or replace`).
- SQL you already ran by hand: commit the file **and** add its version number to `BASELINE`. It is then recorded as
  applied without being executed again.
- Needs only the repository secret `SUPABASE_ACCESS_TOKEN` (no database password); without it the job is skipped.
