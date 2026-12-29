# Quaid-i-Azam Quiz

A small Flask score controller and audience scoreboard for a three-round competition. Quiz questions are handled outside this app.

## Run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000/control` on the operator device and `/display` on the audience screen. Both pages stay in sync while the app is running.

## Round format

- Round 1 starts with Pool A and Pool B, seven teams per pool. More pools and teams can be added while Round 1 is active. Pools can also be removed; removing a pool deletes its Round 1 teams.
- The operator chooses how many top teams advance from each pool to the semifinal. Teams currently in a qualifying position get an `ON TRACK` highlight.
- Advancing from the semifinal selects the two highest scoring teams for the final.
- A tie at an advancement cutoff opens a sudden-death tie-break. The operator marks each tied team's answer to the same question and resolves the question: one correct answer advances that team; multiple correct answers eliminate incorrect teams and continue if needed; all incorrect answers repeat with a new question. Tie-breaks can also be started from a pool, semifinal, or final table.
- The audience screen can show all pool standings or one selected pool. A tie-break winner is listed first and marked without changing their points.
- The operator can edit team names, adjust scores, focus a team, and mark each of its five question results correct or incorrect from the control room. Each correct result automatically adds 10 points; changing it to incorrect removes those points. Manual score controls adjust by 10 points.
- Each team question has its own timer. The default is 10 seconds, and the operator can choose a different duration before starting or stopping a timer.

The default database is `quaid_quiz.sqlite3` in this folder. Set `QUIZ_DB` to use another path. Reset clears scores and returns the event to Round 1 while keeping the current Round 1 roster, names, and pool assignments.

Opening slide portrait: Muhammad Ali Jinnah, official studio portrait distributed by the Press Information Department of Pakistan in 1953; public domain in Pakistan. Source: https://commons.wikimedia.org/wiki/File:Muhammad_Ali_Jinnah.png.
