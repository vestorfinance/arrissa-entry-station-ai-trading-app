// Commands for a self-hosted (Docker) install that has gone wrong, shared by the
// install guide and the page a Community box shows when it cannot open its own
// database. One copy, so the two can never tell somebody different things.

// The database password. Postgres takes its password once, when its volume is first made, so a
// database left by an earlier try keeps the OLD one while Settings and keys writes a new one into
// .env. The app then cannot sign in to its own database, cannot tell this is a fresh install, and
// never offers to create the account. The fix sets the database to the password the containers
// were given; it reads it inside the container, because .env holds a blank DB_PASSWORD line from
// the example file above the real one and reading it by hand picks up both.
export const DB_SYNC = String.raw`docker compose exec db sh -c 'psql -U entrystation -d entrystation -c "ALTER USER entrystation PASSWORD '\''$POSTGRES_PASSWORD'\''"'`

// The same, typed inside `docker compose exec db bash`: PowerShell has no '\'' quoting.
export const DB_SYNC_INSIDE = `psql -U entrystation -d entrystation -c "ALTER USER entrystation PASSWORD '$POSTGRES_PASSWORD'"`

// Where every guide installs to.
export const HOME_DIR = '~/entrystation'
export const WIN_DIR = '$env:USERPROFILE\\entrystation'
