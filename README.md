<p align="center">
  <img src="src/static/img/hero-students-800.webp" alt="Students studying together" width="520">
</p>

<h1 align="center">Studiamo</h1>

<p align="center">
  <b>Learn, practise and sit your exams for real, on a phone or a computer.</b><br>
  A study and exam platform for Cameroonian students and lecturers, in English and French.
</p>

<p align="center">
  <a href="https://github.com/yvesdylane/studiamo/actions/workflows/ci.yml"><img src="https://github.com/yvesdylane/studiamo/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/yvesdylane/studiamo/actions/workflows/deploy.yml"><img src="https://github.com/yvesdylane/studiamo/actions/workflows/deploy.yml/badge.svg" alt="Deploy"></a>
  <a href="https://studiamo.code-alchemists.dev"><img src="https://img.shields.io/badge/live-studiamo.code--alchemists.dev-5b2a86" alt="Live site"></a>
  <a href="https://m8ven.ai/mcp/yvesdylane/studiamo?s=readme"><img src="https://m8ven.ai/badge/mcp/yvesdylane/studiamo" alt="M8ven Score"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
</p>

---

Lecturers write notes, exercises and exams. Students read, practise, earn exp and climb the ranks, then sit timed exams under real exam conditions. Studiamo is growing into an **exam simulator for the GCE, HND, BTS, BEPC, Probatoire, Baccalauréat and the concours**: real paper formats, real timings and real grades.

## What it does

### For students
- **Notes** with runnable code, diagrams and comparisons, written in [Studiamo Markdown](docs/studiamo-markdown.md).
- **Exercises and exams** with automatic marking for multiple-choice questions, and a review of every answer with its explanation.
- **Short answers and typed essays marked automatically** against the lecturer's model answers and key words (spelling slips and accents forgiven). Unsure marks and every essay go to the lecturer with a suggested mark; students see the key words they found and missed.
- **Exp, levels and ranks** (F1 to S5), daily tasks, streaks, badges, a leaderboard with privacy settings, and a seven-axis skill graph.
- **Join an exam with a code**, with or without an account: guests get a link to the exam by email.

### Exams under real conditions
- One question at a time, a timer that keeps running, and a layout made for phones.
- **Exam guard:** the exam runs in full screen. Leaving it asks first, then submits. Leaving the tab or app gives a warning, then submits on the second time. Split screen and pop-up windows hide the questions. The screen stays awake.
- **Entry check:** before starting, the student tests camera and microphone and films the room; the lecturer lets each person in from a waiting room.
- Exam pages count down to the opening time and open by themselves.

### For lecturers
- A studio for courses, topics, notes, a question bank, exercises and exams.
- **Import notes with AI** (Word, PowerPoint, PDF, text) using your own Claude, Gemini or OpenAI key, and an **MCP server** so your AI assistant can write notes and create exams for you.
- **Live results** that update by themselves, what happened during each attempt, marking of written answers, and **export to Excel**.
- Admins review content and set its exp before students see it.

## Built with

| | |
|---|---|
| Web | Python 3.15, Flask 3, Jinja, Flask-Babel (English and French) |
| Data | PostgreSQL 16, SQLAlchemy 2, Alembic (migrations run when the app starts) |
| Front end | Tailwind CSS 4 (standalone CLI, no Node), plain JavaScript |
| Sign-in | Email and password with email verification, Google sign-in (Authlib) |
| Email | Resend |
| AI | Anthropic Claude, Google Gemini, OpenAI (the user's own keys, encrypted) |
| Hosting | Gunicorn behind nginx on an Ubuntu server, deployed by GitHub Actions |

## Run it on your computer

You need [uv](https://docs.astral.sh/uv/) and a PostgreSQL database.

```bash
git clone git@github.com:yvesdylane/studiamo.git
cd studiamo
uv sync
cp .env.example .env        # then fill in DATABASE_URL and SECRET_KEY at least
uv run python main.py       # http://localhost:3000
```

The database is migrated when the app starts. Every setting is explained in [`.env.example`](.env.example). Without `RESEND_API_KEY`, emails (verification links, exam links) are written to the log instead of being sent.

### After changing templates, styles or text

```bash
uv run tailwindcss -i src/styles/app.css -o src/static/css/app.css --minify   # styles
uv run pybabel extract -F babel.cfg -k _l -o messages.pot --no-location .
uv run pybabel update --no-wrap -i messages.pot -d src/translations            # then fill messages.po
uv run pybabel compile -d src/translations                                     # French
```

The built CSS and the compiled French file are committed, so the server builds nothing.

## Tests

Each suite is a script that creates its own `@studiamo-test.example` accounts and deletes them at the end. The suites only run on a **test database**: one whose name ends in `_test` (or `_ci`, as in CI), never on Supabase. Anything else stops them before they touch it (`tests/safety.py`). Make one once and point `TEST_DATABASE_URL` at it in `.env`; it takes over from `DATABASE_URL` for the tests only:

```bash
createdb studiamo_test
# in .env:
TEST_DATABASE_URL=postgresql://<user>:<password>@localhost:5432/studiamo_test
```

Then run a suite:

```bash
uv run python -m tests.test_exam_guard
```

Run one suite at a time. CI runs every suite on an empty database.

## How changes reach the live site

```
branch → pull request → CI passes → merge into main → CI again → automatic deploy
```

- **CI** ([`ci.yml`](.github/workflows/ci.yml)) checks that the Python files compile, that the built CSS and the French translations are up to date, that every migration runs on an empty PostgreSQL 16, and that every test suite passes.
- `main` only accepts pull requests whose CI passed.
- **Deploy** ([`deploy.yml`](.github/workflows/deploy.yml)) runs [`scripts/deploy.sh`](scripts/deploy.sh) on the server: it updates the code, installs the locked packages, restarts and waits for the site. If the site does not come back, the server returns to the previous version.

Server setup and the one-time deploy configuration are in [`docs/deploy.md`](docs/deploy.md).

## Project layout

```
src/
  app.py            the Flask app: settings, blueprints, migrations at start-up
  <domain>/         services and models: user, course, question, exercise, exam,
                    attempt, progress, review, ai, content, mail, storage
  web/              pages and routes (one blueprint per area)
  templates/        Jinja pages
  static/           built CSS, JavaScript (exam guard, entry check, note editor…), images
  styles/           Tailwind sources
  translations/     French
migrations/         Alembic migrations (raw SQL)
tests/              one script per area
docs/               Studiamo Markdown guide, deploy guide
scripts/deploy.sh   what Deploy runs on the server
```

Services take and return DTOs and raise errors from `src/base/ServiceErrors.py`; routes in `src/web/` stay thin.

## Roadmap

Done: a catalogue of official exams and their papers; a question bank tagged by exam, paper and year; short answers and essays marked by similarity and key words.

Next is the rest of the exam simulator:
- loading past papers with AI;
- mock papers of one year or mixed;
- real grades (A–E/U, marks out of 20);
- a review that explains every mistake;
- full exam sessions on your own timetable, with reminders;
- live invigilation.

## License

MIT: see [LICENSE](LICENSE).

---

<p align="center">Built by <b>Code Alchemists</b> · Knowledge and practice always pay off</p>
