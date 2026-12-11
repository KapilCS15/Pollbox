# PollBox

A small polling app: people ask a question, others vote, and everyone sees live results.
Django + Django REST Framework backend, plain HTML/CSS/JavaScript front end (no build step).

## Quick start (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python manage.py migrate
python manage.py runserver
```

Open **http://127.0.0.1:8000/**, create an account, and ask your first question.
Optional: `python manage.py createsuperuser` and visit `/admin/` to browse the data.

macOS/Linux: same commands, but activate with `source .venv/bin/activate`.

## What you can do

- Create an account and log in (token authentication)
- Create a poll with 2 to 6 choices
- Vote once per poll, see results as percentage bars (the leading choice is highlighted)
- Peek at results before voting
- Close / reopen / delete your own polls
- Search polls, filter to "My polls", page through long lists
- Light and dark themes (follows your system, remembers your choice)

## The rules (enforced on the server, each one tested)

1. One vote per person per poll. This is guaranteed by a database **unique constraint**, not only by a check in code,
   so two simultaneous requests cannot both succeed.
2. No voting on a closed poll.
3. A vote's choice must belong to that poll.
4. Only the creator can close, reopen or delete a poll (anyone else gets 403).
5. Voting and creating need a login (401 otherwise). Reading polls is public.
6. Questions (max 200 chars) and choices (max 100) are trimmed; blanks and duplicate choices are rejected.

## API

All JSON under `/api/`. Send `Authorization: Token <token>` where a login is needed.

| Endpoint | Purpose |
|---|---|
| `POST /api/register/` `{username, password}` | Create account, returns `{token, user}` |
| `POST /api/login/` `{username, password}` | Returns `{token, user}` |
| `POST /api/logout/` | Invalidate your token |
| `GET /api/me/` | Who am I |
| `GET /api/polls/?search=&mine=1&page=` | List polls, newest first (10 per page) |
| `POST /api/polls/` `{question, choices:[...]}` | Create a poll |
| `GET /api/polls/{id}/` | One poll with choices and counts |
| `PATCH /api/polls/{id}/` `{is_open}` | Close or reopen (owner only) |
| `DELETE /api/polls/{id}/` | Delete (owner only) |
| `POST /api/polls/{id}/vote/` `{choice}` | Cast your vote |
| `GET /api/polls/{id}/results/` | Votes and percentages, sorted, with the leader(s) |

Example from PowerShell:

```powershell
$login = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/login/ `
  -ContentType "application/json" -Body '{"username":"kapil","password":"your-password"}'
Invoke-RestMethod -Uri http://127.0.0.1:8000/api/polls/ -Headers @{ Authorization = "Token $($login.token)" }
```

## How it is built (talking points)

- **Models**: `Poll` -> `Choice`, and `Vote` (poll, choice, user) with the unique constraint above.
- **No N+1 queries**: the list endpoint runs a constant number of queries however many polls exist. Vote counts come from `Count()`
  annotations, the caller's own vote from a `Subquery`, and choices are loaded with one `Prefetch`. A test proves it.
- **Passwords** are hashed by Django and checked against its password rules. Login and register are rate limited (20/min).
- **XSS-safe UI**: every piece of user text is inserted with `textContent`, never `innerHTML`. A test poll titled
  `<img onerror=...>` shows up as plain text.
- **Accessible UI**: real radio buttons styled as ballot boxes (keyboard works), labelled dialogs, visible focus, reduced-motion support.
- **Gotcha found by the tests**: Django ignores `Meta.ordering` on queries that use `Count()`, so the list is ordered explicitly.

## Tests

```powershell
python manage.py test
```

33 tests cover registration/login, every rule above, results maths (percentages, ties, zero votes), ownership, pagination,
search and the query-count check.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DJANGO_DEBUG` | `1` | Set `0` in production (then `DJANGO_SECRET_KEY` is required) |
| `DJANGO_SECRET_KEY` | dev key | Long random string in production |
| `DJANGO_ALLOWED_HOSTS` | localhost | Comma-separated hostnames |
| `SQLITE_PATH` | `db.sqlite3` | Database file location |
| `POLLBOX_AUTH_RATE` | `20/min` | Login/register rate limit |

## Deploying (Render, Railway, etc.)

Add `gunicorn` to your install step, run `python manage.py collectstatic --noinput && python manage.py migrate` on build,
and start with `gunicorn config.wsgi`. Set the environment variables above. SQLite is fine for a demo; for real traffic
switch `DATABASES` in `config/settings.py` to Postgres.

## Ideas for next steps

Poll expiry dates, allow changing your vote, share links to a single poll, a React version of the front end, or an
anonymous-voting mode.

## Layout

```
config/                   settings and root URLs
polls/models.py           Poll, Choice, Vote
polls/serializers.py      request/response shapes and validation
polls/views.py            API endpoints and voting rules
polls/tests/test_api.py   the 33 tests
polls/templates/polls/    index.html (the page)
polls/static/polls/       style.css, app.js (the UI)
```
