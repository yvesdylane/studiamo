# Running Studiamo on a server

## First time

```bash
git clone git@github.com:yvesdylane/studiamo.git
cd studiamo
curl -LsSf https://astral.sh/uv/install.sh | sh     # installs uv
source ~/.bashrc
uv sync --frozen                                    # exact versions from uv.lock
```

Copy your `.env` to the server (never through git) and make sure it has a real
`SECRET_KEY`:

```bash
python3 -c "import secrets; print('SECRET_KEY=' + secrets.token_hex(32))" >> .env
```

`AI_KEYS_SECRET` must stay the same as wherever users saved AI keys, or those
keys can no longer be read (see `.env.example`).

## Start

```bash
uv run gunicorn --bind 0.0.0.0:3000 --workers 1 --threads 8 --timeout 900 main:app
```

- `0.0.0.0`: reachable from other machines.
- One worker, 8 threads: the app runs its database migrations at start-up, and
  several workers starting together would run them at the same time.
- `--timeout 900`: AI imports can take a few minutes.

Do not use `python main.py` on a server: it is Flask's development server with
the debugger on.

Keep it running after you log out (good enough for testing):

```bash
nohup uv run gunicorn --bind 0.0.0.0:3000 --workers 1 --threads 8 --timeout 900 main:app > studiamo.log 2>&1 &
tail -f studiamo.log                 # watch the log (Ctrl+C stops watching only)
pkill -f "gunicorn.*main:app"        # stop it
```

## Is it reachable?

```bash
curl -I http://localhost:3000/       # on the server: 200 OK
```

Then open `http://SERVER_IP:3000` from another machine. If it does not load,
the port is closed:

- the cloud provider's firewall (Oracle Cloud: the subnet's Security List;
  AWS: the security group) must allow TCP 3000 in;
- on the machine itself: `sudo ufw allow 3000/tcp`, or on Oracle's Ubuntu
  images `sudo iptables -I INPUT -p tcp --dport 3000 -j ACCEPT`.

## Update: automatic, through GitHub

Changes reach the server only through a pull request into `main`:

1. Work on a branch and open a pull request into `main`.
2. **CI** (`.github/workflows/ci.yml`) runs on the pull request: Python files compile, the
   built CSS and the French `.mo` are up to date, every migration runs on an empty
   PostgreSQL 16, and every suite in `tests/` passes.
3. The pull request can only be merged when CI has passed (branch rule on `main`).
4. On `main`, CI runs again on the merged commit; when it passes, **Deploy**
   (`.github/workflows/deploy.yml`) connects to the server over SSH and runs
   `scripts/deploy.sh`: fast-forward to that commit, `uv sync --frozen --no-dev`, restart,
   and wait for the site to answer. If it does not come back within a minute, the server
   returns to the previous commit and the run fails.

A redeploy by hand: GitHub → Actions → Deploy → Run workflow.

### One-time setup (already done if Deploy runs)

A key used only by GitHub to reach the server:

```bash
ssh-keygen -t ed25519 -N "" -C "github-deploy-studiamo" -f studiamo_deploy
ssh-copy-id -i studiamo_deploy.pub ubuntu@SERVER_IP      # adds it to ~/.ssh/authorized_keys
gh secret set DEPLOY_SSH_KEY < studiamo_deploy
ssh-keyscan -t ed25519 SERVER_IP | gh secret set DEPLOY_KNOWN_HOSTS
gh variable set DEPLOY_HOST --body SERVER_IP
gh variable set DEPLOY_USER --body ubuntu
rm studiamo_deploy studiamo_deploy.pub
```

Then, in the repository's Settings → Rules, protect `main`: require a pull request and the
`test` check from CI before merging, and block force pushes.

### By hand (only if GitHub cannot reach the server)

```bash
git pull
uv sync --frozen --no-dev
sudo systemctl restart studiamo      # or, without the service: stop gunicorn and start it again
```

New migrations run by themselves when the app starts. The built CSS
(`src/static/css/app.css`) and the French translations (`messages.mo`) are
committed, so the server builds nothing.

## Styles and translations (on your machine, before committing)

Styles are Tailwind: classes in the templates, shared components in
`src/styles/`. After changing either, rebuild:

```bash
uv run tailwindcss -i src/styles/app.css -o src/static/css/app.css --minify
```

Text is English in the code, translated to French in
`src/translations/fr/LC_MESSAGES/messages.po`. After adding or changing text:

```bash
uv run pybabel extract -F babel.cfg -k _l -o messages.pot --no-location .
uv run pybabel update -i messages.pot -d src/translations
# fill in the new empty msgstr lines in messages.po, then:
uv run pybabel compile -d src/translations
```

## Not yet working on http://SERVER_IP:3000

- Google login: Google only accepts registered addresses (a domain with https).
- Emails to anyone but you: verify a domain in Resend and set `MAIL_FROM` on it.
- Behind nginx with https, set `TRUST_PROXY=1` and `SESSION_COOKIE_SECURE=1`.
