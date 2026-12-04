# top-10 ladder

A daily ranking puzzle. Every day there is a new Top-10 list, such as the largest countries or the longest rivers, and your job is to put all 10 answers in the right order before you run out of lives.

## How to play

- The board has 10 rows, one for each rank. Type an answer into any row and press **guess**. The down and right arrow keys move to the next row, and the up and left arrow keys move to the previous one.
- Each guess is graded row by row:
  - **Green** means the right answer in the right spot. The row locks.
  - **Yellow** means the answer is in the top 10, but in a different spot.
  - **Grey** means it is not in the top 10.
- Every guess that doesn't finish the ladder costs one of your 5 lives. Solve all 10 rows to win.
- To move an answer, drag its row by the number (or any empty part of the row) onto another row to swap them. The colour travels with the answer, and typing in a row clears its colour. On a keyboard, hold Alt and press the up or down arrow while typing in a row.
- Small typos are forgiven, and common alternative names work too ("USA", "Everest", "Bombay").

## Keyboard shortcuts

These work while your cursor is in one of the answer boxes.

| Keys | What it does |
| --- | --- |
| Down arrow or Right arrow | Moves to the next row and selects its text, so you can type over it. |
| Up arrow or Left arrow | Moves to the previous row and selects its text. |
| Enter | Moves to the next row. On the last open row it submits your guess. |
| Alt + Up arrow | Swaps the current row with the row above it. |
| Alt + Down arrow | Swaps the current row with the row below it. |
| Shift, Ctrl or Cmd + an arrow | Left alone, so selecting text and jumping by word work as usual. |
| Tab and Shift + Tab | Move between boxes and buttons, as in any web page. |

Notes:

- Locked green rows are skipped when you move between rows, and they can't be swapped.
- The arrows don't wrap around. Pressing Up on the first row or Down on the last row does nothing.
- Because Left and Right change rows, they no longer move the text cursor inside a box. Use Home, End, Backspace or a click to edit a typo.
- With a mouse or touch screen, you can also drag a row by its number onto another row to swap them.

## The daily puzzle

- Everyone gets the same puzzle each day. It changes at midnight in your own time zone.
- Solving it earns **1 point plus your current streak**. With no streak you get 1 point, with a 1-day streak you get 2, with a 2-day streak you get 3, and so on.
- Missing a day, or failing the puzzle, resets your streak.
- When you finish, a bar graph shows how many people solved it in 1, 2, 3, 4 or 5 guesses, and how many failed. Below it you can see what share of finishers you are ahead of or level with.
- **Copy result** gives you a spoiler-free summary to share.
- Once you finish the daily, you move on to **free play**: random categories with no points and no limit. There is a button to skip a category you don't like. The next daily appears when the countdown ends.

There are 30 categories, shuffled so none repeats within any 30-day stretch.

## Privacy

There are no accounts. Your streak, points and daily progress are tied to a random ID stored in a cookie in your browser, and no IP addresses are used or stored. Your browser's time zone is used to decide when your day starts. This means each browser is its own player: a phone and a laptop on the same Wi-Fi are separate, and clearing your cookies, using private browsing, or switching to another browser or device starts you fresh.

## Run it locally

You need Python 3.9 or newer.

    git clone <this repository>
    cd top10-ladder
    python3 -m venv venv
    source venv/bin/activate
    pip install -r requirements.txt
    python app.py

On Windows, activate the environment with `venv\Scripts\Activate.ps1`. Then open http://127.0.0.1:5000.

Locally, progress is saved in a `ladder.db` file next to the app.

## Project layout

    app.py               game logic, daily schedule, scoring and storage
    categories.py        all Top-10 lists
    templates/index.html the whole front end (HTML, CSS and JavaScript)
    favicons/            favicon and app icons
    requirements.txt     Python dependencies

All answers stay on the server. The page only receives an answer once a row is solved or the round ends.

## Add a category

Open `categories.py` and add an entry with a new id and 10 answers in rank order:

    "tallest_example": {
        "title": "Top 10 Tallest Examples",
        "answers": [
            a("First answer", "a fun detail", "alias one", "alias two"),
            ...
        ],
        "decoys": ["Near Miss"],
    },

- `a(name, detail, *aliases)` builds one answer. The detail is shown when the row is revealed.
- `decoys` is optional. It lists real wrong answers that look so much like a correct one that they would be accepted as a typo.
- Adding or removing categories changes the daily schedule, so do it before launch if you can.

To check that every category has exactly 10 answers:

    python3 -c "from categories import CATEGORIES; print({k: len(v['answers']) for k, v in CATEGORIES.items() if len(v['answers']) != 10} or 'ok')"

Many figures are approximate and come from census, UN and similar public sources. If you spot an error, please open an issue or a pull request.

## Host your own copy

The app is a standard Flask app and runs on Vercel without extra configuration. It reads these environment variables:

| Variable | Needed | What it does |
| --- | --- | --- |
| `SECRET_KEY` | Yes, when hosted | Signs cookies and hashes player IDs before they are stored. Use a long random string and keep it stable. |
| `KV_REST_API_URL` and `KV_REST_API_TOKEN` | For hosting on Vercel | Connect an Upstash Redis database. Without it, streaks, points and the results graph are not saved on serverless hosting. |
| `TIMEZONE` | No | Fallback time zone for visitors whose browser doesn't report one, such as `America/Los_Angeles`. Defaults to UTC. |
| `CLIENT_TIMEZONE` | No | Set to `0` to ignore visitors' time zones and reset the daily at midnight in `TIMEZONE`. |
| `TRUST_PROXY` | No | Set to `1` if you run behind your own reverse proxy so the page's public address (https and host name) is detected correctly. Always on in Vercel. |
| `SITE_URL` | No | The public address of your site, such as `https://example.com`. Used for the canonical link, sitemap and search-engine site name. Defaults to the address the page is served from. |
| `LADDER_DB` | No | Path of the local SQLite file. Defaults to `ladder.db`. |
