import os
import tempfile
import unittest
from unittest import mock

import ai
import db
import email_scan
import triage


def mail(ref, subject="A message"):
    return {
        "id": ref,
        "from": "sender@example.com",
        "date": "2026-09-20",
        "subject": subject,
        "snippet": "Some short email text.",
    }


class EmailScanCostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmp.name, "life.db")
        self.conn = db.init()

    def tearDown(self):
        self.conn.close()
        db.DB_PATH = self.old_path
        self.tmp.cleanup()

    def test_non_commitments_are_paid_for_only_once(self):
        messages = [mail("<one>"), mail("<two>")]
        with (mock.patch.object(email_scan, "fetch", return_value=messages),
              mock.patch.object(triage, "available", return_value=False),
              mock.patch.object(ai, "find_commitments", return_value=[]) as extract):
            email_scan.scan(self.conn)
            email_scan.scan(self.conn)

        extract.assert_called_once()
        self.assertEqual(db.seen_refs(self.conn), {"<one>", "<two>"})
        outcomes = dict(self.conn.execute(
            "SELECT source_ref, outcome FROM email_reviews"
        ).fetchall())
        self.assertEqual(outcomes, {
            "<one>": "model_rejected",
            "<two>": "model_rejected",
        })

    def test_provider_failure_stays_retryable(self):
        messages = [mail("<retry>")]
        with (mock.patch.object(email_scan, "fetch", return_value=messages),
              mock.patch.object(triage, "available", return_value=False),
              mock.patch.object(ai, "find_commitments", side_effect=RuntimeError("down"))):
            with self.assertRaisesRegex(RuntimeError, "down"):
                email_scan.scan(self.conn)

        self.assertNotIn("<retry>", db.seen_refs(self.conn))

    def test_jev_rejects_ordinary_mail_before_extraction(self):
        ordinary = mail("<ordinary>", "Your weekly digest")
        bill = mail("<bill>", "Payment due")
        result = {
            "ref": "<bill>",
            "title": "Pay card",
            "due_date": "2026-09-25",
            "area": "Money",
            "rationale": "payment is due",
        }
        with (mock.patch.object(email_scan, "fetch", return_value=[ordinary, bill]),
              mock.patch.object(triage, "available", return_value=True),
              mock.patch.object(
                  triage, "select",
                  return_value=([bill], {"<ordinary>": 0.01, "<bill>": 0.97}),
              ),
              mock.patch.object(ai, "find_commitments", return_value=[result]) as extract):
            written = email_scan.scan(self.conn)

        self.assertEqual(written, ["Pay card"])
        sent = extract.call_args.args[0]
        self.assertEqual([item["id"] for item in sent], ["<bill>"])
        outcomes = dict(self.conn.execute(
            "SELECT source_ref, outcome FROM email_reviews"
        ).fetchall())
        self.assertEqual(outcomes, {
            "<ordinary>": "triage_rejected",
            "<bill>": "suggested",
        })

    def test_threshold_is_inclusive(self):
        low, edge = mail("<low>"), mail("<edge>")
        with mock.patch.object(
            triage, "score", return_value={"<low>": 0.29, "<edge>": 0.30}
        ):
            selected, _ = triage.select([low, edge], "2026-09-20")
        self.assertEqual([item["id"] for item in selected], ["<edge>"])

    def test_completion_pass_sends_only_new_mail_when_tasks_are_unchanged(self):
        task_id = db.add_task(self.conn, "Pay card", area="Money")
        db.set_kv(self.conn, "completions_scanned_task_id", str(task_id))
        old = mail("<old>", "Old receipt")
        fresh = mail("<fresh>", "New receipt")

        with mock.patch.object(ai, "find_completions", return_value=[]) as classify:
            email_scan._scan_completions(self.conn, [old, fresh], [fresh])

        classify.assert_called_once()
        sent_mail, sent_tasks = classify.call_args.args[:2]
        self.assertEqual([item["id"] for item in sent_mail], ["<fresh>"])
        self.assertEqual([item["id"] for item in sent_tasks], [task_id])

    def test_completion_pass_covers_each_changed_pair_once(self):
        old_task = db.add_task(self.conn, "Old task")
        db.set_kv(self.conn, "completions_scanned_task_id", str(old_task))
        new_task = db.add_task(self.conn, "New task")
        old = mail("<old>", "Old receipt")
        fresh = mail("<fresh>", "New receipt")

        with mock.patch.object(ai, "find_completions", return_value=[]) as classify:
            email_scan._scan_completions(self.conn, [old, fresh], [fresh])

        self.assertEqual(classify.call_count, 2)
        new_mail_call, new_task_call = classify.call_args_list
        self.assertEqual(
            [item["id"] for item in new_mail_call.args[0]], ["<fresh>"])
        self.assertEqual(
            [item["id"] for item in new_mail_call.args[1]], [old_task, new_task])
        self.assertEqual(
            [item["id"] for item in new_task_call.args[0]], ["<old>"])
        self.assertEqual(
            [item["id"] for item in new_task_call.args[1]], [new_task])


if __name__ == "__main__":
    unittest.main()
