import tempfile
import unittest
from pathlib import Path
from unittest import mock

import orchestration_watcher as watcher
from orchestration_mcp.db import connect, migrate


def make_run(worker: str, execution: str) -> dict:
    return {
        "group": "g-1",
        "worker": worker,
        "execution": execution,
        "verification": "NOT_STARTED",
        "cancellation": "NONE",
    }


class SessionLoadTests(unittest.TestCase):
    def test_first_poll_treats_history_as_baseline(self) -> None:
        current = {
            "groups": {},
            "runs": {f"r{i}": make_run("qoder", "SUCCEEDED") for i in range(5)},
            "pending_decisions": [],
        }
        counted: dict = {}
        alerted: set = set()
        warnings = watcher.session_load_warnings(current, None, counted, alerted)
        self.assertEqual(warnings, [])
        self.assertEqual(counted, {"qoder": set()})

    def test_new_runs_alert_once_at_threshold(self) -> None:
        counted: dict = {}
        alerted: set = set()
        previous = {"groups": {}, "runs": {}, "pending_decisions": []}
        self.assertEqual(watcher.session_load_warnings(previous, None, counted, alerted), [])
        warnings: list[str] = []
        for i in range(3):
            current = {
                "groups": {},
                "runs": {**previous["runs"], f"n{i}": make_run("zcode", "RUNNING")},
                "pending_decisions": [],
            }
            warnings += watcher.session_load_warnings(current, previous, counted, alerted)
            previous = current
        self.assertEqual(len(warnings), 1)
        self.assertIn("SESSION_LOAD: worker zcode has picked up 3 distinct runs", warnings[0])
        current = {
            "groups": {},
            "runs": {**previous["runs"], "n3": make_run("zcode", "RUNNING")},
            "pending_decisions": [],
        }
        self.assertEqual(watcher.session_load_warnings(current, previous, counted, alerted), [])

    def test_pending_to_running_counts_as_new_run(self) -> None:
        counted: dict = {}
        alerted: set = set()
        previous = {"groups": {}, "runs": {"r1": make_run("qoder", "PENDING")}, "pending_decisions": []}
        watcher.session_load_warnings(previous, None, counted, alerted)
        current = {"groups": {}, "runs": {"r1": make_run("qoder", "RUNNING")}, "pending_decisions": []}
        self.assertEqual(watcher.session_load_warnings(current, previous, counted, alerted), [])
        self.assertEqual(counted["qoder"], {"r1"})


class DiffStateTests(unittest.TestCase):
    def test_reports_dispatch_status_change_and_new_decision(self) -> None:
        previous = {"groups": {"g-1": "ACTIVE"}, "runs": {}, "pending_decisions": []}
        current = {
            "groups": {"g-1": "SUCCEEDED", "g-2": "ACTIVE"},
            "runs": {},
            "pending_decisions": [{"decision_id": "d-1", "run_id": "r-1", "status": "PENDING"}],
        }
        joined = "\n".join(watcher.diff_state(previous, current))
        self.assertIn("group g-1 status: ACTIVE -> SUCCEEDED", joined)
        self.assertIn("group g-2 dispatched (status ACTIVE)", joined)
        self.assertIn("PENDING decision awaiting Codex: d-1", joined)

    def test_initial_diff_only_reports_initialization(self) -> None:
        current = {"groups": {"g-1": "ACTIVE"}, "runs": {}, "pending_decisions": []}
        self.assertEqual(watcher.diff_state(None, current), ["watcher initialized"])


class ReadStateTests(unittest.TestCase):
    def test_read_state_opens_read_only_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.db"
            conn = connect(db_path)
            migrate(conn)
            conn.execute(
                "INSERT INTO task_groups(task_group_id,dispatch_id,title,task,base_repository,base_commit,acceptance_spec,status,created_at,updated_at)"
                " VALUES('g-1','d-1','t','task','C:/repo','abc123','spec','ACTIVE','now','now')"
            )
            conn.execute(
                "INSERT INTO worker_runs(run_id,task_group_id,worker_id,current_attempt,execution_status,verification_status,cancellation_status,created_at,updated_at)"
                " VALUES('r-1','g-1','qoder',1,'PENDING','NOT_STARTED','NONE','now','now')"
            )
            conn.commit()
            conn.close()
            with mock.patch.object(watcher, "DB_PATH", db_path):
                state = watcher.read_state()
        self.assertEqual(state["groups"], {"g-1": "ACTIVE"})
        self.assertEqual(state["runs"]["r-1"]["worker"], "qoder")
        self.assertEqual(state["pending_decisions"], [])


class PollOnceTests(unittest.TestCase):
    def _add_run(self, db_path: Path, group_id: str, run_id: str, worker: str, status: str) -> None:
        conn = connect(db_path)
        migrate(conn)
        conn.execute(
            "INSERT OR IGNORE INTO task_groups(task_group_id,dispatch_id,title,task,base_repository,base_commit,acceptance_spec,status,created_at,updated_at)"
            " VALUES(?,'d-'||?,'t','task','C:/repo','abc123','spec','ACTIVE','now','now')",
            (group_id, group_id),
        )
        conn.execute(
            "INSERT INTO worker_runs(run_id,task_group_id,worker_id,current_attempt,execution_status,verification_status,cancellation_status,created_at,updated_at)"
            " VALUES(?,?,?,1,?,'NOT_STARTED','NONE','now','now')",
            (run_id, group_id, worker, status),
        )
        conn.commit()
        conn.close()

    def test_historical_runs_do_not_raise_session_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "state.db"
            status_path = tmp_path / "status.json"
            events_path = tmp_path / "events.log"
            for i in range(10):
                self._add_run(db_path, f"hg{i}", f"h{i}", "qoder", "SUCCEEDED")
            with mock.patch.multiple(
                watcher, DB_PATH=db_path, STATUS_PATH=status_path, EVENTS_PATH=events_path
            ):
                counted: dict = {}
                alerted: set = set()
                previous = watcher.poll_once(None, counted, alerted)
                self.assertNotIn("SESSION_LOAD", events_path.read_text(encoding="utf-8"))
                self.assertEqual(counted, {"qoder": set()})
                for i in range(3):
                    self._add_run(db_path, f"ng{i}", f"n{i}", "qoder", "RUNNING")
                    previous = watcher.poll_once(previous, counted, alerted)
                log = events_path.read_text(encoding="utf-8")
            self.assertEqual(log.count("SESSION_LOAD"), 1)
            self.assertIn("picked up 3 distinct runs", log)
            snapshot = status_path.read_text(encoding="utf-8")
            self.assertIn('"runs_since_start": {\n    "qoder": 3\n  }', snapshot)


if __name__ == "__main__":
    unittest.main()
