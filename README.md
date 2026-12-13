# top-10 ladder

**Play it now: [top-ten-ladder.vercel.app](https://top-ten-ladder.vercel.app/)**

A daily ranking puzzle. Every day there is a new Top-10 list, such as the largest countries or the longest rivers, and your job is to put all 10 answers in the right order before you run out of lives.

## How to play

- The board has 10 rows, one for each rank. Type an answer into any row and press **guess**. The down and right arrow keys move to the next row, and the up and left arrow keys move to the previous one.
- Each guess is graded row by row:
  - **Green** means the right answer in the right spot. The row locks.
  - **Yellow** means the answer is in the top 10, but in a different spot.
  - **Grey** means it is not in the top 10.
- Every guess that doesn't finish the ladder costs one of your 5 lives. Solve all 10 rows to win.
- The **clear grey** button empties every box that is currently grey, including the check box, so you can type fresh guesses without deleting text by hand.
- Below the list there is an optional check box for one extra guess. When you press **guess**, it turns yellow if that answer is in the top 10 and grey if it isn't. It doesn't count toward finishing the ladder, and you can swap its text with any row.
- The category title starts mostly hidden, showing "Top 10", the ordering word after it (like "Largest" or "Most") and about a third of the next word. Each time you lose a life, more of the title is revealed, so you can't just search for it. The full title appears when the round ends.
- To move an answer, drag its row by the number (or any empty part of the row) onto another row to swap them. The colour travels with the answer, and typing in a row clears its colour. On a keyboard, hold Alt (Option on a Mac) and press an arrow key while typing in a row: up or left swaps with the row above, down or right swaps with the row below.
- Small typos are forgiven, and common alternative names work too ("USA", "Everest", "Bombay").

## Keyboard shortcuts

These work while your cursor is in one of the answer boxes.

| Keys | What it does |
| --- | --- |
| Down arrow or Right arrow | Moves to the next row and selects its text, so you can type over it. On the 10th row it moves to the check box. |
| Up arrow or Left arrow | Moves to the previous row and selects its text. From the check box it moves to the 10th row. |
| Enter | Moves to the next row. On the 10th row, or in the check box, it submits your guess. |
| Alt or Option + Up arrow, or + Left arrow | Swaps the current row with the row above it. In the check box it swaps with the 10th row. |
| Alt or Option + Down arrow, or + Right arrow | Swaps the current row with the row below it. On the 10th row it swaps with the check box. |
| Shift, Ctrl or Cmd + an arrow | Left alone, so selecting text and jumping by word work as usual. |
| Tab and Shift + Tab | Move between boxes and buttons, as in any web page. |

Notes:

- Locked green rows are skipped when you move between rows, and they can't be swapped.
- The arrows don't wrap around. Pressing Up on the first row or Down in the check box does nothing.
- Because Left and Right change rows, they no longer move the text cursor inside a box. Use Home, End, Backspace or a click to edit a typo.
- With a mouse or touch screen, you can also drag a row by its number onto another row, or onto the check box, to swap them.

## The daily puzzle

- Everyone gets the same puzzle each day. It changes at midnight in your own time zone.
- Solving it earns **1 point plus your current streak**. With no streak you get 1 point, with a 1-day streak you get 2, with a 2-day streak you get 3, and so on.
- Missing a day, or failing the puzzle, resets your streak.
- When you finish, a bar graph shows how many people solved it in 1, 2, 3, 4 or 5 guesses, and how many failed. Below it you can see what share of finishers you are ahead of or level with.
- **Copy result** gives you a spoiler-free summary to share.
- Once you finish the daily, you move on to **free play**: random categories with no points and no limit. There is a button to skip a category you don't like. The next daily appears when the countdown ends.

There are 30 categories, shuffled so none repeats within any 30-day stretch.

## Privacy

You can play without an account. Your streak, points and daily progress are tied to a random ID stored in a cookie in your browser, and no IP addresses are stored. Your browser's time zone is used to decide when your day starts. The font is hosted on this site, so your browser doesn't contact Google Fonts.

Without an account, each browser is its own player: a phone and a laptop on the same Wi-Fi are separate, and clearing your cookies, using private browsing, or switching to another browser or device starts you fresh.

You can also sign up with just your email address, with no password. We email you a one-time sign-in link that works for 30 minutes. Opening it saves your streak and points to your email, so you can restore them in another browser or after clearing your cookies by requesting a link for the same address. Your browser keeps its cookie ID even after you sign up, so you can keep playing without signing in again.

We don't store your email address. We keep only a scrambled copy of it, plus a shortened version such as m***@gmail.com to show which account you're signed in with. To limit abuse, sign-in requests are counted per email address, browser and network address for up to an hour, using scrambled values that are deleted automatically.

## Project layout

    app.py               game logic, daily schedule, scoring and storage
    categories.py        all Top-10 lists
    templates/index.html the whole front end (HTML, CSS and JavaScript)
    favicons/            favicon, app icons and the social preview image
    fonts/               the Syne Mono font files and their license (SIL Open Font License)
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
- Titles must start with "Top 10" followed by an ordering word such as "Largest", "Most" or "Earliest". That word and about a third of the next one are shown from the start, and the rest is revealed as lives are lost: one more word per life if the title has exactly 5 words (not counting anything in parentheses), otherwise a fifth of the remaining letters per life. Anything in parentheses stays hidden until the round ends.
- Adding or removing categories changes the daily schedule, so do it before launch if you can.

To check that every category has exactly 10 answers:

    python3 -c "from categories import CATEGORIES; print({k: len(v['answers']) for k, v in CATEGORIES.items() if len(v['answers']) != 10} or 'ok')"

Many figures are approximate and come from census, UN and similar public sources. If you spot an error, please open an issue or a pull request.
