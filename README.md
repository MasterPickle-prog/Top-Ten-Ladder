# top-10 ladder

A daily ranking puzzle. Fill in all 10 spots of a Top-10 list before you run out of lives.

## Run locally

    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
    python app.py

Open http://127.0.0.1:5000. Streaks and points are saved in a local `ladder.db` file.

## Deploy to Vercel

1. Push this folder to a Git repository and import it in Vercel, or run `vercel` from this folder.
2. In the project's Environment Variables, add:
   - `SECRET_KEY`: a long random string. Generate one with `python3 -c "import secrets; print(secrets.token_hex(32))"`.
   - `TIMEZONE`: the time zone the daily resets in, for example `America/Los_Angeles`. Without it the daily resets at midnight UTC.
3. In the project's Storage tab, add an Upstash Redis database from the Marketplace and connect it to the project. This sets `KV_REST_API_URL` and `KV_REST_API_TOKEN`, which the app uses to save streaks, points and daily progress.
4. Redeploy so the new variables take effect.

Vercel's filesystem is read-only, so without the Redis store streaks, points and the shared results graph will not persist.

## Add a category

Copy any entry in `categories.py`, give it a new id, and list 10 answers in rank order. Adding or removing categories reshuffles the daily schedule.