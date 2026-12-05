import os
import sqlite3
from pathlib import Path

path = Path(os.environ.get("ORCHESTRATION_DB") or Path.home() / ".orchestration" / "state.db").expanduser()
conn = sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True)
rows = conn.execute(
    "select decision_id, run_id, attempt_no, kind, status, created_at, substr(question, 1, 60) "
    "from decision_requests where status = 'PENDING' order by created_at"
).fetchall()
for row in rows:
    print(row)
print("count:", len(rows))
